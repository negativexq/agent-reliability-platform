"""Which agents worked in a trace, which of them worked for another, and whose step each span is.

Frameworks write agents down in their own ways (checked against real output of LangGraph 1.2, the OpenAI
Agents SDK 0.26, PydanticAI and CrewAI, `tests/support/agent_traces.py`):

- A span of kind `agent` is an agent, with three exceptions. LangGraph's `agent` node is a step of the
  graph it is in. A span below another one of the same name, with no tool call between them, is the same
  agent once more (a graph inside the node that runs it). And a span around an agent that has no name and
  no step of its own is an envelope: the OpenAI Agents SDK's "Agent workflow", or the span an application
  puts around a turn.
- A LangGraph graph with an `agent` or `model` node is an agent also when its span does not say so.
- An agent below another one works for it: the caller gets what it returns. Agents next to each other
  under one step of a framework take the conversation over from each other, and nothing is returned.

A trace's parts are what the agents say about themselves; nothing here makes them more than that.
"""

import heapq
import json
from dataclasses import dataclass, replace
from functools import cached_property
from typing import Any

# LangGraph's and LangChain's prebuilt agents call the model in a node of this name
_STEP_NODES = ("agent", "model")
# names a framework gives when nobody gave one
_NO_NAME = ("LangGraph", "invoke_agent")
_OWN_STEPS = ("llm", "tool", "retrieval", "memory", "plan")


@dataclass(frozen=True)
class AgentRun:
    """One time an agent was at work."""

    span_id: str
    name: str | None  # None when the trace does not say
    caller: str | None = None  # span id of the agent it works for
    tool: str | None = None  # span id of the caller's tool call it ran in
    after: str | None = None  # span id of the agent it took the conversation over from


def _attrs(span: dict[str, Any]) -> dict[str, Any]:
    return span.get("attributes") or {}


def _langgraph(span: dict[str, Any]) -> dict[str, Any] | None:
    """LangGraph's own data on a span, as its OpenInference instrumentation writes it."""
    raw = _attrs(span).get("metadata")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return None
    return raw if isinstance(raw, dict) and raw.get("ls_integration") == "langgraph" else None


def graph_steps(spans: list[dict[str, Any]], name: str) -> list[tuple[dict[str, Any], bool | None]]:
    """The times a graph ran its node `name`, and whether that step came to its end. The nodes are
    LangGraph's own, and any span that names the node it is (OpenInference's `graph.node.id` or
    `graph.node.name`). A graph inside a node of its name is the same step.

    LangGraph 1.2 writes a node that stopped to wait for a person (`interrupt`) down as "ok". What gives
    it away is that it has no output, and that no later step of its graph follows. A node that returned an
    empty update as the last step looks the same, so nobody can tell (None)."""
    by_id = {str(s.get("span_id")): s for s in spans if _attrs(s).get("agentrel.source") != "platform"}
    steps: dict[str, dict[str, Any]] = {}
    last: dict[str, int] = {}  # the graph's span -> its last step
    for i, s in by_id.items():
        attrs, own = _attrs(s), _langgraph(s) or {}
        is_node = s.get("name") == own.get("langgraph_node") and s.get("kind") != "tool"
        if is_node and isinstance(own.get("langgraph_step"), int):
            graph = str(s.get("parent_span_id"))
            last[graph] = max(own["langgraph_step"], last.get(graph, 0))
        named = s.get("kind") != "tool" and name in (attrs.get("graph.node.id"), attrs.get("graph.node.name"))
        if named or (is_node and s.get("name") == name):
            steps[i] = own

    def ended(i: str) -> bool | None:
        s, own = by_id[i], steps[i]
        if s.get("status") == "error":
            return False
        if not own or _attrs(s).get("output.value") is not None:
            return True
        step = own.get("langgraph_step")
        return True if isinstance(step, int) and step < last.get(str(s.get("parent_span_id")), 0) else None

    return [(by_id[i], ended(i)) for i in steps if str(by_id[i].get("parent_span_id")) not in steps]


class Agents:
    """The agents of a trace. `runs` in the order they started, by span id; `owner` has the run each span
    is a step of (spans outside every agent are not in it); `faces` the spans that are a run itself.
    Each part goes over the spans once: a trace is what somebody sent, and may be deep, wide or a loop."""

    def __init__(self, spans: list[dict[str, Any]]) -> None:
        # the platform's own spans repeat the messages it sent and received
        self._spans = {
            str(s.get("span_id")): s for s in spans if _attrs(s).get("agentrel.source") != "platform"
        }
        self._graph = {i: g for i, s in self._spans.items() if (g := _langgraph(s))}
        self._below: dict[str, list[str]] = {}
        for sid, s in self._spans.items():
            self._below.setdefault(str(s.get("parent_span_id")), []).append(sid)
        self.runs: dict[str, AgentRun] = {}
        self.owner: dict[str, str] = {}
        self.faces: dict[str, str] = {}
        self._open(self._envelopes(self._walk()))
        self._order()

    def _is_step_node(self, sid: str) -> bool:
        name = self._spans[sid].get("name")
        return name in _STEP_NODES and self._graph.get(sid, {}).get("langgraph_node") == name

    def _is_agent(self, sid: str) -> bool:
        span = self._spans[sid]
        kind = span.get("kind")
        # ingest gives every span a kind; one without it that names its agent still is one
        if kind == "agent" or (
            not kind and _attrs(span).get("gen_ai.agent.name")
        ):  # making an agent is not a run of it
            return _attrs(span).get("gen_ai.operation.name") != "create_agent"
        return sid in self._graph and any(self._is_step_node(c) for c in self._below.get(sid, ()))

    def _name(self, sid: str) -> str | None:
        """The agent's name if the span gives one."""
        attrs, graph = _attrs(self._spans[sid]), self._graph.get(sid)
        given = [attrs.get("gen_ai.agent.name"), attrs.get("agent.name"), attrs.get("graph.node.id")]
        if graph:
            given += [graph.get("lc_agent_name"), self._spans[sid].get("name")]
        return next((g for g in given if isinstance(g, str) and g and g not in _NO_NAME), None)

    def _service(self, sid: str) -> Any:
        return _attrs(self._spans[sid]).get("service.name")

    def _walk(self) -> dict[str, str]:
        """Finds the runs, a caller before those that work for it. Returns, for each, the span right
        below its caller on the way to it."""
        roots = [i for i, s in self._spans.items() if str(s.get("parent_span_id")) not in self._spans]
        way: dict[str, str] = {}
        seen: set[str] = set()
        for start in (*roots, *self._spans):  # a span whose parents form a loop has no root
            todo: list[tuple[str, str | None, str | None, str]] = [(start, None, None, start)]
            while todo:
                sid, run, tool, first = todo.pop()
                if sid in seen:
                    continue
                seen.add(sid)
                inside = first
                if self._is_agent(sid) and not (run and self._is_step_node(sid)):
                    name, above = self._name(sid), self.runs.get(run or "")
                    if (
                        above
                        and not tool
                        and name
                        and name == above.name
                        and self._service(sid) == self._service(above.span_id)
                    ):
                        self.faces[sid] = above.span_id
                    else:
                        self.runs[sid] = AgentRun(sid, name, caller=run, tool=tool)
                        way[sid], inside = first, ""
                        self.faces[sid] = run = sid
                        tool = None
                if run:
                    self.owner[sid] = run
                if self._spans[sid].get("kind") == "tool":
                    tool = sid
                todo.extend((c, run, tool, inside or c) for c in self._below.get(sid, ()))
        return way

    def _envelopes(self, way: dict[str, str]) -> set[str]:
        busy = {r for i, r in self.owner.items() if self._spans[i].get("kind") in _OWN_STEPS}
        inside: dict[str, list[str]] = {}
        out: set[str] = set()
        for sid, run in reversed(self.runs.items()):  # those that work for it are known by now
            if run.caller:
                inside.setdefault(run.caller, []).append(sid)
            under = inside.get(sid, [])
            if (
                under
                and not run.name
                and sid not in busy
                and len({way[i] for i in under}) == 1  # it starts one thing, and does nothing else
                and all(self.runs[i].name or i in self._graph or i in out for i in under)
                # one in another program was called
                and all(self._service(i) == self._service(sid) for i in under)
            ):
                out.add(sid)
        return out

    def _open(self, envelopes: set[str]) -> None:
        """Takes the envelopes out: what is in one belongs to whoever is around it."""
        if not envelopes:
            return
        around: dict[str, tuple[str | None, str | None]] = {}  # envelope -> (agent, its tool call)
        same: dict[str, str] = {}  # what was around it is the same agent: that one's span
        for sid, run in list(self.runs.items()):
            if run.caller in around:
                caller, tool = around[run.caller]
                run = self.runs[sid] = replace(run, caller=caller, tool=run.tool or tool)
                above = self.runs.get(caller or "")
                if (
                    above
                    and sid not in envelopes
                    and not run.tool
                    and run.name
                    and run.name == above.name
                    and self._service(sid) == self._service(above.span_id)
                ):
                    same[sid] = above.span_id
                    del self.runs[sid]
                    continue
            elif run.caller in same:
                run = self.runs[sid] = replace(run, caller=same[run.caller])
            if sid in envelopes:
                around[sid] = (run.caller, run.tool)
                del self.runs[sid]
        self.faces = {i: same.get(r, r) for i, r in self.faces.items() if r not in around}
        owner = {i: around[r][0] if r in around else same.get(r, r) for i, r in self.owner.items()}
        self.owner = {i: r for i, r in owner.items() if r}

    def _order(self) -> None:
        """Start order, and who took over from whom."""

        def at(sid: str, key: str) -> str:
            return str(self._spans[sid].get(key) or "")

        order = sorted(self.runs, key=lambda i: (at(i, "start_time"), i))
        self.runs = {i: self.runs[i] for i in order}
        working: dict[str, list[tuple[str, str]]] = {}  # a framework's step -> (end, agent) in it
        done: dict[str, str] = {}  # the step -> the agent in it that was done last
        for sid in order:
            step = str(self._spans[sid].get("parent_span_id"))
            if step not in self._spans or step in self.faces or self._spans[step].get("kind") == "tool":
                continue  # an agent or a tool that starts several agents calls each of them
            start = at(sid, "start_time")
            ends = working.setdefault(step, [])
            while ends and ends[0][0] <= start:
                done[step] = heapq.heappop(ends)[1]
            before = done.get(step)
            if before and self.runs[before].name != self.runs[sid].name:
                self.runs[sid] = replace(self.runs[sid], after=before)
            heapq.heappush(ends, (at(sid, "end_time") or start, sid))

    def label(self, run: AgentRun) -> str | None:
        """What to call it: its name, else its span's; None when that is only a framework's word."""
        if run.name:
            return run.name
        name = str(self._spans[run.span_id].get("name") or "")
        return None if not name or name in _NO_NAME else name

    def is_main(self, sid: str) -> bool:
        """The span is not a sub-agent's: its agent works for no other, or it is outside every agent."""
        run = self.owner.get(sid)
        return run is None or self.runs[run].caller is None

    @property
    def subs(self) -> list[AgentRun]:
        """The agents that worked for another one."""
        return [r for r in self.runs.values() if r.caller]

    @cached_property
    def _faces_of(self) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for i, r in self.faces.items():
            out.setdefault(r, []).append(self._spans[i])
        return out

    def spans_of(self, run: AgentRun) -> list[dict[str, Any]]:
        """The spans that are the agent itself: more than one when a framework writes it twice."""
        return self._faces_of.get(run.span_id, [])

    def steps_of(self, run: AgentRun, kind: str) -> list[dict[str, Any]]:
        steps = [self._spans[i] for i, r in self.owner.items() if r == run.span_id]
        return sorted(
            (s for s in steps if s.get("kind") == kind), key=lambda s: str(s.get("start_time") or "")
        )

    def tool_of(self, run: AgentRun) -> dict[str, Any] | None:
        return self._spans.get(run.tool or "")
