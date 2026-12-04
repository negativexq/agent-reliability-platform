"""Signing in creates an API key for this browser; signing out revokes it."""

import pytest
from agentrel_cli.client import ApiError
from playwright.sync_api import expect


def test_sign_in_with_a_password_and_sign_out_revokes_the_key(open_as, api):
    page = open_as(None)
    page.goto("/findings")
    expect(page).to_have_url("/login?next=%2Ffindings")
    page.get_by_label("Email").fill("admin@agentrel.local")
    page.get_by_label("Password").fill("wrong-password")
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("alert")).to_be_visible()  # refused, still on the sign-in page
    page.get_by_label("Password").fill("test-admin-password")
    page.get_by_role("button", name="Sign in").click()
    expect(page).to_have_url("/findings")  # back where the person was going
    expect(page.get_by_role("heading", name="Findings")).to_be_visible()

    key = page.evaluate("localStorage.getItem('agentrel.key')")
    assert key and key.startswith("ar_")
    page.get_by_role("button", name="Account menu for", exact=False).click()
    page.get_by_role("menuitem", name="Sign out").click()
    expect(page).to_have_url("/login")
    from agentrel_cli.client import Api

    with pytest.raises(ApiError, match="401"):
        Api(api.http, key).get("/me")  # the browser's key no longer works
