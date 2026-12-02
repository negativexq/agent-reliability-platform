import { useId } from "react";

/** Tiny area sparkline for a stat card (decorative; the card states the number). */
export function Sparkline({ values, color = "var(--info)", className }: { values: (number | null)[]; color?: string; className?: string }) {
  const gid = useId().replace(/:/g, "");
  const nums = values.map((v) => v ?? 0);
  const max = Math.max(...nums, 0) || 1;
  const W = 112, Hs = 32;
  const pts: [number, number][] = nums.map((v, i) => [(i / Math.max(1, nums.length - 1)) * W, Hs - 2 - (v / max) * (Hs - 4)]);
  if (pts.length < 2) return null;
  const d = pts.map(([x, yy], i) => `${i ? "L" : "M"}${x.toFixed(1)},${yy.toFixed(1)}`).join("");
  return (
    <svg viewBox={`0 0 ${W} ${Hs}`} preserveAspectRatio="none" className={className} aria-hidden>
      <defs>
        <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={color} stopOpacity={0.25} />
          <stop offset="100%" stopColor={color} stopOpacity={0} />
        </linearGradient>
      </defs>
      <path d={`${d}L${W},${Hs}L0,${Hs}Z`} fill={`url(#${gid})`} />
      <path d={d} fill="none" stroke={color} strokeWidth={1.5} strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

/**
 * Pass rates of an agent's recent runs on a fixed 0–100% scale, oldest to newest, for a table
 * cell. Runs with critical failures are hollow red dots; the newest run is a filled dot. The
 * label states the numbers, so the line is never the only carrier of them.
 */
export function RateSpark({ points, suite }: { points: { pass_rate: number; critical_failures?: number; version?: string }[]; suite?: string }) {
  if (points.length < 2) return <span className="text-faint">{points.length ? "1 run" : "—"}</span>;
  const W = 88, H = 22, pad = 3;
  const x = (i: number) => pad + (i / (points.length - 1)) * (W - 2 * pad);
  const y = (v: number) => H - pad - v * (H - 2 * pad);
  const d = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.pass_rate).toFixed(1)}`).join("");
  const first = points[0]!, last = points[points.length - 1]!;
  const pc = (v: number) => `${Math.round(v * 100)}%`;
  const label = `Pass rate of the last ${points.length} runs${suite ? ` of ${suite}` : ""}: ${pc(first.pass_rate)} to ${pc(last.pass_rate)}`;
  return (
    <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label} className="block overflow-visible">
      <title>{label}</title>
      <line x1={pad} x2={W - pad} y1={y(1)} y2={y(1)} stroke="var(--line)" strokeDasharray="2 3" />
      <path d={d} fill="none" stroke="var(--info)" strokeWidth={1.5} strokeLinejoin="round" strokeLinecap="round" />
      {points.map((p, i) => (p.critical_failures ? <circle key={i} cx={x(i)} cy={y(p.pass_rate)} r={2.5} fill="var(--panel)" stroke="var(--fail)" strokeWidth={1.5} /> : null))}
      {!last.critical_failures && <circle cx={x(points.length - 1)} cy={y(last.pass_rate)} r={2.5} fill="var(--info)" />}
    </svg>
  );
}
