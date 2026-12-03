import type React from "react";
import { useEffect, useId, useRef, useState } from "react";
import { Area, Bar, CartesianGrid, ComposedChart, Line, ReferenceArea, useActiveTooltipLabel, XAxis, YAxis } from "recharts";
import { LOCALE } from "../lib/format";
import { cx } from "./ui";
import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "./vendor/chart";

/**
 * One time-bucketed metric chart on Recharts: stacked bars, lines or a gradient area on a
 * single y-axis. Charts that share a `syncId` move their crosshair together, and dragging
 * across any of them selects a time range to zoom into (`onZoom` gets its ISO start and end).
 * A click without a drag picks one bucket (`onPick` gets its start, end and, on a bar, the
 * series clicked), so a page can open the records behind it.
 */
export type MetricSeries = { key: string; type: "bar" | "line" | "area"; stack?: string };

type Row = Record<string, any> & { t: string };

export function bucketLabel(iso: string, bucketSeconds: number, long = false) {
  const d = new Date(iso);
  const day = d.toLocaleDateString(LOCALE, { month: "short", day: "numeric" });
  if (bucketSeconds >= 86400) return day;
  const time = d.toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  return long || bucketSeconds >= 6 * 3600 ? `${day} ${time}` : time;
}

/** Reports the bucket the tooltip is on, whether the pointer or the arrow keys put it there. */
function ActiveBucket({ onChange }: { onChange: (label: string | undefined) => void }) {
  const label = useActiveTooltipLabel();
  useEffect(() => onChange(label == null ? undefined : String(label)), [label, onChange]);
  return null;
}

/**
 * Where to put x-axis ticks, from the rows alone so charts over the same rows line up. Hourly
 * buckets over several days tick once a day, labelled with the date (`days`).
 */
function axisTicks(rows: Row[], bucketSeconds: number, most = 5) {
  const spanDays = rows.length * bucketSeconds / 86400;
  const days = bucketSeconds < 86400 && spanDays > 1.5;
  const day = (t: string) => new Date(t).toDateString();
  // the first bucket of each local day, whatever hour the buckets start at
  const at = days ? rows.filter((r, i) => i > 0 && day(r.t) !== day(rows[i - 1]!.t)) : rows;
  const step = Math.max(1, Math.ceil(at.length / most));
  return { ticks: at.filter((_, i) => i % step === 0).map((r) => r.t), days };
}

/**
 * A y-axis top that keeps the typical values readable when one bucket towers over the rest:
 * when the highest value is over 4× the 90th percentile, the axis stops at 1.5× that
 * percentile. Returns undefined when the values are not that lopsided.
 */
function outlierCap(rows: Row[], keys: string[]) {
  const vals = rows.flatMap((r) => keys.map((k) => r[k])).filter((v): v is number => typeof v === "number").sort((a, b) => a - b);
  if (vals.length < 8) return undefined;
  const p90 = vals[Math.floor(0.9 * (vals.length - 1))]!;
  const max = vals.at(-1)!;
  return p90 > 0 && max > 4 * p90 ? p90 * 1.5 : undefined;
}

export function MetricChart({ rows, config, series, format, bucketSeconds, label, syncId, onZoom, onPick, capOutliers, yTop, height = 190 }: {
  rows: Row[];
  config: ChartConfig;
  series: MetricSeries[];
  format: (v: number | null | undefined) => string;
  bucketSeconds: number;
  label: string;
  syncId?: string;
  onZoom?: (start: string, end: string) => void;
  onPick?: (start: string, end: string, key?: string) => void;
  /** Lines only: cut the y-axis above rare spikes, naming the peak under the chart. */
  capOutliers?: boolean;
  /** A fixed top for the y-axis (from 0), ticked in quarters: for bounded values such as a rate. */
  yTop?: number;
  height?: number;
}) {
  const [fullScale, setFullScale] = useState(false);
  const axis = axisTicks(rows, bucketSeconds);
  const cap = capOutliers ? outlierCap(rows, series.map((s) => s.key)) : undefined;
  const capped = cap != null && !fullScale;
  const peak = cap == null ? undefined : rows.reduce<{ t: string; v: number; key: string } | undefined>((best, r) => {
    for (const s of series) if (typeof r[s.key] === "number" && (!best || r[s.key] > best.v)) best = { t: r.t, v: r[s.key], key: s.key };
    return best;
  }, undefined);
  const [drag, setDrag] = useState<{ a: string; b: string } | null>(null);
  const end = (t: string) => new Date(new Date(t).getTime() + bucketSeconds * 1000).toISOString();

  // the bar under the pointer on a plain click; its click event lands after the chart's mouseup
  const barKey = useRef<string | undefined>(undefined);
  // where the button went down: a pick needs the pointer to stay put, so a drag that never
  // crossed a bucket does nothing rather than open the bucket it started in
  const downAt = useRef<{ x: number; y: number } | null>(null);

  // keyboard: the chart's arrow keys move the active bucket, Enter or Space opens it
  const [active, setActive] = useState<string | undefined>();
  // charts share a crosshair, so only the focused one reads its bucket out
  const [focused, setFocused] = useState(false);
  const hintId = useId();
  const activeRow = active ? rows.find((r) => r.t === active) : undefined;
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (!onPick || !active || (e.key !== "Enter" && e.key !== " ")) return;
    e.preventDefault();
    onPick(active, end(active));
  };

  const finish = (e?: React.MouseEvent) => {
    const moved = !!(e && downAt.current && Math.hypot(e.clientX - downAt.current.x, e.clientY - downAt.current.y) > 5);
    downAt.current = null;
    if (drag && onZoom && drag.a !== drag.b) {
      const [lo, hi] = [drag.a, drag.b].sort();
      onZoom(lo!, end(hi!));
      barKey.current = undefined;
    } else if (drag && onPick && !moved) {
      const at = drag.a;
      setTimeout(() => {
        onPick(at, end(at), barKey.current);
        barKey.current = undefined;
      });
    } else barKey.current = undefined;
    setDrag(null);
  };

  return (
    <div
      role="group"
      aria-label={label}
      aria-describedby={onPick ? hintId : undefined}
      onKeyDown={onKeyDown}
      onFocus={() => setFocused(true)}
      onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && setFocused(false)}
      className={cx("relative", onPick ? "cursor-pointer select-none" : onZoom && "cursor-crosshair select-none")}
    >
      {onPick && <span id={hintId} className="sr-only">Arrow keys move between time buckets; Enter opens the traces of the bucket.</span>}
      {/* what the tooltip shows, read out as the active bucket changes */}
      <span className="sr-only" aria-live="polite">
        {focused && activeRow && `${bucketLabel(activeRow.t, bucketSeconds, true)}: ${series.map((x) => `${config[x.key]?.label ?? x.key} ${(config[x.key]?.format ?? format)(activeRow[x.key])}`).join(", ")}`}
      </span>
      <ChartContainer config={config} style={{ height }}>
        <ComposedChart
          accessibilityLayer={!!onPick}
          data={rows}
          syncId={syncId}
          margin={{ top: 8, right: 8, bottom: 0, left: 0 }}
          barCategoryGap="22%"
          onMouseDown={(s, e) => {
            if (s?.activeLabel == null || !(onZoom || onPick)) return;
            downAt.current = { x: e.clientX, y: e.clientY };
            setDrag({ a: String(s.activeLabel), b: String(s.activeLabel) });
          }}
          onMouseMove={(s) => drag && s?.activeLabel != null && setDrag({ ...drag, b: String(s.activeLabel) })}
          onMouseUp={(_, e) => finish(e)}
          onMouseLeave={() => setDrag(null)}
        >
          <defs>
            {series.filter((s) => s.type === "area").map((s) => (
              <linearGradient key={s.key} id={`fill-${s.key}`} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={`var(--color-${s.key})`} stopOpacity={0.3} />
                <stop offset="100%" stopColor={`var(--color-${s.key})`} stopOpacity={0.02} />
              </linearGradient>
            ))}
          </defs>
          <CartesianGrid vertical={false} strokeDasharray="3 4" />
          <XAxis dataKey="t" tickLine={false} axisLine={false} tickMargin={6} ticks={axis.ticks} interval={0} tickFormatter={(t) => bucketLabel(t, axis.days ? 86400 : bucketSeconds)} />
          <YAxis tickLine={false} axisLine={false} width={46} tickCount={4} tickFormatter={(v) => format(v)} allowDecimals={false} domain={yTop != null ? [0, yTop] : capped ? [0, cap] : undefined} ticks={yTop != null ? [0, yTop / 4, yTop / 2, (3 * yTop) / 4, yTop] : undefined} allowDataOverflow={capped} />
          <ChartTooltip
            cursor={series.some((s) => s.type === "bar") ? true : { strokeWidth: 1 }}
            isAnimationActive={false}
            content={(p: any) => <ChartTooltipContent active={p.active} payload={p.payload} label={p.label} labelFormatter={(l) => bucketLabel(String(l), bucketSeconds, true)} reverse />}
          />
          {series.map((s) => {
            const color = `var(--color-${s.key})`;
            const c = config[s.key];
            // empty buckets break the line (no traces is not 0ms), so a value with empty
            // buckets on both sides has nothing to join: draw it as a dot or it vanishes
            const lone = (i: number) => rows[i]?.[s.key] != null && rows[i - 1]?.[s.key] == null && rows[i + 1]?.[s.key] == null;
            const dot = (p: any) => lone(p.index) ? <circle key={p.index} cx={p.cx} cy={p.cy} r={2.5} fill={color} stroke="none" /> : <g key={p.index} />;
            if (s.type === "bar") {
              const last = series.filter((x) => x.type === "bar" && x.stack === s.stack).at(-1)?.key === s.key;
              return <Bar key={s.key} dataKey={s.key} stackId={s.stack} fill={color} radius={last ? [3, 3, 0, 0] : 0} maxBarSize={28} isAnimationActive={false} onMouseDown={() => (barKey.current = s.key)} />;
            }
            if (s.type === "area") {
              return <Area key={s.key} dataKey={s.key} type="monotone" stroke={color} strokeWidth={2} fill={`url(#fill-${s.key})`} connectNulls={false} dot={dot} activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--panel)" }} isAnimationActive={false} />;
            }
            return <Line key={s.key} dataKey={s.key} type="monotone" stroke={color} strokeWidth={2} strokeDasharray={c?.indicator === "dashed" ? "5 4" : undefined} connectNulls={false} dot={dot} activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--panel)" }} isAnimationActive={false} />;
          })}
          <ActiveBucket onChange={setActive} />
          {drag && drag.a !== drag.b && <ReferenceArea x1={drag.a} x2={drag.b} strokeOpacity={0} fillOpacity={1} />}
        </ComposedChart>
      </ChartContainer>
      {cap != null && peak && (
        // over the chart's top edge, so a cut scale never changes the panel's height
        <p className="absolute top-0 right-2 flex items-baseline gap-2 rounded bg-panel/90 px-1 text-[11px] whitespace-nowrap text-muted">
          <span title={`${config[peak.key]?.label ?? peak.key} peaked at ${(config[peak.key]?.format ?? format)(peak.v)} (${bucketLabel(peak.t, bucketSeconds, true)}); the scale stops at ${format(cap)} so typical values stay readable.`}>
            {capped && `Peak ${(config[peak.key]?.format ?? format)(peak.v)} off scale`}
          </span>
          <button type="button" className="text-info hover:underline" onClick={() => setFullScale(!fullScale)}>
            {capped ? "Show all" : "Fit typical"}
          </button>
        </p>
      )}
    </div>
  );
}
