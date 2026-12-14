"""Browser tests of the console against the real API (ADR-0002 database, in-process worker).

The console is built once per session and served from the same origin as an in-process API
server on a free port, so the browser talks to the API the way it does in production, without
CORS setup. Data is arranged through the API and the worker, as the integration tests do; the
assertions are what a person sees and does in the console.

Needs the `browser` dependency group and Chromium:
    uv sync --group browser && uv run playwright install chromium
Set E2E_WEB_DIST to reuse a console build (CI builds it in an earlier step).
"""

import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api", reason="browser tests need `uv sync --group browser`")

from tests.conftest import ADMIN, REVIEWER  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.integration, pytest.mark.browser]


@pytest.fixture(scope="session")
def web_dist():
    if dist := os.environ.get("E2E_WEB_DIST"):  # CI builds the console in an earlier step
        yield Path(dist).resolve()
        return
    if shutil.which("npx") is None:
        pytest.skip("node is not installed")
    out = Path(tempfile.mkdtemp(prefix="agentrel-web-"))
    subprocess.run(
        ["npx", "vite", "build", "--outDir", str(out), "--emptyOutDir", "--logLevel", "error"],
        cwd=ROOT / "apps/web",
        check=True,
    )
    yield out
    shutil.rmtree(out, ignore_errors=True)


def _same_origin(api_app, dist: Path):
    """API under /api and /health, the console's files elsewhere (index.html for app routes)."""
    from starlette.responses import FileResponse

    dist = dist.resolve()  # a temp dir may be a symlink (/var -> /private/var on macOS)
    index = dist / "index.html"

    async def app(scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] == "lifespan" or path.startswith("/api/") or path == "/health":
            return await api_app(scope, receive, send)
        file = (dist / path.lstrip("/")).resolve()
        ok = file.is_file() and dist in file.parents
        return await FileResponse(file if ok else index)(scope, receive, send)

    return app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def console_url(web_dist, migrated):
    import uvicorn
    from agentrel_api.main import app

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(_same_origin(app, web_dist), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("console server did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(10)


@pytest.fixture(scope="package")
def browser_session():
    """Closed when the browser tests end: while it is open, Playwright keeps an event loop
    running on the main thread, which would break later tests that call `asyncio.run`."""
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


def _context(browser_session, console_url, key: str | None):
    """A browser context pointed at the test server; with a key, signed in the way the console's
    "Use an API key" does it: the key opens a session and the browser keeps only the HttpOnly
    cookie (ADR-0026)."""
    import httpx

    ctx = browser_session.new_context(base_url=console_url, viewport={"width": 1280, "height": 900})
    ctx.add_init_script(f"localStorage.setItem('agentrel.url', {console_url!r});")
    ctx.set_default_timeout(15_000)
    if key:
        r = httpx.post(f"{console_url}/api/v1/auth/session", headers={"Authorization": f"Bearer {key}"})
        r.raise_for_status()
        ctx.add_cookies(
            [
                {
                    "name": "agentrel_session",
                    "value": r.cookies["agentrel_session"],
                    "domain": "127.0.0.1",
                    "path": "/api",
                    "httpOnly": True,
                    "sameSite": "Strict",
                }
            ]
        )
    return ctx


@pytest.fixture
def open_as(browser_session, console_url, db):
    """`open_as(key)` gives a page signed in with that API key (None: signed out). Each page has
    its own browser context, so two people can be signed in at once."""
    contexts = []
    errors: list[str] = []

    def make(key: str | None = ADMIN):
        ctx = _context(browser_session, console_url, key)
        contexts.append(ctx)
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        return page

    yield make
    for ctx in contexts:
        ctx.close()
    assert errors == [], errors  # an uncaught error in the console fails the test


@pytest.fixture
def admin_page(open_as):
    return open_as(ADMIN)


@pytest.fixture
def reviewer_page(open_as):
    return open_as(REVIEWER)


class _ThreadedWorker:
    """Playwright's sync API keeps an event loop running on the test's thread, and the worker
    runs agent calls with `asyncio.run`: it drains on a thread of its own."""

    def __init__(self, inner):
        self.inner = inner

    def drain(self, timeout_s: float = 60) -> None:
        failure: list[BaseException] = []

        def run() -> None:
            try:
                self.inner.drain(timeout_s)
            except BaseException as exc:  # noqa: BLE001 - re-raised on the test's thread
                failure.append(exc)

        t = threading.Thread(target=run)
        t.start()
        t.join(timeout_s + 5)
        if failure:
            raise failure[0]

    def __getattr__(self, name):
        return getattr(self.inner, name)


@pytest.fixture
def worker(db):
    from agentrel_api.modules.evaluations import service
    from agentrel_api.workers.runner import Worker

    from tests.support.demo import DemoRouter

    service.adapter_transport = DemoRouter()
    yield _ThreadedWorker(Worker(concurrency=1, worker_id="test-worker"))
    service.adapter_transport = None
