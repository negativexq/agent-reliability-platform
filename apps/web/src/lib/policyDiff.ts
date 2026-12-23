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

function flatten(v: unknown, path = "", out = new Map<string, string>()): Map<string, string> {
  if (v && typeof v === "object" && !Array.isArray(v)) {
    for (const [k, x] of Object.entries(v)) flatten(x, path ? `${path}.${k}` : k, out);
  } else if (v !== null && v !== undefined && !(Array.isArray(v) && v.length === 0)) {
    out.set(path, typeof v === "string" ? v : JSON.stringify(v)); // null and [] are "not set"
  }
  return out;
}
