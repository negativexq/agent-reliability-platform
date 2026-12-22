"""The console's part of the model proxy (ADR-0030): its key, and how it is doing."""

import re
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import uuid4

from agentrel_api.modules.model_proxy import service as model_proxy
from playwright.sync_api import expect

from tests.conftest import api_for


def test_the_proxys_key_and_its_status(admin_page, api, client):
    agent = api.post(
        "/agents", {"slug": "behind-proxy", "name": "Behind", "risk_level": "low", "agent_type": "rag"}
    )
    adapter = {"type": "http", "endpoint": "http://localhost:8100/invoke", "model_proxy": {}}
    api.post(f"/agents/{agent['id']}/versions", {"version": "1.0.0", "adapter_config": adapter})

    page = admin_page
    page.goto(f"/agents/{agent['id']}")
    expect(page.get_by_text("Never connected")).to_be_visible()

    page.goto("/settings?tab=keys")
    page.get_by_role("button", name="New API key").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_placeholder("ci-pipeline").fill("proxy key")
    dialog.get_by_role("button", name="Access").click()
    page.get_by_role("option", name="Only the model proxy of behind-proxy").click()
    dialog.get_by_role("button", name="Create key").click()
    expect(dialog.get_by_text(re.compile("^ar_"))).to_be_visible()
    key = re.search(r"ar_[\w-]+", dialog.inner_text())[0]
    dialog.get_by_role("button", name="I've copied it").click()
    expect(page.get_by_text("model proxy of behind-proxy only")).to_be_visible()

    record = {
        "sent_at": datetime.now(UTC).isoformat(),
        "kind": "generation",
        "path": "responses",
        "bytes": 10,
    }
    sent = [{**record, "id": str(uuid4()), "trace_id": "ab" * 16} for _ in range(3)]
    api_for(client, key).post(
        "/model-requests", {"instance": str(uuid4()), "holds_key": True, "requests": sent}
    )
    page.goto(f"/agents/{agent['id']}")
    expect(page.get_by_text("Running", exact=True)).to_be_visible()
    expect(page.get_by_text("3 requests in the last 24 hours, 0 with a planted secret.")).to_be_visible()
    with patch.object(model_proxy, "STATUS_OF", 2):
        page.reload()
        expect(page.get_by_text("The newest 2 requests in the last 24 hours")).to_be_visible()
