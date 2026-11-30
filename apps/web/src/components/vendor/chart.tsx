/**
 * Chart container, tooltip and legend for Recharts.
 *
 * Adapted from shadcn/ui's `chart` component (MIT, https://ui.shadcn.com/docs/components/chart),
 * restyled with this app's tokens and extended with a per-series value formatter and line
 * indicators, so a tooltip prints "1.2s" or "$0.04" rather than a raw number.
 */
import * as React from "react";
import * as RechartsPrimitive from "recharts";
import { cx } from "../ui";
import { LOCALE } from "../../lib/format";

export type ChartConfig = Record<
  string,
  {
    label: React.ReactNode;
    /** any CSS color, normally a theme variable; exposed to marks as var(--color-<key>) */
    color: string;
    /** how this series' values print in the tooltip */
    format?: (v: number | null | undefined) => string;
    /** the swatch drawn for it in tooltips and legends */
    indicator?: "dot" | "line" | "dashed";
  }
>;

const ChartContext = React.createContext<{ config: ChartConfig } | null>(null);

function useChart() {
  const ctx = React.useContext(ChartContext);
  if (!ctx) throw new Error("useChart must be used within a <ChartContainer />");
  return ctx;
}

export function ChartContainer({ id, className, children, config, style, ...props }: React.ComponentProps<"div"> & {
  config: ChartConfig;
  children: React.ComponentProps<typeof RechartsPrimitive.ResponsiveContainer>["children"];
}) {
  const uid = React.useId();
  const chartId = `chart-${id ?? uid.replace(/:/g, "")}`;
  return (
    <ChartContext.Provider value={{ config }}>
      <div
        data-slot="chart"
        data-chart={chartId}
        className={cx(
          "flex justify-center text-[11px]",
          "[&_.recharts-cartesian-axis-tick_text]:fill-faint [&_.recharts-cartesian-grid_line]:stroke-line",
          "[&_.recharts-curve.recharts-tooltip-cursor]:stroke-line-strong [&_.recharts-rectangle.recharts-tooltip-cursor]:fill-subtle",
          "[&_.recharts-reference-area-rect]:fill-info/10 [&_.recharts-layer]:outline-hidden [&_.recharts-surface]:rounded-md [&_.recharts-surface]:outline-hidden",
          // keyboard focus on an interactive chart is visible
          "[&_.recharts-surface:focus-visible]:outline-solid [&_.recharts-surface:focus-visible]:outline-2 [&_.recharts-surface:focus-visible]:outline-offset-2 [&_.recharts-surface:focus-visible]:outline-info",
          className,
        )}
        style={{ ...Object.fromEntries(Object.entries(config).map(([k, c]) => [`--color-${k}`, c.color])), ...style } as React.CSSProperties}
        {...props}
      >
        <RechartsPrimitive.ResponsiveContainer initialDimension={{ width: 520, height: 190 }}>{children}</RechartsPrimitive.ResponsiveContainer>
      </div>
    </ChartContext.Provider>
  );
}

export const ChartTooltip = RechartsPrimitive.Tooltip;

function Swatch({ kind = "dot", color }: { kind?: "dot" | "line" | "dashed"; color: string }) {
  if (kind === "dot") return <span className="h-2.5 w-2.5 shrink-0 rounded-[3px]" style={{ background: color }} />;
  return (
    <svg width="14" height="6" className="shrink-0" aria-hidden>
      <line x1="1" x2="13" y1="3" y2="3" stroke={color} strokeWidth="2" strokeLinecap="round" strokeDasharray={kind === "dashed" ? "3 3" : undefined} />
    </svg>
  );
}

type TooltipItem = { dataKey?: unknown; name?: unknown; value?: unknown; color?: string; type?: string };

export function ChartTooltipContent({ active, payload, label, labelFormatter, reverse }: {
  active?: boolean;
  payload?: TooltipItem[];
  label?: unknown;
  labelFormatter?: (label: unknown) => React.ReactNode;
  /** list series top-down in stack order (the last stacked series is drawn on top) */
  reverse?: boolean;
}) {
  const { config } = useChart();
  if (!active || !payload?.length) return null;
  const items = payload.filter((p) => p.type !== "none");
  return (
    <div className="grid min-w-40 gap-1.5 rounded-lg border border-line bg-panel px-2.5 py-2 text-xs shadow-lg">
      <div className="font-medium text-fg">{labelFormatter ? labelFormatter(label) : String(label ?? "")}</div>
      <div className="grid gap-1">
        {(reverse ? [...items].reverse() : items).map((item) => {
          const key = String(item.dataKey ?? item.name ?? "value");
          const c = config[key];
          const v = typeof item.value === "number" ? item.value : item.value == null ? null : Number(item.value);
          return (
            <div key={key} className="flex items-center gap-2">
              <Swatch kind={c?.indicator} color={c?.color ?? item.color ?? "currentColor"} />
              <span className="text-muted">{c?.label ?? key}</span>
              <span className="ml-auto pl-3 font-medium text-fg tabular-nums">{c?.format ? c.format(v) : v?.toLocaleString(LOCALE) ?? "—"}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** Legend row, from the config (not Recharts' payload), so it can sit in a panel header. */
export function ChartLegendRow({ config, className }: { config: ChartConfig; className?: string }) {
  return (
    <div className={cx("flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted", className)}>
      {Object.entries(config).map(([k, c]) => (
        <span key={k} className="inline-flex items-center gap-1.5">
          <Swatch kind={c.indicator} color={c.color} />
          {c.label}
        </span>
      ))}
    </div>
  );
}
