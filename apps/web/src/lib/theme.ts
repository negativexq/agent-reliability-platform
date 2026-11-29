import { useSyncExternalStore } from "react";

/**
 * Colour theme shared by the profile menu and Settings → Appearance.
 * "system" follows the operating system and updates live when it changes.
 * Stored per browser under `agentrel.theme`; with nothing stored the console starts dark.
 */
export type ThemeMode = "light" | "dark" | "system";

const KEY = "agentrel.theme";
const media = () => window.matchMedia?.("(prefers-color-scheme: dark)");
const listeners = new Set<() => void>();

const read = (): ThemeMode => {
  const v = localStorage.getItem(KEY);
  return v === "light" || v === "system" ? v : "dark";
};

const resolve = (mode: ThemeMode) => (mode === "system" ? media()?.matches ?? true : mode === "dark");

export function applyTheme() {
  document.documentElement.classList.toggle("dark", resolve(read()));
}

export function setTheme(mode: ThemeMode) {
  localStorage.setItem(KEY, mode);
  applyTheme();
  listeners.forEach((l) => l());
}

media()?.addEventListener("change", () => {
  if (read() === "system") {
    applyTheme();
    listeners.forEach((l) => l());
  }
});

const subscribe = (l: () => void) => {
  listeners.add(l);
  return () => listeners.delete(l);
};

/** Current mode and whether the page is dark right now. */
export function useTheme() {
  const mode = useSyncExternalStore(subscribe, read);
  const dark = useSyncExternalStore(subscribe, () => resolve(read()));
  return { mode, dark, setTheme };
}
