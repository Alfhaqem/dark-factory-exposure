"""Reviewer dashboard checks for Exposure stage 2 (browser, Playwright + Chromium).

    BASE_URL=http://127.0.0.1:PORT python -m pytest -q review/stage-2/test_dashboard_reviewer.py

Screenshots are written to review/stage-2/screens/ at 390 px and 1280 px for visual review.
"""
import os
import pathlib
import re
import uuid

import httpx
import pytest
from playwright.sync_api import sync_playwright

BASE = os.environ["BASE_URL"].rstrip("/")
SCREENS = pathlib.Path(__file__).resolve().parent / "screens"
FEED, SCANNER, OPS = "feed-token", "scanner-token", "ops-token"
T1 = "team-token-t1"
TID = "[data-testid='{}']"
WIDTHS = [390, 1280]


def api(method, path, token=None, body=None):
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.request(method, BASE + path, headers=headers, json=body, timeout=5)


@pytest.fixture(scope="module", autouse=True)
def seeded():
    fleet = {"teams": [{"team_id": "t1", "token": T1}],
             "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                              "windows": [0]},
                             {"deployment_id": "d2", "team_id": "t1", "criticality": 5,
                              "windows": [0, 3]}],
             "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}
    assert httpx.post(BASE + "/_test/reset", json=fleet, timeout=10).status_code == 204
    for eco, v in (("wren", "1.0.0"), ("wren", "1.1.0"), ("heron", "2.0"), ("crane", "1.0-1")):
        assert api("POST", "/releases", FEED, {"ecosystem": eco, "package": "libz",
                                              "version": v, "day": 0}).status_code == 201
    assert api("POST", "/advisories", FEED, {"advisory_id": "A1", "ecosystem": "wren",
               "package": "libz", "ranges": [{"introduced": None, "fixed": "1.1.0"}],
               "severity": 95, "likelihood": 100, "day": 0}).status_code == 201
    assert api("POST", "/advisories", FEED, {"advisory_id": "A2", "ecosystem": "heron",
               "package": "libz", "ranges": [{"introduced": None, "fixed": "2.1"}],
               "severity": 50, "likelihood": 100, "day": 0}).status_code == 201
    assert api("POST", "/advisories/A2/exploited", FEED, {"day": 0}).status_code == 200
    assert api("POST", "/deployments/d1/scans", SCANNER, {"day": 0, "packages": [
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "heron", "package": "libz", "version": "2.0"}]}).status_code == 200
    assert api("POST", "/deployments/d2/scans", SCANNER, {"day": 0, "packages": [
        {"ecosystem": "crane", "package": "libz", "version": "1.0-1"}]}).status_code == 200
    yield


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def new_page(browser, width, origins):
    ctx = browser.new_context(viewport={"width": width, "height": 900})
    page = ctx.new_page()
    page.on("request", lambda r: origins.append(r.url))
    page.on("dialog", lambda d: d.dismiss())
    return ctx, page


def open_as(page, token):
    page.goto(BASE + "/dashboard")
    page.fill(TID.format("dashboard-token"), token)
    page.click(TID.format("dashboard-open"))
    page.locator(f"{TID.format('summary-day')}, {TID.format('dashboard-error')}").first \
        .wait_for(timeout=5000)


@pytest.mark.parametrize("width", WIDTHS)
def test_dashboard_is_served_without_a_token_and_loads_nothing_external(browser, width):
    r = httpx.get(BASE + "/dashboard", timeout=5)
    assert r.status_code == 200 and "text/html" in r.headers.get("content-type", "")
    assert not re.search(r"(src|href)\s*=\s*[\"']?(https?:)?//", r.text), "external reference"
    assert "@import" not in r.text
    origins = []
    ctx, page = new_page(browser, width, origins)
    page.goto(BASE + "/dashboard")
    page.wait_for_load_state("networkidle")
    ctx.close()
    external = [u for u in origins if not u.startswith(BASE) and not u.startswith("data:")]
    assert external == [], external


@pytest.mark.parametrize("width", WIDTHS)
def test_before_open_no_summary_or_exposure_is_visible(browser, width):
    ctx, page = new_page(browser, width, [])
    page.goto(BASE + "/dashboard")
    for sel in ("[data-testid^='summary-']", "[data-testid^='exposure-']"):
        for i in range(page.locator(sel).count()):
            assert not page.locator(sel).nth(i).is_visible(), sel
    ctx.close()


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("token", [T1, "nonsense"])
def test_non_ops_token_shows_error_and_no_fleet(browser, width, token):
    ctx, page = new_page(browser, width, [])
    open_as(page, token)
    assert page.locator(TID.format("dashboard-error")).is_visible()
    assert page.locator(TID.format("dashboard-error")).inner_text().strip() != ""
    for i in range(page.locator("[data-testid^='summary-']").count()):
        assert not page.locator("[data-testid^='summary-']").nth(i).is_visible()
    for i in range(page.locator("[data-testid^='exposure-']").count()):
        assert not page.locator("[data-testid^='exposure-']").nth(i).is_visible()
    ctx.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_ops_token_shows_summary_matching_api(browser, width):
    summary = api("GET", "/summary", OPS).json()
    ctx, page = new_page(browser, width, [])
    open_as(page, OPS)
    for name in ("day", "open-exposures", "overdue", "exploited-open", "risk"):
        key = name.replace("-", "_")
        text = page.locator(TID.format(f"summary-{name}")).inner_text().strip()
        assert text == str(summary[key]), (name, text)
    page.screenshot(path=str(SCREENS / f"dashboard-{width}-open.png"), full_page=True)
    assert page.evaluate("document.documentElement.scrollWidth") <= width, "horizontal scroll"
    ctx.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_ecosystem_select_options_and_filtering(browser, width):
    ctx, page = new_page(browser, width, [])
    open_as(page, OPS)
    sel = page.locator(TID.format("exposures-ecosystem"))
    values = sel.locator("option").evaluate_all("els => els.map(e => e.value)")
    assert values == ["", "plain", "wren", "heron", "crane"], values
    rows = lambda: page.locator("[data-testid='exposures'] [data-testid^='exposure-']"
                                ).evaluate_all("els => els.map(e => e.dataset.testid)")
    all_rows = rows()
    assert all_rows, "no exposure rows"
    sel.select_option("heron")
    page.wait_for_timeout(300)
    heron = page.locator(TID.format("exposure-d1/A2-package"))
    assert heron.is_visible() and heron.inner_text().strip() == "heron libz"
    assert page.locator(TID.format("exposure-d1/A1")).count() == 0
    sel.select_option("wren")
    page.wait_for_timeout(300)
    assert page.locator(TID.format("exposure-d1/A1-package")).inner_text().strip() == "wren libz"
    page.screenshot(path=str(SCREENS / f"dashboard-{width}-wren.png"), full_page=True)
    ctx.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_rows_show_ids_and_distinct_states(browser, width):
    ctx, page = new_page(browser, width, [])
    open_as(page, OPS)
    page.locator(TID.format("exposures-ecosystem")).select_option("")
    page.wait_for_timeout(300)
    state_a2 = page.locator(TID.format("exposure-d1/A2-state")).inner_text().strip()
    state_a1 = page.locator(TID.format("exposure-d1/A1-state")).inner_text().strip()
    assert state_a2 == "exploited", state_a2
    assert state_a1 == "open", state_a1
    for row in ("exposure-d1/A1", "exposure-d1/A2"):
        assert page.locator(TID.format(row)).inner_text().strip() != ""
    assert page.locator(TID.format("exposure-d1/A1-due")).inner_text().strip().isdigit()
    assert page.locator(TID.format("exposure-d1/A1-version")).inner_text().strip() == "1.0.0"
    page.screenshot(path=str(SCREENS / f"dashboard-{width}-all.png"), full_page=True)
    assert page.evaluate("document.documentElement.scrollWidth") <= width, "horizontal scroll"
    ctx.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_refresh_keeps_token_and_filter(browser, width):
    ctx, page = new_page(browser, width, [])
    open_as(page, OPS)
    page.locator(TID.format("exposures-ecosystem")).select_option("heron")
    page.wait_for_timeout(200)
    page.click(TID.format("dashboard-refresh"))
    page.wait_for_timeout(300)
    assert page.locator(TID.format("exposure-d1/A2-package")).is_visible()
    ctx.close()
