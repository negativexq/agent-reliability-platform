/**
 * Where in a block-YAML text a validation error points. The server answers with a path
 * (`["checks", 2, "tool"]`); this finds the line of the deepest part of that path that the text
 * spells out, so the editor can mark it. Segments it cannot find (a union member's name, a value
 * written inline) are skipped, so the mark lands on the nearest enclosing key.
 */

const indentOf = (s: string) => s.length - s.trimStart().length;
const blank = (s: string) => !s.trim() || s.trimStart().startsWith("#");
const keyRe = (key: string) => new RegExp(`^(?:"${escape(key)}"|'${escape(key)}'|${escape(key)})\\s*:(\\s|$)`);
function escape(s: string) {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** 1-based line of `path` in `text`, or null when not even its first key is there. */
export function lineOfPath(text: string, path: readonly unknown[]): number | null {
  // A list item's first key sits on the dash line; blanking the dash lets it be found as a key.
  const lines = text.split("\n");
  let start = 0;
  let end = lines.length;
  let found: number | null = null;
  for (const seg of path) {
    if (seg === "body") continue;
    const inner = blockIndent(lines, start, end);
    if (inner === null) break;
    if (typeof seg === "number") {
      let n = -1;
      let at = -1;
      for (let i = start; i < end; i++) {
        if (blank((lines[i] ?? "")) || indentOf((lines[i] ?? "")) !== inner) continue;
        const t = (lines[i] ?? "").trimStart();
        if (t === "-" || t.startsWith("- ")) n++;
        if (n === seg) { at = i; break; }
      }
      if (at < 0) continue;
      found = at;
      lines[at] = (lines[at] ?? "").replace(/^(\s*)-/, "$1 ");
      start = at;
      end = blockEnd(lines, at + 1, end, inner);
    } else {
      const re = keyRe(String(seg));
      let at = -1;
      for (let i = start; i < end; i++) {
        if (!blank((lines[i] ?? "")) && indentOf((lines[i] ?? "")) === inner && re.test((lines[i] ?? "").trimStart())) { at = i; break; }
      }
      if (at < 0) continue;
      found = at;
      const own = indentOf(lines[at] ?? "");
      start = at + 1;
      end = blockEnd(lines, at + 1, end, own, true);
    }
  }
  return found === null ? null : found + 1;
}

function blockIndent(lines: string[], start: number, end: number): number | null {
  for (let i = start; i < end; i++) if (!blank((lines[i] ?? ""))) return indentOf((lines[i] ?? ""));
  return null;
}

/** Where a block that opened under `parentIndent` ends. A key's list may sit at the key's own
 * indent (`checks:` then `- …`), so for a key those dash lines still belong to it. */
function blockEnd(lines: string[], from: number, limit: number, parentIndent: number, key = false) {
  for (let i = from; i < limit; i++) {
    if (blank((lines[i] ?? ""))) continue;
    const ind = indentOf((lines[i] ?? ""));
    const dash = /^-(\s|$)/.test((lines[i] ?? "").trimStart());
    if (ind < parentIndent || (ind === parentIndent && !(key && dash))) return i;
  }
  return limit;
}

/** The lines a YAML parse error names, in order and once each: PyYAML names where the
 * construct opened ("while parsing a flow mapping … line 20") and where it broke ("line 21"). */
export function linesOfMessage(message: unknown): number[] {
  const all = [...String(message ?? "").matchAll(/line (\d+)/g)].map((m) => Number(m[1]));
  return [...new Set(all)];
}

/** A parse error without PyYAML's `in "<unicode string>"` source notes. */
export function tidyParseMessage(message: unknown): string {
  return String(message ?? "").replace(/\s*in "<unicode string>",/g, "").trim();
}

/**
 * The fields a message names before its text ("side_effect_count: expected: Input should be…"):
 * a check's errors come back at the check (`["assertions", 0]`) with the rest of the path in the
 * message, so those names extend the path. Dotted names split, numbers become list indexes.
 */
export function pathInMessage(message: unknown): (string | number)[] {
  const out: (string | number)[] = [];
  const parts = String(message ?? "").replace(/^Value error, /, "").split(": ");
  for (const part of parts.slice(0, -1)) {
    if (!/^[A-Za-z_][\w.]*$/.test(part)) break;
    for (const seg of part.split(".")) out.push(/^\d+$/.test(seg) ? Number(seg) : seg);
  }
  return out;
}

