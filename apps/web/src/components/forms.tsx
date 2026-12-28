import { CheckCircleIcon, PlusIcon, TrashIcon, WarningCircleIcon, XIcon } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { post } from "../lib/api";
import { typed } from "../lib/yaml";
import { Button, cx, ErrorState, Input, Label, Tabs } from "./ui";
import { CodeEditor, type Problem } from "./CodeEditor";
import { lineOfPath, linesOfMessage, pathInMessage, tidyParseMessage } from "../lib/yamlLines";

/**
 * Building blocks for the forms that write definitions (scenarios, policies, judges) so nobody
 * has to type YAML. The form edits a plain object; DefinitionEditor shows the YAML it turns into,
 * checks it with the server as you type, and keeps a raw YAML view for those who want it.
 */

export function Field({ label, hint, children, className }: { label: ReactNode; hint?: string; children: ReactNode; className?: string }) {
  return (
    <div className={className}>
      <Label hint={hint}>{label}</Label>
      {children}
    </div>
  );
}

export function FormSection({ title, description, children, actions }: { title: string; description?: ReactNode; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="border-t border-line pt-5 first:border-t-0 first:pt-0">
      <div className="mb-3 flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-[13.5px] font-semibold tracking-tight">{title}</h3>
          {description && <p className="mt-0.5 text-[12.5px] leading-snug text-muted">{description}</p>}
        </div>
        {actions && <div className="flex shrink-0 gap-2">{actions}</div>}
      </div>
      <div className="space-y-3">{children}</div>
    </section>
  );
}

export function Check({ checked, onChange, children, disabled, hint }: { checked: boolean; onChange: (v: boolean) => void; children: ReactNode; disabled?: boolean; hint?: string }) {
  return (
    <label className={cx("flex items-start gap-2 text-[13px]", disabled ? "opacity-60" : "cursor-pointer")}>
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} className="mt-[3px] accent-[var(--brand)]" />
      <span>
        {children}
        {hint && <span className="block text-[12px] text-faint">{hint}</span>}
      </span>
    </label>
  );
}

/** Number field that reports null when left empty, so optional numbers stay optional. */
export function NumberInput({ value, onChange, min, max, step, placeholder, className, "aria-label": ariaLabel }: { value: number | null | undefined; onChange: (v: number | null) => void; min?: number; max?: number; step?: number | "any"; placeholder?: string; className?: string; "aria-label"?: string }) {
  const [text, setText] = useState(value == null ? "" : String(value));
  useEffect(() => {
    // Follow outside changes without fighting partial input like "0." while typing.
    if ((value ?? null) !== (text.trim() === "" ? null : Number(text))) setText(value == null ? "" : String(value));
  }, [value]);
  return (
    <Input
      type="number" inputMode="decimal" value={text} min={min} max={max} step={step ?? "any"} placeholder={placeholder} aria-label={ariaLabel} className={className}
      onChange={(e) => {
        setText(e.target.value);
        const t = e.target.value.trim();
        if (t === "") onChange(null);
        else if (Number.isFinite(Number(t))) onChange(Number(t));
      }}
    />
  );
}

/** Percentage field over a 0–1 value: shows 95, stores 0.95. */
export function PercentInput({ value, onChange, placeholder, min = 0, max = 100, "aria-label": ariaLabel }: { value: number | null | undefined; onChange: (v: number | null) => void; placeholder?: string; min?: number; max?: number; "aria-label"?: string }) {
  return (
    <div className="relative">
      <NumberInput value={value == null ? null : Math.round(value * 10000) / 100} onChange={(v) => onChange(v == null ? null : Math.round(v * 100) / 10000)} min={min} max={max} placeholder={placeholder} aria-label={ariaLabel} className="pr-7" />
      <span className="pointer-events-none absolute inset-y-0 right-2.5 grid place-items-center text-[12px] text-faint">%</span>
    </div>
  );
}

/** A list of short words (tags, tool names, suites) typed one by one; Enter or comma adds. */
export function TagInput({ value, onChange, placeholder, suggestions, "aria-label": ariaLabel }: { value: string[]; onChange: (v: string[]) => void; placeholder?: string; suggestions?: string[]; "aria-label"?: string }) {
  const [draft, setDraft] = useState("");
  const list = useId();
  const items = value ?? [];
  const add = (raw: string) => {
    const words = raw.split(",").map((w) => w.trim()).filter((w) => w && !items.includes(w));
    if (words.length) onChange([...items, ...words]);
    setDraft("");
  };
  return (
    <div className="flex min-h-8 flex-wrap items-center gap-1 rounded-lg border border-line bg-panel px-1.5 py-1 shadow-[var(--shadow-card)] focus-within:border-info focus-within:ring-3 focus-within:ring-info/15">
      {items.map((t) => (
        <span key={t} className="mono inline-flex min-h-6 max-w-full items-center gap-1 rounded-md bg-subtle py-0.5 pr-1 pl-2 text-[12px] [overflow-wrap:anywhere]">
          {t}
          <button type="button" onClick={() => onChange(items.filter((x) => x !== t))} className="grid h-4 w-4 shrink-0 place-items-center rounded text-faint hover:bg-line hover:text-fg" aria-label={`Remove ${t}`}><XIcon size={10} /></button>
        </span>
      ))}
      <input
        value={draft} list={suggestions?.length ? list : undefined} aria-label={ariaLabel} placeholder={items.length ? "" : placeholder}
        onChange={(e) => (e.target.value.endsWith(",") ? add(e.target.value) : setDraft(e.target.value))}
        onKeyDown={(e) => {
          if (e.key === "Enter") { e.preventDefault(); add(draft); }
          else if (e.key === "Backspace" && !draft && items.length) onChange(items.slice(0, -1));
        }}
        onBlur={() => draft && add(draft)}
        className="h-6 min-w-[8rem] flex-1 bg-transparent px-1 text-[13px] outline-none placeholder:text-faint"
      />
      {suggestions?.length ? <datalist id={list}>{suggestions.filter((s) => !items.includes(s)).map((s) => <option key={s} value={s} />)}</datalist> : null}
    </div>
  );
}

/** Field = value pairs (a record's fields, a filter); values typed as number / true / false when they look like one. */
export function KeyValueEditor({ value, onChange, keyLabel = "Field", valueLabel = "Value", addLabel = "Add field", minRows = 0 }: { value: Record<string, unknown> | null | undefined; onChange: (v: Record<string, unknown>) => void; keyLabel?: string; valueLabel?: string; addLabel?: string; minRows?: number }) {
  // Rows are kept locally so an empty or duplicate key while typing does not drop the row.
  const pad = (r: [string, string][]) => (r.length < minRows ? [...r, ...Array.from({ length: minRows - r.length }, () => ["", ""] as [string, string])] : r);
  const [rows, setRows] = useState<[string, string][]>(() => pad(Object.entries(value ?? {}).map(([k, v]) => [k, show(v)])));
  const last = useRef(JSON.stringify(value ?? {}));
  useEffect(() => {
    const s = JSON.stringify(value ?? {});
    if (s !== last.current) { last.current = s; setRows(pad(Object.entries(value ?? {}).map(([k, v]) => [k, show(v)]))); }
  }, [value]);
  const commit = (next: [string, string][]) => {
    setRows(next);
    const out = Object.fromEntries(next.filter(([k]) => k.trim()).map(([k, v]) => [k.trim(), typed(v)]));
    last.current = JSON.stringify(out);
    onChange(out);
  };
  return (
    <div className="space-y-1.5">
      {rows.map(([k, v], i) => (
        <div key={i} className="flex gap-1.5">
          <Input value={k} placeholder={keyLabel} aria-label={keyLabel} onChange={(e) => commit(rows.map((r, j) => (j === i ? [e.target.value, r[1]] : r)))} className="mono w-1/2" />
          <Input value={v} placeholder={valueLabel} aria-label={valueLabel} onChange={(e) => commit(rows.map((r, j) => (j === i ? [r[0], e.target.value] : r)))} />
          <IconButton label="Remove" onClick={() => commit(rows.filter((_, j) => j !== i))}><TrashIcon size={13} /></IconButton>
        </div>
      ))}
      <Button type="button" size="sm" variant="ghost" onClick={() => setRows([...rows, ["", ""]])}><PlusIcon size={12} /> {addLabel}</Button>
    </div>
  );
}

const show = (v: unknown) => (v === null ? "null" : typeof v === "object" ? JSON.stringify(v) : String(v));

export function IconButton({ label, onClick, children }: { label: string; onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" onClick={onClick} aria-label={label} title={label} className="grid h-8 w-8 shrink-0 place-items-center rounded-md text-faint hover:bg-subtle hover:text-fail">
      {children}
    </button>
  );
}

/** Text for one validation error location: ["assertions", 0, "tool"] → "assertions › 1 › tool". */
const locText = (loc: unknown[] | undefined) => (loc ?? []).filter((x) => x !== "body").map((x) => (typeof x === "number" ? String(x + 1) : String(x).replace(/_/g, " "))).join(" › ");

/** Validation problems placed on the lines of the YAML they are about. */
function problemsIn(text: string, data: any): Problem[] | undefined {
  if (!data || data.valid) return undefined;
  const errors: any[] = Array.isArray(data.errors) ? data.errors : [];
  if (!errors.length) {
    const message = tidyParseMessage(data.message ?? "Not valid YAML");
    const lines = linesOfMessage(data.message);
    return lines.length ? lines.map((line) => ({ line, message })) : [{ line: null, message }];
  }
  return errors.map((e) => ({
    line: lineOfPath(text, [...(e.loc ?? []), ...pathInMessage(e.msg)]),
    message: e.msg === "Field required" ? `${locText(e.loc)} is required` : `${locText(e.loc) || "definition"}: ${String(e.msg).replace(/^Value error, /, "")}`,
  }));
}

function ValidationList({ data }: { data: any }) {
  if (!data) return <p className="text-[12.5px] text-faint">Checking…</p>;
  if (data.valid) return <p className="flex items-center gap-1.5 text-[12.5px] font-medium text-pass"><CheckCircleIcon size={14} weight="fill" /> Ready to save</p>;
  const errors: any[] = Array.isArray(data.errors) ? data.errors : [];
  return (
    <div className="text-[12.5px] text-fail" role="status">
      <p className="flex items-center gap-1.5 font-medium"><WarningCircleIcon size={14} weight="fill" /> {errors.length ? `${errors.length} thing${errors.length > 1 ? "s" : ""} to fix` : tidyParseMessage(data.message)}</p>
      {errors.length > 0 && (
        <ul className="mt-1.5 space-y-1 pl-5">
          {errors.slice(0, 8).map((e, i) => (
            <li key={i} className="list-disc">{e.msg === "Field required" ? <><span className="text-fg">{locText(e.loc)}</span> is required</> : <><span className="text-fg">{locText(e.loc) || "definition"}</span>: {String(e.msg).replace(/^Value error, /, "")}</>}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

/**
 * Form and YAML side by side. The form is the default way in; the YAML it writes is shown live
 * and checked against the server (POST validatePath) as you type. "YAML" switches to editing the
 * text directly; going back to the form reads the text in again, so neither view loses changes.
 */
export function DefinitionEditor<T>({ value, onChange, render, yamlOf, validatePath, onSave, saving, saveLabel, saveError, actions, normalize }: {
  value: T;
  onChange: (v: T) => void;
  render: () => ReactNode;
  yamlOf: (v: T) => string;
  /** Gives raw YAML read from the text view the shape the form expects (lists, maps). */
  normalize?: (raw: any) => T;
  validatePath: string;
  onSave: (yaml: string) => void;
  saving?: boolean;
  saveLabel: string;
  saveError?: unknown;
  actions?: ReactNode;
}) {
  const [mode, setMode] = useState<"form" | "yaml">("form");
  const [text, setText] = useState("");
  const [switchError, setSwitchError] = useState<string | null>(null);
  const formYaml = yamlOf(value);
  const source = mode === "form" ? formYaml : text;
  const [debounced, setDebounced] = useState(source);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(source), 400);
    return () => clearTimeout(t);
  }, [source]);
  const check = useQuery({ queryKey: ["validate", validatePath, debounced], queryFn: () => post(validatePath, { yaml: debounced }), staleTime: Infinity, retry: false, placeholderData: (p) => p });
  const current = debounced === source ? check.data : undefined;

  async function switchTo(next: string) {
    setSwitchError(null);
    if (next === "yaml") { setText(formYaml); setMode("yaml"); return; }
    const r = await post(validatePath, { yaml: text }).catch((e) => ({ valid: false, message: e.message }));
    // An unfinished definition (no name yet, a check without its tool) still opens in the form;
    // what is missing shows on the right. Only text that is not YAML at all stays here.
    const read = r.valid ? r.definition : r.data;
    if (read) { onChange(normalize ? normalize(read) : read); setMode("form"); }
    else {
      const line = String(r.message ?? "").match(/line (\d+)/g)?.pop();
      setSwitchError(`The form can't read this text yet${line ? ` (problem near ${line})` : ""}. Fix the YAML, or undo your last change.`);
    }
  }

  return (
    <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-4 xl:grid-cols-[minmax(0,1.45fr)_minmax(0,1fr)]">
      <div className="min-w-0 rounded-xl border border-line bg-panel shadow-[var(--shadow-card)]">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 pt-3">
          <Tabs value={mode} onChange={switchTo} tabs={[{ id: "form", label: "Form" }, { id: "yaml", label: "YAML" }]} />
          <div className="mb-4 flex items-center gap-2">{actions}</div>
        </div>
        <div className="p-4">
          {switchError && <p className="mb-3 rounded-lg bg-fail/8 px-3 py-2 text-[12.5px] text-fail" role="alert">{switchError}</p>}
          {mode === "form" ? <div className="space-y-5">{render()}</div> : <CodeEditor rows={24} value={text} onChange={setText} aria-label="Definition YAML" problems={mode === "yaml" ? problemsIn(text, current) : undefined} />}
        </div>
      </div>
      <aside className="min-w-0 space-y-3 xl:sticky xl:top-4">
        <div className="rounded-xl border border-line bg-panel shadow-[var(--shadow-card)]">
          <div className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
            <ValidationList data={current} />
            <Button variant="primary" disabled={saving || !current?.valid} onClick={() => onSave(source)}>{saving ? "Saving…" : saveLabel}</Button>
          </div>
          {mode === "form" && (
            <details className="group">
              <summary className="cursor-pointer px-4 py-2.5 text-[12.5px] text-muted select-none hover:text-fg">Show the YAML this saves</summary>
              <pre className="mono max-h-[60vh] overflow-auto border-t border-line bg-subtle/50 px-4 py-3 text-[12px] leading-relaxed whitespace-pre">{formYaml}</pre>
            </details>
          )}
        </div>
        {saveError != null && <ErrorState error={saveError} />}
      </aside>
    </div>
  );
}
