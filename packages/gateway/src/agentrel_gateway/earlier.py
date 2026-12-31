"""What became of a call whose outcome was not known when the agent was answered (ADR-0070).

A tool can start work that ends an hour later, accept a call, or not answer at all. The gateway goes on asking
and signs what became of it, and the agent has gone on by then. So the gateway has one tool of its own. The
agent calls it without arguments and hears of all such calls of its session, so there is no number that a
model could forget or make up. It is there if the policy names it, like every tool, and its calls are decided
and signed like every call.

The gateway cannot speak first. But as long as the agent has not heard how such a call ended, each answer that
it gets for another call says that there is something to hear. It says no more than that, or a model could
take the one for the other.

What is kept of a call lies with the session (`SessionState.later`), so that any copy of the gateway can
answer. What this process has not written there yet, or what it is still asking for, is in `mine`.
"""

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from weakref import WeakValueDictionary

import mcp_types as types
from agentrel_guardrails import ExecutionContext

from agentrel_gateway.mcp_client import UpstreamError
from agentrel_gateway.remembered import SessionBusy, StateUnavailable
from agentrel_gateway.spool import SpoolError

if TYPE_CHECKING:
    from agentrel_gateway.service import Outcome, Session, ToolGateway

log = logging.getLogger("agentrel_gateway")
State = Literal["open", "done", "not_done", "unknown"]

TOOL = "check_earlier_calls"
DESCRIPTION = (
    "Says what became of earlier tool calls of this conversation that had no final answer yet: whether the "
    "work is done, was not done, or is still open, with its result if there is one. Takes no arguments. Call "
    "it before you say or do anything that depends on such work."
)
POINT = f"Call `{TOOL}` before you say or do anything that depends on this work: it says what became of it."
NEWS = (
    "Not about this call: it is known now what became of an earlier one of this conversation, and you have "
    f"not heard it yet. Call `{TOOL}` before you answer."
)
# the same, while the policy would refuse the call: an agent that is sent to it hears "no", and asks again
_NOT_NOW = f"The policy does not allow `{TOOL}` right now, so you cannot ask."
POINT_NOT_NOW = f"What becomes of this work is not known. {_NOT_NOW}"
NEWS_NOT_NOW = (
    "Not about this call: it is known now what became of an earlier one of this conversation, and you have "
    f"not heard it yet. {_NOT_NOW} Do not say that the earlier work is done."
)
KEPT = 100  # of one session
LOOK_S = 5.0  # how long the agent waits for a fresh look at what is still open, and again for the results
ASKED_AGAIN_S = 1.0  # an agent that asks in a loop does not make the gateway do so

SAY_STILL = "The tool had not finished it when it was last asked, and it can still fail."
SAY_STILL_WAITS = "The work waits for an answer from its user, and that cannot be given here."
SAY_NOT_SEEN = (
    "It is not known yet whether it was done. The system of record is asked again. Making the call again "
    "could do the work twice."
)
SAY_NOBODY = (
    "It is not known whether it was done, and there is nobody the gateway could ask. A person has to look. "
    "Making the call again could do the work twice."
)
SAY_WORK = {
    "committed": "The tool says that the work is done.",
    "not_committed": "The tool says that the work was not done.",
    "ruled_out": "The work ended with an error or was given up. It may have changed something before that.",
}
SAY_NO_RESULT = "Its result cannot be fetched."
SAY_NONE = (
    "The gateway has no call of this conversation on its list whose outcome was open. That does not say "
    "whether anything was done."
)
SAY_LOST = "What this conversation did before cannot be read, so calls can be missing here."
OUTCOME: dict[State, str] = {
    "open": "not known yet",
    "done": "done",
    "not_done": "not done",
    "unknown": "not known",
}


@dataclass
class Mine:
    owner: str  # the agent's credential, and its session: nobody else hears of the call
    session: str
    note: dict[str, Any]


def tool() -> types.Tool:
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    only_reads = types.ToolAnnotations(read_only_hint=True)
    return types.Tool(name=TOOL, description=DESCRIPTION, input_schema=schema, annotations=only_reads)


def still(entry: Mapping[str, Any]) -> str:
    """What can be said of a call that is still asked for."""
    if (task := entry.get("task")) is None:
        return SAY_NOT_SEEN
    return SAY_STILL_WAITS if task.get("status") == "input_required" else SAY_STILL


class EarlierCalls:
    def __init__(self, gw: "ToolGateway"):
        self.gw = gw
        self.offered = TOOL in gw.engine.policy.tools and gw._spec(TOOL) is None
        self.mine: dict[str, Mine] = {}  # by the call's receipt id
        self.locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self.at_work: set[asyncio.Task[None]] = set()
        self.named: set[str] = set()  # tools that were named in the log because there is no such tool

    def lock(self, call: str) -> asyncio.Lock:
        """A call is asked for by one at a time: the round and an agent that wants to know could both sign."""
        if (found := self.locks.get(call)) is None:
            found = self.locks[call] = asyncio.Lock()
        return found

    # ------------------------------------------------------------------ what is kept

    def whose(self, receipt: Mapping[str, Any]) -> dict[str, Any]:
        """What the entry of a call that is asked for has beside that, for a gateway that starts again. Not
        for an agent that cannot ask: nothing more of its call is kept."""
        if not self.offered:
            return {}
        return {"owner": receipt["act"]["credential_id"], "preview": receipt["args_preview"]}

    def keep(
        self,
        call: str,
        receipt: Mapping[str, Any],
        entry: Mapping[str, Any] | None,
        sent_at: float | None = None,
        heard: bool = True,
    ) -> None:
        """The outcome of a call is open. `entry`: how it is asked for, or None if nobody can be. `heard`:
        the agent is told so with its answer."""
        if self.offered:
            whose = {**self.whose(receipt), "tool": receipt["tool"], "context": receipt["context"]}
            self._mine(call, {"sent_at": sent_at, **whose, **(entry or {})}, asked=entry is not None)
            self.mine[call].note["heard"] = heard

    def _mine(self, call: str, entry: Mapping[str, Any], asked: bool) -> None:
        note = {
            "tool": entry["tool"],
            "args": entry["preview"],
            "at": float(entry.get("sent_at") or time.time()),
            "state": "open" if asked else "unknown",
            "says": still(entry) if asked else SAY_NOBODY,
            "task": (entry.get("task") or {}).get("id"),
            "heard": True,  # that it is open. Not when it has ended, until the agent has asked
        }
        self.mine[call] = Mine(entry["owner"], entry["context"]["session_id"], note)

    def recall(self, entries: Iterable[Mapping[str, Any]]) -> None:
        """What the gateway was still asking for when it stopped."""
        for e in entries if self.offered else ():
            if "owner" in e and "settling" not in e:  # of a settling one the agent was told already
                self._mine(e["receipt_id"], e, asked=True)

    async def left_open(self, call: str, tool: str, done: "Outcome", may_ask: bool) -> None:
        """The agent is about to hear that the outcome is open: where it can ask later is told with it."""
        if not self.offered:
            if tool not in self.named:
                self.named.add(tool)
                log.warning(
                    "what became of a call to %s was not known when its agent was answered, and the agent "
                    "cannot ask for it later: name the tool `%s` in the policy",
                    tool,
                    TOOL,
                )
            return
        open_ = self.mine[call].note["state"] == "open"
        await self._write(call)
        if not open_:
            return
        point = POINT if may_ask else POINT_NOT_NOW
        if done.error is not None:
            status, code, message = done.error
            done.error = (status, code, f"{message.rstrip('.')}. {point}")
        else:
            done.note = f"{done.note} {point}" if done.note else point

    async def became(self, entry: Mapping[str, Any], state: State, says: str) -> None:
        """What is known now of the call with this entry, also if the agent has heard something else of it.
        Not of a call whose agent still waits: that one hears it with its answer."""
        call = entry["receipt_id"]
        if call in self.gw._in_call:
            return
        if call not in self.mine and self.offered and "owner" in entry:
            self._mine(call, entry, asked=True)
        if (mine := self.mine.get(call)) is None:
            return
        if (mine.note["state"], mine.note["says"]) == (state, says):
            return  # nothing happened in the session, so it goes on being idle
        mine.note = {**mine.note, "state": state, "says": says, "heard": state == "open"}
        await self._write(call)

    async def _write(self, call: str) -> None:
        """Puts it where the session is kept. What cannot be written now stays in `mine`."""
        mine, gw = self.mine[call], self.gw
        note, here = mine.note, gw.sessions.get((mine.owner, mine.session))
        try:
            async with gw.store.turn(mine.owner, mine.session) as turn:
                past = turn.past or (here.past() if here else gw.remembered.load(mine.owner, mine.session))
                later = past.guard.later
                later[call] = note
                while len(later) > KEPT:
                    del later[next((k for k, n in later.items() if n["state"] != "open"), next(iter(later)))]
                if here is not None:
                    # the end of its work is something that happened in it: or it would be forgotten for
                    # having been idle, and this with it
                    here.guard.later, here.used = later, gw.clock()
                await turn.save(past)
        except (SessionBusy, StateUnavailable, SpoolError) as exc:
            log.warning("what became of call %s is not with its session yet: %s", call, exc)
            return
        if note["state"] != "open" and self.mine.get(call) is mine and mine.note is note:
            del self.mine[call]

    async def flush(self) -> None:
        for call in [c for c, m in self.mine.items() if m.note["state"] != "open"]:
            if call in self.mine and call not in self.gw._in_call:
                await self._write(call)

    # ------------------------------------------------------------------ the agent asks

    def has_news(self, cred: Any, session: "Session") -> bool:
        """Whether something is known of an earlier call that the agent has not heard."""
        return self.offered and any(not n["heard"] for n in self._notes(cred, session).values())

    @staticmethod
    def remind(done: "Outcome", may_ask: bool) -> None:
        """`done`: what the agent is about to get for another call."""
        news = NEWS if may_ask else NEWS_NOT_NOW
        done.note = f"{done.note} {news}" if done.note else news

    async def answer(
        self,
        cred: Any,
        session: "Session",
        asked: ExecutionContext,
        headers: Mapping[str, str],
        receipt: dict[str, Any],
    ) -> "Outcome":
        """Raises SessionBusy, StateUnavailable and SpoolError if it cannot be written down that the session
        has seen what it is given."""
        from agentrel_gateway.service import Outcome, _result_digest

        began = time.monotonic()
        here = {c for c, n in self._notes(cred, session).items() if n["state"] == "open"}
        await self._each(self._look, [c for c in here if c in self.mine])
        listed = self._notes(cred, session)
        notes = sorted(listed.values(), key=lambda n: float(n["at"]))
        new = {c: n for c, n in listed.items() if not n["heard"]}
        found: dict[int, types.CallToolResult | str] = {}

        async def fetch(i: int) -> None:
            if (got := await self._result(notes[i], asked, headers)) is not None:
                found[i] = got

        await self._each(fetch, [i for i, n in enumerate(notes) if n["task"] and n["state"] != "open"])
        found = dict(found)  # as it is now: a late one is not in the answer
        brings = {notes[i]["tool"] for i in found}
        if brings or new:  # before the agent has it, as with a call that goes out
            async with self.gw._turn(cred, session) as turn:
                for name in brings:
                    self.gw.engine.saw(name, session.guard)
                later = session.guard.later
                later |= {c: {**n, "heard": True} for c, n in new.items() if later.get(c) == n}
                await turn.save(session.past())
            for c, n in new.items():  # what could not be written there yet
                if (mine := self.mine.get(c)) is not None and mine.note == n:
                    mine.note = {**n, "heard": True}
        calls, more = [], []
        for i, n in enumerate(notes):
            item = {
                "tool": n["tool"],
                "arguments": n["args"],
                "sent": datetime.fromtimestamp(n["at"], UTC).isoformat(timespec="seconds"),
                "outcome": OUTCOME[n["state"]],
                "says": n["says"],
            }
            got = found.get(i)
            if isinstance(got, types.CallToolResult):
                item["result"], others = _content(got)
                more += others
            elif got is not None:
                item["says"] += f" {got}"
            elif n["task"] and n["state"] == "done":
                item["says"] += f" {SAY_NO_RESULT}"
            calls.append(item)
        says = [*([] if session.known else [SAY_LOST]), *([] if calls else [SAY_NONE])]
        payload = {"calls": calls, **({"says": " ".join(says)} if says else {})}
        text = types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))
        result = types.CallToolResult(content=[text, *more], structured_content=payload)
        receipt["upstream"] = {
            "status": 200,
            "latency_ms": int((time.monotonic() - began) * 1000),
            "result_digest": _result_digest(result),
            "attestation": None,
        }
        left = sum(n["state"] == "open" for n in notes)
        said = f"answered by the gateway itself: {len(notes)} earlier calls, {left} of them still open"
        receipt["reason"] = "; ".join(filter(None, [receipt["reason"], said]))[:1000]
        return Outcome(result=result)

    def _notes(self, cred: Any, session: "Session") -> dict[str, dict[str, Any]]:
        key = (cred.credential_id, session.id)
        mine = {c: m.note for c, m in self.mine.items() if (m.owner, m.session) == key}
        return {**session.guard.later, **mine}

    async def _each(self, do: Callable[[Any], Awaitable[None]], over: list[Any]) -> None:
        """The agent waits for it so long and no longer. What has begun then goes on without it: it can be at
        signing what it found, and is not cut off there."""
        from agentrel_gateway.service import LOOKUPS

        left, ends = iter(over), time.monotonic() + LOOK_S

        async def work() -> None:
            for x in left:
                if time.monotonic() < ends:
                    await do(x)

        if not over:
            return
        workers = {asyncio.create_task(work()) for _ in range(min(LOOKUPS, len(over)))}
        self.at_work |= workers
        for w in workers:
            w.add_done_callback(self.at_work.discard)
        done, late = await asyncio.wait(workers, timeout=LOOK_S)
        if late:
            log.warning("not all earlier calls of a session were asked for in time")
        for w in done:
            w.result()

    async def _look(self, call: str) -> None:
        """Asks now what the round would ask later, if that was not done a moment ago."""
        gw = self.gw
        async with self.lock(call):  # somebody may be asking at this moment: then that is what it hears
            entry = await asyncio.to_thread(gw.unresolved.get, call)
            if entry is None or call in gw._in_call:
                return
            every = max(float((entry.get("task") or {}).get("every_s", 0)), ASKED_AGAIN_S)
            if 0 <= time.time() - gw._looked.get(call, 0.0) < every:
                return
            try:
                await gw._reconcile_now(entry, gw._timeout(entry["tool"]))
            except Exception as exc:  # noqa: BLE001 - then it stays open, and the round asks again
                log.warning("call %s could not be looked up for its agent: %s", call, type(exc).__name__)

    async def _result(
        self, note: Mapping[str, Any], asked: ExecutionContext, headers: Mapping[str, str]
    ) -> types.CallToolResult | str | None:
        """What the work brought, or why it failed, in the words of its server, which keeps it. Only what fits
        the outcome: a result that says "done" beside a record that says "not done" is not passed on. Where
        nobody knows, and nothing in the config reads what the tool answers, the agent's model can."""
        from agentrel_gateway.service import Outcome, _any_answer_is_a_yes

        gw = self.gw
        if (at := gw.mcp_tools.get(note["tool"])) is None:
            return None
        try:
            now = await at[0].task(note["task"], headers)
        except UpstreamError as exc:
            log.warning("the result of %s was not fetched: %s", note["tool"], exc.message)
            return None
        failed = note["state"] != "done"
        for_the_model = note["state"] == "unknown" and _any_answer_is_a_yes(gw._spec(note["tool"]))
        if now.result is None:
            if not failed or not now.why:
                return None
            words = types.TextContent(type="text", text=now.why)
            done = Outcome(result=types.CallToolResult(content=[words], is_error=True))
        elif bool(now.result.is_error) is failed or for_the_model:
            done = Outcome(result=now.result)
        else:
            return None
        held = gw._held_back(note["tool"], asked, done, {"decision": "ALLOW", "reason": ""})
        if held.refusal is not None:
            return f"Its result is not passed on: {held.refusal['reason']}."
        return held.result


def _content(result: types.CallToolResult) -> tuple[Any, list[types.ContentBlock]]:
    """What a model can read of a result, and the parts that are no text."""
    if result.structured_content is not None:
        return result.structured_content, []
    texts = [c.text for c in result.content if isinstance(c, types.TextContent)]
    return "\n".join(texts), [c for c in result.content if not isinstance(c, types.TextContent)]
