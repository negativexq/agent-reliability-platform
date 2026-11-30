import { useId, useLayoutEffect, useRef, useState } from "react";
import { cx } from "./ui";

/**
 * Time-bucketed chart in plain SVG: stacked bars, lines or a gradient area on one y-axis,
 * with a crosshair tooltip on hover and arrow-key focus (no chart library).
 *
 * Every bucket is drawn, empty ones included, so gaps in traffic read as zero rather than
 * disappearing. A null value (no data to take a percentile of) breaks a line instead.
 */
export type ChartSeries = {
  key: string;
  label: string;
  /** a CSS color, normally a theme variable such as var(--info) */
  color: string;
  type: "bar" | "line" | "area";
  dashed?: boolean;
};

type Row = Record<string, any> & { t: string };

const H = 188;
const PAD = { top: 10, right: 8, bottom: 22, left: 44 };

function niceMax(v: number) {
  if (v <= 0) return 1;
  const exp = Math.pow(10, Math.floor(Math.log10(v)));
  const f = v / exp;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * exp;
}

function bucketLabel(iso: string, bucketSeconds: number, long = false) {
  const d = new Date(iso);
  if (bucketSeconds >= 86400) return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  const time = d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return long || bucketSeconds > 3600 ? `${d.toLocaleDateString(undefined, { month: "short", day: "numeric" })} ${time}` : time;
}

export function TimeChart({ rows, series, format, bucketSeconds, label, height = H }: {
  rows: Row[];
  series: ChartSeries[];
  format: (v: number | null | undefined) => string;
  bucketSeconds: number;
  label: string;
  height?: number;
}) {
  const wrap = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(560);
  const [hover, setHover] = useState<number | null>(null);
  const gid = useId().replace(/:/g, "");
  useLayoutEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setW(Math.max(240, el.clientWidth)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const bars = series.filter((s) => s.type === "bar");
  const lines = series.filter((s) => s.type !== "bar");
  const n = rows.length;
  const innerW = w - PAD.left - PAD.right;
  const innerH = height - PAD.top - PAD.bottom;
  const slot = innerW / Math.max(1, n);
  const peak = Math.max(
    0,
    ...rows.map((r) => bars.reduce((a, s) => a + (r[s.key] ?? 0), 0)),
    ...rows.flatMap((r) => lines.map((s) => r[s.key] ?? 0)),
  );
  const max = niceMax(peak);
  const y = (v: number) => PAD.top + innerH - (v / max) * innerH;
  const cx0 = (i: number) => PAD.left + slot * i + slot / 2;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * max);
  const every = Math.ceil(n / Math.max(2, Math.floor(innerW / 64)));
  const barW = Math.max(2, Math.min(28, slot * 0.62));

  const path = (key: string) => {
    let d = "";
    let pen = false;
    rows.forEach((r, i) => {
      const v = r[key];
      if (v == null) { pen = false; return; }
      d += `${pen ? "L" : "M"}${cx0(i).toFixed(1)},${y(v).toFixed(1)}`;
      pen = true;
    });
    return d;
  };

  const move = (clientX: number) => {
    const box = wrap.current?.getBoundingClientRect();
    if (!box || !n) return;
    const i = Math.floor((clientX - box.left - PAD.left) / slot);
    setHover(i >= 0 && i < n ? i : null);
  };

  const row = hover != null ? rows[hover] : null;
  const tipLeft = hover != null ? cx0(hover) : 0;
  const flip = tipLeft > w * 0.62;

  return (
    <div
      ref={wrap}
      className="relative outline-none select-none"
      tabIndex={0}
      role="img"
      aria-label={label}
      onMouseMove={(e) => move(e.clientX)}
      onMouseLeave={() => setHover(null)}
      onBlur={() => setHover(null)}
      onKeyDown={(e) => {
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        e.preventDefault();
        setHover((h) => Math.min(n - 1, Math.max(0, (h ?? n) + (e.key === "ArrowLeft" ? -1 : 1))));
      }}
    >
      <svg width={w} height={height} className="block" aria-hidden>
        <defs>
          {lines.filter((s) => s.type === "area").map((s) => (
            <linearGradient key={s.key} id={`${gid}-${s.key}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={s.color} stopOpacity={0.28} />
              <stop offset="100%" stopColor={s.color} stopOpacity={0.02} />
            </linearGradient>
          ))}
        </defs>
        {ticks.map((v, i) => (
          <g key={i}>
            <line x1={PAD.left} x2={w - PAD.right} y1={y(v)} y2={y(v)} stroke="var(--line)" strokeDasharray={i === 0 ? undefined : "3 4"} />
            <text x={PAD.left - 8} y={y(v)} dy="0.32em" textAnchor="end" className="fill-faint text-[10.5px] tabular-nums">{i % 2 === 0 ? format(v) : ""}</text>
          </g>
        ))}
        {rows.map((r, i) => (i % every === 0 ? (
          <text key={r.t} x={cx0(i)} y={height - 6} textAnchor="middle" className="fill-faint text-[10.5px]">{bucketLabel(r.t, bucketSeconds)}</text>
        ) : null))}
        {hover != null && <rect x={PAD.left + slot * hover} y={PAD.top} width={slot} height={innerH} fill="var(--subtle)" />}
        {bars.length > 0 && rows.map((r, i) => {
          let base = 0;
          const segs = bars.map((s) => {
            const v = r[s.key] ?? 0;
            const top = base + v;
            const seg = { s, y0: y(base), y1: y(top), v };
            base = top;
            return seg;
          }).filter((g) => g.v > 0);
          return segs.map((g, k) => {
            const last = k === segs.length - 1;
            const h = Math.max(1, g.y0 - g.y1 - (k > 0 ? 2 : 0));
            const r4 = last ? Math.min(3, barW / 2, h) : 0;
            const x = cx0(i) - barW / 2;
            const yTop = g.y1;
            return (
              <path
                key={g.s.key}
                fill={g.s.color}
                opacity={hover == null || hover === i ? 1 : 0.55}
                d={`M${x},${yTop + h} V${yTop + r4} Q${x},${yTop} ${x + r4},${yTop} H${x + barW - r4} Q${x + barW},${yTop} ${x + barW},${yTop + r4} V${yTop + h} Z`}
              />
            );
          });
        })}
        {lines.map((s) => {
          const d = path(s.key);
          if (!d) return null;
          return (
            <g key={s.key}>
              {s.type === "area" && (
                <path d={`${d}L${cx0(n - 1)},${y(0)}L${cx0(0)},${y(0)}Z`.replace(/^M/, "M")} fill={`url(#${gid}-${s.key})`} />
              )}
              <path d={d} fill="none" stroke={s.color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" strokeDasharray={s.dashed ? "5 4" : undefined} />
            </g>
          );
        })}
        {hover != null && (
          <>
            <line x1={cx0(hover)} x2={cx0(hover)} y1={PAD.top} y2={PAD.top + innerH} stroke="var(--line-strong)" />
            {row && lines.map((s) => row[s.key] != null && (
              <circle key={s.key} cx={cx0(hover)} cy={y(row[s.key])} r={4} fill={s.color} stroke="var(--panel)" strokeWidth={2} />
            ))}
          </>
        )}
      </svg>
      {row && (
        <div
          className="pointer-events-none absolute top-1 z-10 min-w-40 rounded-lg border border-line bg-panel px-2.5 py-2 text-xs shadow-[var(--shadow-pop,var(--shadow-card))]"
          style={flip ? { right: w - tipLeft + 10 } : { left: tipLeft + 10 }}
        >
          <div className="mb-1.5 font-medium text-fg">{bucketLabel(row.t, bucketSeconds, true)}</div>
          {[...series].reverse().map((s) => (
            <div key={s.key} className="flex items-center gap-2 py-0.5">
              <span className={cx("h-2.5 w-2.5 shrink-0", s.type === "bar" ? "rounded-[3px]" : "h-[3px] rounded-full")} style={{ background: s.color }} />
              <span className="text-muted">{s.label}</span>
              <span className="ml-auto pl-3 font-medium text-fg tabular-nums">{format(row[s.key])}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/** Legend row: one swatch per series, matching the mark it names (square for bars, line for lines). */
export function ChartLegend({ series }: { series: ChartSeries[] }) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
      {series.map((s) => (
        <span key={s.key} className="inline-flex items-center gap-1.5">
          {s.type === "bar" ? (
            <span className="h-2.5 w-2.5 rounded-[3px]" style={{ background: s.color }} />
          ) : (
            <svg width="16" height="6" aria-hidden><line x1="1" x2="15" y1="3" y2="3" stroke={s.color} strokeWidth="2" strokeLinecap="round" strokeDasharray={s.dashed ? "4 3" : undefined} /></svg>
          )}
          {s.label}
        </span>
      ))}
    </div>
  );
}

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
