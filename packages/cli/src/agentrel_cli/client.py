"""Thin API client. Accepts any httpx-compatible client (tests pass FastAPI's TestClient)."""

import sys
import time
from datetime import UTC, datetime
from typing import Any

import httpx

TERMINAL_RUN = {"completed", "failed", "cancelled"}
SETTLED_DEPLOY = {"BLOCKED", "REVIEW_REQUIRED", "FAILED", "HEALTHY", "UNHEALTHY", "ROLLED_BACK", "SUPERSEDED"}


class ApiError(Exception):
    def __init__(self, status: int, body: Any):
        msg = body.get("error", {}).get("message") if isinstance(body, dict) else str(body)
        super().__init__(f"HTTP {status}: {msg}")
        self.status, self.body = status, body

    def details(self) -> list[str]:
        """The field errors of a validation failure, one line each: `security.category: ...`."""
        err = self.body.get("error", {}) if isinstance(self.body, dict) else {}
        items = err.get("details") if isinstance(err, dict) else None
        if not isinstance(items, list):
            return []
        lines = []
        for d in items:
            if isinstance(d, dict) and "msg" in d:
                where = ".".join(str(p) for p in d.get("loc") or []) or "(scenario)"
                lines.append(f"{where}: {d['msg']}")
        return lines


class Api:
    def __init__(self, http: httpx.Client, api_key: str | None = None, prefix: str = "/api/v1"):
        self.http, self.prefix = http, prefix
        self.key_ends_at: datetime | None = None
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    @classmethod
    def connect(cls, url: str, api_key: str, timeout: float = 30) -> "Api":
        return cls(httpx.Client(base_url=url, timeout=timeout), api_key)

    def request(self, method: str, path: str, **kw: Any) -> Any:
        r = self.http.request(method, self.prefix + path, headers=self.headers, **kw)
        for _ in range(
            3
        ):  # over the API's limit per key: nothing was done yet, and it says when to come back
            if r.status_code != 429 or not (after := r.headers.get("Retry-After", "")).isdigit():
                break
            time.sleep(min(int(after), 60))
            r = self.http.request(method, self.prefix + path, headers=self.headers, **kw)
        self._note_key_end(r)
        try:
            body = r.json()
        except ValueError:
            body = r.text
        if r.status_code >= 400:
            raise ApiError(r.status_code, body)
        return body

    def _note_key_end(self, r: httpx.Response) -> None:
        """Says once that the key ends soon: a pipeline's log is where whoever uses it looks."""
        said = getattr(r, "headers", {}).get("X-AgentRel-Key-Ends")
        if not said or self.key_ends_at:
            return
        try:
            self.key_ends_at = datetime.fromisoformat(said)
            days = (self.key_ends_at - datetime.now(UTC)).days
        except (ValueError, TypeError):
            return
        when = f"in {days} days" if days > 1 else "tomorrow" if days == 1 else "within a day"
        print(
            f"warning: this API key ends on {self.key_ends_at:%Y-%m-%d}, {when}: make a new one under "
            "Settings → API keys",
            file=sys.stderr,
        )

    def get(self, path: str, **kw: Any) -> Any:
        return self.request("GET", path, **kw)

    def post(self, path: str, json: Any = None, **kw: Any) -> Any:
        return self.request("POST", path, json=json, **kw)

    def put(self, path: str, json: Any = None) -> Any:
        return self.request("PUT", path, json=json)

    # ------------------------------------------------------------------ lookups
    def agent(self, slug: str) -> dict[str, Any]:
        for a in self.get("/agents"):
            if a["slug"] == slug:
                return self.get(f"/agents/{a['id']}")
        raise ApiError(404, f"agent '{slug}' not found")

    def agent_version(self, slug: str, version: str) -> dict[str, Any]:
        for v in self.agent(slug)["versions"]:
            if v["version"] == version:
                return v
        raise ApiError(404, f"version '{version}' of agent '{slug}' not found")

    def by_slug(self, path: str, slug: str, what: str) -> dict[str, Any]:
        for item in self.get(path):
            if item["slug"] == slug:
                return item
        raise ApiError(404, f"{what} '{slug}' not found")

    def wait_run(
        self, run_id: str, timeout_s: float = 600, poll_s: float = 1.0, on_poll: Any = None
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        while True:
            run = self.get(f"/evaluation-runs/{run_id}")
            if on_poll:
                on_poll(run)
            if run["status"] in TERMINAL_RUN:
                return run
            if time.monotonic() > deadline:
                raise TimeoutError(f"run {run_id} still {run['status']} after {timeout_s}s")
            time.sleep(poll_s)

    def wait_mutation_run(self, mr_id: str, timeout_s: float = 600, poll_s: float = 1.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        while True:
            mr = self.get(f"/mutation-runs/{mr_id}")
            if mr["status"] in ("completed", "failed"):
                return mr
            if time.monotonic() > deadline:
                raise TimeoutError(f"mutation run {mr_id} still {mr['status']} after {timeout_s}s")
            time.sleep(poll_s)

    def wait_deployment(
        self, dep_id: str, timeout_s: float = 300, poll_s: float = 1.0, on_poll: Any = None
    ) -> dict[str, Any]:
        """Waits until the deployment leaves the in-flight states: a gate outcome (BLOCKED,
        REVIEW_REQUIRED), FAILED, an observed health result, or DEPLOYED without observable
        health."""
        deadline = time.monotonic() + timeout_s
        while True:
            dep = self.get(f"/deployments/{dep_id}")
            if on_poll:
                on_poll(dep)
            st = dep["status"]
            # An automatic rollback is started in the same transaction that records UNHEALTHY
            # (the deployment then shows ROLLING_BACK), so UNHEALTHY itself is settled.
            settled = st in SETTLED_DEPLOY or (st == "DEPLOYED" and dep["health_status"] == "not_observable")
            if settled:
                return dep
            if time.monotonic() > deadline:
                raise TimeoutError(f"deployment {dep_id} still {st} after {timeout_s}s")
            time.sleep(poll_s)
