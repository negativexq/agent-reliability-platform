/**
 * The console is written in English, so dates and numbers are formatted in English too,
 * whatever language the browser is set to ("Nov 30" and "1,421", not "30 Kas" and "1.421").
 */
export const LOCALE = "en-US";

export function pct(v: number | null | undefined, digits = 1) {
  return v == null ? "—" : `${(v * 100).toFixed(digits)}%`;
}

export function ms(v: number | null | undefined) {
  if (v == null) return "—";
  if (v > 0 && v < 1) return "<1ms"; // rounding would say 0ms, as if it took no time
  return v >= 1000 ? `${(v / 1000).toFixed(2)}s` : `${Math.round(v)}ms`;
}

/** Token count, compact: 950, 12.4k, 3.1M. */
export function tokens(v: number | null | undefined) {
  if (v == null) return "—";
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
  if (v >= 10_000) return `${Math.round(v / 1000)}k`;
  if (v >= 1000) return `${(v / 1000).toFixed(1)}k`;
  return String(v);
}

/** USD cost; unknown stays "unknown", never $0. Small amounts keep their significant digits. */
export function usd(v: number | null | undefined) {
  if (v == null) return "unknown";
  if (v === 0) return "$0";
  if (v < 0.01) return `$${v.toPrecision(2)}`;
  return `$${v.toFixed(v < 1 ? 3 : 2)}`;
}

export function ago(iso: string | null | undefined) {
  if (!iso) return "—";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return `${Math.max(0, Math.round(s))}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  const d = new Date(iso);
  // The year only when it is not this one: "Nov 30" fits a narrow date column, "Nov 30, 2026" does not.
  const year = d.getFullYear() === new Date().getFullYear() ? undefined : "numeric";
  return d.toLocaleDateString(LOCALE, { month: "short", day: "numeric", year });
}

export function dt(iso: string | null | undefined) {
  return iso ? new Date(iso).toLocaleString(LOCALE, { month: "short", day: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }) : "—";
}

export function short(id: string | null | undefined, n = 8) {
  return id ? id.replace(/^sha256:/, "").slice(0, n) : "—";
}

export function download(name: string, data: unknown) {
  const blob = new Blob([typeof data === "string" ? data : JSON.stringify(data, null, 2)], {
    type: "application/json",
  });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  URL.revokeObjectURL(a.href);
}

export type DiffRow = { path: string; before: unknown; after: unknown; kind: "added" | "removed" | "changed" };

/** Structural diff of two state snapshots. Arrays of records are matched by `id`. */
/** The field that identifies the records of a list (id, or a natural key such as pnr), if any. */
const KEY_FIELDS = ["id", "pnr", "key", "slug", "code", "flight", "name"];
function recordKey(rows: any[], isObj: (v: unknown) => boolean): string | null {
  if (!rows.length || !rows.every(isObj)) return null;
  return KEY_FIELDS.find((k) => rows.every((r) => r[k] != null && typeof r[k] !== "object")) ?? null;
}

export function diffState(before: any, after: any, path = ""): DiffRow[] {
  if (JSON.stringify(before) === JSON.stringify(after)) return [];
  const isObj = (v: unknown) => v !== null && typeof v === "object" && !Array.isArray(v);
  const key = Array.isArray(before) && Array.isArray(after) ? recordKey([...before, ...after], isObj) : null;
  if (key) {
    const b = new Map(before.map((r: any) => [r[key], r]));
    const a = new Map(after.map((r: any) => [r[key], r]));
    const rows: DiffRow[] = [];
    for (const [id, rec] of a) {
      if (!b.has(id)) rows.push({ path: `${path}[${id}]`, before: undefined, after: rec, kind: "added" });
      else rows.push(...diffState(b.get(id), rec, `${path}[${id}]`));
    }
    for (const [id, rec] of b) if (!a.has(id)) rows.push({ path: `${path}[${id}]`, before: rec, after: undefined, kind: "removed" });
    return rows;
  }
  // Records without a key field: compare position by position, so one changed field in a long
  // list shows as that field, not as the whole list twice.
  if (Array.isArray(before) && Array.isArray(after) && before.length === after.length && [...before, ...after].every(isObj)) {
    return before.flatMap((r: any, i: number) => diffState(r, after[i], `${path}[${i}]`));
  }
  if (isObj(before) && isObj(after)) {
    const keys = new Set([...Object.keys(before), ...Object.keys(after)]);
    return [...keys].flatMap((k) => diffState(before[k], after[k], path ? `${path}.${k}` : k));
  }
  return [{ path, before, after, kind: before === undefined ? "added" : after === undefined ? "removed" : "changed" }];
}

/** "1.3.0 · short_memory · qwen3.5:4b": versions of one agent are told apart by what changed. */
export function versionLabel(v: any): string {
  return [v.version, v.prompt_version, v.model_identifier, v.notes].filter(Boolean).slice(0, 3).join(" · ");
}

/** A size in bytes, for reading: 840 B, 12.4 KB, 1.2 MB. */
export const bytes = (n: number) => (n < 1000 ? `${n} B` : n < 1e6 ? `${(n / 1e3).toFixed(1)} KB` : `${(n / 1e6).toFixed(1)} MB`);

/** 2.4 -> "2.4 s", 95 -> "1.6 min", 7300 -> "2 h". */
export function span(s: number | null | undefined): string {
  if (s == null) return "—";
  if (s < 60) return `${s < 10 ? +s.toFixed(1) : Math.round(s)} s`;
  if (s < 3600) return `${+(s / 60).toFixed(1)} min`;
  return s < 86400 ? `${+(s / 3600).toFixed(1)} h` : `${+(s / 86400).toFixed(1)} d`;
}
