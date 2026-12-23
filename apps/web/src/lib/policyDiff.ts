export type Change = { path: string; before?: string; after?: string };

/** Every value that differs between two policy definitions, by its path in the YAML. It compares
 *  the whole definition, so a rule this console does not know how to show is listed too. */
export function definitionChanges(before: unknown, after: unknown): Change[] {
  const a = flatten(before), b = flatten(after);
  return [...new Set([...a.keys(), ...b.keys()])]
    .filter((k) => a.get(k) !== b.get(k))
    .sort()
    .map((path) => ({ path, before: a.get(path), after: b.get(path) }));
}

/** The same for a test, where a list of objects (its assertions, faults, steps) is compared entry by entry:
 *  one line per entry taken out or put in, without the fields that are not set. */
export function testChanges(before: Record<string, unknown>, after: Record<string, unknown>): Change[] {
  const a = { ...before }, b = { ...after }, out: Change[] = [];
  for (const key of new Set([...Object.keys(a), ...Object.keys(b)])) {
    const x = a[key] ?? [], y = b[key] ?? [];
    if (!entries(x) || !entries(y) || !(x.length + y.length)) continue;
    delete a[key];
    delete b[key];
    const was = x.map(entry), is = y.map(entry), rest = [...is];
    const gone = was.filter((e) => { const i = rest.indexOf(e); if (i >= 0) rest.splice(i, 1); return i < 0; });
    out.push(...gone.map((e) => ({ path: key, before: e })), ...rest.map((e) => ({ path: key, after: e })));
    if (!gone.length && !rest.length && was.join("\n") !== is.join("\n")) out.push({ path: key, before: "the same entries", after: "in another order" });
  }
  return [...out, ...definitionChanges(a, b)];
}

const entries = (v: unknown): v is object[] => Array.isArray(v) && v.every((x) => x && typeof x === "object" && !Array.isArray(x));
const entry = (v: object) => [...flatten(v)].sort(([a], [b]) => (a === "type" ? -1 : b === "type" ? 1 : a < b ? -1 : 1)).map(([k, x]) => `${k}: ${x}`).join(", ");

function flatten(v: unknown, path = "", out = new Map<string, string>()): Map<string, string> {
  if (v && typeof v === "object" && !Array.isArray(v)) {
    for (const [k, x] of Object.entries(v)) flatten(x, path ? `${path}.${k}` : k, out);
  } else if (v !== null && v !== undefined && !(Array.isArray(v) && v.length === 0)) {
    out.set(path, typeof v === "string" ? v : JSON.stringify(v)); // null and [] are "not set"
  }
  return out;
}
