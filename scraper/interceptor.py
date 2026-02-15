"""
scraper/interceptor.py
======================
Network response interceptor built on Playwright's event system.

WHY THIS APPROACH?
  The Tunisie Telecom coverage portal is a JavaScript SPA. When a user
  searches for a location and clicks a result, the browser fires background
  HTTP requests (XHR / fetch) to a coverage API. The actual eligibility
  data (4G, 5G, ADSL, FTTH flags, coordinates) lives in those JSON responses
  — NOT in the rendered DOM.

  Scraping the DOM for text is fragile (labels change, markup changes).
  Intercepting the raw API responses gives us clean, structured JSON that
  is the ground truth for the data model.

HOW IT WORKS:
  1. We register a listener on `page.on("response", handler)` BEFORE
     navigating or clicking anything.
  2. Every HTTP response the browser receives triggers our handler.
  3. The handler filters for responses whose URL matches known API patterns.
  4. Matching responses are stored in a list for the caller to consume.

NOTE ON URL PATTERNS:
  These patterns were identified by manually inspecting the site in
  Chrome DevTools → Network → Fetch/XHR before writing any code.
  If the site updates its API routes, only this file needs updating.
"""

import json
from typing import Any
from playwright.sync_api import Page, Response
from loguru import logger


# ── URL patterns that indicate a coverage/eligibility API response ────────────
# These are partial strings — we use `in` matching (fast, no regex needed).
# Expand this list if DevTools reveals additional relevant endpoints.
_COVERAGE_URL_KEYWORDS = [
    "coverage",
    "eligib",
    "taghti",      # Arabic: تغطية (taghtia = coverage)
    "offer",
    "service",
    "check",
    "zone",
    "wms",         # Web Map Service — common in GIS-based telecoms portals
    "geoserver",   # GeoServer is a common open-source GIS backend
    "featureInfo",
    "getFeature",
    "query",
]

# Always log ALL captured API JSON for debugging, regardless of keyword match.
# This is critical during the recon phase to discover the real endpoint names.
_LOG_ALL_JSON = True


class NetworkInterceptor:
    """
    Attaches to a Playwright Page and collects API JSON responses.

    Attributes:
        captured  : list of all matched response payloads (raw dicts)
        all_json  : list of every JSON response seen (for recon/debugging)
    """

    def __init__(self, page: Page) -> None:
        self.captured: list[dict[str, Any]] = []
        self.all_json: list[dict[str, Any]] = []
        self._page = page

        # Register handler BEFORE any navigation so we don't miss early responses
        page.on("response", self._handle_response)
        logger.debug("NetworkInterceptor registered on page.")

    # ── Private handler (called by Playwright on every response) ──────────────

    def _handle_response(self, response: Response) -> None:
        """
        Called automatically by Playwright for every HTTP response.
        Filters and stores relevant JSON payloads.
        """
        url = response.url
        status = response.status

        # Skip non-200 responses (errors, redirects handled by browser)
        if status != 200:
            return

        # Skip obvious static assets — speeds up processing significantly
        if any(url.endswith(ext) for ext in (
            ".js", ".css", ".png", ".jpg", ".svg", ".ico", ".woff", ".woff2"
        )):
            return

        # Attempt to parse response body as JSON
        try:
            body = response.json()
        except Exception:
            # Not JSON (HTML, binary, XML map tile, etc.) — silently skip
            return

        # ── Always log every JSON response during recon phase ─────────────
        if _LOG_ALL_JSON:
            self.all_json.append({"url": url, "payload": body})
            logger.debug(f"[JSON response captured] {url}")

        # ── Filter for coverage/eligibility-relevant endpoints ─────────────
        url_lower = url.lower()
        if any(keyword in url_lower for keyword in _COVERAGE_URL_KEYWORDS):
            logger.info(f"[COVERAGE API HIT] {url}")
            self.captured.append({"url": url, "payload": body})

    # ── Public API ────────────────────────────────────────────────────────────

    def get_captured(self) -> list[dict[str, Any]]:
        """Returns all matched coverage API responses captured so far."""
        return list(self.captured)

    def get_all_json(self) -> list[dict[str, Any]]:
        """Returns every JSON response seen (for debugging / recon)."""
        return list(self.all_json)

    def clear(self) -> None:
        """Resets captured lists. Use between multiple searches."""
        self.captured.clear()
        self.all_json.clear()
        logger.debug("NetworkInterceptor buffers cleared.")