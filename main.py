"""
main.py
=======
Pipeline orchestrator — the single entry point.

EXECUTION FLOW:
  1. Pre-flight checks (DB connection, schema init)
  2. Launch Chromium via Playwright
  3. Register network interceptor BEFORE navigation
  4. Navigate to the coverage portal
  5. Search for TARGET_AREA and trigger coverage data load
  6. Collect intercepted API responses
  7. Parse each response into a validated EligibilityRecord
  8. Insert records into PostgreSQL
  9. Print a human-readable summary
  10. Save full recon log (all JSON responses) for debugging

WHAT HAPPENS IF THE SITE CHANGES?
  - The interceptor will still log ALL JSON responses to logs/recon_dump.json
  - Open that file to identify the new endpoint and update interceptor.py
    and parser/models.py accordingly — no other files need changing.

RUN:
    python main.py
"""

import sys
import json
from datetime import datetime, timezone
from pathlib import Path
from loguru import logger

# ── Logging setup (must happen before other imports that log) ─────────────────
import config.settings as cfg

logger.remove()   # remove default handler
logger.add(
    sys.stdout,
    level="INFO",
    colorize=True,
    format=(
        "<green>{time:HH:mm:ss}</green> | "
        "<level>{level:<8}</level> | "
        "<cyan>{function}</cyan> | "
        "{message}"
    ),
)
logger.add(
    str(cfg.LOG_FILE),
    level="DEBUG",
    rotation="10 MB",
    retention="7 days",
    encoding="utf-8",
)

# ── Project imports ────────────────────────────────────────────────────────────
from database.connection import test_connection, initialize_schema
from database.repository  import insert_record, fetch_all_records
from scraper.browser       import managed_browser
from scraper.interceptor   import NetworkInterceptor
from scraper.interactions  import (
    navigate_to_site,
    search_area,
    trigger_coverage_check,
    extract_dom_fallback,
)
from parser.models import parse_api_response


# ── Constants ──────────────────────────────────────────────────────────────────
RECON_DUMP_PATH = cfg.LOG_DIR / "recon_dump.json"


def run_scraper() -> None:
    """
    Main pipeline function. Raises on critical failures.
    """

    # ══════════════════════════════════════════════════════════════════════════
    # PHASE 1 — PRE-FLIGHT CHECKS
    # ══════════════════════════════════════════════════════════════════════════
    logger.info("=" * 55)
    logger.info("  Tunisie Telecom Coverage Scraper — Starting")
    logger.info(f"  Target area : {cfg.TARGET_AREA}")
    logger.info(f"  Headless    : {cfg.HEADLESS}")
    logger.info("=" * 55)

    logger.info("Phase 1 | Pre-flight checks")

    if not test_connection():
        logger.critical(
            "Cannot connect to PostgreSQL. "
            "Check your .env DB_* settings and that PostgreSQL is running."
        )
        sys.exit(1)

    initialize_schema()   # idempotent — safe to call every run

    # ══════════════════════════════════════════════════════════════════════════
    # PHASE 2 — BROWSER SCRAPE
    # ══════════════════════════════════════════════════════════════════════════
    logger.info("Phase 2 | Launching browser and scraping")

    captured_responses = []
    dom_fallback       = {}

    with managed_browser() as (browser, page):

        # Register interceptor BEFORE any navigation
        interceptor = NetworkInterceptor(page)

        # Navigate to site and wait for the map to load
        navigate_to_site(page)

        # Type the search query and click the autocomplete result
        search_found = search_area(page, cfg.TARGET_AREA)

        if not search_found:
            logger.warning(
                f"Search returned no results for '{cfg.TARGET_AREA}'. "
                "The area name may not match the site's autocomplete. "
                "Continuing to collect any background API responses that fired."
            )

        # Click any explicit "check coverage" button if present
        trigger_coverage_check(page)

        # Capture whatever the DOM is showing as a fallback
        dom_fallback = extract_dom_fallback(page)

        # Collect all intercepted responses
        captured_responses = interceptor.get_captured()
        all_json           = interceptor.get_all_json()

        # Save full recon dump for debugging (all JSON responses seen)
        _save_recon_dump(all_json)

        logger.info(
            f"Phase 2 complete | "
            f"Coverage API hits: {len(captured_responses)} | "
            f"Total JSON responses: {len(all_json)}"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # PHASE 3 — PARSE + STORE
    # ══════════════════════════════════════════════════════════════════════════
    logger.info("Phase 3 | Parsing responses and writing to DB")

    saved_ids: list[int] = []

    for resp in captured_responses:
        record = parse_api_response(
            url=resp["url"],
            payload=resp["payload"],
            area_name=cfg.TARGET_AREA,
        )
        if record is not None:
            row_id = insert_record(record)
            saved_ids.append(row_id)

    # If network interception found nothing but DOM has text, log it as a warning
    if not saved_ids:
        logger.warning(
            "No records were stored. Possible causes:\n"
            "  1. The site uses a different API endpoint — check logs/recon_dump.json\n"
            "  2. The search did not produce a result (wrong area name spelling)\n"
            "  3. The parser patterns do not match this site's JSON schema\n"
            "     → Open recon_dump.json, find the coverage endpoint, update parser/models.py"
        )
        if dom_fallback.get("raw_dom_text"):
            logger.info("DOM fallback content (raw text from page):")
            for block in dom_fallback["raw_dom_text"]:
                logger.info(f"  [{block['selector']}] {block['text'][:200]}")

    # ══════════════════════════════════════════════════════════════════════════
    # PHASE 4 — SUMMARY
    # ══════════════════════════════════════════════════════════════════════════
    logger.info("Phase 4 | Final summary")

    if saved_ids:
        rows = fetch_all_records()
        print("\n" + "=" * 55)
        print(f"  ✅  Scrape complete — {len(saved_ids)} record(s) saved")
        print("=" * 55)
        for row in rows[:5]:   # show up to 5 most recent rows
            print(
                f"  id={row['id']:<4} | "
                f"zone={row['area_zone']!r:<25} | "
                f"lat={row['latitude']:.5f} | "
                f"lon={row['longitude']:.5f} | "
                f"offers={row['eligibility_offer']}"
            )
        print("=" * 55 + "\n")
    else:
        print("\n" + "=" * 55)
        print("  ⚠️   Scrape finished — 0 records stored")
        print(f"  See: {RECON_DUMP_PATH}")
        print("=" * 55 + "\n")


def _save_recon_dump(all_json: list[dict]) -> None:
    """
    Saves all intercepted JSON responses to a JSON file.
    This is the primary debugging tool when the parser fails to match
    a response — open this file to see exactly what the site returned.
    """
    try:
        with open(RECON_DUMP_PATH, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "scraped_at": datetime.now(timezone.utc).isoformat(),
                    "target_area": cfg.TARGET_AREA,
                    "total_responses": len(all_json),
                    "responses": all_json,
                },
                f,
                indent=2,
                ensure_ascii=False,
                default=str,   # handles datetime objects etc.
            )
        logger.info(f"Recon dump saved → {RECON_DUMP_PATH}")
    except Exception as exc:
        logger.warning(f"Could not save recon dump: {exc}")


if __name__ == "__main__":
    run_scraper()