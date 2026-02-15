"""
scraper/interactions.py
=======================
All DOM interaction logic — what to click, type, and wait for.

DESIGN PHILOSOPHY:
  Each function has ONE job. This makes the flow easy to debug:
  if something breaks, you know exactly which interaction step failed.

  Every interaction uses explicit waits (`wait_for_selector`,
  `wait_for_load_state`) rather than arbitrary `time.sleep()` calls.
  This is more robust: it waits for the actual condition to be true,
  not just hopes that N seconds was enough.

SELECTOR STRATEGY:
  We prefer (in order of stability):
    1. `role` / ARIA attributes  → most stable, semantic
    2. `placeholder` / `name`    → stable form attributes
    3. `data-*` attributes       → developer-controlled, stable
    4. CSS class names           → LEAST stable (change on rebuild)

  If the selectors below break after a site update, open DevTools,
  right-click the element → Inspect, and find the new stable attribute.
"""

import time
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout
from loguru import logger
import config.settings as cfg


def navigate_to_site(page: Page) -> None:
    """
    Navigate to the coverage portal and wait for the map to fully initialize.

    We wait for `networkidle` (no network requests for 500ms) rather than
    just `domcontentloaded`, because the map tiles and JS bundles must
    finish loading before we can interact with search elements.
    """
    timeout_ms = cfg.PAGE_LOAD_TIMEOUT_S * 1000
    logger.info(f"Navigating to: {cfg.BASE_URL}")

    page.goto(cfg.BASE_URL, wait_until="domcontentloaded", timeout=timeout_ms)

    # Give the SPA's JS framework time to mount and render the search widget.
    # networkidle is the most reliable signal that the page is interactive.
    try:
        page.wait_for_load_state("networkidle", timeout=timeout_ms)
        logger.info("Page reached networkidle state — map is ready.")
    except PlaywrightTimeout:
        # networkidle can sometimes not fire on map-heavy pages (tiles keep loading).
        # Log a warning but continue — the search widget is usually ready before tiles.
        logger.warning(
            "networkidle timeout — continuing anyway. "
            "Map tiles may still be loading, but the search input should be available."
        )


def search_area(page: Page, area: str) -> bool:
    """
    Type the target area name into the site's search / autocomplete input,
    wait for suggestions to appear, and click the best matching result.

    Args:
        page: Active Playwright page.
        area: Search string, e.g. "oualegh djerba"

    Returns:
        True  if a suggestion was found and clicked.
        False if no suggestion appeared (area not found on the site).
    """
    timeout_ms = cfg.PAGE_LOAD_TIMEOUT_S * 1000

    # ── Step 1: Locate the search input ──────────────────────────────────────
    # We try multiple selector strategies in order of reliability.
    # The first one that exists on the page wins.
    search_input = None
    _selectors = [
        "input[type='search']",
        "input[type='text']",
        "input[placeholder*='adresse']",      # French: "adresse" = address
        "input[placeholder*='recherche']",    # French: "recherche" = search
        "input[placeholder*='localit']",      # French: "localité" = location
        ".search-input",
        "#search",
        "[role='searchbox']",
        "[role='combobox']",
    ]

    for selector in _selectors:
        try:
            element = page.wait_for_selector(selector, timeout=3000, state="visible")
            if element:
                search_input = element
                logger.info(f"Search input found with selector: '{selector}'")
                break
        except PlaywrightTimeout:
            continue

    if search_input is None:
        # Fallback: dump all input elements to help diagnose
        inputs = page.query_selector_all("input")
        logger.error(
            f"Could not find a search input. "
            f"Found {len(inputs)} input(s) on page. "
            "Check DevTools to identify the correct selector."
        )
        _dump_page_inputs(page)
        return False

    # ── Step 2: Type the search query ────────────────────────────────────────
    # We clear any existing text first, then type character by character.
    # Using .type() (not .fill()) triggers JS keypress/input/change events,
    # which is required to activate the autocomplete dropdown.
    search_input.click()
    search_input.fill("")           # clear existing content
    logger.info(f"Typing search query: '{area}'")
    search_input.type(area, delay=80)   # 80ms between keystrokes = human-like

    # ── Step 3: Wait for autocomplete dropdown ────────────────────────────────
    # Common patterns for autocomplete suggestion containers across frameworks.
    _dropdown_selectors = [
        ".autocomplete-results",
        ".suggestions",
        ".dropdown-menu",
        "[role='listbox']",
        "[role='option']",
        "ul.pac-container",     # Google Maps autocomplete
        ".leaflet-control-geocoder-alternatives",  # Leaflet geocoder
        ".tt-menu",             # Twitter Typeahead
        ".ui-autocomplete",     # jQuery UI
        "ul li a",              # Generic list items
    ]

    dropdown_found = False
    for selector in _dropdown_selectors:
        try:
            page.wait_for_selector(selector, timeout=5000, state="visible")
            logger.info(f"Autocomplete dropdown appeared: '{selector}'")
            dropdown_found = True

            # ── Step 4: Click the first / best matching suggestion ─────────
            suggestions = page.query_selector_all(selector)
            if suggestions:
                logger.info(
                    f"Found {len(suggestions)} suggestion(s). "
                    f"Clicking first result."
                )
                suggestions[0].click()
                # Wait for the map to pan/zoom to the selected area
                page.wait_for_load_state("networkidle", timeout=timeout_ms)
                logger.info("Suggestion clicked. Map should now be focused on the area.")
                return True
        except PlaywrightTimeout:
            continue

    if not dropdown_found:
        # Last resort: press Enter and hope the site handles it
        logger.warning(
            "No autocomplete dropdown detected. "
            "Pressing Enter as fallback — results may vary."
        )
        page.keyboard.press("Enter")
        time.sleep(3)   # brief pause only as absolute last resort
        return True     # optimistic — we pressed Enter, something may have loaded

    return False


def trigger_coverage_check(page: Page) -> None:
    """
    After the map is focused on the search result area, trigger the
    coverage/eligibility data fetch.

    On many coverage portals, the data loads automatically when a location
    is selected. But some require an explicit action (clicking a "Check"
    button, or clicking on the map polygon itself).

    This function:
      1. First waits a moment for any auto-loaded data.
      2. Then looks for and clicks a "check coverage" / "verify" button.
      3. Finally, attempts a click at the map center as a last resort trigger.
    """
    timeout_ms = cfg.PAGE_LOAD_TIMEOUT_S * 1000

    # Brief wait for any auto-triggered API calls after the location select
    logger.info("Waiting for auto-triggered coverage API response...")
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except PlaywrightTimeout:
        pass  # not fatal — continue to try explicit button click

    # ── Look for an explicit "check eligibility" button ───────────────────────
    _button_selectors = [
        "button:has-text('Vérifier')",          # French: Verify
        "button:has-text('Tester')",            # French: Test
        "button:has-text('Chercher')",          # French: Search
        "button:has-text('Check')",
        "button:has-text('Eligibilité')",
        "button[type='submit']",
        "input[type='submit']",
        ".btn-check",
        ".btn-eligibility",
    ]

    for selector in _button_selectors:
        try:
            btn = page.wait_for_selector(selector, timeout=2000, state="visible")
            if btn:
                logger.info(f"Found coverage check button: '{selector}'. Clicking.")
                btn.click()
                page.wait_for_load_state("networkidle", timeout=timeout_ms)
                return
        except PlaywrightTimeout:
            continue

    logger.info(
        "No explicit check button found — "
        "coverage data may load automatically on area selection."
    )


def extract_dom_fallback(page: Page) -> dict:
    """
    Fallback extractor: reads visible text from the results panel in the DOM.

    This is a SECONDARY source used only to validate / supplement the
    network-intercepted data. The network payload is always preferred
    because it is structured JSON; the DOM is human-readable text that
    requires fragile parsing.

    Returns a dict with whatever text was found, keyed by rough category.
    """
    results: dict = {"raw_dom_text": [], "page_url": page.url}

    # Common selectors for coverage result panels / info boxes
    _result_selectors = [
        ".result",
        ".eligibility",
        ".coverage-info",
        ".panel-body",
        ".info-box",
        "[class*='result']",
        "[class*='eligib']",
        "[class*='coverage']",
        "[class*='offre']",     # French: offre = offer
        ".popup",
        ".modal-body",
        ".sidebar",
    ]

    found_any = False
    for selector in _result_selectors:
        elements = page.query_selector_all(selector)
        for el in elements:
            text = el.inner_text().strip()
            if text and len(text) > 5:   # ignore empty or near-empty elements
                results["raw_dom_text"].append({"selector": selector, "text": text})
                found_any = True

    if found_any:
        logger.info(
            f"DOM fallback found {len(results['raw_dom_text'])} text block(s)."
        )
    else:
        logger.warning("DOM fallback found no result panels. Check the page selectors.")

    return results


# ── Internal debug helpers ─────────────────────────────────────────────────────

def _dump_page_inputs(page: Page) -> None:
    """
    Logs all <input> elements found on the page.
    Called when the search input cannot be located, to aid debugging.
    """
    inputs = page.query_selector_all("input")
    logger.debug(f"--- Dumping {len(inputs)} input element(s) ---")
    for i, inp in enumerate(inputs):
        attrs = {
            "type":        inp.get_attribute("type"),
            "id":          inp.get_attribute("id"),
            "name":        inp.get_attribute("name"),
            "placeholder": inp.get_attribute("placeholder"),
            "class":       inp.get_attribute("class"),
        }
        logger.debug(f"  [{i}] {attrs}")