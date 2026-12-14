import { MoonIcon as Moon, PulseIcon as Activity, SunIcon as Sun } from "@phosphor-icons/react";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { HalftoneScene, type Phase } from "../components/HalftoneScene";
import { config } from "../lib/api";
import { useTheme } from "../lib/theme";

/**
 * Sign-in page. Its own two-ink world, like a halftone print: a temple portico at dusk printed in
 * cream dots on teal fills the screen, and the form sits on a cream sheet laid over the open sky.
 * Dark mode prints the same scene at night. The scene reacts to signing in: a beam while the
 * server checks, ink flooding up on success, a glitch on a wrong password.
 * Email and password, or an existing API key, open a session (POST /auth/sign-in, /auth/session):
 * the server sets an HttpOnly cookie and the console keeps nothing secret (ADR-0026). In dev
 * builds the demo account from .env is filled in.
 */

const INKS = {
  light: { field: "oklch(0.4 0.055 220)", glyph: "oklch(0.92 0.065 95)", sheet: "oklch(0.95 0.04 95)", ink: "oklch(0.29 0.05 225)", accent: "oklch(0.46 0.075 215)", shadow: "oklch(0.24 0.045 225)", danger: "oklch(0.48 0.17 30)" },
  dark: { field: "oklch(0.2 0.035 232)", glyph: "oklch(0.78 0.06 90)", sheet: "oklch(0.24 0.035 228)", ink: "oklch(0.93 0.04 95)", accent: "oklch(0.74 0.08 200)", shadow: "oklch(0.13 0.03 232)", danger: "oklch(0.76 0.13 30)" },
};

const DEMO = import.meta.env.DEV
  ? { email: (import.meta.env.VITE_DEMO_EMAIL as string | undefined) ?? "", password: (import.meta.env.VITE_DEMO_PASSWORD as string | undefined) ?? "" }
  : { email: "", password: "" };

/** Only same-app paths: never send the user to another origin after sign-in. */
const safeNext = (next: string | null) => (next && next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/login") ? next : "/");

const field =
  "h-11 w-full rounded-[3px] border-[1.5px] border-[var(--ink)]/70 bg-[var(--sheet)] px-3 text-[15px] text-[var(--ink)] placeholder:text-[var(--ink)]/40 transition-colors hover:border-[var(--ink)] focus:border-[var(--ink)] focus:outline-2 focus:outline-offset-2 focus:outline-[var(--accent)]";
const label = "mb-1.5 block text-[13px] font-medium";

/** Printer's crop marks just outside the sheet's corners. */
function CropMarks({ color }: { color: string }) {
  const corner = "pointer-events-none absolute h-3 w-3";
  const line = { borderColor: color };
  return (
    <>
      <span aria-hidden className={`${corner} -top-6 -left-6 border-r border-b`} style={line} />
      <span aria-hidden className={`${corner} -top-6 -right-6 border-b border-l`} style={line} />
      <span aria-hidden className={`${corner} -bottom-6 -left-6 border-t border-r`} style={line} />
      <span aria-hidden className={`${corner} -right-6 -bottom-6 border-t border-l`} style={line} />
    </>
  );
}

function useWide() {
  const [wide, setWide] = useState(() => window.matchMedia("(min-width: 900px)").matches);
  useEffect(() => {
    const m = window.matchMedia("(min-width: 900px)");
    const on = () => setWide(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  return wide;
}

export function LoginPage() {
  const wide = useWide();
  const { dark, setTheme } = useTheme();
  const c = dark ? INKS.dark : INKS.light;
  const nav = useNavigate();
  const qc = useQueryClient();
  const [params] = useSearchParams();
  const [mode, setMode] = useState<"password" | "key">("password");
  const [email, setEmail] = useState(DEMO.email);
  const [password, setPassword] = useState(DEMO.password);
  const [apiKey, setApiKey] = useState("");
  const [show, setShow] = useState(false);
  const [url, setUrl] = useState(config.url);
  const [editUrl, setEditUrl] = useState(false);
  const [busy, setBusy] = useState(false);
  const [phase, setPhase] = useState<Phase>("idle");
  const [error, setError] = useState<string | null>(null);
  const demoFilled = mode === "password" && !!DEMO.email && email === DEMO.email && password === DEMO.password;
  const host = url.replace(/^https?:\/\//, "").replace(/\/$/, "");

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setPhase("busy");
    setError(null);
    const base = url.trim().replace(/\/$/, "");
    try {
      const res =
        mode === "password"
          ? await fetch(`${base}/api/v1/auth/sign-in`, {
              method: "POST",
              credentials: "include",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ email: email.trim(), password }),
            })
          : await fetch(`${base}/api/v1/auth/session`, {
              method: "POST",
              credentials: "include",
              headers: { Authorization: `Bearer ${apiKey.trim()}` },
            });
      const body = await res.json().catch(() => null);
      if (!res.ok) {
        if (mode === "key" && res.status === 401) throw new Error("This key was rejected. It may be revoked or mistyped.");
        throw new Error(body?.error?.message ?? `The server answered ${res.status}.`);
      }
      // The cookie is HttpOnly, so ask the server whether the browser kept it. Browsers drop it
      // when the console and the API are on different sites.
      const check = await fetch(`${base}/api/v1/me`, { credentials: "include" });
      if (!check.ok) throw new Error(`Signed in, but this browser did not keep the session for ${base.replace(/^https?:\/\//, "")}. Serve the console from the same site as the API.`);
      config.setUrl(base);
      setApiKey("");
      qc.clear();
      // Let the ink flood the print before the console takes over.
      setPhase("granted");
      if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches) await new Promise((r) => setTimeout(r, 650));
      nav(safeNext(params.get("next")), { replace: true });
    } catch (err) {
      setError(err instanceof TypeError ? `Can't reach the server at ${host}. Check that the API is running.` : (err as Error).message);
      setBusy(false);
      setPhase("denied");
      setTimeout(() => setPhase((p) => (p === "denied" ? "idle" : p)), 600);
    }
  }

  return (
    <div
      className="relative min-h-dvh overflow-hidden text-[var(--ink)]"
      style={{ background: c.field, "--accent": c.accent, "--sheet": c.sheet, "--ink": c.ink, "--shadow": c.shadow, "--danger": c.danger } as React.CSSProperties}
    >
      {/* Fixed to the viewport, so the print never moves or re-renders when the form changes height. */}
      <HalftoneScene
        ink={c.field}
        paper={c.glyph}
        phase={phase}
        anchor={wide ? 0.5 : 0.78}
        className={wide ? "fixed inset-0 h-dvh w-full" : "fixed inset-x-0 top-0 h-[62svh] w-full"}
      />

      <div className="relative flex min-h-dvh items-end justify-center px-4 pt-[40svh] pb-4 min-[900px]:items-start min-[900px]:justify-end min-[900px]:px-10 min-[900px]:pt-[max(2.5rem,12vh)] min-[900px]:pb-10 min-[1200px]:pr-[8vw]">
      <main className="relative w-full max-w-[460px] rounded-[4px] border-[1.5px] border-[var(--ink)] bg-[var(--sheet)] px-6 py-7 shadow-[10px_10px_0_0_var(--shadow)] sm:px-10 sm:py-9">
        <CropMarks color={c.glyph} />
        <div className="flex items-center gap-2.5">
          <span className="grid h-8 w-8 place-items-center rounded-[4px] bg-[var(--ink)] text-[var(--sheet)]">
            <Activity size={17} weight="bold" />
          </span>
          <span className="text-[15px] font-semibold tracking-tight">AgentReliability</span>
          <button
            type="button"
            onClick={() => setTheme(dark ? "light" : "dark")}
            aria-label={dark ? "Switch to light mode" : "Switch to dark mode"}
            title={dark ? "Light mode" : "Dark mode"}
            className="ml-auto grid h-9 w-9 place-items-center rounded-[3px] text-[var(--ink)]/75 hover:bg-[var(--ink)]/10 hover:text-[var(--ink)]"
          >
            {dark ? <Sun size={18} /> : <Moon size={18} />}
          </button>
        </div>

        <div className="w-full pt-8 pb-6">
          <h1 className="text-[48px] leading-[1] font-semibold tracking-[-0.04em]">Sign in</h1>
          <p className="mt-3 text-[15px] leading-relaxed text-[var(--ink)]/75">
            Release control for your agents: evaluations, policies and the evidence behind every ship decision.
          </p>

          <form onSubmit={submit} className="mt-8 space-y-4" noValidate={false}>
            {mode === "password" ? (
              <>
                <div>
                  <label htmlFor="email" className={label}>Email</label>
                  <input id="email" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} className={field} spellCheck={false} />
                </div>
                <div>
                  <label htmlFor="password" className={label}>Password</label>
                  <div className="relative">
                    <input id="password" type={show ? "text" : "password"} autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} className={`${field} pr-16`} />
                    <button type="button" onClick={() => setShow((v) => !v)} className="absolute inset-y-0 right-1.5 my-1.5 rounded-[3px] px-2.5 text-[13px] font-medium text-[var(--ink)]/70 hover:bg-[var(--ink)]/8 hover:text-[var(--ink)]">
                      {show ? "Hide" : "Show"}
                    </button>
                  </div>
                </div>
                {demoFilled && (
                  <p className="border-l-2 border-[var(--accent)] pl-3 text-[13px] leading-snug text-[var(--ink)]/75">
                    The demo admin account is filled in. Press Sign in to look around.
                  </p>
                )}
              </>
            ) : (
              <div>
                <label htmlFor="apikey" className={label}>API key</label>
                <input id="apikey" required value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="ar_…" className={`${field} font-mono text-[13.5px]`} spellCheck={false} autoComplete="off" />
                <p className="mt-1.5 text-[12.5px] text-[var(--ink)]/65">A workspace admin creates keys under Settings, API keys.</p>
              </div>
            )}

            <div className="text-[13px] text-[var(--ink)]/70">
              {editUrl ? (
                <div>
                  <label htmlFor="server" className={label}>Server</label>
                  <input id="server" value={url} onChange={(e) => setUrl(e.target.value)} className={`${field} font-mono text-[13.5px]`} spellCheck={false} placeholder="http://localhost:8000" />
                </div>
              ) : (
                <>Server <span className="font-mono text-[var(--ink)]">{host}</span>{" "}
                  <button type="button" onClick={() => setEditUrl(true)} className="font-medium text-[var(--ink)] underline decoration-[var(--ink)]/30 underline-offset-[3px] hover:decoration-[var(--ink)]">Change</button>
                </>
              )}
            </div>

            <div aria-live="polite">
              {error && <p role="alert" className="rounded-[3px] bg-[var(--danger)]/12 px-3 py-2 text-[13.5px] font-medium text-[var(--danger)]">{error}</p>}
            </div>

            <button
              type="submit"
              disabled={busy}
              className="h-11 w-full rounded-[3px] bg-[var(--ink)] text-[15px] font-semibold text-[var(--sheet)] transition-[background-color,transform] hover:bg-[var(--accent)] active:translate-y-px disabled:opacity-70 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
            >
              {busy ? "Signing in…" : "Sign in"}
            </button>
            <button
              type="button"
              onClick={() => { setMode((m) => (m === "password" ? "key" : "password")); setError(null); }}
              className="w-full py-1 text-center text-[13.5px] font-medium text-[var(--ink)]/75 hover:text-[var(--ink)]"
            >
              {mode === "password" ? "Use an API key instead" : "Use email and password instead"}
            </button>
          </form>
        </div>

        <p className="border-t border-[var(--ink)]/20 pt-4 text-[12.5px] leading-snug text-[var(--ink)]/60">
          Signing in starts a session in this browser. It ends when you sign out, or after a while without use.
        </p>
      </main>
      </div>
    </div>
  );
}
