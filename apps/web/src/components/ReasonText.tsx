import type { ReactNode } from "react";

/**
 * Renders an evaluator's free-text reason in a readable form:
 * - a leading "criterion: score X < threshold Y — …" (LLM judge) becomes a score line plus prose;
 * - `backticked` and 'quoted' identifiers render as inline code;
 * - the prose is split into sentences so a long rationale reads as short lines, not a wall of text.
 */
const JUDGE = /^(?:([\w-]+):\s*)?score\s+([\d.]+)\s*([<>]=?)\s*threshold\s+([\d.]+)\s*[—–-]\s*([\s\S]*)$/i;

function inline(text: string): ReactNode[] {
  // `code`, or 'quoted' tokens that look like identifiers/paths (no spaces).
  const parts = text.split(/(`[^`]+`|'[^'\s]+')/g);
  return parts.map((p, i) =>
    /^`[^`]+`$/.test(p) || /^'[^'\s]+'$/.test(p) ? (
      <code key={i} className="mono rounded bg-subtle px-1 py-px text-[0.92em] text-fg">{p.slice(1, -1)}</code>
    ) : (
      <span key={i}>{p}</span>
    ),
  );
}

function sentences(text: string): string[] {
  // Split after . ! ? followed by a space and an uppercase letter; keeps decimals and paths intact.
  return text.trim().split(/(?<=[.!?])\s+(?=[A-Z(])/).filter(Boolean);
}

export function ReasonText({ reason }: { reason: string | null | undefined }) {
  if (!reason) return <p className="text-[13px] text-faint">No explanation recorded.</p>;
  const m = reason.match(JUDGE);
  const body = m ? m[5]! : reason;
  const lines = sentences(body);
  return (
    <div className="space-y-3">
      {m && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[12.5px]">
          <span className="text-muted">
            Judge score <span className="text-[15px] font-semibold text-fail tabular-nums">{m[2]}</span>
            <span className="text-faint"> · needs ≥ {m[4]}</span>
          </span>
          {m[1] && m[1] !== "custom" && <span className="text-muted">Criterion <span className="mono text-fg">{m[1]}</span></span>}
        </div>
      )}
      {lines.length > 1 ? (
        <ul className="space-y-1.5 border-l-2 border-line pl-3 text-[13.5px] leading-relaxed text-fg">
          {lines.map((s, i) => <li key={i}>{inline(s)}</li>)}
        </ul>
      ) : (
        <p className="border-l-2 border-line pl-3 text-[13.5px] leading-relaxed text-fg">{inline(body)}</p>
      )}
    </div>
  );
}
