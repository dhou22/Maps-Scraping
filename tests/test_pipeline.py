"""
tests/test_pipeline.py
======================
Lightweight integration + unit tests for the full pipeline.

RUN WITH:
    python -m pytest tests/test_pipeline.py -v

Or run directly:
    python tests/test_pipeline.py

Tests are organized in dependency order:
  1. Config loads correctly
  2. DB connection works
  3. Schema initializes without error
  4. Pydantic model validates and rejects correctly
  5. DB insert and fetch round-trip
  6. Network interceptor URL filtering logic
  7. API response parser handles known patterns

NOTE: Tests 2–5 require a running PostgreSQL instance configured in .env
"""

import sys
import json
from pathlib import Path
from datetime import datetime, timezone

# ── Make sure project root is in sys.path ─────────────────────────────────────
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger


# ── Helpers ───────────────────────────────────────────────────────────────────

def _pass(name: str) -> None:
    logger.info(f"  ✅  PASS  |  {name}")

def _fail(name: str, reason: str) -> None:
    logger.error(f"  ❌  FAIL  |  {name}  →  {reason}")


# ── Test 1: Configuration ─────────────────────────────────────────────────────

def test_config():
    """Verifies that settings.py loads without errors and has expected fields."""
    name = "Config loading"
    try:
        import config.settings as cfg
        assert isinstance(cfg.DB_HOST, str) and cfg.DB_HOST
        assert isinstance(cfg.DB_PORT, int) and 1 <= cfg.DB_PORT <= 65535
        assert isinstance(cfg.BASE_URL, str) and cfg.BASE_URL.startswith("http")
        assert isinstance(cfg.HEADLESS, bool)
        assert isinstance(cfg.TARGET_AREA, str) and cfg.TARGET_AREA
        _pass(name)
        return True
    except Exception as exc:
        _fail(name, str(exc))
        return False


# ── Test 2: Database connection ───────────────────────────────────────────────

def test_db_connection():
    """Verifies psycopg2 can connect to PostgreSQL using .env credentials."""
    name = "DB connection"
    try:
        from database.connection import test_connection
        result = test_connection()
        if result:
            _pass(name)
        else:
            _fail(name, "test_connection() returned False — check .env credentials")
        return result
    except Exception as exc:
        _fail(name, str(exc))
        return False


# ── Test 3: Schema initialization ─────────────────────────────────────────────

def test_schema_init():
    """Verifies the DDL runs without error (idempotent — safe to run repeatedly)."""
    name = "Schema initialization"
    try:
        from database.connection import initialize_schema
        initialize_schema()
        _pass(name)
        return True
    except Exception as exc:
        _fail(name, str(exc))
        return False


# ── Test 4: Pydantic model — valid data ───────────────────────────────────────

def test_model_valid():
    """Verifies that a correctly structured dict produces a valid EligibilityRecord."""
    name = "Pydantic model — valid input"
    try:
        from parser.models import EligibilityRecord
        record = EligibilityRecord(
            area_zone="Oualegh, Djerba",
            latitude=33.8765,
            longitude=10.8512,
            eligibility_offer={"4G": True, "ADSL": True, "5G": False},
            scraped_at=datetime.now(timezone.utc),
        )
        assert record.area_zone == "Oualegh, Djerba"
        assert -90 <= record.latitude <= 90
        assert isinstance(record.eligibility_offer, dict)
        _pass(name)
        return True
    except Exception as exc:
        _fail(name, str(exc))
        return False


# ── Test 5: Pydantic model — invalid data ────────────────────────────────────

def test_model_invalid():
    """Verifies that invalid coordinates are rejected with a ValidationError."""
    name = "Pydantic model — invalid input (lat=999)"
    try:
        from parser.models import EligibilityRecord
        from pydantic import ValidationError
        try:
            EligibilityRecord(
                area_zone="Oualegh, Djerba",
                latitude=999.0,     # INVALID — must be -90 to 90
                longitude=10.85,
                eligibility_offer={},
            )
            _fail(name, "Should have raised ValidationError but did not")
            return False
        except ValidationError:
            _pass(name)
            return True
    except Exception as exc:
        _fail(name, str(exc))
        return False


# ── Test 6: DB round-trip insert + fetch ──────────────────────────────────────

def test_db_insert_fetch():
    """Inserts a test record and verifies it can be retrieved from the DB."""
    name = "DB insert + fetch round-trip"
    try:
        from parser.models import EligibilityRecord
        from database.repository import insert_record, fetch_all_records
        import time

        # Use a unique test zone name with a timestamp to avoid conflicts
        test_zone = f"TEST_Oualegh_{int(time.time())}"

        record = EligibilityRecord(
            area_zone=test_zone,
            latitude=33.8765,
            longitude=10.8512,
            eligibility_offer={"4G": True, "ADSL": True, "5G": False, "FTTH": False},
        )

        row_id = insert_record(record)
        assert isinstance(row_id, int) and row_id > 0

        rows = fetch_all_records()
        found = any(r["area_zone"] == test_zone for r in rows)
        assert found, f"Inserted record with zone='{test_zone}' not found in fetch results"

        _pass(name)
        return True
    except Exception as exc:
        _fail(name, str(exc))
        return False


# ── Test 7: Interceptor URL matching logic ────────────────────────────────────

def test_interceptor_filter():
    """
    Unit-tests the keyword matching logic in the interceptor WITHOUT
    launching a browser. Verifies correct URLs are flagged.
    """
    name = "Interceptor URL keyword filter"
    try:
        from scraper.interceptor import _COVERAGE_URL_KEYWORDS

        should_match = [
            "https://geo.example.com/geoserver/wfs?request=getFeature",
            "https://api.example.com/coverage?lat=33&lon=10",
            "https://example.com/eligib/check?zone=djerba",
            "https://maps.example.com/taghti/query",
        ]
        should_not_match = [
            "https://cdn.example.com/app.bundle.js",
            "https://fonts.googleapis.com/css2?family=Roboto",
            "https://example.com/login",
        ]

        url_lower_match = lambda url: any(k in url.lower() for k in _COVERAGE_URL_KEYWORDS)

        for url in should_match:
            assert url_lower_match(url), f"Expected match but got miss for: {url}"
        for url in should_not_match:
            assert not url_lower_match(url), f"Expected miss but got match for: {url}"

        _pass(name)
        return True
    except Exception as exc:
        _fail(name, str(exc))
        return False


# ── Test 8: Parser — GeoJSON pattern ─────────────────────────────────────────

def test_parser_geojson():
    """
    Unit-tests the GeoJSON FeatureCollection parsing pattern with a
    synthetic payload matching the GeoServer standard format.
    """
    name = "Parser — GeoJSON FeatureCollection pattern"
    try:
        from parser.models import parse_api_response

        payload = {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [10.8512, 33.8765]   # [lon, lat] in GeoJSON
                },
                "properties": {
                    "nom_localite": "Oualegh",
                    "4G": True,
                    "ADSL": 1,
                    "5G": False,
                    "FTTH": 0,
                }
            }]
        }

        record = parse_api_response(
            url="https://fake.geoserver.com/wfs?request=getFeature",
            payload=payload,
            area_name="Oualegh, Djerba",
        )

        assert record is not None, "Parser returned None — GeoJSON pattern failed"
        assert abs(record.latitude - 33.8765) < 0.001
        assert abs(record.longitude - 10.8512) < 0.001
        assert record.area_zone == "Oualegh"

        _pass(name)
        return True
    except Exception as exc:
        _fail(name, str(exc))
        return False


# ── Runner ────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    from loguru import logger
    import config.settings as cfg

    logger.remove()
    logger.add(sys.stdout, level="DEBUG", colorize=True,
               format="<green>{time:HH:mm:ss}</green> | <level>{level:<8}</level> | {message}")

    print("\n" + "="*60)
    print("  TT Coverage Scraper — Test Suite")
    print("="*60 + "\n")

    tests = [
        test_config,
        test_db_connection,
        test_schema_init,
        test_model_valid,
        test_model_invalid,
        test_db_insert_fetch,
        test_interceptor_filter,
        test_parser_geojson,
    ]

    passed = sum(1 for t in tests if t())
    total  = len(tests)

    print(f"\n{'='*60}")
    print(f"  Results: {passed}/{total} passed")
    print(f"{'='*60}\n")

    sys.exit(0 if passed == total else 1)