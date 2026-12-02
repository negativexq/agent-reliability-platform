/**
 * CodeMirror 6 behind <CodeEditor>. Loaded on first use only (see CodeEditor.tsx), so pages
 * without an editor never download it. Colours come from the console's CSS variables, so the
 * editor follows the light/dark theme without a second theme.
 */
import { defaultKeymap, history, historyKeymap, indentWithTab } from "@codemirror/commands";
import { json, jsonParseLinter } from "@codemirror/lang-json";
import { yaml } from "@codemirror/lang-yaml";
import { bracketMatching, HighlightStyle, indentOnInput, indentUnit, syntaxHighlighting } from "@codemirror/language";
import { type Diagnostic, linter, lintGutter, setDiagnostics } from "@codemirror/lint";
import { Compartment, EditorState } from "@codemirror/state";
import { drawSelection, EditorView, highlightActiveLine, highlightActiveLineGutter, keymap, lineNumbers, placeholder as placeholderExt } from "@codemirror/view";
import { tags as t } from "@lezer/highlight";
import { useEffect, useRef } from "react";
import type { CodeEditorProps, Problem } from "./CodeEditor";

const highlight = HighlightStyle.define([
  { tag: [t.propertyName, t.definition(t.propertyName)], color: "var(--info)" },
  { tag: [t.string, t.special(t.string), t.content], color: "var(--fg)" },
  { tag: [t.number, t.bool, t.null, t.atom, t.keyword], color: "var(--warn)" },
  { tag: [t.comment, t.lineComment, t.blockComment], color: "var(--faint)", fontStyle: "italic" },
  { tag: [t.punctuation, t.separator, t.squareBracket, t.brace, t.meta, t.typeName, t.labelName], color: "var(--muted)" },
  { tag: t.invalid, color: "var(--fail)" },
]);

const theme = EditorView.theme({
  "&": { fontSize: "12.5px", backgroundColor: "transparent", color: "var(--fg)" },
  "&.cm-focused": { outline: "none" },
  ".cm-scroller": { fontFamily: "var(--font-mono)", lineHeight: "1.6", maxHeight: "var(--cm-max)", overflow: "auto" },
  // The empty part of a short text is still the editor: clicking it puts the cursor there.
  ".cm-content": { padding: "6px 0", caretColor: "var(--fg)", minHeight: "var(--cm-min)" },
  ".cm-line": { padding: "0 10px 0 6px" },
  ".cm-gutters": { backgroundColor: "transparent", color: "var(--faint)", border: "none", borderRight: "1px solid var(--line)" },
  ".cm-lineNumbers .cm-gutterElement": { padding: "0 6px 0 10px", minWidth: "32px" },
  ".cm-activeLine": { backgroundColor: "color-mix(in oklab, var(--fg) 4%, transparent)" },
  ".cm-activeLineGutter": { backgroundColor: "transparent", color: "var(--muted)" },
  "&.cm-focused .cm-cursor": { borderLeftColor: "var(--fg)" },
  ".cm-selectionBackground, &.cm-focused .cm-selectionBackground, ::selection": { backgroundColor: "color-mix(in oklab, var(--info) 28%, transparent) !important" },
  ".cm-matchingBracket": { backgroundColor: "color-mix(in oklab, var(--info) 18%, transparent)", outline: "none" },
  ".cm-placeholder": { color: "var(--faint)" },
  ".cm-lintRange-error": { backgroundImage: "none", textDecoration: "underline wavy var(--fail)", textUnderlineOffset: "3px" },
  ".cm-gutter-lint": { width: "12px" },
  ".cm-gutter-lint .cm-gutterElement": { padding: "0", display: "flex", alignItems: "center", justifyContent: "center" },
  ".cm-lint-marker": { width: "6px", height: "6px", borderRadius: "50%" },
  ".cm-lint-marker-error": { content: "none", backgroundColor: "var(--fail)" },
  ".cm-tooltip": { backgroundColor: "var(--panel)", color: "var(--fg)", border: "1px solid var(--line-strong)", borderRadius: "8px", boxShadow: "var(--shadow-card)" },
  ".cm-tooltip-lint": { padding: "2px 0" },
  ".cm-diagnostic": { fontFamily: "var(--font-sans)", fontSize: "12.5px", padding: "4px 10px" },
  ".cm-diagnostic-error": { borderLeft: "3px solid var(--fail)" },
});

/** The diagnostics a set of problems makes in this document: each marks its whole line. */
function diagnostics(state: EditorState, problems: Problem[] | undefined): Diagnostic[] {
  const out: Diagnostic[] = [];
  for (const p of problems ?? []) {
    if (!p.line || p.line < 1 || p.line > state.doc.lines) continue;
    const line = state.doc.line(p.line);
    const from = line.from + (line.text.length - line.text.trimStart().length);
    out.push({ from, to: Math.max(from, line.to), severity: "error", message: p.message });
  }
  return out;
}

/** JSON parse errors; an empty field is not one (it means "not set"). */
const parseJson = jsonParseLinter();
const jsonLint = (view: EditorView) => (view.state.doc.toString().trim() ? parseJson(view) : []);

function nameAttrs(ariaLabel?: string, labelledBy?: string) {
  const attrs: Record<string, string> = { "aria-multiline": "true", spellcheck: "false", autocapitalize: "off", autocorrect: "off" };
  if (ariaLabel) attrs["aria-label"] = ariaLabel;
  else if (labelledBy) attrs["aria-labelledby"] = labelledBy;
  return EditorView.contentAttributes.of(attrs);
}

export default function CodeEditorImpl({ value, onChange, language = "yaml", rows = 12, maxHeight, readOnly, placeholder, problems, labelledBy, "aria-label": ariaLabel, className }: CodeEditorProps & { labelledBy?: string }) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const change = useRef(onChange);
  change.current = onChange;
  const editable = useRef(new Compartment());
  const named = useRef(new Compartment());

  useEffect(() => {
    const v = new EditorView({
      parent: host.current!,
      state: EditorState.create({
        doc: value,
        extensions: [
          lineNumbers(), highlightActiveLineGutter(), highlightActiveLine(), drawSelection(), history(), indentOnInput(), bracketMatching(),
          indentUnit.of("  "), EditorState.tabSize.of(2),
          // Tab indents; Escape then Tab leaves the editor (CodeMirror's own focus escape).
          keymap.of([...defaultKeymap, ...historyKeymap, indentWithTab]),
          language === "json" ? [json(), linter(jsonLint, { delay: 300 })] : language === "yaml" ? yaml() : [],
          // Long lines (descriptions, messages) wrap, as they did in the text area.
          EditorView.lineWrapping,
          syntaxHighlighting(highlight), lintGutter(), theme,
          named.current.of(nameAttrs(ariaLabel, labelledBy)),
          editable.current.of([EditorState.readOnly.of(!!readOnly), EditorView.editable.of(!readOnly)]),
          placeholder ? placeholderExt(placeholder) : [],
          EditorView.updateListener.of((u) => { if (u.docChanged) change.current?.(u.state.doc.toString()); }),
        ],
      }),
    });
    view.current = v;
    return () => { v.destroy(); view.current = null; };
    // The editor is built once; value, problems and read-only are synced by the effects below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [language]);

  // A value set from outside (a reset, a file picked, the form's YAML) replaces the text; the
  // editor's own edits come back equal and are left alone, so the cursor stays where it is.
  useEffect(() => {
    const v = view.current;
    if (v && v.state.doc.toString() !== value) v.dispatch({ changes: { from: 0, to: v.state.doc.length, insert: value } });
  }, [value]);

  useEffect(() => {
    const v = view.current;
    if (v) v.dispatch(setDiagnostics(v.state, diagnostics(v.state, problems)));
  }, [problems, value]);

  // The label is found after the editor is built (see CodeEditor), so its name is set again then.
  useEffect(() => {
    view.current?.dispatch({ effects: named.current.reconfigure(nameAttrs(ariaLabel, labelledBy)) });
  }, [ariaLabel, labelledBy]);

  useEffect(() => {
    view.current?.dispatch({ effects: editable.current.reconfigure([EditorState.readOnly.of(!!readOnly), EditorView.editable.of(!readOnly)]) });
  }, [readOnly]);

  const minHeight = `calc(${rows} * 1.6em + 12px)`;
  return (
    <div
      ref={host}
      className={className}
      style={{ ["--cm-min" as string]: minHeight, ["--cm-max" as string]: maxHeight ?? "none" }}
    />
  );
}
