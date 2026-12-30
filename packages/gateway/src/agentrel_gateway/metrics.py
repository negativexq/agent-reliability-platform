"""What the gateway counts, as Prometheus reads it (ADR-0072): `GET /metrics`.

Numbers and the names of the configured tools, and nothing of what a call was about: that is in the
receipts. The labels are named as OpenTelemetry names the same things (`gen_ai.tool.name`, `error.type`). Its
own metrics for this are not settled yet and only know MCP, and the gateway takes calls over HTTP too.
"""

import bisect
import contextlib
import os
import resource
import time
from collections import Counter
from collections.abc import Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentrel_gateway.service import Outcome, ToolGateway

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300)
OTHER = "_OTHER"  # a name that no tool has: the agent could send a new one each time
P = "agentrel_gateway_"


class Durations:
    def __init__(self) -> None:
        self.seen: dict[str, list[int]] = {}
        self.sum: Counter[str] = Counter()

    def add(self, tool: str, seconds: float) -> None:
        self.seen.setdefault(tool, [0] * (len(BUCKETS) + 1))[bisect.bisect_left(BUCKETS, seconds)] += 1
        self.sum[tool] += seconds  # type: ignore[assignment]

    def lines(self, name: str) -> Iterator[str]:
        for tool, counts in sorted(self.seen.items()):
            so_far = 0
            for le, n in zip((*map(str, BUCKETS), "+Inf"), counts, strict=True):
                so_far += n
                yield _line(f"{name}_bucket", so_far, gen_ai_tool_name=tool, le=le)
            yield _line(f"{name}_sum", round(self.sum[tool], 6), gen_ai_tool_name=tool)
            yield _line(f"{name}_count", so_far, gen_ai_tool_name=tool)


class Metrics:
    def __init__(self) -> None:
        self.calls: Counter[tuple[str, str, str]] = Counter()  # tool, outcome, error type
        self.whole, self.at_tool = Durations(), Durations()

    def called(self, tool: str, out: "Outcome", seconds: float) -> None:
        self.calls[tool, *_became(out)] += 1
        self.whole.add(tool, seconds)

    @contextlib.contextmanager
    def tool(self, tool: str) -> Iterator[None]:
        began = time.monotonic()
        try:
            yield
        finally:
            self.at_tool.add(tool, time.monotonic() - began)

    def text(self, gw: "ToolGateway", state: str) -> str:
        h = gw.health()
        room = gw.room
        out: list[str] = []

        def add(name: str, kind: str, what: str, lines: Iterator[str] | list[str]) -> None:
            out.extend((f"# HELP {name} {what}", f"# TYPE {name} {kind}", *lines))

        def one(name: str, kind: str, what: str, value: float) -> None:
            add(name, kind, what, [_line(name, value)])

        add(
            f"{P}calls_total",
            "counter",
            "Tool calls, by what the agent got for them.",
            [
                _line(f"{P}calls_total", n, gen_ai_tool_name=tool, outcome=became, error_type=error)
                for (tool, became, error), n in sorted(self.calls.items())
            ],
        )
        name = f"{P}call_duration_seconds"
        add(name, "histogram", "How long the agent waited for a call.", self.whole.lines(name))
        name = f"{P}tool_duration_seconds"
        add(name, "histogram", "How much of it was the tool.", self.at_tool.lines(name))
        add(
            f"{P}calls_under_way",
            "gauge",
            "Calls under way now, by tool server.",
            [
                _line(f"{P}calls_under_way", room.under_way[s], server=s)
                for s in sorted({*room.each, *room.under_way})
            ],
        )
        add(
            f"{P}calls_max",
            "gauge",
            "How many calls a tool server may have under way (max_calls); without a label, the gateway.",
            [
                _line(f"{P}calls_max", room.all),
                *(_line(f"{P}calls_max", n, server=s) for s, n in sorted(room.each.items())),
            ],
        )
        one(f"{P}ready", "gauge", "1 if calls are taken.", int(state == "ok"))
        one(f"{P}needs_restart", "gauge", "1 if only a restart helps.", int(gw.needs_restart))
        one(f"{P}receipts_total", "counter", "Receipts signed since the chain began.", h["seq"])
        one(f"{P}receipts_unsigned", "gauge", "Calls that wait for a signature or the disk.", h["unsigned"])
        one(f"{P}receipts_rejected_total", "counter", "Receipts the platform rejected.", h["rejected"])
        one(f"{P}backlog_bytes", "gauge", "Receipts that the platform does not have yet.", h["backlog_bytes"])
        one(f"{P}unresolved_calls", "gauge", "Calls of unknown outcome, still looked up.", h["unresolved"])
        one(f"{P}tools_changed", "gauge", "Tools that are not as pinned.", len(h["tools_changed"]))
        one(
            f"{P}agent_stopped",
            "gauge",
            "1 if a person stopped the agent.",
            int(h["agent_stopped"] is not None),
        )
        if (files := _open_files()) is not None:
            one("process_open_fds", "gauge", "Number of open file descriptors.", files)
        one(
            "process_max_fds",
            "gauge",
            "Maximum number of open file descriptors.",
            resource.getrlimit(resource.RLIMIT_NOFILE)[0],
        )
        return "\n".join(out) + "\n"


def _became(out: "Outcome") -> tuple[str, str]:
    """The outcome for the agent, and the kind of error if it is one."""
    if out.error is not None:
        return "error", out.error[1]
    if out.refusal is not None:
        return ("needs_approval" if out.refusal["outcome"] == "REQUIRE_APPROVAL" else "refused"), ""
    if out.question is not None:
        return "question", ""
    if out.answer is not None and out.answer.status >= 400 or out.result is not None and out.result.is_error:
        return "tool_error", "tool_error"
    said_202 = out.answer is not None and out.answer.status == 202
    return ("open" if out.open or out.task or said_202 else "ok"), ""


def _open_files() -> int | None:
    for folder in ("/proc/self/fd", "/dev/fd"):
        with contextlib.suppress(OSError):
            return len(os.listdir(folder))
    return None


def _line(name: str, value: float, **labels: str) -> str:
    said = ",".join(f'{k}="{_escaped(v)}"' for k, v in labels.items())
    return f"{name}{{{said}}} {value}" if said else f"{name} {value}"


def _escaped(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
