# ADR-0026: The console signs in with a session cookie, not an API key in the browser

**Status:** accepted · **Date:** 2026-12-15

## Context

Signing in to the console exchanged an email and password for an ordinary API key named
"console sign-in", and the console kept it in `localStorage` and sent it as a bearer token. Any
script running in the console's origin (an XSS in any page, a compromised dependency) could
read that key and use it from anywhere, for as long as it stayed valid, which was until someone
signed out or revoked it by hand. An API key is the right credential for the CLI, CI and
exporters. It is the wrong one to leave in a browser.

## Decision

**The console holds a session, kept in an HttpOnly cookie that scripts cannot read.**

- `POST /api/v1/auth/sign-in` (email and password) and `POST /api/v1/auth/session` (an API key
  as bearer, for people who sign in with a key) open a session and set the cookie. Neither
  returns a credential in the body. The console stores nothing secret.
- The cookie `agentrel_session` holds a 256-bit random token; the database stores its SHA-256
  (`console_sessions`, migration 0034), like API keys. It is `HttpOnly`, `SameSite=Strict`,
  `Path=/api`, and `Secure` when the request came over HTTPS
  (`AGENTREL_SESSION_COOKIE_SECURE` forces it either way, for a TLS-terminating proxy).
- A session ends after **2 hours without use** (`AGENTREL_SESSION_IDLE_MINUTES`) or **12 hours
  after sign-in** (`AGENTREL_SESSION_MAX_HOURS`), whichever comes first, and at sign-out.
  `last_seen_at` is written at most once a minute, as for API keys.
- The role comes from the membership on every request, so a role change applies at once. A
  session opened with an API key ends when that key is revoked. Telemetry and gateway keys
  cannot open a session: they are not people.
- **Cross-site request forgery.** `SameSite=Strict` keeps the cookie off requests started by
  other sites. Sites on the same host with another port are the same site, though, so a
  request that changes something (any method but GET, HEAD and OPTIONS) and carries the cookie
  must also send an `Origin` that is either the API's own origin or one of
  `AGENTREL_CORS_ORIGINS`. Browsers always send `Origin` on those requests. Sign-in applies
  the same check when an `Origin` is present, so another site cannot sign a browser in to its
  own account.
- Bearer API keys work exactly as before. When a request carries both, the key wins.
- The migration revokes every active "console sign-in" key: the console no longer sends them,
  and they would otherwise stay valid in old browsers' storage.

## Consequences

- The console and the API must be the **same site** (same scheme and registrable domain; the
  port may differ, as `localhost:5173` and `localhost:8000` do). Serving both from one origin
  behind a reverse proxy is the simplest setup. Across sites the browser treats the cookie as
  third-party and drops it; the sign-in page says so instead of failing silently.
- CORS now allows credentials, for the origins in `AGENTREL_CORS_ORIGINS` only.
- Expired and revoked sessions of a user are deleted when that user next signs in.
- Not done: a list of a user's sessions with "sign out everywhere", and OIDC/SSO (not planned,
  decided 2026-12-04).
