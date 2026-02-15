"""
config/settings.py
==================
Central configuration loader.

Reads all runtime parameters from the .env file using python-dotenv.
Every other module imports from here — no other file touches os.environ directly.
This single-point-of-truth pattern makes the project easy to reconfigure
without hunting through code files.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# Resolve the project root (one level above this file) and load .env
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_PROJECT_ROOT / ".env")


# ── Database ──────────────────────────────────────────────────────────────────
DB_HOST: str     = os.getenv("DB_HOST", "localhost")
DB_PORT: int     = int(os.getenv("DB_PORT", "5432"))
DB_NAME: str     = os.getenv("DB_NAME", "postgres")
DB_USER: str     = os.getenv("DB_USER", "postgres")
DB_PASSWORD: str = os.getenv("DB_PASSWORD", "123")

# Composed SQLAlchemy-compatible DSN (Data Source Name)
DATABASE_URL: str = (
    f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

# ── Scraper Behaviour ─────────────────────────────────────────────────────────
HEADLESS: bool         = os.getenv("HEADLESS", "false").lower() == "true"
SLOW_MO_MS: int        = int(os.getenv("SLOW_MO_MS", "120"))
PAGE_LOAD_TIMEOUT_S: int = int(os.getenv("PAGE_LOAD_TIMEOUT_S", "30"))

# ── Target ────────────────────────────────────────────────────────────────────
# The search string typed into the website's autocomplete box.
# For the POC we target a single area; this can be turned into a list later.
TARGET_AREA: str = "oualegh djerba"

# ── Website ───────────────────────────────────────────────────────────────────
BASE_URL: str = "https://geo.tunisietelecom.tn/mytaghtia"

# ── Logging ───────────────────────────────────────────────────────────────────
LOG_DIR: Path = _PROJECT_ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)
LOG_FILE: Path = LOG_DIR / "scraper.log"