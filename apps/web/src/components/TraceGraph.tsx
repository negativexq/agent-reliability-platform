import { useMemo } from "react";
import { cx } from "./ui";

/**
 * The agent's tool calls and other steps (searches, memory, plans) as a flow graph: one node per tool (in order of its first call), one arrow
 * per transition between consecutive calls, labelled with how often it happened. The flow runs top
 * to bottom; arrows that jump forward arc on the right, arrows that go back (retries, loops) arc on
 * the left, so repeated work and skipped steps are visible at a glance. Clicking a node selects
 * that tool's first span.
 */
const STEP_KINDS = new Set(["tool", "approval", "guardrail", "retrieval", "memory", "plan"]);
const W = 240, H = 44, GAP = 30, END_H = 26, SIDE = 96, PAD = 14;

const BAR: Record<string, string> = { tool: "bg-pass", approval: "bg-warn", guardrail: "bg-fail", retrieval: "bg-cat-cyan", memory: "bg-cat-lime", plan: "bg-fg" };

type Node = { key: string; label: string; kind: string; spans: any[]; problem: string | null; y: number; h: number; terminal?: boolean };

export function stepsOf(spans: any[]) {
  return spans.filter((s) => STEP_KINDS.has(s.kind)).sort((a, b) => a.start_time.localeCompare(b.start_time));
}

/** Whether the conversations of a test ran one after the other. */
function inOrder(spans: any[]): boolean {
  const own = spans.filter((s) => s.kind === "internal" && s.attributes?.["agentrel.conversation"] && s.name === `conversation ${s.attributes["agentrel.conversation"]}`)
    .sort((a, b) => Date.parse(a.start_time) - Date.parse(b.start_time));
  return own.length > 1 && own.every((s, i) => !i || Date.parse(s.start_time) >= Date.parse(own[i - 1]!.end_time));
}

/** The steps of each conversation. Of conversations that ran at once, the calls are mixed in time;
 * an arrow from one's call to the other's would show a repeat or an order that no one made. */
function threadsOf(spans: any[]): any[][] {
  const byId = new Map(spans.map((s) => [s.span_id, s]));
  const conversationOf = (s: any) => {
    const seen = new Set();
    for (let at = s; at && !seen.has(at.span_id); at = byId.get(at.parent_span_id)) {
      if (at.attributes?.["agentrel.conversation"]) return at.attributes["agentrel.conversation"];
      seen.add(at.span_id);
    }
    return "";
  };
  const threads = new Map<string, any[]>();
  for (const s of stepsOf(spans)) {
    const c = conversationOf(s);
    threads.set(c, [...(threads.get(c) ?? []), s]);
  }
  return [...threads.values()];
}

const toolOf = (s: any): string => s.attributes?.["tool.name"] ?? s.name.replace(/^tool:/, "");

export function TraceGraph({ spans, evidence, selected, onSelect }: { spans: any[]; evidence: any[]; selected?: string; onSelect: (spanId: string) => void }) {
  const { nodes, edges, height, sequence } = useMemo(() => layout(spans, evidence), [spans, evidence]);
  if (nodes.length <= 2) return <p className="px-4 py-10 text-center text-[13px] text-muted">This trace has no tool calls or other steps to draw.</p>;

  const width = SIDE + W + SIDE;
  const left = SIDE, right = SIDE + W, center = SIDE + W / 2;
  const at = (i: number) => nodes[i]!;
  const selectedKey = nodes.find((n) => n.spans.some((s) => s.span_id === selected))?.key;

  return (
    <div className="max-h-[70vh] overflow-auto py-2">
      <div className="relative mx-auto" style={{ width, height }}>
        <svg width={width} height={height} className="absolute inset-0" role="img" aria-label={`Tool call order: ${sequence}`}>
          <defs>
            <marker id="tg-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M0,0 L8,4 L0,8 z" className="fill-faint" />
            </marker>
            <marker id="tg-arrow-hi" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M0,0 L8,4 L0,8 z" className="fill-fg" />
            </marker>
          </defs>
          {edges.map((e) => {
            const a = at(e.from), b = at(e.to);
            const hi = selectedKey && (a.key === selectedKey || b.key === selectedKey);
            const cls = cx("fill-none", hi ? "stroke-fg" : "stroke-faint");
            const marker = hi ? "url(#tg-arrow-hi)" : "url(#tg-arrow)";
            const ay = a.y + a.h / 2, by = b.y + b.h / 2;
            let d: string, lx: number, ly: number, anchor: "start" | "end" = "start";
            if (e.to === e.from + 1) {
              d = `M${center},${a.y + a.h} L${center},${b.y - 2}`;
              lx = center + 8; ly = (a.y + a.h + b.y) / 2 + 4;
            } else if (e.to === e.from) {
              d = `M${left},${ay - 10} C${left - 36},${ay - 18} ${left - 36},${ay + 18} ${left - 2},${ay + 10}`;
              lx = left - 34; ly = ay + 4; anchor = "end";
            } else {
              const forward = e.to > e.from;
              const span = Math.abs(e.to - e.from);
              const x0 = forward ? right : left;
              const c = forward ? Math.min(width - 8, right + 22 + span * 12) : Math.max(8, left - 22 - span * 12);
              const y1 = ay + (forward ? 8 : -8), y2 = by + (forward ? -8 : 8);
              d = `M${x0},${y1} C${c},${y1} ${c},${y2} ${forward ? x0 + 2 : x0 - 2},${y2}`;
              lx = 0.25 * x0 + 0.75 * c + (forward ? 4 : -4); ly = (y1 + y2) / 2 + 4; anchor = forward ? "start" : "end";
            }
            return (
              <g key={`${e.from}-${e.to}`}>
                <path d={d} className={cls} strokeWidth={hi ? 1.6 : 1.2} markerEnd={marker} />
                {e.count > 1 && <text x={lx} y={ly} textAnchor={anchor} className={cx("text-[11px] tabular-nums", hi ? "fill-fg" : "fill-muted")}>×{e.count}</text>}
              </g>
            );
          })}
        </svg>
        {nodes.map((n) =>
          n.terminal ? (
            <div key={n.key} className="absolute grid place-items-center rounded-full border border-line bg-subtle text-[11px] text-muted" style={{ left: center - 32, top: n.y, width: 64, height: n.h }}>
              {n.label}
            </div>
          ) : (
            <button
              key={n.key}
              onClick={() => onSelect(n.spans[0].span_id)}
              title={n.problem ?? `${n.label}: called ${n.spans.length} ${n.spans.length === 1 ? "time" : "times"}`}
              className={cx(
                "absolute flex overflow-hidden rounded-lg border bg-panel text-left shadow-[var(--shadow-card)] hover:bg-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand",
                n.problem ? "border-fail" : selectedKey === n.key ? "border-fg" : "border-line",
              )}
              style={{ left, top: n.y, width: W, height: n.h }}
            >
              <span className={cx("w-1 shrink-0", BAR[n.kind] ?? "bg-faint")} aria-hidden />
              <span className="flex min-w-0 flex-1 items-center justify-between gap-2 px-2.5">
                <span className="mono truncate text-[12.5px] font-medium">{n.label}</span>
                <span className={cx("shrink-0 text-[11px]", n.problem ? "text-fail" : "text-muted")}>
                  {n.problem ?? (n.spans.length > 1 ? `${n.spans.length} calls` : n.kind)}
                </span>
              </span>
            </button>
          ),
        )}
      </div>
    </div>
  );
}

function layout(spans: any[], evidence: any[]) {
  const steps = stepsOf(spans);
  const failedSpans = new Set(evidence.filter((e) => e.status === "FAIL" && e.span_id).map((e) => e.span_id));
  const order: string[] = [];
  const byKey = new Map<string, any[]>();
  for (const s of steps) {
    const key = toolOf(s);
    if (!byKey.has(key)) { byKey.set(key, []); order.push(key); }
    byKey.get(key)!.push(s);
  }
  const nodes: Node[] = [{ key: "__start", label: "Start", kind: "", spans: [], problem: null, y: PAD, h: END_H, terminal: true }];
  let y = PAD + END_H + GAP;
  for (const key of order) {
    const ss = byKey.get(key)!;
    const bad = ss.find((s) => s.status === "error" || (s.attributes?.["tool.status"] && s.attributes["tool.status"] !== "completed"));
    const flagged = ss.some((s) => failedSpans.has(s.span_id));
    const problem = bad ? (bad.attributes?.["tool.status"] && bad.attributes["tool.status"] !== "completed" ? bad.attributes["tool.status"] : "error") : flagged ? "check failed here" : null;
    nodes.push({ key, label: key, kind: ss[0].kind, spans: ss, problem, y, h: H });
    y += H + GAP;
  }
  nodes.push({ key: "__end", label: "End", kind: "", spans: [], problem: null, y, h: END_H, terminal: true });

  const index = new Map(nodes.map((n, i) => [n.key, i]));
  const threads = threadsOf(spans);
  const counts = new Map<string, { from: number; to: number; count: number }>();
  for (const thread of threads) {
    const path = [0, ...thread.map((s) => index.get(toolOf(s))!), nodes.length - 1];
    for (let i = 1; i < path.length; i++) {
      const k = `${path[i - 1]}-${path[i]}`;
      const e = counts.get(k) ?? { from: path[i - 1]!, to: path[i]!, count: 0 };
      e.count++;
      counts.set(k, e);
    }
  }
  return { nodes, edges: [...counts.values()], height: y + END_H + PAD, sequence: threads.map((t) => t.map(toolOf).join(", then ")).join(inOrder(spans) ? "; in the next conversation: " : "; at the same time: ") };
}
