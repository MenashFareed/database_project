import os
import re
from uuid import uuid4

import pytest
from playwright.sync_api import expect, sync_playwright


@pytest.fixture
def base_url():
    url = os.getenv("AUCTIONLAB_TEST_BASE_URL")
    if not url:
        pytest.skip("Set AUCTIONLAB_TEST_BASE_URL to the running AuctionLab proxy")
    return url.rstrip("/")


@pytest.fixture
def pages():
    with sync_playwright() as runner:
        browser = runner.chromium.launch(
            executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE"),
            args=["--no-proxy-server"],
        )
        try:
            author = browser.new_page()
            viewer = browser.new_page()
            viewer.add_init_script(
                """window.__auctionlabTestSockets = [];
                window.WebSocket = class extends window.WebSocket {
                    constructor(...args) {
                        super(...args);
                        if (new URL(args[0], window.location.href).pathname.startsWith('/ws/auctions/')) {
                            window.__auctionlabTestSockets.push(this);
                        }
                    }
                };"""
            )
            yield author, viewer
        finally:
            browser.close()


def log_in(page, username):
    page.get_by_role("button", name="Sign in").click()
    page.get_by_label("Demo account").select_option(username)
    page.get_by_role("button", name="Continue as bidder").click()


def test_two_browser_sessions_create_bid_reconnect_and_close(base_url, pages):
    author, viewer = pages
    auction_name = f"Browser test {uuid4().hex[:10]}"
    author.goto(base_url)
    log_in(author, "demo_admin")
    author.get_by_role("navigation", name="Main navigation").get_by_role("link", name="Create auction", exact=True).click()
    author.get_by_label("Item name", exact=True).fill(auction_name)
    author.get_by_label("Description", exact=True).fill("Synthetic item for the browser correctness test.")
    author.get_by_label("Category", exact=True).fill("Research")
    author.get_by_label("Starting price ($)", exact=True).fill("10.00")
    author.get_by_label("Minimum increment ($)", exact=True).fill("1.00")
    author.get_by_label("Duration (seconds)", exact=True).fill("15")
    author.get_by_role("button", name="Publish auction").click()
    expect(author.get_by_role("heading", name=auction_name)).to_be_visible()

    viewer.goto(base_url)
    log_in(viewer, "bidder_002")
    viewer.get_by_role("navigation", name="Main navigation").get_by_role("link", name="Marketplace", exact=True).click()
    viewer.get_by_role("link", name=f"View auction: {auction_name}", exact=True).click()
    expect(viewer.get_by_role("heading", name=auction_name)).to_be_visible()
    expect(viewer.get_by_text("Live connection", exact=True)).to_be_visible()

    author.get_by_label("Bid amount ($)", exact=True).fill("11.00")
    author.get_by_role("button", name="Place bid", exact=True).click()
    expect(viewer.get_by_text("$11.00", exact=True).first).to_be_visible()

    viewer.get_by_label("Bid amount ($)", exact=True).fill("10.00")
    viewer.get_by_role("button", name="Place bid", exact=True).click()
    expect(
        viewer.get_by_role("status").filter(has_text="Bid too low").first
    ).to_be_visible()

    socket_count = viewer.evaluate("() => window.__auctionlabTestSockets.length")
    viewer.evaluate("() => window.__auctionlabTestSockets.at(-1).close(1000, 'browser test')")
    author.get_by_label("Bid amount ($)", exact=True).fill("12.00")
    author.get_by_role("button", name="Place bid", exact=True).click()
    viewer.wait_for_function(
        "previousCount => window.__auctionlabTestSockets.length > previousCount", arg=socket_count
    )
    expect(viewer.get_by_text("Live connection", exact=True)).to_be_visible()
    expect(viewer.get_by_text("$12.00", exact=True).first).to_be_visible()

    expect(viewer.get_by_text(re.compile(r"won at \$12\.00", re.I))).to_be_visible(timeout=20_000)
    expect(viewer.get_by_role("button", name="Place bid", exact=True)).to_have_count(0)
