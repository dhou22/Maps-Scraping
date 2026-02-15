"""
scraper/browser.py
==================
Playwright browser lifecycle manager.

Responsibilities:
  - Launch a Chromium browser with the correct settings (headless, slow_mo, UA)
  - Provide a context manager so the browser is ALWAYS closed cleanly,
    even if an exception occurs mid-scrape.
  - Apply a realistic User-Agent to reduce bot-detection probability.

Design choice — why a context manager?
  Using `with managed_browser() as (browser, page):` guarantees that
  browser.close() is called on every exit path (normal or exception).
  This prevents orphaned Chromium processes that eat RAM silently.
"""

from contextlib import contextmanager
from playwright.sync_api import sync_playwright, Browser, Page
from loguru import logger
import config.settings as cfg


# A realistic Chrome 124 User-Agent string.
# Headless Chromium has a default UA that some bot-detectors flag.
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


@contextmanager
def managed_browser():
    """
    Context manager that yields a (Browser, Page) tuple.

    Usage:
        with managed_browser() as (browser, page):
            page.goto(cfg.BASE_URL)

    The browser and all its resources are released on exit,
    regardless of whether an exception was raised.
    """
    playwright = sync_playwright().start()
    logger.info(
        f"Launching Chromium | headless={cfg.HEADLESS} | slow_mo={cfg.SLOW_MO_MS}ms"
    )

    browser: Browser = playwright.chromium.launch(
        headless=cfg.HEADLESS,
        slow_mo=cfg.SLOW_MO_MS,   # artificial delay between actions (ms)
        args=["--no-sandbox"],     # required in some Linux / Docker environments
    )

    # A BrowserContext is an isolated session (own cookies, storage, etc.)
    context = browser.new_context(
        user_agent=_USER_AGENT,
        viewport={"width": 1280, "height": 800},
        locale="fr-TN",            # matches the site's language (French / Tunisian)
        timezone_id="Africa/Tunis",
    )

    page: Page = context.new_page()

    try:
        yield browser, page
    finally:
        logger.info("Closing browser and releasing Playwright resources.")
        context.close()
        browser.close()
        playwright.stop()