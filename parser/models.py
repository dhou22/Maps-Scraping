"""
parser/models.py
================
Pydantic data models for coverage eligibility records.

WHY PYDANTIC?
  Before any data reaches PostgreSQL, it must conform to a strict schema.
  Pydantic enforces this at the Python layer with zero extra code:
  it raises a clear ValidationError if a field is missing or the wrong type,
  rather than letting bad data silently corrupt the database.

  The model also handles coercion (e.g., a string "33.8" becomes float 33.8)
  and provides a clean .model_dump() method for DB insertion.

DATA SOURCE PRIORITY:
  1. Network interceptor JSON payload  → primary (structured, reliable)
  2. DOM text fallback                 → secondary (used only if API returns nothing)
  3. Manual defaults                   → last resort (area name from config)
"""

from datetime import datetime, timezone
from typing import Any, Optional
from pydantic import BaseModel, Field, field_validator
import config.settings as cfg


class EligibilityRecord(BaseModel):
    """
    Represents one coverage eligibility data point.

    Fields map directly to the PostgreSQL table columns.

    area_zone        : Human-readable location name (from autocomplete result)
    latitude         : WGS84 decimal degrees, north positive
    longitude        : WGS84 decimal degrees, east positive
    eligibility_offer: Dict of offer-type → bool/str (e.g. {"4G": True, "ADSL": False})
    scraped_at       : UTC timestamp of when this record was collected
    raw_payload      : Full original API response kept for audit / re-parsing
    """

    area_zone: str = Field(
        ...,
        description="Location name as returned by the autocomplete / API",
        min_length=1,
    )
    latitude: float = Field(
        ...,
        description="WGS84 latitude in decimal degrees",
        ge=-90.0,
        le=90.0,
    )
    longitude: float = Field(
        ...,
        description="WGS84 longitude in decimal degrees",
        ge=-180.0,
        le=180.0,
    )
    eligibility_offer: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Key-value map of offer type to eligibility status. "
            "Example: {'4G': True, '5G': False, 'ADSL': True, 'FTTH': False}"
        ),
    )
    scraped_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp when the record was scraped",
    )
    raw_payload: Optional[dict[str, Any]] = Field(
        default=None,
        description="Full original API response for auditing and re-parsing",
        exclude=True,   # excluded from .model_dump() used for DB insert
    )

    @field_validator("area_zone", mode="before")
    @classmethod
    def strip_whitespace(cls, v: str) -> str:
        return v.strip()

    @field_validator("latitude", "longitude", mode="before")
    @classmethod
    def coerce_to_float(cls, v: Any) -> float:
        """Accept string coordinates (e.g. "33.876") and coerce to float."""
        try:
            return float(v)
        except (TypeError, ValueError):
            raise ValueError(f"Cannot convert '{v}' to a float coordinate.")

    def to_db_dict(self) -> dict[str, Any]:
        """
        Returns a dict ready for direct psycopg2 / SQLAlchemy INSERT.
        Excludes raw_payload (already excluded via Field config).
        """
        return self.model_dump()


def parse_api_response(
    url: str,
    payload: dict[str, Any],
    area_name: str = cfg.TARGET_AREA,
) -> Optional["EligibilityRecord"]:
    """
    Attempts to extract an EligibilityRecord from a raw API JSON payload.

    This function contains the mapping logic between the site's specific
    JSON structure and our data model. Because we do not know the exact
    JSON schema until we intercept a real response, this function uses a
    "try many known patterns" strategy.

    If none of the known patterns match, it returns None and logs the
    full payload so the developer can update the mapping.

    Args:
        url      : The API endpoint URL (for logging context)
        payload  : Raw JSON dict from the interceptor
        area_name: Fallback area name if the API does not return one

    Returns:
        EligibilityRecord if parsing succeeded, None otherwise.
    """
    from loguru import logger

    logger.debug(f"Parsing payload from: {url}")
    logger.debug(f"Payload preview: {str(payload)[:500]}")

    lat, lon = None, None
    offers: dict[str, Any] = {}
    zone_name = area_name

    # ── Pattern 1: GeoJSON FeatureCollection (GeoServer / WFS standard) ───────
    # {"type": "FeatureCollection", "features": [...]}
    if payload.get("type") == "FeatureCollection":
        features = payload.get("features", [])
        if features:
            feature = features[0]
            geom = feature.get("geometry", {})
            coords = geom.get("coordinates", [])
            props = feature.get("properties", {})

            # GeoJSON coords are [longitude, latitude]
            if len(coords) >= 2:
                lon, lat = float(coords[0]), float(coords[1])
            elif isinstance(coords, list) and coords:
                # Point geometry
                lon, lat = float(coords[0]), float(coords[1])

            zone_name = (
                props.get("nom_localite")
                or props.get("nom")
                or props.get("name")
                or props.get("zone")
                or area_name
            )
            # Extract all boolean/flag fields as offer eligibility
            offers = {
                k: v for k, v in props.items()
                if isinstance(v, (bool, int)) or str(v).upper() in ("YES", "NO", "OUI", "NON")
            }

    # ── Pattern 2: Direct coordinate + offers dict ────────────────────────────
    # {"lat": ..., "lon": ..., "offers": {"4G": true, ...}}
    elif "lat" in payload or "latitude" in payload:
        lat = payload.get("lat") or payload.get("latitude")
        lon = payload.get("lon") or payload.get("lng") or payload.get("longitude")
        offers = payload.get("offers") or payload.get("eligibility") or {}
        zone_name = payload.get("zone") or payload.get("area") or area_name

    # ── Pattern 3: Nested "result" or "data" wrapper ──────────────────────────
    # {"result": {"location": {...}, "services": {...}}}
    elif "result" in payload or "data" in payload:
        inner = payload.get("result") or payload.get("data") or {}
        loc = inner.get("location") or inner.get("coordinates") or {}
        lat = loc.get("lat") or loc.get("latitude")
        lon = loc.get("lon") or loc.get("lng") or loc.get("longitude")
        offers = inner.get("services") or inner.get("offers") or inner.get("eligibility") or {}
        zone_name = inner.get("zone") or inner.get("name") or area_name

    # ── Pattern 4: WMS GetFeatureInfo XML-converted-to-JSON ───────────────────
    # Some GeoServer endpoints return {"LAYERS": {...}, "4G_COVERAGE": "1", ...}
    elif any(k.upper() in ("4G", "5G", "ADSL", "FTTH", "COVERAGE", "TAGHTI")
             for k in payload.keys()):
        # Treat the whole payload as offer flags + extract coords if present
        offers = payload
        lat = payload.get("lat") or payload.get("y") or payload.get("latitude")
        lon = payload.get("lon") or payload.get("x") or payload.get("longitude")

    # ── No pattern matched ─────────────────────────────────────────────────────
    if lat is None or lon is None:
        logger.warning(
            f"Could not extract coordinates from payload at {url}. "
            f"Full payload: {payload}"
        )
        return None

    # ── Build and validate the record ─────────────────────────────────────────
    try:
        record = EligibilityRecord(
            area_zone=zone_name,
            latitude=lat,
            longitude=lon,
            eligibility_offer=offers,
            raw_payload=payload,
        )
        logger.info(
            f"✓ Parsed record | zone='{record.area_zone}' | "
            f"lat={record.latitude} | lon={record.longitude} | "
            f"offers={list(record.eligibility_offer.keys())}"
        )
        return record
    except Exception as exc:
        logger.error(f"Pydantic validation failed for payload from {url}: {exc}")
        return None