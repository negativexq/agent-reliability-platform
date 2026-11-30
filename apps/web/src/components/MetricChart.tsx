import type React from "react";
import { useEffect, useId, useRef, useState } from "react";
import { Area, Bar, CartesianGrid, ComposedChart, Line, ReferenceArea, useActiveTooltipLabel, XAxis, YAxis } from "recharts";
import { LOCALE } from "../lib/format";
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

export function MetricChart({ rows, config, series, format, bucketSeconds, label, syncId, onZoom, onPick, height = 190 }: {
  rows: Row[];
  config: ChartConfig;
  series: MetricSeries[];
  format: (v: number | null | undefined) => string;
  bucketSeconds: number;
  label: string;
  syncId?: string;
  onZoom?: (start: string, end: string) => void;
  onPick?: (start: string, end: string, key?: string) => void;
  height?: number;
}) {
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
      className={onPick ? "cursor-pointer select-none" : onZoom ? "cursor-crosshair select-none" : undefined}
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
          <XAxis dataKey="t" tickLine={false} axisLine={false} tickMargin={6} minTickGap={28} tickFormatter={(t) => bucketLabel(t, bucketSeconds)} />
          <YAxis tickLine={false} axisLine={false} width={46} tickCount={4} tickFormatter={(v) => format(v)} allowDecimals={false} />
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
    </div>
  );
}
