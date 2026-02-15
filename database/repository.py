"""
database/repository.py
======================
Data access layer — all INSERT / SELECT logic lives here.

Keeps SQL out of business logic (scraper / parser modules).
Parameterized queries prevent SQL injection by design.
"""

import json
from typing import Any
from loguru import logger
from database.connection import managed_connection
from parser.models import EligibilityRecord


# ── INSERT ────────────────────────────────────────────────────────────────────

_INSERT_SQL = """
INSERT INTO coverage_eligibility
    (area_zone, latitude, longitude, eligibility_offer, scraped_at)
VALUES
    (%(area_zone)s, %(latitude)s, %(longitude)s, %(eligibility_offer)s, %(scraped_at)s)
ON CONFLICT ON CONSTRAINT uq_area_daily
DO UPDATE SET
    latitude          = EXCLUDED.latitude,
    longitude         = EXCLUDED.longitude,
    eligibility_offer = EXCLUDED.eligibility_offer
RETURNING id;
"""
# ON CONFLICT … DO UPDATE means: if a record for the same area already exists
# today, overwrite it with the new data instead of raising a duplicate error.
# This makes the scraper safely re-runnable within the same day.


def insert_record(record: EligibilityRecord) -> int:
    """
    Inserts (or upserts) one EligibilityRecord into PostgreSQL.

    Args:
        record: A validated EligibilityRecord from the parser.

    Returns:
        The integer `id` of the inserted / updated row.

    Raises:
        Exception: Re-raised after logging if the INSERT fails.
    """
    db_dict = record.to_db_dict()

    # psycopg2 does not auto-serialize nested dicts to JSONB.
    # We must wrap it in psycopg2.extras.Json or json.dumps.
    db_dict["eligibility_offer"] = json.dumps(db_dict["eligibility_offer"])

    logger.info(
        f"Inserting record | zone='{record.area_zone}' | "
        f"lat={record.latitude} | lon={record.longitude}"
    )

    with managed_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(_INSERT_SQL, db_dict)
            row_id = cur.fetchone()[0]

    logger.info(f"✓ Record saved to DB with id={row_id}")
    return row_id


def fetch_all_records() -> list[dict[str, Any]]:
    """
    Retrieves all records from the coverage_eligibility table.
    Used for post-scrape validation and in the test suite.

    Returns:
        List of dicts, one per row, with column names as keys.
    """
    _SELECT_SQL = """
    SELECT id, area_zone, latitude, longitude, eligibility_offer, scraped_at
    FROM coverage_eligibility
    ORDER BY scraped_at DESC;
    """
    with managed_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(_SELECT_SQL)
            columns = [desc[0] for desc in cur.description]
            rows = cur.fetchall()

    records = [dict(zip(columns, row)) for row in rows]
    logger.info(f"Fetched {len(records)} record(s) from DB.")
    return records