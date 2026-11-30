/**
 * Popover on Base UI.
 *
 * Adapted from coss ui's `popover` (MIT, https://coss.com/ui/docs/components/popover), restyled
 * with this app's tokens. Base UI handles focus, dismissal and positioning.
 */
import { Popover as PopoverPrimitive } from "@base-ui/react/popover";
import type React from "react";
import { cx } from "../ui";

export const Popover = PopoverPrimitive.Root;
export const PopoverTrigger = PopoverPrimitive.Trigger;
export const PopoverClose = PopoverPrimitive.Close;

export function PopoverPopup({ children, className, side = "bottom", align = "end", sideOffset = 6, ...props }: PopoverPrimitive.Popup.Props & {
  side?: PopoverPrimitive.Positioner.Props["side"];
  align?: PopoverPrimitive.Positioner.Props["align"];
  sideOffset?: PopoverPrimitive.Positioner.Props["sideOffset"];
}): React.ReactElement {
  return (
    <PopoverPrimitive.Portal>
      <PopoverPrimitive.Positioner side={side} align={align} sideOffset={sideOffset} className="z-50">
        <PopoverPrimitive.Popup
          className={cx(
            "origin-(--transform-origin) rounded-xl border border-line bg-panel text-fg shadow-lg outline-none",
            "transition-[scale,opacity] duration-150 data-starting-style:scale-98 data-starting-style:opacity-0 data-ending-style:scale-98 data-ending-style:opacity-0 motion-reduce:transition-none",
            className,
          )}
          {...props}
        >
          {children}
        </PopoverPrimitive.Popup>
      </PopoverPrimitive.Positioner>
    </PopoverPrimitive.Portal>
  );
}
