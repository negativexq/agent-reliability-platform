/**
 * YAML/JSON editor: line numbers, highlighting, Tab indentation and validation problems marked
 * on their line. CodeMirror loads on first use; until then (and if it cannot load) the same text
 * is a plain textarea, so the field is usable at once.
 */
import { Component, lazy, type ReactNode, Suspense, useId, useLayoutEffect, useRef, useState } from "react";
import { cx, Textarea } from "./ui";

export type Problem = { line: number | null; message: string };

export type CodeEditorProps = {
  value: string;
  onChange?: (value: string) => void;
  /** "text": no highlighting (JSON Lines, CSV). */
  language?: "yaml" | "json" | "text";
  /** Height before the text grows it. */
  rows?: number;
  /** Past this the editor scrolls, e.g. "60vh" in a dialog. Unset: it grows with the text. */
  maxHeight?: string;
  readOnly?: boolean;
  placeholder?: string;
  problems?: Problem[];
  "aria-label"?: string;
  className?: string;
};

const Impl = lazy(() => import("./CodeEditorImpl"));

class Fallback extends Component<{ children: ReactNode; fallback: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

export function CodeEditor(props: CodeEditorProps) {
  const { value, onChange, rows = 12, readOnly, placeholder, className } = props;
  const box = useRef<HTMLDivElement>(null);
  const labelId = useId();
  const [labelledBy, setLabelledBy] = useState<string | undefined>();

  // Forms here put a <label> right before the field (<div><Label/><field/></div>). A label can't
  // point at the editor with htmlFor, so name the editor by it and let a click on it focus the text.
  useLayoutEffect(() => {
    if (props["aria-label"]) return;
    const label = labelBefore(box.current);
    if (!(label instanceof HTMLLabelElement)) return;
    if (!label.id) label.id = labelId;
    setLabelledBy(label.id);
    const focus = () => box.current?.querySelector<HTMLElement>(".cm-content, textarea")?.focus();
    label.addEventListener("click", focus);
    return () => label.removeEventListener("click", focus);
  }, [props["aria-label"], labelId]);

  const plain = (
    <Textarea
      code rows={rows} value={value} readOnly={readOnly} placeholder={placeholder}
      onChange={(e) => onChange?.(e.target.value)} aria-label={props["aria-label"]} aria-labelledby={labelledBy}
      className="border-0 shadow-none focus:ring-0"
    />
  );
  return (
    <div
      ref={box}
      className={cx(
        "code-editor min-w-0 overflow-hidden rounded-lg border border-line bg-panel shadow-[var(--shadow-card)] transition-colors hover:border-line-strong focus-within:border-info focus-within:ring-3 focus-within:ring-info/15",
        problems(props) && "border-fail/60",
        className,
      )}
    >
      <Fallback fallback={plain}>
        <Suspense fallback={plain}>
          <Impl {...props} labelledBy={labelledBy} />
        </Suspense>
      </Fallback>
    </div>
  );
}

const problems = (p: CodeEditorProps) => (p.problems ?? []).some((x) => x.line);

/** The <label> right before the editor, or before the wrapper the editor opens (a field that
 * puts a hint under the editor wraps both in a <div>). */
function labelBefore(el: HTMLElement | null): Element | null | undefined {
  if (el?.previousElementSibling instanceof HTMLLabelElement) return el.previousElementSibling;
  const parent = el?.parentElement;
  return parent && parent.firstElementChild === el ? parent.previousElementSibling : null;
}
