"""An admin invites someone; the person opens the link, chooses a password and is signed in."""

from playwright.sync_api import expect

PASSWORD = "four unrelated words here"


def test_an_invited_person_joins_through_the_link(admin_page, open_as):
    page = admin_page
    page.goto("/settings?tab=members")
    page.get_by_role("button", name="Invite member").click()
    page.get_by_label("Email").fill("nur@agentrel.local")
    page.get_by_role("button", name="Create invite link").click()
    link = page.get_by_text("/accept#").inner_text().strip()
    page.get_by_role("button", name="I've copied it").click()
    expect(page.get_by_text("Invite as engineer, by admin@agentrel.local")).to_be_visible()

    # the person, in their own browser
    them = open_as(None)
    them.goto(link)
    expect(them.get_by_role("heading", name="Join the workspace")).to_be_visible()
    assert "#" not in them.url  # the token leaves the address bar at once
    expect(them.get_by_label("Email")).to_have_value("nur@agentrel.local")
    them.get_by_label("Password", exact=True).fill("too short")
    expect(them.get_by_text("At least 12 characters")).to_be_visible()
    them.get_by_label("Password", exact=True).fill(PASSWORD)
    them.get_by_label("Password again").fill(PASSWORD + "!")
    expect(them.get_by_text("The two passwords are not the same.")).to_be_visible()
    expect(them.get_by_role("button", name="Join and sign in")).to_be_disabled()
    them.get_by_label("Password again").fill(PASSWORD)
    them.get_by_role("button", name="Join and sign in").click()
    expect(them).to_have_url("/")
    assert them.evaluate("document.cookie") == ""  # signed in with the HttpOnly session

    them.goto(link)  # once only
    expect(them.get_by_role("heading", name="Link not valid")).to_be_visible()

    page.reload()
    expect(page.get_by_text("nur@agentrel.local")).to_be_visible()
    expect(page.get_by_text("Waiting to be opened")).to_have_count(0)
