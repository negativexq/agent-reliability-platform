import {
  type ColumnDef,
  flexRender,
  getCoreRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  type SortingState,
  useReactTable,
} from "@tanstack/react-table";
import clsx from "clsx";
import { CheckIcon as Check, CheckCircleIcon as CheckCircle, WarningCircleIcon as WarningCircle, InfoIcon as InfoI, WarningIcon as AlertTriangle, CaretDownIcon as ChevronDown, CaretLeftIcon as ChevronLeft, CaretRightIcon as ChevronRight, CaretUpIcon as ChevronUp, CaretUpDownIcon as ChevronUpDown, CopyIcon as Copy, TrayIcon as Inbox, CircleNotchIcon as Loader2, XIcon as X } from "@phosphor-icons/react";
import { Children, Fragment, isValidElement, type ReactNode, type RefObject, useEffect, useId, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import { ApiError } from "../lib/api";

export const cx = clsx;

// ------------------------------------------------------------------ primitives

export function Button({
  variant = "default",
  size = "md",
  className,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "default" | "primary" | "danger" | "ghost"; size?: "sm" | "md" }) {
  return (
    <button
      className={cx(
        "inline-flex items-center justify-center gap-1.5 rounded-lg border font-medium whitespace-nowrap transition-[background-color,border-color,opacity,transform] duration-150 active:scale-[0.98] disabled:pointer-events-none disabled:opacity-50",
        size === "sm" ? "h-7 px-2.5 text-xs" : "h-8 px-3 text-[13px]",
        variant === "primary" && "border-brand bg-brand text-brand-fg shadow-[var(--shadow-card)] hover:opacity-90",
        variant === "default" && "border-line bg-panel shadow-[var(--shadow-card)] hover:border-line-strong hover:bg-subtle",
        variant === "danger" && "border-fail/30 bg-panel text-fail hover:bg-fail/10",
        variant === "ghost" && "border-transparent text-muted hover:bg-subtle hover:text-fg",
        className,
      )}
      {...props}
    />
  );
}

// An explicit width in className (w-28, w-44 ...) replaces the default full width.
const fieldCls = (extra?: string): string => cx(field, !/(^|\s)w-/.test(extra ?? "") && "w-full", extra);
const field = "rounded-lg border border-line bg-panel px-2.5 py-1.5 text-[13px] shadow-[var(--shadow-card)] transition-colors placeholder:text-faint hover:border-line-strong focus:border-info focus:ring-3 focus:ring-info/15 focus:outline-none";

/**
 * Forms here are written as <div><Label/><Input/></div>. Link that sibling <label> to the
 * control (htmlFor) so clicking the label focuses it and screen readers announce its name.
 */
function useSiblingLabel(ref: RefObject<HTMLElement | null>, id: string, explicit?: string) {
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || explicit || el.getAttribute("aria-label")) return;
    const label = el.parentElement?.querySelector(":scope > label");
    if (label instanceof HTMLLabelElement && !label.htmlFor) label.htmlFor = id;
  }, [ref, id, explicit]);
}

/** Calls every ref with the node: the component's own and one passed in (React 19 `ref` prop,
 * e.g. react-hook-form's register()), so neither silently replaces the other. */
function useMergedRef<T>(own: RefObject<T | null>, outer?: React.Ref<T>) {
  return (node: T | null) => {
    own.current = node;
    if (typeof outer === "function") outer(node);
    else if (outer) (outer as React.RefObject<T | null>).current = node;
  };
}

export function Input({ ref: outer, ...props }: React.InputHTMLAttributes<HTMLInputElement> & { ref?: React.Ref<HTMLInputElement> }) {
  const ref = useRef<HTMLInputElement>(null);
  const auto = useId();
  useSiblingLabel(ref, props.id ?? auto, props.id);
  return <input id={auto} {...props} ref={useMergedRef(ref, outer)} className={fieldCls(cx("h-8", props.className))} />;
}

type SelectOption = { value: string; label: ReactNode; text: string; disabled: boolean };

function nodeText(n: ReactNode): string {
  if (n == null || typeof n === "boolean") return "";
  if (typeof n === "string" || typeof n === "number") return String(n);
  if (Array.isArray(n)) return n.map(nodeText).join("");
  if (isValidElement(n)) return nodeText((n.props as { children?: ReactNode }).children);
  return "";
}

/** Reads <option> children (through arrays and fragments) the way a native <select> would. */
function readOptions(children: ReactNode): SelectOption[] {
  const out: SelectOption[] = [];
  Children.forEach(children, (c) => {
    if (!isValidElement(c)) return;
    const props = c.props as { value?: unknown; children?: ReactNode; disabled?: boolean };
    if (c.type === Fragment) { out.push(...readOptions(props.children)); return; }
    if (c.type !== "option") return;
    const text = nodeText(props.children);
    out.push({ value: props.value == null ? text : String(props.value), label: props.children, text, disabled: !!props.disabled });
  });
  return out;
}

type SelectProps = {
  value?: string | number | null;
  onChange?: (e: { target: { value: string } }) => void;
  children?: ReactNode;
  className?: string;
  disabled?: boolean;
  id?: string;
  "aria-label"?: string;
};

/**
 * Select with a custom listbox menu (same API as a native select: <option> children,
 * onChange(e) with e.target.value). Keyboard: arrows / Home / End / type-ahead, Enter or
 * Space to pick, Escape or Tab to close. Focus stays on the button (aria-activedescendant).
 */
export function Select({ value, onChange, children, className, disabled, id, "aria-label": ariaLabel }: SelectProps) {
  const ref = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const auto = useId();
  const btnId = id ?? auto;
  useSiblingLabel(ref, btnId, id);
  const options = readOptions(children);
  const current = String(value ?? "");
  const selIndex = options.findIndex((o) => o.value === current);
  const selected = options[selIndex] ?? options[0];
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [pos, setPos] = useState<{ left: number; top?: number; bottom?: number; width: number; maxHeight: number } | null>(null);
  const typed = useRef({ text: "", at: 0 });
  const anchor = useRef({ left: 0, top: 0 });

  const place = () => {
    const r = ref.current?.getBoundingClientRect();
    if (!r) return;
    anchor.current = { left: r.left, top: r.top };
    const below = window.innerHeight - r.bottom - 8;
    const above = r.top - 8;
    const up = below < 220 && above > below;
    setPos({ left: r.left, width: r.width, maxHeight: Math.min(320, (up ? above : below) - 4), ...(up ? { bottom: window.innerHeight - r.top + 4 } : { top: r.bottom + 4 }) });
  };
  const show = () => {
    if (disabled || !options.length) return;
    place();
    setActive(Math.max(0, selIndex));
    setOpen(true);
  };
  const pick = (i: number) => {
    const o = options[i];
    if (!o || o.disabled) return;
    setOpen(false);
    if (o.value !== current) onChange?.({ target: { value: o.value } });
  };
  const step = (from: number, dir: 1 | -1) => {
    for (let i = from + dir; i >= 0 && i < options.length; i += dir) if (!options[i]!.disabled) return i;
    return from;
  };

  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => {
      const t = e.target as Node;
      if (!menu.current?.contains(t) && !ref.current?.contains(t)) setOpen(false);
    };
    const moved = () => {
      const r = ref.current?.getBoundingClientRect();
      return !r || Math.abs(r.top - anchor.current.top) > 1 || Math.abs(r.left - anchor.current.left) > 1;
    };
    // Close when the person scrolls the button away. What moves by itself (a scroll from before the menu
    // opened that reports late, an editor above that finishes loading) must not close it: the menu follows.
    let byHand = false;
    const hand = (e: Event) => {
      if (e instanceof KeyboardEvent && !["PageUp", "PageDown"].includes(e.key)) return;
      if (!menu.current?.contains(e.target as Node)) byHand = true;
    };
    const scroll = (e: Event) => {
      if (byHand && !menu.current?.contains(e.target as Node) && moved()) setOpen(false);
    };
    let frame = requestAnimationFrame(function follow() {
      if (moved()) {
        ref.current?.scrollIntoView({ block: "nearest" }); // it may have been pushed out of sight
        place();
      }
      frame = requestAnimationFrame(follow);
    });
    const hands = ["wheel", "touchmove", "keydown"] as const;
    hands.forEach((h) => window.addEventListener(h, hand, { capture: true, passive: true }));
    const resize = () => setOpen(false);
    // Capture phase on window: an open menu takes Escape before a surrounding dialog or sheet does.
    const esc = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      setOpen(false);
      ref.current?.focus();
    };
    window.addEventListener("keydown", esc, true);
    document.addEventListener("mousedown", outside);
    window.addEventListener("scroll", scroll, true);
    window.addEventListener("resize", resize);
    return () => { cancelAnimationFrame(frame); hands.forEach((h) => window.removeEventListener(h, hand, true)); window.removeEventListener("keydown", esc, true); document.removeEventListener("mousedown", outside); window.removeEventListener("scroll", scroll, true); window.removeEventListener("resize", resize); };
  }, [open]);
  useEffect(() => {
    if (open) menu.current?.querySelector<HTMLElement>(`[data-i="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [open, active]);

  const onKey = (e: React.KeyboardEvent) => {
    if (!open) {
      if (["ArrowDown", "ArrowUp", "Enter", " "].includes(e.key)) { e.preventDefault(); show(); }
      return;
    }
    if (e.key === "Tab") setOpen(false);
    else if (e.key === "ArrowDown") { e.preventDefault(); setActive((a) => step(a, 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setActive((a) => step(a, -1)); }
    else if (e.key === "Home") { e.preventDefault(); setActive(step(-1, 1)); }
    else if (e.key === "End") { e.preventDefault(); setActive(step(options.length, -1)); }
    else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(active); }
    else if (e.key.length === 1) {
      const now = Date.now();
      typed.current = { text: (now - typed.current.at < 600 ? typed.current.text : "") + e.key.toLowerCase(), at: now };
      const i = options.findIndex((o) => !o.disabled && o.text.toLowerCase().startsWith(typed.current.text));
      if (i >= 0) setActive(i);
    }
  };

  return (
    <>
      <button
        ref={ref}
        id={btnId}
        type="button"
        disabled={disabled}
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? `${btnId}-list` : undefined}
        aria-activedescendant={open ? `${btnId}-o${active}` : undefined}
        onClick={() => (open ? setOpen(false) : show())}
        onKeyDown={onKey}
        className={fieldCls(cx(
          "inline-flex h-8 min-w-0 items-center justify-between gap-2 text-left font-medium disabled:cursor-not-allowed disabled:opacity-50",
          open && "border-info ring-3 ring-info/15",
          className,
        ))}
      >
        <span className={cx("truncate", !selected?.value && "text-muted")}>{selected?.label ?? ""}</span>
        <ChevronUpDown size={13} className="shrink-0 text-faint" aria-hidden />
      </button>
      {open && pos && createPortal(
        <div
          ref={menu}
          id={`${btnId}-list`}
          role="listbox"
          aria-labelledby={btnId}
          onMouseDown={(e) => e.preventDefault()}
          style={{ position: "fixed", left: pos.left, top: pos.top, bottom: pos.bottom, minWidth: Math.max(pos.width, 160), maxWidth: Math.max(pos.width, 360), maxHeight: pos.maxHeight }}
          className="animate-menu z-[70] overflow-y-auto rounded-lg border border-line bg-panel p-1 shadow-[0_12px_32px_-8px_oklch(0.15_0.02_240/0.28),0_2px_6px_oklch(0.15_0.02_240/0.06)]"
        >
          {options.map((o, i) => {
            const isSel = i === selIndex || (selIndex < 0 && i === 0);
            return (
              <div
                key={`${o.value}-${i}`}
                id={`${btnId}-o${i}`}
                data-i={i}
                role="option"
                aria-selected={isSel}
                aria-disabled={o.disabled || undefined}
                onMouseEnter={() => !o.disabled && setActive(i)}
                onClick={() => pick(i)}
                className={cx(
                  "flex min-h-8 cursor-pointer items-center justify-between gap-3 rounded-md px-2 py-1.5 text-[13px]",
                  i === active && "bg-subtle",
                  isSel ? "font-medium text-brand" : "text-fg",
                  !o.value && !isSel && "text-muted",
                  o.disabled && "cursor-default opacity-40",
                )}
              >
                <span className="truncate">{o.label}</span>
                {isSel && <Check size={13} weight="bold" className="shrink-0" aria-hidden />}
              </div>
            );
          })}
        </div>,
        document.body,
      )}
    </>
  );
}

/** A multi-line text field for prose (notes, comments, descriptions); `code` sets it in the
 *  monospace face with spell checking off, for YAML, JSON and the like. */
export function Textarea({ ref: outer, code, ...props }: React.TextareaHTMLAttributes<HTMLTextAreaElement> & { ref?: React.Ref<HTMLTextAreaElement>; code?: boolean }) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const auto = useId();
  useSiblingLabel(ref, props.id ?? auto, props.id);
  return <textarea id={auto} spellCheck={!code} {...props} ref={useMergedRef(ref, outer)} className={fieldCls(cx(code ? "mono leading-relaxed" : "leading-normal", props.className))} />;
}

export function Label({ children, hint }: { children: ReactNode; hint?: string }) {
  return (
    <label className="mb-1 block text-xs font-medium text-muted">
      {children}
      {hint && <span className="ml-1 font-normal text-faint">{hint}</span>}
    </label>
  );
}

export function Panel({ title, description, actions, children, className, pad = true }: { title?: ReactNode; description?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; pad?: boolean }) {
  return (
    <section className={cx("min-w-0 rounded-xl border border-line bg-panel shadow-[var(--shadow-card)]", className)}>
      {(title || actions) && (
        // One fixed header height (description kept to one line) so panels side by side in a grid line up.
        <header className="flex min-h-[58px] items-center justify-between gap-3 border-b border-line px-4 py-2">
          <div className="min-w-0">
            <h2 className={cx("text-[14px] leading-5 font-semibold tracking-tight", typeof title === "string" && "truncate")}>{title}</h2>
            {description && <p className="mt-0.5 truncate text-[12.5px] leading-[18px] text-muted" title={typeof description === "string" ? description : undefined}>{description}</p>}
          </div>
          <div className="flex shrink-0 items-center gap-2">{actions}</div>
        </header>
      )}
      <div className={pad ? "p-4" : ""}>{children}</div>
    </section>
  );
}

export const pageTitle = (name: string) => { document.title = name ? `${name} · AgentReliability` : "AgentReliability"; };

export function PageHeader({ title, subtitle, actions, crumbs }: { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode; crumbs?: ReactNode }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { // the tab says which page it is: the heading without its badges
    const texts = document.createTreeWalker(heading.current!, NodeFilter.SHOW_TEXT);
    let name = "";
    while (!name && texts.nextNode()) name = texts.currentNode.textContent!.trim();
    pageTitle(name);
  });
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-x-4 gap-y-3">
      <div className="min-w-0">
        {crumbs && <div className="mb-1.5 text-xs text-faint [&_a:hover]:text-fg">{crumbs}</div>}
        <h1 ref={heading} className="text-[21px] leading-7 font-semibold tracking-tight [overflow-wrap:anywhere] sm:truncate">{title}</h1>
        {subtitle && <div className="mt-1 max-w-3xl text-[13.5px] text-muted">{subtitle}</div>}
      </div>
      <div className="flex max-w-full shrink-0 flex-wrap items-center gap-2">{actions}</div>
    </div>
  );
}

const TONE_TEXT = { pass: "text-pass", fail: "text-fail", warn: "text-warn", info: "text-info" } as const;
const TONE_BG = { pass: "bg-pass", fail: "bg-fail", warn: "bg-warn", info: "bg-info" } as const;

/** Small bar series: each bar is a real recorded value (0..1), oldest first. */
export function MiniBars({ values, tone, className }: { values: (number | null)[]; tone?: keyof typeof TONE_BG; className?: string }) {
  if (!values.length) return null;
  return (
    <div className={cx("flex h-8 items-end gap-[3px]", className)} aria-hidden>
      {values.map((v, i) => (
        <span
          key={i}
          className={cx("bar-grow w-full min-w-[4px] rounded-[2px]", v == null ? "bg-subtle" : i === values.length - 1 ? (tone ? TONE_BG[tone] : "bg-fg") : "bg-faint/45")}
          style={{ height: `${Math.max(8, (v ?? 0.15) * 100)}%`, animationDelay: `${i * 18}ms` }}
        />
      ))}
    </div>
  );
}

export function Stat({ label, value, hint, tone, icon: Icon, bars, foot }: { label: string; value: ReactNode; hint?: ReactNode; tone?: "pass" | "fail" | "warn" | "info"; icon?: React.ComponentType<{ size?: number; className?: string }>; bars?: (number | null)[]; foot?: [string, ReactNode][] }) {
  return (
    <div className="flex min-w-0 flex-col rounded-xl border border-line bg-panel shadow-[var(--shadow-card)]">
      <div className="flex-1 px-4 pt-3.5 pb-3">
        <div className="flex items-center gap-1.5 text-[12.5px] text-muted">
          {Icon && <Icon size={14} className={tone ? TONE_TEXT[tone] : "text-faint"} />}
          {label}
        </div>
        <div className="mt-2 flex items-end justify-between gap-3">
          <div className={cx("text-[26px] leading-none font-semibold tracking-tight tabular-nums", tone && TONE_TEXT[tone])}>{value}</div>
          {bars && <MiniBars values={bars} tone={tone} className="w-28" />}
        </div>
        {hint && <div className="mt-2 text-xs text-muted">{hint}</div>}
      </div>
      {foot && (
        <dl className="space-y-1 border-t border-line px-4 py-2.5 text-xs">
          {foot.map(([k, v]) => (
            <div key={k} className="flex justify-between gap-2"><dt className="text-muted">{k}</dt><dd className="font-medium tabular-nums">{v}</dd></div>
          ))}
        </dl>
      )}
    </div>
  );
}

export function KV({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[minmax(110px,max-content)_1fr] gap-x-4 gap-y-1.5">
      {items.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-muted">{k}</dt>
          <dd className="min-w-0 break-words">{v ?? "—"}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Mono({ children, copy, className }: { children: ReactNode; copy?: string; className?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <span className={cx("mono inline-flex max-w-full items-center gap-1 text-muted", className)}>
      {copy ? <span className="min-w-0 break-all">{children}</span> : children}
      {copy && (
        <button
          title={copied ? "Copied" : "Copy"}
          aria-label={copied ? "Copied" : `Copy ${copy}`}
          className={cx("grid h-5 w-5 shrink-0 place-items-center rounded transition-colors hover:bg-subtle", copied ? "text-pass" : "text-faint hover:text-fg")}
          onClick={(e) => {
            e.stopPropagation();
            navigator.clipboard.writeText(copy).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1200); });
          }}
        >
          {copied ? <Check size={11} weight="bold" /> : <Copy size={11} />}
        </button>
      )}
    </span>
  );
}

export function Json({ value, className, maxHeight = 360 }: { value: unknown; className?: string; maxHeight?: number }) {
  return (
    <pre className={cx("mono overflow-auto rounded-lg border border-line bg-subtle/60 p-3 text-[11.5px] leading-relaxed", className)} style={{ maxHeight }}>
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

// ------------------------------------------------------------------ status

const TONES: Record<string, string> = {
  pass: "bg-pass/10 text-pass border-pass/20",
  fail: "bg-fail/10 text-fail border-fail/20",
  warn: "bg-warn/12 text-warn border-warn/25",
  info: "bg-info/10 text-info border-info/20",
  neutral: "bg-subtle text-muted border-line",
};
const DOT: Record<string, string> = { pass: "bg-pass", fail: "bg-fail", warn: "bg-warn", info: "bg-info", neutral: "bg-faint" };

const STATUS_TONE: Record<string, keyof typeof TONES> = {
  PASS: "pass", passed: "pass", completed: "pass", ok: "pass", succeeded: "pass", approve: "pass", sent: "pass",
  FAIL: "fail", failed: "fail", BLOCK: "fail", error: "fail", ERROR: "fail", reject: "fail", critical: "fail",
  INCONCLUSIVE: "warn", inconclusive: "warn", REVIEW: "warn", MISSING_EVIDENCE: "warn", cancelling: "warn", high: "warn", SKIPPED: "neutral",
  running: "info", queued: "neutral", cancelled: "neutral", NOT_APPLICABLE: "neutral", medium: "info", low: "neutral",
  PENDING_REVIEW: "warn", unset: "neutral",
  // deployments (§28)
  HEALTHY: "pass", healthy: "pass", DEPLOYED: "info", APPROVED: "info", DEPLOYING: "info", EVALUATING: "info",
  CREATED: "neutral", BLOCKED: "fail", REVIEW_REQUIRED: "warn", FAILED: "fail", UNHEALTHY: "fail", unhealthy: "fail",
  ROLLING_BACK: "warn", ROLLED_BACK: "neutral", SUPERSEDED: "neutral", not_observable: "neutral", unknown: "neutral",
};
const SPIN = new Set(["running", "DEPLOYING", "ROLLING_BACK", "EVALUATING"]);

export function Badge({ children, tone = "neutral", className }: { children: ReactNode; tone?: keyof typeof TONES; className?: string }) {
  return <span className={cx("inline-flex h-5 items-center gap-1 rounded-md border px-1.5 text-[11px] font-medium whitespace-nowrap", TONES[tone], className)}>{children}</span>;
}

/** Status badge. `compact` renders only the coloured dot (name in the tooltip and for screen readers). */
/**
 * Status badge. `slot` reserves a fixed width so the text after it lines up across list rows
 * (PASS and FAIL, or BLOCK and REVIEW, are different widths).
 */
const SLOT_W = { sm: "min-w-[4.25rem]", md: "min-w-[5.75rem]", lg: "min-w-[7.25rem]" } as const;
type SlotSize = keyof typeof SLOT_W;

/**
 * Reserves a fixed width for a badge so its column (or the text after it) does not move when the
 * value changes, e.g. CONSUMED vs EXPIRED after a filter or page change.
 * sm: PASS / FAIL verdicts · md: severity and risk · lg: run status and release decisions.
 */
export function Slot({ size = "md", children }: { size?: SlotSize; children: ReactNode }) {
  return <span className={cx("inline-flex shrink-0", SLOT_W[size])}>{children}</span>;
}

export function Status({ value, className, compact, slot }: { value: string | null | undefined; className?: string; compact?: boolean; slot?: boolean | SlotSize }) {
  if (slot) return <Slot size={slot === true ? "sm" : slot}><Status value={value} className={className} compact={compact} /></Slot>;
  if (!value) return <span className="text-faint">—</span>;
  // "completed" only means the run finished, not that the agent passed: a neutral check, so it
  // never reads as a green result next to a 40% pass rate. Results carry their own colour.
  if (value === "completed")
    return (
      <span className={cx("inline-flex shrink-0 items-center text-faint", className)} title="Completed (finished running)">
        <CheckCircle size={compact ? 14 : 16} weight="fill" aria-hidden />
        <span className="sr-only">completed</span>
      </span>
    );
  const tone = STATUS_TONE[value] ?? "neutral";
  if (compact)
    return (
      <span className={cx("inline-grid h-4 w-4 shrink-0 place-items-center", className)} title={value}>
        {SPIN.has(value) ? <Loader2 size={11} className="animate-spin text-info" /> : <span className={cx("h-2 w-2 rounded-full", DOT[tone])} />}
        <span className="sr-only">{value}</span>
      </span>
    );
  return (
    <Badge tone={tone} className={cx("pl-1.5", className)}>
      {SPIN.has(value) ? <Loader2 size={10} className="animate-spin" /> : <span className={cx("h-1.5 w-1.5 rounded-full", DOT[tone])} />}
      {value}
    </Badge>
  );
}

export function Progress({ counts, total }: { counts: Record<string, number>; total: number }) {
  const order: [string, string][] = [["passed", "bg-pass"], ["failed", "bg-fail"], ["error", "bg-fail/60"], ["inconclusive", "bg-warn"], ["cancelled", "bg-faint"], ["running", "bg-info"]];
  return (
    <div className="flex h-1.5 w-full overflow-hidden rounded-full bg-subtle">
      {total > 0 && order.map(([k, c]) => (counts[k] ? <div key={k} className={c} style={{ width: `${(counts[k]! / total) * 100}%` }} title={`${k}: ${counts[k]}`} /> : null))}
    </div>
  );
}

// ------------------------------------------------------------------ states

/** Placeholder rows shaped like a table, so the panel already has its height while data loads. */
export function Loading({ label = "Loading", rows = 4 }: { label?: string; rows?: number }) {
  return (
    <div className="space-y-2.5 p-4" role="status" aria-label={`${label}…`}>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="flex items-center gap-4">
          <span className="skeleton h-3.5 rounded" style={{ width: `${[38, 30, 42, 26][i % 4]}%` }} />
          <span className="skeleton h-3.5 flex-1 rounded opacity-60" />
          <span className="skeleton h-3.5 w-16 rounded opacity-60" />
        </div>
      ))}
    </div>
  );
}

/** What is wrong with each field of a refused request, as the server lists it. The message is the first of them in words. */
const fieldErrors = (d: unknown): any[] | null => Array.isArray(d) && d.length > 0 && d.every((x) => x?.loc && x?.msg) ? d : null;

export function ErrorState({ error }: { error: unknown }) {
  const e = error as ApiError;
  const fields = fieldErrors(e?.details);
  return (
    <div className="flex items-start gap-2.5 rounded-xl border border-fail/25 bg-fail/5 p-3.5 text-fail" role="alert">
      <AlertTriangle size={14} className="mt-0.5 shrink-0" />
      <div className="min-w-0 flex-1">
        <div className="font-medium break-words">{e?.message ?? "Something went wrong"}</div>
        {e?.status === 401 && <div className="mt-1 text-xs">Check the API key in Settings.</div>}
        {fields && fields.length > 1 && (
          <ul className="mt-1.5 max-h-52 space-y-0.5 overflow-auto text-xs break-words text-fg">
            {fields.slice(1).map((x, i) => <li key={i}><span className="mono">{x.loc.slice(1).join(".")}</span>: {String(x.msg).replace(/^Value error, /, "")}</li>)}
          </ul>
        )}
        {e?.details != null && !fields && <Json value={e.details} className="mt-2 text-fg" maxHeight={200} />}
      </div>
    </div>
  );
}

/** Footer of a server-paged list: loads the next page. Renders nothing on the last page. */
export function LoadMore({ more }: { more: { has: boolean; load: () => void; loading: boolean } }) {
  if (!more.has) return null;
  return (
    <div className="flex justify-center border-t border-line px-4 py-2.5">
      <Button size="sm" variant="ghost" onClick={more.load} disabled={more.loading}>{more.loading ? "Loading…" : "Load more"}</Button>
    </div>
  );
}

export function Empty({ title, children, icon: IconC = Inbox }: { title: string; children?: ReactNode; icon?: React.ComponentType<{ size?: number; className?: string; weight?: "duotone" }> }) {
  return (
    <div className="flex flex-col items-center justify-center gap-1.5 px-6 py-10 text-center text-muted">
      <span className="mb-1 grid h-9 w-9 place-items-center rounded-lg border border-line bg-subtle"><IconC size={16} className="text-faint" /></span>
      <div className="font-medium text-fg">{title}</div>
      {children && <div className="max-w-md text-xs">{children}</div>}
    </div>
  );
}

/**
 * Page-shaped placeholder for detail pages and dashboards that load in one request:
 * a title block (unless the page header is already rendered), a row of summary cards and two panels.
 */
export function PageSkeleton({ header = true }: { header?: boolean }) {
  return (
    <div className="space-y-4" role="status" aria-label="Loading…">
      {header && (
        <div className="mb-6 space-y-2.5 pt-1">
          <span className="skeleton block h-3 w-28 rounded" />
          <span className="skeleton block h-6 w-72 rounded" />
          <span className="skeleton block h-3.5 w-[min(32rem,80%)] rounded opacity-60" />
        </div>
      )}
      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="space-y-3 rounded-xl border border-line bg-panel p-4">
            <span className="skeleton block h-3 w-24 rounded opacity-70" />
            <span className="skeleton block h-7 w-16 rounded" />
          </div>
        ))}
      </div>
      {[0, 1].map((i) => (
        <div key={i} className="overflow-hidden rounded-xl border border-line bg-panel">
          <div className="space-y-2 border-b border-line px-4 py-3.5">
            <span className="skeleton block h-3.5 w-40 rounded" />
            <span className="skeleton block h-3 w-64 rounded opacity-60" />
          </div>
          <Loading rows={i === 0 ? 5 : 3} />
        </div>
      ))}
    </div>
  );
}

export function Query<T>({ q, children, empty, skeleton = "rows" }: { q: { data?: T; isLoading: boolean; error: unknown; isPlaceholderData?: boolean }; children: (d: T) => ReactNode; empty?: (d: T) => ReactNode | null; skeleton?: "rows" | "page" | "content" }) {
  if (q.isLoading) return skeleton === "rows" ? <Loading /> : <PageSkeleton header={skeleton === "page"} />;
  if (q.error) return <ErrorState error={q.error} />;
  if (q.data === undefined) return null;
  const e = empty?.(q.data);
  // While a new filter loads, the previous result stays on screen (dimmed) so nothing jumps.
  if (q.isPlaceholderData) return <div className="opacity-55 transition-opacity duration-150" aria-busy="true">{e ?? children(q.data)}</div>;
  return <>{e ?? children(q.data)}</>;
}

// ------------------------------------------------------------------ sliding selection

/**
 * Measures the selected child of a container (by selector) so a single highlight can slide
 * between options instead of jumping. Returns a ref for the container and the highlight element.
 * The container must be `relative`; options should sit above the highlight (`relative z-[1]`).
 */
export function useSlidingHighlight<E extends HTMLElement = HTMLDivElement>(key: unknown, selector = '[data-active="true"]') {
  const ref = useRef<E>(null);
  const [box, setBox] = useState<{ x: number; y: number; w: number; h: number } | null>(null);
  const [animate, setAnimate] = useState(false);
  const measure = () => {
    const root = ref.current;
    if (!root) return;
    const el = root.querySelector<HTMLElement>(selector);
    const next = el ? { x: el.offsetLeft, y: el.offsetTop, w: el.offsetWidth, h: el.offsetHeight } : null;
    setBox((prev) => (prev && next && prev.x === next.x && prev.y === next.y && prev.w === next.w && prev.h === next.h ? prev : next));
  };
  // Re-measure after every render: option labels can change width (counts arriving, renames).
  useLayoutEffect(measure);
  useLayoutEffect(() => {
    const root = ref.current;
    if (!root) return;
    // Watch the container and every option, so a sibling growing (e.g. "consumed 1") moves the highlight too.
    const ro = new ResizeObserver(measure);
    ro.observe(root);
    Array.from(root.children).forEach((c) => ro.observe(c));
    // Turn transitions on after the first paint so the highlight does not fly in from the corner.
    const t = requestAnimationFrame(() => setAnimate(true));
    return () => { ro.disconnect(); cancelAnimationFrame(t); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, selector]);
  const highlight = box ? (
    <span
      aria-hidden
      className={cx(
        "pointer-events-none absolute top-0 left-0 rounded-[inherit] bg-brand shadow-[var(--shadow-card)]",
        animate && "transition-[transform,width,height] duration-250 ease-[cubic-bezier(0.2,0.8,0.2,1)] motion-reduce:transition-none",
      )}
      style={{ transform: `translate(${box.x}px, ${box.y}px)`, width: box.w, height: box.h, borderRadius: "var(--slide-radius, 0.5rem)" }}
    />
  ) : null;
  return [ref, highlight] as const;
}

// ------------------------------------------------------------------ tabs, dialog

export function Tabs({ tabs, value, onChange }: { tabs: { id: string; label: ReactNode }[]; value: string; onChange: (id: string) => void }) {
  const [ref, highlight] = useSlidingHighlight(value);
  return (
    <div ref={ref} className="relative mb-4 inline-flex max-w-full flex-wrap gap-0.5 rounded-lg border border-line bg-subtle/70 p-0.5 [--slide-radius:0.375rem]" role="tablist">
      {highlight}
      {tabs.map((t) => (
        <button
          key={t.id}
          role="tab"
          aria-selected={value === t.id}
          data-active={value === t.id}
          onClick={() => onChange(t.id)}
          className={cx(
            "relative z-[1] inline-flex h-7 items-center gap-1.5 rounded-md px-2.5 text-[13px] whitespace-nowrap transition-colors duration-200",
            value === t.id ? "font-medium text-brand-fg" : "text-muted hover:text-fg",
          )}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}

/** Moves focus into `box` while `open`, keeps Tab inside it, and gives focus back on close. */
// Open overlays (sheets, dialogs), innermost last: only the topmost one reacts to Escape and Tab,
// so a dialog opened from a sheet closes on its own without taking the sheet with it.
const layers: object[] = [];

function useFocusTrap(box: RefObject<HTMLElement | null>, open: boolean, onClose: () => void) {
  const [layer] = useState(() => ({}));
  useEffect(() => {
    if (!open) return;
    layers.push(layer);
    return () => { layers.splice(layers.indexOf(layer), 1); };
  }, [open, layer]);
  useEffect(() => {
    if (!open) return;
    const h = (e: KeyboardEvent) => e.key === "Escape" && layers[layers.length - 1] === layer && onClose();
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [open, onClose, layer]);
  useEffect(() => {
    if (!open) return;
    const before = document.activeElement as HTMLElement | null;
    const sel = 'input:not([disabled]), select:not([disabled]), textarea:not([disabled]), button:not([disabled]), [href], [tabindex]:not([tabindex="-1"])';
    const items = () => Array.from(box.current?.querySelectorAll<HTMLElement>(sel) ?? []);
    const first = items().find((el) => el.getAttribute("aria-label") !== "Close") ?? items()[0];
    first?.focus();
    const trap = (e: KeyboardEvent) => {
      if (e.key !== "Tab" || layers[layers.length - 1] !== layer) return;
      const list = items();
      if (!list.length) return;
      const [a, z] = [list[0]!, list[list.length - 1]!];
      if (e.shiftKey && document.activeElement === a) { e.preventDefault(); z.focus(); }
      else if (!e.shiftKey && document.activeElement === z) { e.preventDefault(); a.focus(); }
    };
    document.addEventListener("keydown", trap);
    return () => { document.removeEventListener("keydown", trap); before?.focus?.(); };
  }, [open, box, layer]);
}

function CloseButton({ onClose }: { onClose: () => void }) {
  return (
    <button onClick={onClose} className="grid h-8 w-8 shrink-0 place-items-center rounded-md text-muted hover:bg-subtle hover:text-fg" aria-label="Close">
      <X size={16} />
    </button>
  );
}

export function Dialog({ open, onClose, title, children, wide }: { open: boolean; onClose: () => void; title: string; children: ReactNode; wide?: boolean }) {
  const box = useRef<HTMLDivElement>(null);
  useFocusTrap(box, open, onClose);
  if (!open) return null;
  // Portal to <body>: a dialog opened inside a sheet would otherwise be positioned and clipped
  // by the sheet's animated (transformed) panel.
  return createPortal(
    <div className="animate-fade fixed inset-0 z-[60] flex items-start justify-center bg-[oklch(0.15_0.01_240/0.45)] p-4 pt-[10vh] backdrop-blur-[2px]" onMouseDown={onClose}>
      <div ref={box} className={cx("animate-dialog max-h-[80vh] w-full overflow-y-auto rounded-xl border border-line bg-panel shadow-[0_24px_60px_-12px_oklch(0.15_0.02_240/0.35)]", wide ? "max-w-3xl" : "max-w-lg")} onMouseDown={(e) => e.stopPropagation()} role="dialog" aria-modal="true" aria-label={title}>
        <header className="sticky top-0 z-10 flex h-12 items-center justify-between border-b border-line bg-panel px-4">
          <h2 className="text-[14px] font-semibold tracking-tight">{title}</h2>
          <CloseButton onClose={onClose} />
        </header>
        <div className="p-4">{children}</div>
      </div>
    </div>,
    document.body,
  );
}

/**
 * Side sheet: slides in from the right over the page (half the viewport on wide screens,
 * full width on phones) for inspecting one row without losing the list behind it.
 */
export function Sheet({ open, onClose, title, subtitle, children, label }: { open: boolean; onClose: () => void; title: ReactNode; subtitle?: ReactNode; children: ReactNode; label: string }) {
  const box = useRef<HTMLDivElement>(null);
  useFocusTrap(box, open, onClose);
  if (!open) return null;
  return (
    <div className="animate-fade fixed inset-0 z-50 bg-[oklch(0.15_0.01_240/0.35)] backdrop-blur-[1px]" onMouseDown={onClose}>
      <div
        ref={box}
        role="dialog"
        aria-modal="true"
        aria-label={label}
        onMouseDown={(e) => e.stopPropagation()}
        className="animate-sheet absolute inset-y-0 right-0 flex w-full flex-col border-l border-line bg-panel shadow-[-24px_0_60px_-12px_oklch(0.15_0.02_240/0.3)] sm:w-[min(50vw,760px)] sm:min-w-[440px]"
      >
        <header className="flex items-start justify-between gap-3 border-b border-line px-5 py-3.5">
          <div className="min-w-0">
            <h2 className="truncate text-[15px] font-semibold tracking-tight">{title}</h2>
            {subtitle && <div className="mt-0.5 text-[12.5px] text-muted">{subtitle}</div>}
          </div>
          <CloseButton onClose={onClose} />
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-5">{children}</div>
      </div>
    </div>
  );
}

/** Small filter selector (e.g. issues / failed / passed). The active choice carries the brand colour. */
export function FilterChips<T extends string>({ options, value, onChange, label, render }: { options: readonly T[]; value: T; onChange: (v: T) => void; label: string; render?: (v: T) => ReactNode }) {
  const [ref, highlight] = useSlidingHighlight(value);
  return (
    <div ref={ref} className="relative flex flex-wrap gap-1 [--slide-radius:0.375rem]" role="radiogroup" aria-label={label}
      onKeyDown={(e) => {
        // a radio group: one Tab stop, the arrow keys (and Home/End) move and choose
        const at = options.indexOf(value);
        const to = e.key === "ArrowRight" || e.key === "ArrowDown" ? (at + 1) % options.length
          : e.key === "ArrowLeft" || e.key === "ArrowUp" ? (at - 1 + options.length) % options.length
          : e.key === "Home" ? 0 : e.key === "End" ? options.length - 1 : -1;
        if (to < 0 || at < 0) return;
        e.preventDefault();
        onChange(options[to]!);
        e.currentTarget.querySelectorAll<HTMLButtonElement>("[role=radio]")[to]?.focus();
      }}>
      {highlight}
      {options.map((o) => (
        <button
          key={o}
          type="button"
          role="radio"
          aria-checked={value === o}
          tabIndex={value === o || !options.includes(value) ? 0 : -1}
          data-active={value === o}
          onClick={() => onChange(o)}
          className={cx(
            "relative z-[1] inline-flex h-6 items-center gap-1 rounded-md px-2 text-[12px] pointer-coarse:h-9 pointer-coarse:px-3 font-normal whitespace-nowrap transition-colors duration-200",
            value === o ? "font-medium text-brand-fg" : "text-muted hover:bg-subtle hover:text-fg",
          )}
        >
          {render ? render(o) : o}
        </button>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ table

/** Optional per-column settings: `width` (any CSS length) pins the column width; columns without one share the rest. */
/** `hideBelow` drops a secondary column on narrower screens instead of making the table scroll. */
/** `narrow` is the column's width on phones (below md), where `width` would crowd the table. */
export type ColMeta = { width?: string; narrow?: string; hideBelow?: "md" | "lg" | "xl" };
const HIDE_BELOW = { md: "max-md:hidden", lg: "max-lg:hidden", xl: "max-xl:hidden" } as const;
const BREAKPOINTS = ["md", "lg", "xl"] as const;
const hideClass = (meta: unknown) => {
  const h = (meta as ColMeta | undefined)?.hideBelow;
  return h ? HIDE_BELOW[h] : undefined;
};

function Col({ meta }: { meta?: ColMeta }) {
  if (!meta?.narrow) return <col className={hideClass(meta)} style={{ width: meta?.width }} />;
  return <col className={cx("w-(--w-sm) md:w-(--w)", hideClass(meta))} style={{ "--w": meta.width, "--w-sm": meta.narrow } as React.CSSProperties} />;
}

export function DataTable<T>({ data, columns, onRowClick, rowHref, selected, empty = "No rows", dense, pageSize = 25 }: { data: T[]; columns: ColumnDef<T, any>[]; onRowClick?: (row: T) => void; rowHref?: (row: T) => string | null; selected?: (row: T) => boolean; empty?: string; dense?: boolean; pageSize?: number | false }) {
  const [sorting, setSorting] = useState<SortingState>([]);
  const navigate = useNavigate();
  const clickable = !!(onRowClick || rowHref);
  // Rows that link somewhere behave like links: Cmd/Ctrl/Shift-click or middle-click opens a new tab.
  // Clicks on controls inside a row (links, buttons, inputs) are left to those controls.
  const activate = (row: T, e: React.MouseEvent | React.KeyboardEvent, newTab = false) => {
    if (e.target !== e.currentTarget && (e.target as HTMLElement).closest("a,button,input,select,textarea,label")) return;
    if (rowHref) {
      const href = rowHref(row);
      if (!href) return;
      if (newTab || e.metaKey || e.ctrlKey || e.shiftKey) window.open(href, "_blank", "noopener");
      else navigate(href);
    } else onRowClick?.(row);
  };
  const paged = pageSize !== false && data.length > pageSize;
  const table = useReactTable({
    data,
    columns,
    state: { sorting },
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    ...(paged ? { getPaginationRowModel: getPaginationRowModel(), initialState: { pagination: { pageIndex: 0, pageSize: pageSize as number } } } : {}),
  });
  const { pageIndex, pageSize: size } = table.getState().pagination;
  // Tables always use a fixed layout: column widths never depend on which rows are shown, so
  // filters, paging and loading more rows do not make the columns jump. Columns with meta.width
  // keep that width; the others share what is left, and cells clip content that does not fit.
  const fixedLayout = true;
  // Below this width the table scrolls instead of squeezing its flexible columns further.
  // Columns hidden at a screen size do not count there, or the table would scroll for nothing.
  const minWidth = (shownFrom: number) => `${columns.reduce((sum, c) => {
    const m = c.meta as ColMeta | undefined;
    if (m?.hideBelow && BREAKPOINTS.indexOf(m.hideBelow) >= shownFrom) return sum;
    const w = shownFrom === 0 ? m?.narrow ?? m?.width : m?.width;
    return sum + (w?.endsWith("rem") ? parseFloat(w) : 5);
  }, 0)}rem`;
  return (
    <div>
    {/* relative: absolutely positioned descendants (sr-only labels) stay inside the scroll box instead of widening the page */}
    <div className="relative overflow-x-auto">
      <table
        className={cx("w-full min-w-(--min-sm) border-collapse text-left md:min-w-(--min-md) lg:min-w-(--min-lg) xl:min-w-(--min-xl)", fixedLayout && "table-fixed")}
        style={{ "--min-sm": minWidth(0), "--min-md": minWidth(1), "--min-lg": minWidth(2), "--min-xl": minWidth(3) } as React.CSSProperties}
      >
        {fixedLayout && (
          <colgroup>
            {table.getVisibleLeafColumns().map((c) => <Col key={c.id} meta={c.columnDef.meta as ColMeta | undefined} />)}
          </colgroup>
        )}
        <thead>
          {table.getHeaderGroups().map((hg) => (
            <tr key={hg.id} className="border-b border-line bg-subtle/40">
              {hg.headers.map((h) => (
                <th
                  key={h.id}
                  aria-sort={!h.column.getCanSort() ? undefined : h.column.getIsSorted() === "asc" ? "ascending" : h.column.getIsSorted() === "desc" ? "descending" : "none"}
                  className={cx("h-9 overflow-hidden px-4 text-[12px] max-md:px-2.5 font-medium text-ellipsis whitespace-nowrap text-muted", hideClass(h.column.columnDef.meta))}
                >
                  {h.column.getCanSort() ? (
                    <button className="inline-flex items-center gap-1 hover:text-fg" onClick={h.column.getToggleSortingHandler()}>
                      {flexRender(h.column.columnDef.header, h.getContext())}
                      {h.column.getIsSorted() === "asc" ? <ChevronUp size={11} /> : h.column.getIsSorted() === "desc" ? <ChevronDown size={11} /> : null}
                    </button>
                  ) : (
                    flexRender(h.column.columnDef.header, h.getContext())
                  )}
                </th>
              ))}
            </tr>
          ))}
        </thead>
        <tbody>
          {/* No rows: keep the header and column widths, and say so in a single row, so switching to an empty filter does not collapse the table. */}
          {!data.length && (
            <tr>
              <td colSpan={table.getVisibleLeafColumns().length} className="p-0"><Empty title={empty} /></td>
            </tr>
          )}
          {table.getRowModel().rows.map((r) => {
            // a row whose rowHref is null links nowhere
            const live = clickable && (!rowHref || !!rowHref(r.original));
            return (
            <tr
              key={r.id}
              onClick={live ? (e) => activate(r.original, e) : undefined}
              onAuxClick={rowHref && live ? (e) => { if (e.button === 1) activate(r.original, e, true); } : undefined}
              onKeyDown={live ? (e) => { if (e.key === "Enter" && e.target === e.currentTarget) activate(r.original, e); } : undefined}
              tabIndex={live ? 0 : undefined}
              role={rowHref && live ? "link" : undefined}
              className={cx("border-b border-line transition-colors last:border-0", live && "cursor-pointer hover:bg-subtle/60 focus-visible:bg-subtle/60 focus-visible:outline-offset-[-2px]", selected?.(r.original) && "bg-info/5 shadow-[inset_2px_0_0_var(--info)]")}
            >
              {r.getVisibleCells().map((c) => (
                <td key={c.id} className={cx("px-4 align-middle max-md:px-2.5", dense ? "py-1.5" : "py-2.5", fixedLayout && "overflow-hidden", hideClass(c.column.columnDef.meta))}>
                  {flexRender(c.column.columnDef.cell, c.getContext())}
                </td>
              ))}
            </tr>
            );
          })}
        </tbody>
      </table>
    </div>
    {paged && (
      <div className="flex items-center justify-between gap-3 border-t border-line px-4 py-2 text-[12px] text-muted">
        <span className="tabular-nums">{pageIndex * size + 1}–{Math.min((pageIndex + 1) * size, data.length)} of {data.length}</span>
        <div className="flex items-center gap-1">
          <span className="mr-1 tabular-nums">Page {pageIndex + 1} / {table.getPageCount()}</span>
          <button className="grid h-7 w-7 place-items-center rounded-md border border-line hover:bg-subtle disabled:cursor-default disabled:opacity-40" onClick={() => table.previousPage()} disabled={!table.getCanPreviousPage()} aria-label="Previous page"><ChevronLeft size={13} /></button>
          <button className="grid h-7 w-7 place-items-center rounded-md border border-line hover:bg-subtle disabled:cursor-default disabled:opacity-40" onClick={() => table.nextPage()} disabled={!table.getCanNextPage()} aria-label="Next page"><ChevronRight size={13} /></button>
        </div>
      </div>
    )}
    </div>
  );
}


// ------------------------------------------------------------------ toasts & confirm

type ToastTone = "pass" | "fail" | "info";
type ToastItem = { id: number; title: string; description?: ReactNode; tone: ToastTone };
type ConfirmReq = { title: string; body?: ReactNode; confirmLabel: string; tone: "danger" | "primary"; resolve: (ok: boolean) => void };

/** Tiny external store: toasts and the pending confirmation live outside React so any code can raise them. */
const feedback = (() => {
  let toasts: ToastItem[] = [];
  let ask: ConfirmReq | null = null;
  let seq = 0;
  const subs = new Set<() => void>();
  const emit = () => subs.forEach((f) => f());
  return {
    subscribe: (f: () => void) => { subs.add(f); return () => { subs.delete(f); }; },
    toasts: () => toasts,
    ask: () => ask,
    push: (t: Omit<ToastItem, "id">) => {
      const id = ++seq;
      toasts = [...toasts.slice(-3), { ...t, id }];
      emit();
      setTimeout(() => feedback.dismiss(id), t.tone === "fail" ? 7000 : 4000);
    },
    dismiss: (id: number) => { toasts = toasts.filter((t) => t.id !== id); emit(); },
    confirm: (r: Omit<ConfirmReq, "resolve">) => new Promise<boolean>((resolve) => { ask = { ...r, resolve }; emit(); }),
    settle: (ok: boolean) => { ask?.resolve(ok); ask = null; emit(); },
  };
})();

/** Show a short notice in the corner: `toast.success("Saved")`, `toast.error("Failed", err.message)`. */
export const toast = {
  success: (title: string, description?: ReactNode) => feedback.push({ title, description, tone: "pass" }),
  error: (title: string, description?: ReactNode) => feedback.push({ title, description, tone: "fail" }),
  info: (title: string, description?: ReactNode) => feedback.push({ title, description, tone: "info" }),
};

/** Ask before a consequential action; resolves true when the user confirms. */
export function confirmAction(opts: { title: string; body?: ReactNode; confirmLabel?: string; tone?: "danger" | "primary" }) {
  return feedback.confirm({ confirmLabel: opts.confirmLabel ?? "Confirm", tone: opts.tone ?? "danger", title: opts.title, body: opts.body });
}

const TOAST_ICON = { pass: CheckCircle, fail: WarningCircle, info: InfoI } as const;
const TOAST_TINT = { pass: "text-pass", fail: "text-fail", info: "text-info" } as const;

/** Mount once near the root: renders toasts (polite live region) and the confirmation dialog. */
export function FeedbackHost() {
  const toasts = useSyncExternalStore(feedback.subscribe, feedback.toasts);
  const ask = useSyncExternalStore(feedback.subscribe, feedback.ask);
  return (
    <>
      <div className="pointer-events-none fixed right-4 bottom-4 z-[80] flex w-[min(380px,calc(100vw-2rem))] flex-col gap-2" role="status" aria-live="polite">
        {toasts.map((t) => {
          const I = TOAST_ICON[t.tone];
          return (
            <div key={t.id} className="animate-toast pointer-events-auto flex items-start gap-3 rounded-xl border border-line bg-panel p-3.5 shadow-[0_16px_40px_-12px_oklch(0.15_0.02_240/0.35)]">
              <I size={18} weight="fill" className={cx("mt-px shrink-0", TOAST_TINT[t.tone])} aria-hidden />
              <div className="min-w-0 flex-1">
                <div className="text-[13px] leading-5 font-semibold">{t.title}</div>
                {t.description && <div className="mt-0.5 text-[12.5px] leading-snug break-words text-muted">{t.description}</div>}
              </div>
              <button onClick={() => feedback.dismiss(t.id)} className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-faint hover:bg-subtle hover:text-fg" aria-label="Dismiss notification"><X size={13} /></button>
            </div>
          );
        })}
      </div>
      <Dialog open={!!ask} onClose={() => feedback.settle(false)} title={ask?.title ?? ""}>
        {ask && (
          <div className="space-y-4">
            {ask.body && <div className="text-[13px] leading-relaxed text-muted">{ask.body}</div>}
            <div className="flex justify-end gap-2">
              <Button onClick={() => feedback.settle(false)}>Cancel</Button>
              <Button variant={ask.tone} onClick={() => feedback.settle(true)}>{ask.confirmLabel}</Button>
            </div>
          </div>
        )}
      </Dialog>
    </>
  );
}

/** File picker in the console's own words and style (the native one speaks the browser's language). */
export function FileInput({ accept, file, onFile, label = "Choose file" }: { accept?: string; file: File | null; onFile: (f: File | null) => void; label?: string }) {
  const ref = useRef<HTMLInputElement>(null);
  return (
    <div className="flex min-w-0 items-center gap-2">
      <input ref={ref} type="file" accept={accept} className="sr-only" tabIndex={-1} onChange={(e) => { onFile(e.target.files?.[0] ?? null); e.target.value = ""; }} />
      <Button size="sm" className="shrink-0" onClick={() => ref.current?.click()}>{label}</Button>
      <span className={clsx("min-w-0 truncate text-[12.5px]", file ? "mono text-fg" : "text-faint")} title={file?.name}>{file ? file.name : "No file chosen"}</span>
    </div>
  );
}
