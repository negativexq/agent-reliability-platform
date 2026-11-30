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
