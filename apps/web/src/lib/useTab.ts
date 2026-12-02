import { useCallback } from "react";
import { useSearchParams } from "react-router-dom";

/**
 * The open tab of a page, kept in the URL (`?tab=`) so Back, reload and a shared link return to
 * it. Switching tabs replaces the history entry instead of adding one. The first id is the
 * default and is left out of the URL; an unknown value falls back to it.
 */
export function useTab(ids: readonly string[], key = "tab"): [string, (id: string) => void] {
  const [params, setParams] = useSearchParams();
  const fallback = ids[0]!;
  const asked = params.get(key);
  const tab = asked && ids.includes(asked) ? asked : fallback;
  const set = useCallback(
    (id: string) =>
      setParams(
        (p) => {
          const next = new URLSearchParams(p);
          if (id === fallback) next.delete(key);
          else next.set(key, id);
          return next;
        },
        { replace: true },
      ),
    [setParams, fallback, key],
  );
  return [tab, set];
}

/** Sets or clears one URL parameter and keeps the others (the open tab among them). */
export function withParam(p: URLSearchParams, key: string, value: string | null) {
  const next = new URLSearchParams(p);
  if (value == null) next.delete(key);
  else next.set(key, value);
  return next;
}
