"""Test configuration.

Integration tests use a real PostgreSQL database (`agentrel_test` on the compose Postgres,
port 5433). They are skipped automatically when Postgres is unreachable.
"""

import os

TEST_DB = os.environ.get(
    "AGENTREL_TEST_DATABASE_URL",
    "postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_test",
)
os.environ["AGENTREL_DATABASE_URL"] = TEST_DB
os.environ["AGENTREL_BOOTSTRAP_ADMIN_KEY"] = "ar_test_admin_key_000000000000000000000000000000"
os.environ["AGENTREL_BOOTSTRAP_REVIEWER_KEY"] = "ar_test_reviewer_key_0000000000000000000000000"
os.environ["AGENTREL_BOOTSTRAP_ADMIN_PASSWORD"] = "test-admin-password"
os.environ["AGENTREL_ALLOWED_AGENT_HOSTS"] = "localhost,127.0.0.1"
os.environ["AGENTREL_LOG_LEVEL"] = "WARNING"
# Shared key of the demo tool gateway and the strict demo backend (test-only value).
os.environ["CS_GATEWAY_TOKEN_KEY"] = "test-gateway-token-key-0000000000"
# The demo agent's credential at the standalone tool gateway, ADR-0021 (test-only value).
os.environ["CS_GATEWAY_AGENT_KEY"] = "test-gateway-agent-key-0000000000"
# The demo gateway's client secret at the demo helpdesk MCP server (test-only value).
os.environ["CS_HELPDESK_CLIENT_SECRET"] = "test-helpdesk-client-secret-00000"

import pytest  # noqa: E402
from psycopg.errors import DeadlockDetected  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402

ADMIN = os.environ["AGENTREL_BOOTSTRAP_ADMIN_KEY"]
REVIEWER = os.environ["AGENTREL_BOOTSTRAP_REVIEWER_KEY"]


def _db_available() -> bool:
    url = make_url(TEST_DB)
    try:
        eng = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
        with eng.connect() as c:
            exists = c.execute(
                text("SELECT 1 FROM pg_database WHERE datname=:n"), {"n": url.database}
            ).scalar()
            if not exists:
                c.execute(text(f'CREATE DATABASE "{url.database}"'))
        eng.dispose()
        return True
    except Exception:
        return False


DB_OK = _db_available()


@pytest.fixture(scope="session")
def migrated():
    if not DB_OK:
        pytest.skip("PostgreSQL not reachable (run `make db`)")
    from alembic import command
    from alembic.config import Config

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = Config(os.path.join(root, "alembic.ini"))
    cfg.attributes["database_url"] = TEST_DB
    # Tests truncate when they start, so the last test of the previous session left its rows; a
    # downgrade restoring an older constraint can trip over them (two revisions of one check).
    eng = create_engine(TEST_DB)
    with eng.begin() as c:
        tables = c.execute(
            text(
                "SELECT tablename FROM pg_tables"
                " WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
            )
        ).scalars()
        if names := ", ".join(f'"{t}"' for t in tables):
            c.execute(text(f"TRUNCATE {names} CASCADE"))
    eng.dispose()
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    return True


@pytest.fixture
def db(migrated):
    """Clean database with seeded identities. TRUNCATE does not fire row triggers."""
    from agentrel_api.core.db import get_engine
    from agentrel_api.models import Base
    from agentrel_api.seed import seed

    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    for attempt in range(5):
        try:
            with get_engine().begin() as c:
                c.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
            break
        except OperationalError as exc:
            # a page the previous browser test left open may still be asking for something
            if attempt == 4 or not isinstance(exc.orig, DeadlockDetected):
                raise
    seed()
    yield


@pytest.fixture
def client(db):
    from agentrel_api.main import app
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        yield c


def api_for(client, key=ADMIN):
    from agentrel_cli.client import Api

    return Api(client, key)


@pytest.fixture
def api(client):
    return api_for(client)


@pytest.fixture
def reviewer_api(client):
    return api_for(client, REVIEWER)


@pytest.fixture
def worker(db):
    """In-process worker whose agent calls are routed to the in-process demo apps."""
    from agentrel_api.modules.evaluations import service
    from agentrel_api.workers.runner import Worker

    from tests.support.demo import DemoRouter

    service.adapter_transport = DemoRouter()
    w = Worker(concurrency=1, worker_id="test-worker")
    yield w
    service.adapter_transport = None


@pytest.fixture
def fake_llm():
    """Routes model provider calls to an in-process OpenAI-compatible fake."""
    from agentrel_api.modules.llm import providers

    from tests.support.fake_llm import FakeLLM

    fake = FakeLLM()
    providers.provider_transport = fake
    yield fake
    providers.provider_transport = None
