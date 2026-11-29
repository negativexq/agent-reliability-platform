// Typed fetch wrapper. The API key lives in localStorage: the sign-in page stores it, Settings can change it.
export type Json = Record<string, unknown>;

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details?: unknown) {
    super(message);
  }
}

const DEFAULT_URL = (import.meta.env.VITE_API_URL as string | undefined) ?? "http://localhost:8000";

export const config = {
  get url() {
    return localStorage.getItem("agentrel.url") || DEFAULT_URL;
  },
  get key() {
    return localStorage.getItem("agentrel.key") || "";
  },
  save(url: string, key: string) {
    localStorage.setItem("agentrel.url", url);
    localStorage.setItem("agentrel.key", key);
  },
  signOut() {
    localStorage.removeItem("agentrel.key");
  },
};

export async function api<T = any>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const headers: Record<string, string> = { Authorization: `Bearer ${config.key}` };
  let body = init.body;
  if (init.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(init.json);
  }
  let res: Response;
  try {
    res = await fetch(`${config.url}/api/v1${path}`, { ...init, body, headers: { ...headers, ...(init.headers as any) } });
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
