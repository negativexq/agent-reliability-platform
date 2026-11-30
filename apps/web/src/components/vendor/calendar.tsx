/**
 * Calendar on DayPicker.
 *
 * Adapted from coss ui's `calendar` (MIT, https://coss.com/ui/docs/components/calendar),
 * restyled with this app's tokens and Phosphor icons. Range selection rounds the ends and
 * tints the days between.
 */
import { DayPicker } from "@daypicker/react";
import { CaretLeftIcon, CaretRightIcon } from "@phosphor-icons/react";
import type * as React from "react";
import { cx } from "../ui";

const navButton =
  "relative flex size-(--cell-size) items-center justify-center rounded-lg text-muted hover:bg-subtle hover:text-fg disabled:pointer-events-none disabled:opacity-40";

export function Calendar({ className, classNames, showOutsideDays = true, ...props }: React.ComponentProps<typeof DayPicker>): React.ReactElement {
  return (
    <DayPicker
      showOutsideDays={showOutsideDays}
      data-slot="calendar"
      className={cx("w-fit [--cell-size:--spacing(8.5)]", className)}
      classNames={{
        months: "relative flex flex-col gap-4 sm:flex-row",
        month: "w-full",
        month_caption: "relative z-[2] mx-(--cell-size) mb-1 flex h-(--cell-size) items-center justify-center px-1",
        caption_label: "text-[13px] font-medium",
        nav: "absolute top-0 z-[1] flex w-full justify-between",
        button_previous: navButton,
        button_next: navButton,
        weekday: "size-(--cell-size) p-0 text-[11px] font-medium text-faint",
        day: "size-(--cell-size) py-px text-[13px]",
        day_button: cx(
          "relative flex size-(--cell-size) items-center justify-center rounded-lg text-fg outline-none tabular-nums",
          "not-in-data-selected:hover:bg-subtle focus-visible:z-[1] focus-visible:ring-2 focus-visible:ring-info/50",
          "in-data-selected:bg-brand in-data-selected:text-brand-fg",
          "in-[.range-middle]:rounded-none in-[.range-middle]:in-data-selected:bg-brand-soft in-[.range-middle]:in-data-selected:text-fg",
          "in-[.range-start:not(.range-end)]:rounded-e-none in-[.range-end:not(.range-start)]:rounded-s-none",
          "in-data-disabled:pointer-events-none in-data-disabled:text-faint in-data-disabled:line-through in-data-outside:text-faint",
        ),
        range_start: "range-start",
        range_middle: "range-middle",
        range_end: "range-end",
        today: "*:after:pointer-events-none *:after:absolute *:after:bottom-1 *:after:start-1/2 *:after:size-[3px] *:after:-translate-x-1/2 *:after:rounded-full *:after:bg-info",
        outside: "text-faint",
        hidden: "invisible",
        ...classNames,
      }}
      components={{
        Chevron: ({ orientation, className: c }) =>
          orientation === "left" ? <CaretLeftIcon size={15} className={c} aria-hidden /> : <CaretRightIcon size={15} className={c} aria-hidden />,
      }}
      {...props}
    />
  );
}
