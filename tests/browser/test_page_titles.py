"""Every page says in the browser's tab which one it is (WCAG 2.4.2)."""

import re

from playwright.sync_api import expect


def test_every_page_of_the_menu_has_its_own_title(admin_page):
    page = admin_page
    page.goto("/")
    expect(page.get_by_role("link", name="Agents", exact=True).first).to_be_visible()
    links = page.locator("aside a[href^='/'], nav a[href^='/']").evaluate_all(
        "all => all.map(a => a.getAttribute('href'))"
    )
    paths = list(dict.fromkeys(links))
    assert len(paths) > 20
    titles = {}
    for path in paths:
        page.goto(path)
        heading = page.locator("h1").first
        expect(heading).not_to_be_empty()
        name = heading.evaluate("h => h.innerText.trim().split('\\n')[0]")
        expect(page).to_have_title(f"{name} · AgentReliability")
        titles.setdefault(page.title(), []).append(path)
    assert [t for t in titles.values() if len(t) > 1] == []

    page.goto("/no-such-page")
    expect(page).to_have_title(re.compile("not found|no page", re.IGNORECASE))
    page.get_by_role("link", name="Agents", exact=True).first.click()  # without a reload
    expect(page).to_have_title("Agents · AgentReliability")
