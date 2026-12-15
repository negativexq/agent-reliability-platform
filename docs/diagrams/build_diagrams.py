"""Draws the README's architecture diagrams as self-contained SVGs in the console's light palette.

The beams are animated with CSS. GitHub plays the animation when an SVG is shown as an image,
and it stops for readers who ask for reduced motion. Run it again after changing a diagram:

    uv run python docs/diagrams/build_diagrams.py
"""

from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(__file__).resolve().parent

# The console's light tokens (apps/web/src/index.css), converted from oklch.
CANVAS, PANEL, SUBTLE, LINE = "#f1f4f6", "#ffffff", "#eef2f4", "#dfe3e6"
INK, MUTED, FAINT = "#12191f", "#535c63", "#656d73"
BRAND, PASS, FAIL, WARN, INFO = "#11425d", "#007f43", "#cc272e", "#a65700", "#006dc3"
VIOLET, CYAN = "#8460d2", "#0097ab"
SANS = "Geist, ui-sans-serif, -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "'Geist Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
ARROWS = {
    "brand": BRAND,
    "pass": PASS,
    "fail": FAIL,
    "warn": WARN,
    "info": INFO,
    "violet": VIOLET,
    "cyan": CYAN,
}

ARROW_OF = {color: name for name, color in ARROWS.items()}

STYLE = f"""
  .t {{ font-family: {SANS}; fill: {INK}; }}
  .m {{ font-family: {MONO}; fill: {INK}; }}
  .mut {{ fill: {MUTED}; }}
  .lbl {{ paint-order: stroke; stroke: {CANVAS}; stroke-width: 5px; stroke-linejoin: round; }}
  .flow {{ stroke-dasharray: 6 8; animation: flow 1.6s linear infinite; }}
  .fast {{ animation-duration: 0.8s; }}
  .slow {{ animation-duration: 3.2s; }}
  @keyframes flow {{ to {{ stroke-dashoffset: -28; }} }}
  .pulse {{ animation: pulse 2.4s ease-in-out infinite; }}
  @keyframes pulse {{ 0%, 100% {{ opacity: 1; }} 50% {{ opacity: .35; }} }}
  @media (prefers-reduced-motion: reduce) {{ .flow, .pulse {{ animation: none; }} }}
"""


def svg(width: int, height: int, body: list[str], title: str) -> str:
    markers = [
        f'  <marker id="ah-{name}" viewBox="0 0 10 10" refX="8" refY="5" markerUnits="userSpaceOnUse" '
        f'markerWidth="11" markerHeight="11" orient="auto-start-reverse">'
        f'<path d="M0,0 L10,5 L0,10 z" fill="{color}"/></marker>'
        for name, color in ARROWS.items()
    ]
    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
            f'height="{height}" role="img" aria-label="{escape(title)}">',
            f"<title>{escape(title)}</title>",
            f"<style>{STYLE}</style>",
            "<defs>",
            '  <filter id="sh" x="-10%" y="-10%" width="120%" height="140%"><feDropShadow dx="0" dy="1" '
            'stdDeviation="1.6" flood-color="#0f172a" flood-opacity=".07"/></filter>',
            *markers,
            "</defs>",
            f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="16" fill="{CANVAS}" '
            f'stroke="{LINE}"/>',
            *body,
            "</svg>",
            "",
        ]
    )


def text(
    x: float,
    y: float,
    s: str,
    *,
    size: float = 12,
    weight: int = 400,
    cls: str = "t mut",
    anchor: str = "start",
    fill: str | None = None,
) -> str:
    f = f' style="fill:{fill}"' if fill else ""
    return (
        f'<text x="{x}" y="{y}" class="{cls}" font-size="{size}" font-weight="{weight}" '
        f'text-anchor="{anchor}"{f}>{escape(s)}</text>'
    )


def box(
    x: float, y: float, w: float, h: float, *, rx: float = 10, fill: str = PANEL, shadow: bool = True
) -> str:
    s = ' filter="url(#sh)"' if shadow else ""
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{LINE}"{s}/>'


def dot(x: float, y: float, color: str, r: float = 4.5, pulse: bool = False) -> str:
    c = ' class="pulse"' if pulse else ""
    return f'<circle cx="{x}" cy="{y}" r="{r}" fill="{color}"{c}/>'


def node(
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    sub: str = "",
    *,
    color: str,
    tag: str = "",
    pulse: bool = False,
    mono: bool = False,
) -> list[str]:
    out = [box(x, y, w, h), dot(x + 19, y + 24, color, pulse=pulse)]
    out.append(text(x + 31, y + 28.5, title, size=14, weight=600, cls="m" if mono else "t"))
    if tag:
        out.append(text(x + w - 14, y + 28.5, tag, cls="m mut", anchor="end"))
    for i, line in enumerate(sub.split("\n") if sub else []):
        out.append(text(x + 16, y + 50 + i * 17, line))
    return out


def steps(x: float, y: float, items: list[str], color: str, gap: float = 21) -> list[str]:
    out: list[str] = []
    for i, s in enumerate(items):
        out += [
            text(x, y + i * gap, f"{i + 1}", size=11.5, weight=600, cls="m", fill=color),
            text(x + 18, y + i * gap, s),
        ]
    return out


def row(x: float, y: float, w: float, name: str, color: str, note: str = "") -> list[str]:
    out = [
        f'<rect x="{x}" y="{y}" width="{w}" height="30" rx="7" fill="{SUBTLE}" stroke="{LINE}"/>',
        dot(x + 14, y + 15, color, 3.5),
        text(x + 25, y + 19.5, name, cls="m"),
    ]
    if note:
        out.append(text(x + w - 10, y + 19.5, note, size=11, anchor="end"))
    return out


def beam(
    d: str, color: str, width: float = 2, *, speed: str = "", arrow: str | None = None, dashed: bool = False
) -> list[str]:
    td = ' stroke-dasharray="3 5"' if dashed else ""
    m = f' marker-end="url(#ah-{arrow})"' if arrow else ""
    return [
        f'<path d="{d}" fill="none" stroke="{LINE}" stroke-width="{width + 2}" stroke-linecap="round"{td}/>',
        f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linecap="round" '
        f'class="flow {speed}"{m}/>',
    ]


def label(x: float, y: float, s: str, color: str, anchor: str = "middle") -> str:
    """A beam's label, with a halo of the canvas so a line passing under it cannot cut it."""
    return text(x, y, s, size=11.5, cls="m lbl", anchor=anchor, fill=color)


def curve(x1: float, y1: float, x2: float, y2: float) -> str:
    mx = (x1 + x2) / 2
    return f"M{x1},{y1} C{mx},{y1} {mx},{y2} {x2},{y2}"


def vcurve(x1: float, y1: float, x2: float, y2: float) -> str:
    my = (y1 + y2) / 2
    return f"M{x1},{y1} C{x1},{my} {x2},{my} {x2},{y2}"


# --- architecture -------------------------------------------------------------------------------


def architecture() -> str:
    b: list[str] = []
    W, H = 1240, 760

    # Who talks to the platform.
    b += node(40, 50, 220, 80, "Web console", "React: runs, releases,\nfindings, gateways", color=BRAND)
    b += node(40, 150, 220, 80, "agentrel CLI", "tests and gates in CI,\ndeploys and rollbacks", color=BRAND)
    b += node(40, 250, 220, 80, "Editor", "any MCP client:\ntraces, findings, gates", color=BRAND)
    b += node(
        40, 400, 220, 96, "Production agents", "OTLP or native traces,\nany framework", color=CYAN, pulse=True
    )

    # The API process.
    b += [box(320, 40, 300, 236, rx=14)]
    b += [
        dot(339, 64, BRAND, pulse=True),
        text(351, 68.5, "API", size=14, weight=600, cls="t"),
        text(606, 68.5, "FastAPI /api/v1", cls="m mut", anchor="end"),
        text(336, 92, "Thin routers over application services;"),
        text(336, 109, "nothing long-running happens here."),
    ]
    for i, mod in enumerate(
        [
            "agents · scenarios · datasets",
            "evaluations · chaos · mutations",
            "policies · releases · deployments",
            "tracing · monitors · findings",
            "gateways · receipts · audit · MCP",
        ]
    ):
        b += row(336, 126 + i * 28, 268, mod, BRAND)

    # PostgreSQL: the only shared state.
    b += [box(320, 330, 300, 304, rx=14)]
    b += [
        dot(339, 354, PASS),
        text(351, 358.5, "PostgreSQL", size=14, weight=600, cls="t"),
        text(606, 358.5, "the only shared state", anchor="end"),
    ]
    rows = [
        ("jobs", BRAND, "SKIP LOCKED leases"),
        ("findings, alerts", FAIL, "open until resolved"),
        ("evidence", PASS, "runs, results, spans"),
        ("decisions", PASS, "SHA-256 of evidence"),
        ("tool_receipts", VIOLET, "hash chain"),
        ("audit_events", PASS, "append-only"),
    ]
    for i, (name, color, note) in enumerate(rows):
        b += row(336, 376 + i * 38, 268, name, color, note)
    b.append(
        f'<rect x="330" y="446" width="280" height="154" rx="9" fill="none" stroke="{PASS}" '
        f'stroke-dasharray="3 4"/>'
    )
    b.append(text(336, 619, "Triggers keep these rows immutable.", fill=PASS))

    # The worker process.
    b += [box(690, 330, 250, 190, rx=12)]
    b += [
        dot(709, 354, BRAND, pulse=True),
        text(721, 358.5, "Worker", size=14, weight=600, cls="t"),
        text(926, 358.5, "per execution", cls="t mut", anchor="end"),
    ]
    b += steps(
        706,
        386,
        [
            "reset the sandbox",
            "invoke the agent",
            "collect its spans",
            "snapshot the state",
            "run the evaluators",
        ],
        BRAND,
    )
    b.append(text(706, 502, "also monitors, alerts, deploys"))

    # What the worker reaches.
    b += node(1000, 50, 200, 96, "Agent under test", "your endpoint, HTTP\non a host allowlist", color=INFO)
    b += node(
        1000,
        190,
        200,
        112,
        "Tool gateway",
        "agentrel-gateway:\npolicy on every call,\na signed receipt",
        color=VIOLET,
    )
    b += node(1000, 350, 200, 96, "Sandbox backend", "system of record:\nreset, state, faults", color=WARN)

    # Outside the run.
    b += [box(40, 660, 1160, 76, rx=14, shadow=False)]
    b += [
        text(62, 690, "Around the run", size=14, weight=600, cls="t"),
        text(62, 710, "Results never depend on a paid model."),
    ]
    b += [dot(330, 698, CYAN), text(342, 702.5, "LLM judges, optional", cls="t")]
    b += [dot(580, 698, FAIL), text(592, 702.5, "Webhook, Slack, e-mail alerts", cls="t")]
    b += [dot(880, 698, PASS), text(892, 702.5, "Deploy targets by image digest", cls="t")]

    # Edges: clients to the API.
    for y in (90, 190, 290):
        b += beam(curve(260, y, 320, 120 + (y - 90) / 4), BRAND, 2, arrow="brand")
    b += beam(curve(260, 448, 320, 236), CYAN, 3, speed="fast", arrow="cyan")
    b.append(label(268, 472, "traces", CYAN, anchor="start"))
    # API and worker meet only in the database.
    b += beam("M440,276 L440,330", BRAND, 3, arrow="brand")
    b += beam("M500,330 L500,276", BRAND, 3, arrow="brand")
    b += beam(curve(690, 400, 620, 391), BRAND, 3, speed="slow", arrow="brand")
    b.append(label(655, 382, "jobs", BRAND))
    b += beam(curve(620, 470, 690, 470), PASS, 3, arrow="pass")
    b.append(label(655, 462, "evidence", PASS))
    # The run.
    b += beam(curve(940, 360, 1000, 98), INFO, 3, speed="fast", arrow="info")
    b.append(label(942, 306, "invoke", INFO, anchor="end"))
    b += beam("M1100,146 L1100,190", INFO, 2.5, speed="fast", arrow="info")
    b.append(label(1108, 172, "tool calls", INFO, anchor="start"))
    b += beam("M1100,302 L1100,350", INFO, 2.5, speed="fast", arrow="info")
    b += beam(curve(940, 470, 1000, 410), WARN, 2, speed="slow", arrow="warn", dashed=True)
    b.append(label(968, 470, "state", WARN, anchor="start"))
    # Receipts back to the platform.
    b += beam("M1000,246 C820,246 760,210 620,210", VIOLET, 2, speed="slow", arrow="violet")
    b.append(label(800, 258, "signed receipts", VIOLET))

    return svg(
        W,
        H,
        b,
        "Architecture: the web console, the CLI, editors and production agents talk to one API; the API "
        "and the worker share only PostgreSQL, which holds the job queue and the immutable evidence; for "
        "each execution the worker resets the sandbox, invokes the agent, collects its spans, snapshots the "
        "state and runs the evaluators; the agent's tool calls go through the tool gateway, which sends "
        "signed receipts back to the platform",
    )


# --- release loop -------------------------------------------------------------------------------


def release_loop() -> str:
    b: list[str] = []
    W, H = 1240, 590
    y1, y2, w, h = 100, 340, 160, 116
    xs = [40 + i * 200 for i in range(6)]

    top = [
        ("Agent version", "endpoint and\nartifact digest", BRAND),
        ("Scenarios", "fixtures, steps,\nfaults, checks", BRAND),
        ("Evaluation run", "fresh sandbox,\nevery case N times", BRAND),
        ("Evidence", "reply, tool calls,\ntrace, state diff", PASS),
        ("Policy", "versioned YAML,\ndeterministic", BRAND),
    ]
    for i, (title, sub, color) in enumerate(top):
        b += node(xs[i], y1, w, h, title, sub, color=color, pulse=i == 2)
    b += [
        box(xs[5], y1 - 10, w, h + 40),
        text(xs[5] + 16, y1 + 18.5, "Decision", size=14, weight=600, cls="t"),
    ]
    for i, (d, color) in enumerate(
        [("PASS", PASS), ("REVIEW", WARN), ("INCONCLUSIVE", FAIL), ("BLOCK", FAIL)]
    ):
        y = y1 + 34 + i * 26
        b += [dot(xs[5] + 22, y + 11, color, 4), text(xs[5] + 34, y + 15, d, cls="m", weight=600)]
    for i in range(5):
        b += beam(f"M{xs[i] + w},{y1 + 58} L{xs[i + 1]},{y1 + 58}", BRAND, 2.5, speed="fast", arrow="brand")

    # A blocked version goes back to its authors.
    b += beam(
        f"M{xs[5] + 80},{y1 - 10} C{xs[5] + 80},{y1 - 58} {xs[0] + 80},{y1 - 58} {xs[0] + 80},{y1}",
        FAIL,
        2,
        speed="slow",
        arrow="fail",
        dashed=True,
    )
    b.append(label(640, y1 - 52, "BLOCK: fix it and register a new version", FAIL))

    bottom = [
        (xs[5], "Promote", "the same digest,\ndev → staging → prod", PASS),
        (xs[4], "Production", "traces from the\nagents in use", CYAN),
        (xs[3], "Monitors", "check each trace\nas it arrives", CYAN),
        (xs[2], "Findings", "a critical rule failed\nor the rate rose", FAIL),
        (xs[1], "Regression draft", "you add the fixture,\nthen review it", WARN),
    ]
    for x, title, sub, color in bottom:
        b += node(x, y2, w, h, title, sub, color=color, pulse=title == "Production")
    for (xa, *_), (xb, *_) in zip(bottom, bottom[1:], strict=False):
        b += beam(f"M{xa},{y2 + 58} L{xb + w},{y2 + 58}", CYAN, 2.5, arrow="cyan")
    b += beam(f"M{xs[5] + 80},{y1 + h + 30} L{xs[5] + 80},{y2}", PASS, 3, speed="fast", arrow="pass")
    b.append(label(xs[5] + 90, y2 - 22, "PASS", PASS, anchor="start"))
    b += beam(f"M{xs[1] + 80},{y2} L{xs[1] + 80},{y1 + h}", WARN, 2.5, speed="slow", arrow="warn")
    b.append(label(xs[1] + 90, y2 - 50, "joins a suite", WARN, anchor="start"))

    # Alerts branch off the findings.
    b += node(xs[2] - 20, 500, 200, 64, "Alerts", "webhook, Slack, e-mail", color=FAIL)
    b += beam(f"M{xs[2] + 80},{y2 + h} L{xs[2] + 80},500", FAIL, 2, arrow="fail")

    b += [
        text(xs[0], y2 + 20, "Every rule links to the", size=12.5),
        text(xs[0], y2 + 38, "executions that decided it.", size=12.5),
        text(xs[0], y2 + 70, "Production data is never", size=12.5),
        text(xs[0], y2 + 88, "copied into a test.", size=12.5),
    ]
    b += [
        text(xs[3], 532, "A protected environment refuses any digest", size=12.5),
        text(xs[3], 550, "that did not pass its gate; rollback restores", size=12.5),
        text(xs[3], 568, "the previous approved one.", size=12.5),
    ]

    return svg(
        W,
        H,
        b,
        "Release loop: an agent version is tested against scenarios in a fresh sandbox; the evidence and a "
        "versioned policy give PASS, REVIEW, INCONCLUSIVE or BLOCK; a blocked version goes back to its "
        "authors; a passed one is promoted by digest; production traces are checked by monitors, findings "
        "raise alerts and become regression test drafts that join a suite",
    )


# --- tool gateway -------------------------------------------------------------------------------


def tool_gateway() -> str:
    b: list[str] = []
    W, H = 1240, 640

    b += node(
        40, 110, 230, 130, "Agent", "its own credential;\nPOST /tools/{tool}\nor MCP tools/call", color=INFO
    )
    b += [box(340, 50, 390, 290, rx=14)]
    b += [
        dot(359, 74, VIOLET, pulse=True),
        text(371, 78.5, "Tool gateway", size=14, weight=600, cls="t"),
        text(716, 78.5, "agentrel-gateway", cls="m mut", anchor="end"),
    ]
    b += steps(
        356,
        110,
        [
            "check the agent's credential",
            "decide: allowlist, argument rules,",
            "call the tool in the gateway's own name",
            "sign a receipt, even for a refusal",
            "spool it before the agent gets its answer",
        ],
        VIOLET,
        gap=40,
    )
    b += [
        text(374, 127, "one bearer key per agent"),
        text(374, 167, "amount-bound single-use approvals"),
        text(374, 207, "the agent's key never leaves it"),
        text(374, 247, "Ed25519 over DSSE, seq and prev"),
        text(374, 287, "no receipt, no call"),
    ]
    b += node(
        800,
        50,
        400,
        112,
        "HTTP tool",
        "system of record: refuses a call without\nthe gateway's capability token",
        color=INFO,
        tag="enforced",
    )
    b += node(
        800,
        200,
        400,
        128,
        "MCP server",
        "streamable HTTP, both protocol eras;\nOAuth client credentials, token bound to\n"
        "the server (RFC 8707), issuer pinned",
        color=PASS,
    )

    # The platform.
    b += [box(340, 420, 860, 180, rx=14)]
    b += [
        dot(359, 444, BRAND),
        text(371, 448.5, "Platform", size=14, weight=600, cls="t"),
        text(1186, 448.5, "POST /tool-receipts", cls="m mut", anchor="end"),
    ]
    cards = [
        (
            "Verify",
            "signature and key at signing\ntime, the hash chain, and a\ncheckpoint every minute",
            VIOLET,
        ),
        ("Match", "each receipt to the agent's\ntool span: same tool, arguments\nand decision", BRAND),
        ("Trust", "matched calls count as\nauthenticated; gaps and\nmismatches open findings", PASS),
    ]
    for i, (title, sub, color) in enumerate(cards):
        x = 360 + i * 280
        b += [
            f'<rect x="{x}" y="470" width="260" height="110" rx="9" fill="{SUBTLE}" stroke="{LINE}"/>',
            dot(x + 16, 492, color, 4),
            text(x + 28, 496.5, title, size=13, weight=600, cls="t"),
        ]
        b += [text(x + 14, 518 + j * 17, s) for j, s in enumerate(sub.split("\n"))]
    b += beam("M620,525 L640,525", BRAND, 2, arrow="brand")
    b += beam("M900,525 L920,525", BRAND, 2, arrow="brand")

    # Edges.
    b += beam(curve(270, 150, 340, 150), INFO, 3, speed="fast", arrow="info")
    b.append(label(305, 140, "call", INFO))
    b += beam(curve(340, 210, 270, 210), INFO, 2, arrow="info", dashed=True)
    b.append(label(305, 230, "answer", INFO))
    b += beam(curve(730, 140, 800, 106), INFO, 3, speed="fast", arrow="info")
    b += beam(curve(730, 180, 800, 264), PASS, 3, speed="fast", arrow="pass")
    b.append(label(774, 190, "token", PASS, anchor="start"))
    b += beam("M535,340 L535,420", VIOLET, 2.5, speed="slow", arrow="violet")
    b.append(label(545, 385, "receipts, checkpoints", VIOLET, anchor="start"))
    b += beam("M155,240 C155,430 220,530 340,530", CYAN, 2.5, speed="slow", arrow="cyan")
    b.append(label(188, 380, "trace spans", CYAN, anchor="start"))

    return svg(
        W,
        H,
        b,
        "Tool gateway: the agent calls a tool through the gateway with its own credential; the gateway "
        "decides, calls the HTTP tool with a capability token or the MCP server with its own OAuth token, "
        "and signs a hash-chained receipt for every call, refusals included; the platform verifies the "
        "chain and checkpoints, matches each receipt to the agent's tool span, and counts matched calls as "
        "authenticated",
    )


# --- agent contract -----------------------------------------------------------------------------


def agent_contract() -> str:
    b: list[str] = []
    W, H = 1240, 620

    # What the contract compiles from: the rules stay in the policy.
    b += node(
        40,
        50,
        240,
        130,
        "Agent contract",
        "contracts/*.yaml: the world,\nthe phrases, and per tool the\ncontrol, side effect and\nhand-over",
        color=BRAND,
    )
    b += node(
        40,
        210,
        240,
        120,
        "Guardrail policy",
        "guardrails.yaml: the rules,\nthe same ones the gateway\nenforces at run time",
        color=VIOLET,
    )

    # The compiler.
    b += [box(350, 50, 380, 280, rx=14)]
    b += [
        dot(369, 74, BRAND, pulse=True),
        text(381, 78.5, "Compile", size=14, weight=600, cls="t"),
        text(716, 78.5, "agentrel contract compile", cls="m mut", anchor="end"),
    ]
    b += steps(
        366,
        112,
        [
            "take each rule of a contracted tool",
            "build a record on which it decides",
            "write a policy test and a scenario",
            "assert the contract's invariants",
            "write the release policy",
        ],
        BRAND,
        gap=40,
    )
    b += [
        text(384, 129, "tenant, ownership, limits, rate, escalation"),
        text(384, 169, "at and just past each boundary"),
        text(384, 209, "the case says which control catches it"),
        text(384, 249, "in every case: approval, duplicates"),
        text(384, 289, "writes files, runs nothing"),
    ]

    # What it writes.
    b += node(
        800,
        50,
        400,
        82,
        "Policy tests",
        "the engine on facts: no agent, no backend",
        color=VIOLET,
        tag="layer 1",
    )
    b += node(
        800,
        150,
        400,
        82,
        "Scenarios",
        "the agent in a sandbox; each assertion names\nthe control that should catch a failure",
        color=INFO,
        tag="layer 2",
    )
    b += node(
        800,
        250,
        400,
        82,
        "Release policy",
        "the contract's controls, zero critical failures",
        color=PASS,
        tag="gate",
    )

    # What makes the cases worth trusting.
    b += [box(40, 420, 1160, 170, rx=14)]
    b += [
        dot(59, 444, WARN),
        text(71, 448.5, "Checks", size=14, weight=600, cls="t"),
        text(1186, 448.5, "contract check in CI, contract mutate on a run", cls="m mut", anchor="end"),
    ]
    cards = [
        ("Policy mutants", "check", "break one rule of the policy;\na policy test must notice", VIOLET),
        ("Drift", "check", "a generated file that differs\nfrom what the contract writes\nfails CI", BRAND),
        ("Coverage", "check", "every rule of a contracted\ntool has at least one case", PASS),
        (
            "Trace mutation",
            "mutate",
            "break one rule in a run's\nrecorded evidence; the control\nthe contract names must catch it",
            INFO,
        ),
    ]
    for i, (title, cmd, sub, color) in enumerate(cards):
        x = 60 + i * 285
        b += [
            f'<rect x="{x}" y="470" width="265" height="100" rx="9" fill="{SUBTLE}" stroke="{LINE}"/>',
            dot(x + 16, 492, color, 4),
            text(x + 28, 496.5, title, size=13, weight=600, cls="t"),
            text(x + 251, 496.5, cmd, size=11, cls="m mut", anchor="end"),
        ]
        b += [text(x + 14, 520 + j * 17, s) for j, s in enumerate(sub.split("\n"))]

    # Edges.
    b += beam(curve(280, 115, 350, 150), BRAND, 3, speed="fast", arrow="brand")
    b += beam(curve(280, 270, 350, 230), VIOLET, 3, speed="fast", arrow="violet")
    b += beam(curve(730, 130, 800, 91), VIOLET, 2.5, arrow="violet")
    b += beam(curve(730, 190, 800, 191), INFO, 2.5, arrow="info")
    b += beam(curve(730, 250, 800, 291), PASS, 2.5, arrow="pass")
    # each beam lands on the panel above the card that uses it
    b += beam(vcurve(160, 330, 192, 420), VIOLET, 2.5, speed="slow", arrow="violet", dashed=True)
    b.append(label(196, 380, "copies with one rule broken", VIOLET, anchor="start"))
    b += beam(vcurve(540, 330, 620, 420), WARN, 2.5, speed="slow", arrow="warn")
    b.append(label(608, 380, "the files, again", WARN, anchor="start"))
    b += beam(vcurve(1000, 332, 1047, 420), INFO, 2.5, speed="slow", arrow="info")
    b.append(label(1006, 380, "a run of an agent version", INFO, anchor="end"))

    return svg(
        W,
        H,
        b,
        "Agent contract: the contract and the guardrail policy compile into policy tests, scenarios and "
        "a release policy; the compiler writes files and runs nothing; contract check fails CI on drift "
        "and reports policy mutants and rule coverage, and contract mutate breaks one rule in a run's "
        "evidence and checks that the control the contract names catches it",
    )


# --- onboarding ---------------------------------------------------------------------------------

ONBOARDING = [
    (
        "Sign in",
        "setup",
        "localhost:5173",
        ["Sign in as the admin, then", "invite your team under", "Settings › Members."],
        "a session for the console",
    ),
    (
        "Register your agent",
        "setup",
        "Agents › Register agent",
        ["Give its HTTP endpoint, or", "wrap it with the SDK. Every", "change is a New version."],
        "a version with its digest",
    ),
    (
        "Write scenarios",
        "setup",
        "Test suites › New scenario",
        ["A conversation, the data it", "starts from, what must happen.", "Group them with New suite."],
        "a suite to test against",
    ),
    (
        "Run an evaluation",
        "evaluate",
        "Agents › Run evaluation",
        ["Each case runs N times in a", "fresh sandbox. Follow it live", "under Evaluation runs."],
        "evidence for every execution",
    ),
    (
        "Read the evidence",
        "evaluate",
        "Evaluation runs › a run",
        ["Success with its interval,", "critical failures, latency,", "cost. Open an execution."],
        "reply, tools, trace, state diff",
    ),
    (
        "Set a policy",
        "decide",
        "Policies › New policy",
        ["Start from a template: quality", "bars, never-happen rules,", "latency and cost limits."],
        "a preview on your own runs",
    ),
    (
        "Ask for a decision",
        "decide",
        "Releases › New release",
        ["PASS, REVIEW, INCONCLUSIVE", "or BLOCK; every rule links to", "the executions behind it."],
        "a signed decision",
    ),
    (
        "Review",
        "decide",
        "Releases › Human review",
        ["A REVIEW waits for a reviewer", "other than the author to", "Approve or reject it."],
        "an approved, signed release",
    ),
    (
        "Deploy",
        "ship",
        "Environments › Deploy…",
        ["The same digest moves dev ›", "staging › prod. A protected", "one refuses an unpassed one."],
        "Roll back in one click",
    ),
    (
        "Watch production",
        "operate",
        "Monitors › Findings › Alerts",
        ["Send traces over OTLP. A", "monitor checks each one; a", "finding raises an alert."],
        "a regression test draft",
    ),
]
PHASE_COLOR = {"setup": BRAND, "evaluate": INFO, "decide": WARN, "ship": PASS, "operate": CYAN}


def onboarding() -> str:
    b: list[str] = []
    W, H = 1240, 800
    w, h, gap = 208, 198, 25
    xs = [50 + i * (w + gap) for i in range(5)]
    y1, y2 = 132, 430

    b += [
        text(50, 52, "Your first release, step by step", size=22, weight=650, cls="t"),
        text(
            50,
            78,
            "From signing in to watching production: what to open in the console at each step, "
            "and what you have once it is done.",
            size=13.5,
        ),
    ]
    # Phase legend, top right.
    lx = W - 50
    for phase in reversed(list(PHASE_COLOR)):
        tw = len(phase) * 7.2 + 22
        lx -= tw
        b += [dot(lx + 6, 104, PHASE_COLOR[phase], 4), text(lx + 15, 108, phase, size=12, cls="m mut")]
        lx -= 12

    def card(i: int, x: float, y: float) -> list[str]:
        title, phase, where, lines, gets = ONBOARDING[i]
        c = PHASE_COLOR[phase]
        out = [
            box(x, y, w, h),
            f'<rect x="{x}" y="{y + 12}" width="3" height="30" rx="1.5" fill="{c}"/>',
            f'<circle cx="{x + 30}" cy="{y + 27}" r="13" fill="{c}"/>',
            text(x + 30, y + 31.5, str(i + 1), size=12.5, weight=700, cls="m", anchor="middle", fill=PANEL),
            text(x + 52, y + 32, title, size=14.5, weight=600, cls="t"),
            text(x + 16, y + 64, where, size=12, weight=500, cls="t", fill=c),
        ]
        out += [text(x + 16, y + 90 + k * 18, line, size=12.5) for k, line in enumerate(lines)]
        out += [
            f'<line x1="{x + 16}" y1="{y + h - 40}" x2="{x + w - 16}" y2="{y + h - 40}" stroke="{LINE}"/>',
            text(x + 16, y + h - 17, "✓ " + gets, size=12, weight=500, cls="t", fill=INK),
        ]
        return out

    # Row 1: steps 1-5 left to right; row 2: steps 6-10 right to left.
    for i in range(5):
        b += card(i, xs[i], y1)
        b += card(5 + i, xs[4 - i], y2)
    mid1, mid2 = y1 + 36, y2 + 36
    for i in range(4):
        c = PHASE_COLOR[ONBOARDING[i + 1][1]]
        b += beam(f"M{xs[i] + w + 2},{mid1} L{xs[i + 1] - 2},{mid1}", c, 2, speed="fast", arrow=ARROW_OF[c])
        c2 = PHASE_COLOR[ONBOARDING[6 + i][1]]
        b += beam(
            f"M{xs[4 - i] - 2},{mid2} L{xs[3 - i] + w + 2},{mid2}", c2, 2, speed="fast", arrow=ARROW_OF[c2]
        )
    # 5 -> 6 down the right side.
    b += beam(
        f"M{xs[4] + w + 2},{y1 + h - 60} C{xs[4] + w + 34},{y1 + h - 60} {xs[4] + w + 34},{y2 + 36} "
        f"{xs[4] + w + 2},{y2 + 36}",
        WARN,
        2,
        speed="fast",
        arrow="warn",
    )
    # A finding becomes a regression test that joins a suite (back to step 3).
    loop_y = y1 + h + 50
    b += beam(
        f"M{xs[0] + w / 2},{y2} L{xs[0] + w / 2},{loop_y + 14} Q{xs[0] + w / 2},{loop_y} "
        f"{xs[0] + w / 2 + 14},{loop_y} L{xs[2] + w / 2 - 14},{loop_y} Q{xs[2] + w / 2},{loop_y} "
        f"{xs[2] + w / 2},{loop_y - 14} L{xs[2] + w / 2},{y1 + h + 2}",
        CYAN,
        2,
        speed="slow",
        arrow="cyan",
        dashed=True,
    )
    b.append(label((xs[0] + xs[2] + w) / 2, loop_y - 8, "you accept the draft: it joins a suite", CYAN))
    # A BLOCK goes back to a new version (step 8 -> step 2).
    by = y1 + h + 22
    b += beam(
        f"M{xs[3] + 40},{y2} L{xs[3] + 40},{by + 14} Q{xs[3] + 40},{by} {xs[3] + 26},{by} "
        f"L{xs[1] + w / 2 + 14},{by} Q{xs[1] + w / 2},{by} {xs[1] + w / 2},{by - 14} "
        f"L{xs[1] + w / 2},{y1 + h + 2}",
        FAIL,
        2,
        speed="slow",
        arrow="fail",
        dashed=True,
    )
    b.append(label(xs[1] + w / 2 + 14, by - 6, "BLOCK: fix it, register a new version", FAIL, anchor="start"))

    # When the basics work.
    sy = 676
    b += [
        box(50, sy, W - 100, 92, shadow=False, fill=SUBTLE),
        text(70, sy + 28, "When the basics work", size=13.5, weight=600, cls="t"),
    ]
    more = [
        ("Chaos lab", "timeouts, 503s, lost replies"),
        ("Mutation lab", "does the suite catch a bug?"),
        ("Security", "OWASP agentic coverage"),
        ("LLM judges", "semantic quality, calibrated"),
        ("CI gate", "agentrel release gate"),
    ]
    mw = (W - 100 - 40) / len(more)
    for k, (name, note) in enumerate(more):
        x = 70 + k * mw
        b += [
            dot(x + 4, sy + 55, MUTED, 3.5),
            text(x + 14, sy + 59.5, name, size=12.5, weight=600, cls="t"),
            text(x + 14, sy + 77, note, size=12),
        ]

    return svg(
        W,
        H,
        b,
        "Onboarding, ten steps: sign in; register your agent; write scenarios; run an evaluation; read the "
        "evidence; set a policy; ask for a release decision; review; deploy; watch production. A blocked "
        "release goes back to a new version, and a production finding becomes a regression test that joins "
        "a suite. Then: chaos lab, mutation lab, security, LLM judges and the CI gate",
    )


def main() -> None:
    for name, draw in (
        ("architecture", architecture),
        ("release-loop", release_loop),
        ("tool-gateway", tool_gateway),
        ("agent-contract", agent_contract),
        ("onboarding", onboarding),
    ):
        (OUT / f"{name}.svg").write_text(draw())
        print(f"wrote docs/diagrams/{name}.svg")


if __name__ == "__main__":
    main()
