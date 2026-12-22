"""What must hold before anything runs: production settings, ids in paths, characters that hide."""

import json

import pytest
from agentrel_api.core.config import Settings, UnsafeSettings, check_production
from agentrel_api.core.text import visible
from agentrel_api.modules.mcp.platform import _checked
from mcp.server.mcpserver.exceptions import ToolError

SAFE = {
    "environment": "production",
    "database_url": "postgresql+psycopg://app:7dK2vQ@db/agentrel",
    "bootstrap_admin_key": None,
    "bootstrap_reviewer_key": None,
    "bootstrap_admin_password": None,
    "cors_origins": "https://console.example",
}


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"database_url": "postgresql+psycopg://agentrel:agentrel@db/agentrel"}, "DATABASE_URL"),
        ({"bootstrap_admin_key": "ar_x"}, "BOOTSTRAP_ADMIN_KEY"),
        ({"bootstrap_admin_password": "x"}, "BOOTSTRAP_ADMIN_PASSWORD"),
        ({"session_cookie_secure": False}, "COOKIE_SECURE"),
        ({"cors_origins": "*"}, "CORS_ORIGINS"),
    ],
)
def test_production_does_not_start_on_development_values(change, says):
    check_production(Settings(**SAFE, _env_file=None))
    with pytest.raises(UnsafeSettings, match=says) as e:
        check_production(Settings(**{**SAFE, **change}, _env_file=None))
    assert "ar_x" not in str(e.value) and "agentrel:agentrel" not in str(e.value)
    check_production(Settings(**{**SAFE, **change, "environment": "development"}, _env_file=None))


@pytest.mark.parametrize(
    "path",
    [
        "/findings/../agents",
        "/findings/x?y=/acknowledge",
        "/findings/x#/a",
        "/findings/%2e%2e/a",
        "/findings/a%2Fb",
        "/sessions/..",
        "/sessions/%2E%2E",
        "/findings//a",
        "/findings/a b",
        "/findings/a\\b",
        "",
    ],
)
def test_an_id_cannot_change_the_route(path):
    with pytest.raises(ToolError, match="not found"):
        _checked(path)


def test_ids_that_are_ids():
    for path in (
        "/findings/0b0e-1/acknowledge",
        "/incidents/INC-4",
        "/monitors/my_shop.v2",
        "/sessions/a%2Fb%20c",
    ):
        assert _checked(path) == path


def test_hidden_characters_are_written_out():
    hidden = "ok\u200b\U000e0049\u202e"
    assert visible(hidden) == "ok\\u{200b}\\u{e0049}\\u{202e}"
    assert visible("a\U000e0148\ufe01\u3164") == "a\\u{e0148}\\u{fe01}\\u{3164}"
    assert visible("❤️") == "❤️"
    body = json.dumps({"a": hidden, "tr": "İade ığ 👍"}, ensure_ascii=False, indent=1)
    shown = visible(body, as_json=True)
    assert "\u200b" not in shown and "\U000e0049" not in shown and "İade ığ 👍" in shown
    assert json.loads(shown) == json.loads(body)  # still the same data
