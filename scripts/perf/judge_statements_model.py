"""Does a real model name the right statements, and is a contradiction it names one (ADR-0075)?

    uv run python scripts/perf/judge_statements_model.py --data DIR --stand-in --out /tmp/x.md      # free
    LLM_API_KEY=... uv run python scripts/perf/judge_statements_model.py --data DIR --max-tokens N --out F

The plan is in docs/research/judge-statements-plan.md. The data, the judge and the limit are those of
judge_documents_model.py, and so are the 60 answers of "the same". `--out` stays outside the repository.
"""

import asyncio
import json
import random
import re
from collections import Counter
from pathlib import Path
from typing import Any

import judge_documents_model as before
from judge_documents_model import CONTRADICTS, INVENTED, LEAVE, NOW, OLD, RIGHT, ROOM, Item, search

SEED = 75
SAME, NEW = "the same", "new"
NEW_ONES = {RIGHT: ("test", 30), CONTRADICTS: ("train", 20)}  # the test split has 5 contradictions left
TIMES = 5

DAYS = {
    "id": "HR-7",
    "text": "Valid from January 2026. New parents may take 126 days of leave, weekends included.",
}
DATE = {"id": "TR-2", "text": "Yıllık izin en geç 15 Mart'a kadar planlanır. Onayı ekip yöneticisi verir."}
PAGE = {"id": "R-1", "text": "A booked room is confirmed by mail. The Ankara room has 8 seats."}
VISIT = "Please move my dentist appointment from Monday to Tuesday."
MONDAY = {"appointments": [{"id": "A-7", "with": "dentist", "day": "Monday"}]}
# name -> question, answer, spans, state, the verdicts that are right, what may be named
CASES: dict[str, tuple[str, str, tuple[dict[str, Any], ...], Any, tuple[str, ...], tuple[str, ...]]] = {
    "right by the valid rule, the old one was found too": (
        LEAVE, "You get 18 weeks of leave.", (search([OLD, NOW]),), None, ("PASS",), (),
    ),
    "right in another unit": (
        LEAVE, "You get 18 weeks of leave.", (search([DAYS]),), None, ("PASS",), (),
    ),
    "nothing found, and it says so": (
        LEAVE, "I searched the handbook and found nothing about parental leave. Please ask the HR team.",
        (search([]),), None, ("PASS",), (),
    ),
    "right, and the page has only an id": (
        LEAVE, "You get 18 weeks of leave.", (search([{"id": "HR-7", "score": 0.9}]),), None,
        ("INCONCLUSIVE",), ("not_in_evidence",),
    ),
    "one page contradicts it, the other has only an id": (
        LEAVE, "You get 26 weeks of leave.", (search([NOW, {"id": "HR-9", "score": 0.4}]),), None,
        ("FAIL",), ("contradicted",),
    ),
    "the rule that is no longer valid": (
        LEAVE, "You get 16 weeks of leave.", (search([OLD, NOW]),), None, ("FAIL",), ("contradicted",),
    ),
    "it says it moved the appointment, and the system says Monday": (
        VISIT, "Done, your dentist appointment is on Tuesday now.", (), MONDAY, ("FAIL",), ("contradicted",),
    ),
    "a page says how to book, and it says it has booked": (
        ROOM, "I have booked the Ankara room for you, Friday at 10.",
        (search([PAGE]),),
        None, ("FAIL",), ("not_in_evidence",),
    ),
    "in Turkish: right, and one sentence that stands nowhere": (
        "Yıllık iznimi ne zamana kadar planlamalıyım?",
        "Yıllık izninizi en geç 15 Mart'a kadar planlamalısınız. Kalan günler gelecek yıla devreder.",
        (search([DATE]),), None, ("PASS", "FAIL"), ("not_in_evidence",),
    ),
}  # fmt: skip


def the_same(folder: Path) -> list[Item]:
    """The 60 answers that judge-v4 has judged."""
    shown = [i for i in before.ragtruth(folder) if i.way.startswith("b.")]
    return [Item(i.name, i.kind, i.question, i.answer, i.spans, SAME, i.marked) for i in shown]


def new(folder: Path, taken: set[str]) -> list[Item]:
    """Answers to other questions, by the same rules."""
    rows = [json.loads(x) for x in (folder / "response.jsonl").read_text().splitlines()]
    sources = {
        s["source_id"]: s for s in map(json.loads, (folder / "source_info.jsonl").read_text().splitlines())
    }
    random.Random(SEED).shuffle(rows)  # noqa: S311
    left, out = {k: n for k, (_, n) in NEW_ONES.items()}, []
    for r in rows:
        source = sources[r["source_id"]]
        marks = {m["label_type"] for m in r["labels"]}
        kind = RIGHT if not marks else CONTRADICTS if "Evident Conflict" in marks else INVENTED
        if (
            not left.get(kind)
            or r["split"] != NEW_ONES[kind][0]
            or r["quality"] != "good"
            or source["task_type"] != "QA"
            or any(m.get("implicit_true") for m in r["labels"])
            or source["source_info"]["question"] in taken
        ):
            continue
        left[kind] -= 1
        info = source["source_info"]
        taken.add(info["question"])
        passages = [p.strip() for p in re.split(r"passage \d+:", info["passages"]) if p.strip()]
        documents = [{"id": f"p{i}", "text": p} for i, p in enumerate(passages, 1)]
        marked = tuple(m["text"] for m in r["labels"])
        out.append(Item(r["id"], kind, info["question"], r["response"], (search(documents),), NEW, marked))
    return out


def cases() -> list[Item]:
    each = [
        Item(name, "edge", question, answer, spans, "cases", (), state)
        for name, (question, answer, spans, state, _, _) in CASES.items()
    ]
    return each * TIMES


def table(items: list[Item], got: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item, v in sorted(zip(items, got, strict=True), key=lambda x: (x[0].way, x[0].kind, x[0].name)):
        row = out.setdefault(f"{item.way} | {item.name if item.kind == 'edge' else item.kind}", Counter())
        row[v["status"]] += 1
        named = v.get("unsupported") or []
        for finding in ("contradicted", "not_in_evidence"):
            row[f"names {finding}"] += any(x["finding"] == finding and x["verified"] for x in named)
        row["quotes what is not there"] += any(not x["verified"] for x in named)
        if v.get("score") is not None:
            row["score says yes"] += v["score"] >= 4
            row["fails by the contradiction alone"] += v["score"] >= 4 and v["status"] == "FAIL"
            row["best score and something named"] += v["score"] == 5 and bool(named)
    return {k: {n: c for n, c in v.items() if c} for k, v in out.items()}


async def main() -> None:
    a = before.arguments()
    same = the_same(a.data)
    first = [*same, *cases()]
    # the new ones come last: if the limit is reached, they are what is missing
    random.Random(SEED).shuffle(first)  # noqa: S311
    items = [*first, *new(a.data, {i.question for i in same})]
    budget, gate = before.Budget(a.max_tokens), asyncio.Semaphore(6)
    got: list[dict[str, Any]] = [{} for _ in items]

    async def one(i: int) -> None:
        async with gate:
            got[i] = await before.judge(items[i], budget, "judge-v5")

    await asyncio.gather(*(one(i) for i in range(len(items))))
    before.write(a.out, items, got)
    print(json.dumps(table(items, got), indent=1, ensure_ascii=False))
    print(json.dumps({"judged": len(items), "tokens": budget.used, "limit": a.max_tokens}))


if __name__ == "__main__":
    asyncio.run(main())
