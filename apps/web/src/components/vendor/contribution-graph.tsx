/**
 * Activity calendar: one square per day, weeks as columns, shaded by level.
 *
 * Adapted from Kibo UI's `contribution-graph` (MIT, https://www.kibo-ui.com/components/contribution-graph),
 * restyled with this app's tokens (one hue, light to dark) and with focusable, clickable days.
 */
import type { Day as WeekDay } from "date-fns";
import { differenceInCalendarDays, eachDayOfInterval, formatISO, getDay, getMonth, nextDay, parseISO, subWeeks } from "date-fns";
import type React from "react";
import { createContext, Fragment, type HTMLAttributes, type ReactNode, useContext, useLayoutEffect, useMemo, useRef } from "react";
import { cx } from "../ui";

export type Activity = { date: string; count: number; level: number };
type Week = Array<Activity | undefined>;

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

type Ctx = { weeks: Week[]; blockMargin: number; blockRadius: number; blockSize: number; labelHeight: number; maxLevel: number; width: number; height: number };
const GraphContext = createContext<Ctx | null>(null);
const useGraph = () => {
  const c = useContext(GraphContext);
  if (!c) throw new Error("ContributionGraph components must be used within a ContributionGraph");
  return c;
};

const fillHoles = (activities: Activity[]): Activity[] => {
  if (!activities.length) return [];
  const sorted = [...activities].sort((a, b) => a.date.localeCompare(b.date));
  const byDate = new Map(activities.map((a) => [a.date, a]));
  return eachDayOfInterval({ start: parseISO(sorted[0]!.date), end: parseISO(sorted.at(-1)!.date) }).map((day) => {
    const date = formatISO(day, { representation: "date" });
    return byDate.get(date) ?? { date, count: 0, level: 0 };
  });
};

const groupByWeeks = (activities: Activity[], weekStart: WeekDay): Week[] => {
  const days = fillHoles(activities);
  if (!days.length) return [];
  const first = parseISO(days[0]!.date);
  const firstCalendarDate = getDay(first) === weekStart ? first : subWeeks(nextDay(first, weekStart), 1);
  const padded: Week = [...new Array(differenceInCalendarDays(first, firstCalendarDate)).fill(undefined), ...days];
  return Array.from({ length: Math.ceil(padded.length / 7) }, (_, i) => padded.slice(i * 7, i * 7 + 7));
};

const monthLabels = (weeks: Week[]) =>
  weeks
    .reduce<{ weekIndex: number; label: string }[]>((labels, week, weekIndex) => {
      const firstDay = week.find(Boolean);
      if (!firstDay) return labels;
      const label = MONTHS[getMonth(parseISO(firstDay.date))]!;
      return labels.at(-1)?.label === label ? labels : labels.concat({ weekIndex, label });
    }, [])
    // drop a month label that would collide with its neighbour at either end
    .filter(({ weekIndex }, i, all) => (i === 0 ? (all[1]?.weekIndex ?? Infinity) - weekIndex >= 3 : i === all.length - 1 ? weeks.length - weekIndex >= 3 : true));

export function ContributionGraph({ data, blockMargin = 3, blockRadius = 2, blockSize = 11, fontSize = 11, maxLevel = 4, weekStart = 1, className, children, ...props }: HTMLAttributes<HTMLDivElement> & {
  data: Activity[];
  blockMargin?: number;
  blockRadius?: number;
  blockSize?: number;
  fontSize?: number;
  maxLevel?: number;
  weekStart?: WeekDay;
  children: ReactNode;
}) {
  const weeks = useMemo(() => groupByWeeks(data, weekStart), [data, weekStart]);
  const labelHeight = fontSize + 8;
  const width = weeks.length * (blockSize + blockMargin) - blockMargin;
  const height = labelHeight + (blockSize + blockMargin) * 7 - blockMargin;
  if (!data.length) return null;
  return (
    <GraphContext.Provider value={{ weeks, blockMargin, blockRadius, blockSize, labelHeight, maxLevel, width, height }}>
      <div className={cx("flex w-max max-w-full flex-col gap-2", className)} style={{ fontSize }} {...props}>
        {children}
      </div>
    </GraphContext.Provider>
  );
}

const LEVEL_FILL = [
  "fill-subtle",
  "fill-[color-mix(in_oklab,var(--info)_28%,var(--panel))]",
  "fill-[color-mix(in_oklab,var(--info)_50%,var(--panel))]",
  "fill-[color-mix(in_oklab,var(--info)_75%,var(--panel))]",
  "fill-info",
];

export function ContributionGraphBlock({ activity, dayIndex, weekIndex, className, ...props }: React.SVGProps<SVGRectElement> & { activity: Activity; dayIndex: number; weekIndex: number }) {
  const { blockSize, blockMargin, blockRadius, labelHeight, maxLevel } = useGraph();
  const level = Math.max(0, Math.min(maxLevel, activity.level));
  return (
    <rect
      className={cx(LEVEL_FILL[level], className)}
      data-count={activity.count}
      data-date={activity.date}
      data-level={level}
      height={blockSize}
      width={blockSize}
      rx={blockRadius}
      x={(blockSize + blockMargin) * weekIndex}
      y={labelHeight + (blockSize + blockMargin) * dayIndex}
      {...props}
    />
  );
}

export function ContributionGraphCalendar({ className, children, title, ...props }: Omit<HTMLAttributes<HTMLDivElement>, "children"> & {
  title: string;
  children: (p: { activity: Activity; dayIndex: number; weekIndex: number }) => ReactNode;
}) {
  const { weeks, width, height, blockSize, blockMargin } = useGraph();
  const labels = useMemo(() => monthLabels(weeks), [weeks]);
  // when the year does not fit (phones), open at the recent weeks, where the data is
  const scroller = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = scroller.current;
    if (el) el.scrollLeft = el.scrollWidth;
  }, [weeks.length]);
  return (
    <div ref={scroller} className={cx("max-w-full overflow-x-auto overflow-y-hidden", className)} {...props}>
      <svg className="block overflow-visible" height={height} width={width} viewBox={`0 0 ${width} ${height}`} role="group" aria-label={title}>
        <g className="fill-faint">
          {labels.map(({ label, weekIndex }) => (
            <text key={weekIndex} dominantBaseline="hanging" x={(blockSize + blockMargin) * weekIndex}>{label}</text>
          ))}
        </g>
        {weeks.map((week, weekIndex) => week.map((activity, dayIndex) => (activity ? <Fragment key={`${weekIndex}-${dayIndex}`}>{children({ activity, dayIndex, weekIndex })}</Fragment> : null)))}
      </svg>
    </div>
  );
}

export function ContributionGraphLegend({ className, less = "Less", more = "More" }: { className?: string; less?: string; more?: string }) {
  const { maxLevel, blockSize, blockRadius } = useGraph();
  return (
    <div className={cx("flex items-center gap-[3px] text-faint", className)} aria-hidden>
      <span className="mr-1">{less}</span>
      {Array.from({ length: maxLevel + 1 }, (_, level) => (
        <svg key={level} height={blockSize} width={blockSize}>
          <rect className={LEVEL_FILL[level]} height={blockSize} width={blockSize} rx={blockRadius} />
        </svg>
      ))}
      <span className="ml-1">{more}</span>
    </div>
  );
}
