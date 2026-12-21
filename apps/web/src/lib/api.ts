// Typed fetch wrapper. The console signs in with a session cookie (ADR-0026): HttpOnly, so no
// script here can read it, and the browser sends it with `credentials: "include"`. Only the API's
// address is kept in localStorage.
export type Json = Record<string, unknown>;

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details?: unknown) {
    super(message);
  }
}

const BUILT_FOR = (import.meta.env.VITE_API_URL as string | undefined) ?? "http://localhost:8000";
// "same-origin": the server of the console passes /api on (infra/web.Dockerfile)
const DEFAULT_URL = BUILT_FOR === "same-origin" ? location.origin : BUILT_FOR;

// Earlier versions kept an API key here. Forget it: the session replaces it, and the key was
// revoked when the server moved to sessions.
localStorage.removeItem("agentrel.key");

export const config = {
  get url() {
    return localStorage.getItem("agentrel.url") || DEFAULT_URL;
  },
  setUrl(url: string) {
    localStorage.setItem("agentrel.url", url.trim().replace(/\/$/, ""));
  },
};

export async function api<T = any>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const headers: Record<string, string> = {};
  let body = init.body;
  if (init.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(init.json);
  }
  let res: Response;
  try {
    res = await fetch(`${config.url}/api/v1${path}`, { ...init, body, credentials: "include", headers: { ...headers, ...(init.headers as any) } });
  } catch {
    throw new ApiError(0, "network", `Cannot reach API at ${config.url}`);
  }
  const text = await res.text();
  const data = text ? safeJson(text) : null;
  if (!res.ok) {
    const err = (data as any)?.error;
    throw new ApiError(res.status, err?.code ?? "error", err?.message ?? res.statusText, err?.details);
  }
  return data as T;
}

function safeJson(t: string) {
  try {
    return JSON.parse(t);
  } catch {
    return t;
  }
}

export const post = <T = any>(path: string, json?: unknown) => api<T>(path, { method: "POST", json: json ?? {} });
export const put = <T = any>(path: string, json?: unknown) => api<T>(path, { method: "PUT", json });
