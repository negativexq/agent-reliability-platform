"""The audit log's integrity in the console: signed up to where, and what a change looks like."""

from agentrel_api.core.config import get_settings
from agentrel_api.core.db import get_engine
from playwright.sync_api import expect
from sqlalchemy import text

SEED = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="  # a fixed test seed: 32 bytes 0..31


def test_the_log_is_checked_and_a_change_in_the_database_shows(admin_page, api, monkeypatch):
    monkeypatch.setattr(get_settings(), "attestation_key", SEED)
    for i in range(4):
        api.post("/agents", {"slug": f"a{i}", "name": f"a{i}", "risk_level": "low", "agent_type": "rag"})
    api.post("/audit-chain/checkpoints")
    total = api.get("/audit-chain")["entries"]
    page = admin_page
    page.goto("/audit")
    panel = page.get_by_role("region", name="Integrity of the audit log")
    expect(panel.get_by_text(f"{total} entries, each bound")).to_be_visible()
    expect(panel.get_by_text(f"Signed up to entry {total}")).to_be_visible()
    panel.get_by_role("button", name="Check the log").click()
    expect(panel.get_by_text("nothing was changed")).to_be_visible()

    with get_engine().begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(
            text(
                "UPDATE audit_events SET actor = 'nobody@x.test' WHERE id = "
                "(SELECT event_id FROM audit_chain WHERE seq = 2)"
            )
        )
    panel.get_by_role("button", name="Check again").click()
    expect(panel.get_by_text("The log was changed: 1 problem")).to_be_visible()
    expect(panel.get_by_text("Entry 2 is not what was written")).to_be_visible()

    page.get_by_role("row").filter(has_text="agent.create").first.click()
    expect(page.get_by_text(f"Entry {total}", exact=True)).to_be_visible()
