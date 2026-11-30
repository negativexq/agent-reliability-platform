/**
 * Minimal YAML writer for the definitions the console builds from forms (scenarios, policies,
 * judges). Output is plain block YAML that PyYAML's safe loader reads back to the same value:
 * strings are quoted (JSON-style, which is valid YAML) whenever they could be read as anything
 * else, short scalar lists and small flat records are written inline.
 */

type Value = unknown;

const PLAIN = /^[A-Za-z0-9_./@()À-ɏİıŞşĞğ][^:#\n]*$/;
const RESERVED = /^(true|false|yes|no|on|off|null|~|y|n)$/i;
const NUMBERISH = /^[-+]?(\d[\d_]*(\.\d*)?|\.\d+)([eE][-+]?\d+)?$|^0x[0-9a-f]+$|^[-+]?\.(inf|nan)$/i;

function scalar(v: Value): string {
  if (v === null || v === undefined) return "null";
  if (typeof v === "boolean") return v ? "true" : "false";
  if (typeof v === "number") return Number.isFinite(v) ? String(v) : "null";
  const s = String(v);
  const plain = PLAIN.test(s) && !RESERVED.test(s) && !NUMBERISH.test(s) && s.trim() === s && !s.includes(": ") && !s.includes(" #") && !/[[\]{},&*!|>'"%`]/.test(s);
  return plain ? s : JSON.stringify(s);
}

const isScalar = (v: Value) => v === null || typeof v !== "object";
const isRecord = (v: Value): v is Record<string, Value> => !!v && typeof v === "object" && !Array.isArray(v);

/** Inline form for short scalar lists and small flat records: [a, b] / {min: 0.9}. */
function inline(v: Value): string | null {
  if (Array.isArray(v) && v.every(isScalar)) {
    const s = `[${v.map(scalar).join(", ")}]`;
    return s.length <= 72 ? s : null;
  }
  if (isRecord(v) && Object.values(v).every(isScalar) && Object.keys(v).length <= 6) {
    const s = `{${Object.entries(v).map(([k, x]) => `${scalar(k)}: ${scalar(x)}`).join(", ")}}`;
    return s.length <= 72 ? s : null;
  }
  return null;
}

function block(v: Value, indent: number): string[] {
  const pad = " ".repeat(indent);
  if (Array.isArray(v)) {
    if (!v.length) return [`${pad}[]`];
    return v.flatMap((item) => {
      if (isScalar(item)) return [`${pad}- ${multiline(item, indent + 2) ?? scalar(item)}`];
      const one = inline(item);
      if (one && !isRecord(item)) return [`${pad}- ${one}`];
      const lines = block(item, indent + 2);
      return [`${pad}- ${(lines[0] ?? "").trimStart()}`, ...lines.slice(1)];
    });
  }
  if (isRecord(v)) {
    const entries = Object.entries(v);
    if (!entries.length) return [`${pad}{}`];
    return entries.flatMap(([k, x]) => {
      const key = `${pad}${scalar(k)}:`;
      if (isScalar(x)) return [`${key} ${multiline(x, indent + 2) ?? scalar(x)}`];
      const one = inline(x);
      if (one) return [`${key} ${one}`];
      return [key, ...block(x, Array.isArray(x) ? indent : indent + 2)];
    });
  }
  return [`${pad}${scalar(v)}`];
}

/** Long or multi-line text as a literal block (|), which keeps it readable. */
function multiline(v: Value, indent: number): string | null {
  if (typeof v !== "string" || !v.includes("\n") || /^\s|\s$/.test(v) || v.includes("\r")) return null;
  const pad = " ".repeat(indent);
  return `|-\n${v.split("\n").map((l) => (l ? pad + l : "")).join("\n")}`;
}

export function toYaml(v: Value): string {
  return `${block(v, 0).join("\n")}\n`;
}

/** In `prune` defaults: keep this value exactly as written (test data, evaluator parameters). */
export const KEEP = "\u0000keep";
/** Like KEEP, but an empty list or map is kept too (it can differ from a non-empty default). */
export const RAW = "\u0000raw";

/**
 * Drops what a definition does not need to say: nulls, empty strings, lists and maps, and values
 * equal to the schema default given in `defaults` (same shape as the value; lists use their
 * first element as the default for every item). KEEP and RAW keep a value as written; under the
 * key "*" they apply to every key the defaults do not name.
 */
export function prune(v: Value, defaults?: Value): Value {
  if (defaults === RAW) return v;
  if (defaults === KEEP) return v === undefined || (v && typeof v === "object" && !Object.keys(v).length) ? undefined : v;
  if (Array.isArray(v)) {
    const d = Array.isArray(defaults) ? defaults[0] : undefined;
    const items = v.map((x) => prune(x, d)).filter((x) => x !== undefined);
    return items.length ? items : undefined;
  }
  if (isRecord(v)) {
    const out: Record<string, Value> = {};
    for (const [k, x] of Object.entries(v)) {
      const d = isRecord(defaults) ? (k in defaults ? defaults[k] : defaults["*"]) : undefined;
      if (d !== undefined && isScalar(d) && x === d) continue;
      // An explicit null differs from a non-null default ("no minimum" against "minimum 0.8").
      if (x === null && d !== undefined && d !== null && d !== KEEP && d !== RAW && isScalar(d)) { out[k] = null; continue; }
      const p = prune(x, d);
      if (p === undefined) continue;
      out[k] = p;
    }
    return Object.keys(out).length ? out : undefined;
  }
  if (v === null || v === undefined || v === "") return undefined;
  return v;
}

/** Text typed in a form field to the value it means: numbers, true/false and null are typed. */
export function typed(s: string): Value {
  const t = s.trim();
  if (t === "") return "";
  if (t === "true" || t === "false") return t === "true";
  if (t === "null") return null;
  if (/^-?\d+(\.\d+)?$/.test(t)) return Number(t);
  if (/^[[{]/.test(t)) {
    try { return JSON.parse(t); } catch { /* not JSON: keep the text */ }
  }
  return s;
}
