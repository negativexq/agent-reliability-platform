"""The alert setup dialogs do not open on an error the user has not made: a problem shows once
its field was changed, or when Add is pressed, and Add sends nothing while one is left."""

from playwright.sync_api import expect


def test_the_channel_dialog_shows_a_problem_only_after_the_user_acts(admin_page, api):
    page = admin_page
    page.goto("/alerts")
    page.get_by_role("button", name="Add channel").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("heading", name="Add alert channel")).to_be_visible()
    expect(dialog.get_by_role("alert")).to_have_count(0)  # nothing done yet, nothing wrong yet

    dialog.get_by_role("button", name="Add channel").click()  # pressing Add says what is missing
    expect(dialog.get_by_role("alert")).to_have_text("Give the channel a name.")

    dialog.get_by_placeholder("Ops alerts").fill("Ops webhook")
    expect(dialog.get_by_role("alert")).to_have_text("Enter the receiver's URL.")
    dialog.get_by_placeholder("https://alerts.example.com/agentrel").fill("http://127.0.0.1:9/hook")
    expect(dialog.get_by_role("alert")).to_have_count(0)
    dialog.get_by_role("button", name="Add channel").click()
    expect(dialog).to_have_count(0)
    assert [c["slug"] for c in api.get("/alert-channels")["items"]] == ["ops-webhook"]


def test_a_problem_shows_under_the_field_the_user_changed(admin_page):
    page = admin_page
    page.goto("/alerts")
    page.get_by_role("button", name="Add channel").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("radio", name="Slack").click()  # choosing a type is not a mistake
    expect(dialog.get_by_role("alert")).to_have_count(0)
    dialog.get_by_placeholder("secret:SLACK_OPS").fill("https://hooks.slack.com/x")
    expect(dialog.get_by_role("alert")).to_have_text(
        "The Slack webhook must be a reference such as secret:SLACK_OPS."
    )
