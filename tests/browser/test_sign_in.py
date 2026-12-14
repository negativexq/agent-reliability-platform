"""Signing in opens a session the console's scripts cannot read; signing out ends it (ADR-0026)."""

import httpx
from playwright.sync_api import expect

from tests.conftest import ADMIN


def _session_cookie(page):
    cookies = [c for c in page.context.cookies() if c["name"] == "agentrel_session"]
    assert len(cookies) == 1
    return cookies[0]


def test_sign_in_with_a_password_keeps_only_an_httponly_cookie_and_sign_out_ends_it(open_as, console_url):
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

    cookie = _session_cookie(page)
    assert cookie["httpOnly"] and cookie["sameSite"] == "Strict" and cookie["path"] == "/api"
    # nothing a script in the page could steal
    assert page.evaluate("document.cookie") == ""
    stored = page.evaluate("JSON.stringify(Object.assign({}, localStorage, sessionStorage))")
    assert cookie["value"] not in stored and "ar_" not in stored

    page.goto("/settings?tab=account")
    expect(page.get_by_text("Email and password")).to_be_visible()

    page.get_by_role("button", name="Account menu for", exact=False).click()
    page.get_by_role("menuitem", name="Sign out").click()
    expect(page).to_have_url("/login")
    # a copy of the cookie taken before sign-out no longer works
    me = httpx.get(f"{console_url}/api/v1/me", cookies={"agentrel_session": cookie["value"]})
    assert me.status_code == 401


def test_sign_in_with_an_api_key_does_not_keep_the_key(open_as):
    page = open_as(None)
    page.add_init_script("localStorage.setItem('agentrel.key', 'ar_left_by_an_old_console')")
    page.goto("/login")
    page.get_by_role("button", name="Use an API key instead").click()
    page.get_by_label("API key").fill(ADMIN)
    page.get_by_role("button", name="Sign in").click()
    expect(page).to_have_url("/")
    _session_cookie(page)
    stored = page.evaluate("JSON.stringify(Object.assign({}, localStorage, sessionStorage))")
    assert ADMIN not in stored
    assert "agentrel.key" not in stored  # a key an older console left behind is forgotten
    page.goto("/settings?tab=keys")
    expect(page.get_by_text("your session")).to_be_visible()
