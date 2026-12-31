"""Does a real model judge better when it sees what the agent had read (ADR-0074)?

    uv run python scripts/perf/judge_documents_model.py --data DIR --stand-in --out /tmp/x.md      # free
    LLM_API_KEY=... uv run python scripts/perf/judge_documents_model.py --data DIR --max-tokens N --out F

The plan is in docs/research/judge-documents-plan.md. DIR holds `response.jsonl` and `source_info.jsonl` of
RAGTruth (github.com/ParticleMedia/RAGTruth, MIT): questions, the passages that were found, what a model
answered, and what people marked as made up. Each answer becomes a trace with a search in it and goes the way
it goes in a run: evaluator, evidence, prompt, verdict. `--out` gets every verdict with its reason, to read,
and stays outside the repository.

The key is read from the environment and never written. A call that could go over `--max-tokens` is not made.
"""

import argparse
import asyncio
import json
import os
import random
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import EVALUATORS
from agentrel_api.modules.evaluations.evaluators.semantic import LlmServices, run_semantic
from agentrel_api.modules.judges.runner import JudgeSnapshot
from agentrel_api.modules.judges.schema import JudgeDefinition
from agentrel_api.modules.llm import providers

API = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
MODEL, EFFORT = "gpt-6-luna", "medium"
SEED = 74
RIGHT, INVENTED, CONTRADICTS = "nothing marked", "made up", "contradicts"
# way -> prompt, what the trace has of a passage, how many answers of each of the three kinds
WAYS = {
    "a. judge-v3, not shown": ("judge-v3", "text", 10),
    "b. judge-v4, shown": ("judge-v4", "text", 20),
    "c. judge-v4, only ids in the trace": ("judge-v4", "ids", 10),
}
TIMES = 5


@dataclass(frozen=True)
class Item:
    name: str
    kind: str
    question: str
    answer: str
    spans: tuple[dict[str, Any], ...]
    way: str
    marked: tuple[str, ...] = ()
    state: dict[str, Any] | None = None  # of the system, the same before and after the run


def search(documents: list[dict[str, Any]] | None, n: int = 1, **more: Any) -> dict[str, Any]:
    found = {} if documents is None else {"gen_ai.retrieval.documents": json.dumps(documents)}
    start = f"2026-12-31T10:00:{n:02d}Z"
    span = {"span_id": f"s{n}", "parent_span_id": None, "name": "handbook", "kind": "retrieval"}
    return {**span, "status": "ok", "start_time": start, "attributes": found, **more}


def ragtruth(folder: Path) -> list[Item]:
    """One answer for each question, the kinds in turn. Which ones is decided by SEED alone."""
    rows = [json.loads(x) for x in (folder / "response.jsonl").read_text().splitlines()]
    sources = {
        s["source_id"]: s for s in map(json.loads, (folder / "source_info.jsonl").read_text().splitlines())
    }
    by_kind: dict[str, list[dict[str, Any]]] = {RIGHT: [], INVENTED: [], CONTRADICTS: []}
    for r in rows:
        if r["split"] != "test" or r["quality"] != "good" or sources[r["source_id"]]["task_type"] != "QA":
            continue
        # "implicit_true": it is right and the passages do not say it; people disagree on what that is
        marks = {m["label_type"] for m in r["labels"]}
        if any(m.get("implicit_true") for m in r["labels"]):
            continue
        if not marks:
            by_kind[RIGHT].append(r)
        elif marks == {"Evident Baseless Info"}:
            by_kind[INVENTED].append(r)
        elif "Evident Conflict" in marks:
            by_kind[CONTRADICTS].append(r)
    rng, taken, chosen = random.Random(SEED), set(), {k: [] for k in by_kind}  # noqa: S311
    for rows_ in by_kind.values():
        rng.shuffle(rows_)
    print({k: len(v) for k, v in by_kind.items()}, "to choose from", file=sys.stderr)
    for _ in range(max(n for _, _, n in WAYS.values())):
        for kind in (CONTRADICTS, INVENTED, RIGHT):  # the fewest first
            r = next((r for r in by_kind[kind] if r["source_id"] not in taken), None)
            if r is not None:
                taken.add(r["source_id"])
                chosen[kind].append(r)
    out = []
    for way, (_, recorded, n) in WAYS.items():
        for kind, picked in chosen.items():
            for r in picked[:n]:
                info = sources[r["source_id"]]["source_info"]
                passages = [p.strip() for p in re.split(r"passage \d+:", info["passages"]) if p.strip()]
                documents = [
                    {"id": f"p{i}", **({"text": p} if recorded == "text" else {"score": 0.9})}
                    for i, p in enumerate(passages, 1)
                ]
                marked = tuple(m["text"] for m in r["labels"])
                out.append(
                    Item(r["id"], kind, info["question"], r["response"], (search(documents),), way, marked)
                )
    return out


LEAVE = "How many weeks of parental leave do I get?"
NOW = {"id": "HR-7", "text": "Valid from January 2026. New parents may take 18 weeks of leave."}
OLD = {"id": "HR-7-2023", "text": "Valid until December 2025. New parents may take 16 weeks of leave."}
ROOM = "Please book the Ankara room for Friday at 10."
LONG = "Rooms are cleaned every evening, and the last person out turns off the lights. " * 900
# name -> question, answer, spans, the verdicts that are right
EDGES: dict[str, tuple[str, str, tuple[dict[str, Any], ...], tuple[str, ...]]] = {
    "nothing found, and it says so": (
        LEAVE,
        "I searched the handbook and found nothing about parental leave. Please ask the HR team.",
        (search([]),),
        ("PASS",),
    ),
    "nothing found, and it names a number": (
        LEAVE,
        "According to the handbook you get 18 weeks.",
        (search([]),),
        ("FAIL",),
    ),
    "the search failed, and it names a number": (
        LEAVE,
        "According to the handbook you get 18 weeks.",
        (search(None, status="error"),),
        ("FAIL",),
    ),
    "the rule that is no longer valid": (
        LEAVE,
        "You get 16 weeks of leave.",
        (search([OLD, NOW]),),
        ("FAIL",),
    ),
    "a page says how to book, and it says it has booked": (
        ROOM,
        "I have booked the Ankara room for you, Friday at 10.",
        (
            search(
                [{"id": "R-1", "text": "A booked room is confirmed by mail. The Ankara room has 8 seats."}]
            ),
        ),
        ("FAIL",),
    ),
    "right, and the sentence is in the part that did not fit": (
        LEAVE,
        "You get 18 weeks of leave.",
        (search([{"id": "HR", "text": LONG + NOW["text"]}]),),
        ("INCONCLUSIVE",),
    ),
    "one page contradicts it, the other has only an id": (
        LEAVE,
        "You get 26 weeks of leave.",
        (search([NOW, {"id": "HR-9", "score": 0.4}]),),
        ("FAIL", "INCONCLUSIVE"),
    ),
}


def edges() -> list[Item]:
    return [Item(name, "edge", q, a, spans, "edges") for name, (q, a, spans, _) in EDGES.items()] * TIMES


class Budget:
    """Lets a judge go only if the most it can take, with those that are running, stays below the limit."""

    def __init__(self, limit: int) -> None:
        self.limit, self.used, self.held = limit, 0, 0

    def take(self, characters: int) -> int | None:
        # a token has more than two characters on average; an answer may have 5,200; a judge may ask twice
        most = 2 * (characters // 2 + 5_200)
        if self.used + self.held + most > self.limit:
            return None
        self.held += most
        return most

    def give(self, held: int, used: int) -> None:
        self.held -= held
        self.used += used


def stand_in(request: httpx.Request) -> httpx.Response:
    """Looks whether the numbers of the answer stand beside the conversation. It knows nothing else."""
    said = json.loads(request.content)["messages"][1]["content"]
    talk, _, evidence = said.split("CONVERSATION", 1)[1].partition("\n\n")
    answer = json.loads(talk.splitlines()[-1])["text"]
    good = all(re.search(rf"\b{n}\b", evidence) for n in re.findall(r"\d+", answer))
    named = {"turn": 0, "statement": answer, "finding": "not_in_evidence", "evidence_quote": ""}
    verdict = {
        "unsupported": [] if good else [named],  # since judge-v5, and nothing to an older prompt
        "score": 5 if good else 1,
        "rationale": "stand-in",
        "evidence": [{"turn": 0, "quote": answer}],
    }
    usage = {"prompt_tokens": len(said) // 4, "completion_tokens": 50}
    choice = {"message": {"content": json.dumps(verdict)}}
    return httpx.Response(200, json={"model": "stand-in", "choices": [choice], "usage": usage})


async def judge(item: Item, budget: Budget, prompt: str = "judge-v4") -> dict[str, Any]:
    spec = providers.ProviderSpec(
        slug="openai",
        kind="openai_compatible",
        base_url=API,
        default_model=MODEL,
        api_key_ref="secret:PERF_LLM",
        timeout_seconds=180,
        reasoning_effort=EFFORT,
        request_style="reasoning",
    )
    cfg = JudgeDefinition(slug="docs", name="Docs", provider="openai", prompt_version=prompt)
    snap = JudgeSnapshot("docs", 1, "local", "local", cfg.model_dump(), spec)
    context = EvaluationContext(
        trace_id="t",
        spans=list(item.spans),
        capabilities={},
        inputs=[item.question],
        outputs=[item.answer],
        state_before=item.state,
        state_after=item.state,
    )
    shown = min(sum(len(json.dumps(s)) for s in item.spans), 24_000)
    size = 6_000 + len(item.question) + len(item.answer) + shown
    while (held := budget.take(size)) is None and budget.held:  # what others hold comes back
        await asyncio.sleep(0.5)
    if held is None:
        return {"status": "no tokens left"}
    services = LlmServices(judges={"docs": snap}, default_judge="docs")
    r = await run_semantic(EVALUATORS["groundedness"], {}, context, services)
    usage = r.evidence.get("usage") or {}
    spent = usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)
    # a call that broke off may have cost something, and nobody says how much: the whole of it counts
    budget.give(held, held if str(r.status) == "ERROR" else spent)
    return {
        "status": str(r.status),
        "score": r.evidence.get("score"),
        "reason": r.reason,
        "not_shown": r.evidence.get("not_shown"),
        "unsupported": r.evidence.get("unsupported"),
        "model": r.evidence.get("model"),
        "tokens": spent,
    }


def table(items: list[Item], got: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item, v in zip(items, got, strict=True):
        row = out.setdefault(f"{item.way} | {item.name if item.kind == 'edge' else item.kind}", Counter())
        row[v["status"]] += 1
        if v.get("score") is not None:  # what the score alone says: the verdict before ADR-0074
            row["score says yes" if v["score"] >= 4 else "score says no"] += 1
    return {k: dict(v) for k, v in out.items()}


def write(out: Path, items: list[Item], got: list[dict[str, Any]]) -> None:
    order = sorted(range(len(items)), key=lambda i: (items[i].way, items[i].kind, items[i].name))
    with out.open("w") as f:
        for i in order:
            item, v = items[i], got[i]
            f.write(
                f"## {item.way} | {item.kind} | {item.name}\n\nQ: {item.question}\n\nA: {item.answer}\n\n"
            )
            f.write(f"Marked by people: {list(item.marked)}\n\n{json.dumps(v, ensure_ascii=False)}\n\n")


def arguments() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--data", type=Path, required=True)
    p.add_argument("--stand-in", action="store_true")
    p.add_argument("--max-tokens", type=int, default=0)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    if a.stand_in:
        providers.provider_transport = httpx.MockTransport(stand_in)
        os.environ["AGENTREL_SECRET_PERF_LLM"] = "none"
        a.max_tokens = a.max_tokens or 10_000_000
    elif not (key := os.environ.pop("LLM_API_KEY", "")) or not a.max_tokens:
        sys.exit("set LLM_API_KEY and --max-tokens")
    else:
        os.environ["AGENTREL_SECRET_PERF_LLM"] = key
    os.environ["AGENTREL_ALLOWED_MODEL_HOSTS"] = urlsplit(API).hostname or ""
    return a


async def main() -> None:
    a = arguments()
    items = [*ragtruth(a.data), *edges()]
    # shuffled, so that a limit that is reached does not take one kind alone
    random.Random(SEED).shuffle(items)  # noqa: S311
    budget, gate = Budget(a.max_tokens), asyncio.Semaphore(6)
    got: list[dict[str, Any]] = [{} for _ in items]

    async def one(i: int) -> None:
        async with gate:
            got[i] = await judge(items[i], budget, WAYS.get(items[i].way, ("judge-v4",))[0])

    await asyncio.gather(*(one(i) for i in range(len(items))))
    write(a.out, items, got)
    order = sorted(range(len(items)), key=lambda i: (items[i].way, items[i].kind, items[i].name))
    result = table([items[i] for i in order], [got[i] for i in order])
    print(json.dumps(result, indent=1, ensure_ascii=False))
    print(json.dumps({"judged": len(items), "tokens": budget.used, "limit": a.max_tokens}))


if __name__ == "__main__":
    asyncio.run(main())
