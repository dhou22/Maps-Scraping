"""
database/connection.py
======================
Gestion des connexions PostgreSQL + PostGIS.

Le DDL (schéma, index, vue) est entièrement externalisé dans
database/sql/schema.sql — ce fichier ne contient que la logique
de connexion et d'exécution, pas de SQL inline.

Avantages de cette séparation :
  - Le SQL bénéficie de la coloration syntaxique dans les éditeurs
  - Exécutable directement via psql sans lancer Python
  - Versionnable indépendamment de la logique applicative
  - Lisible par un DBA sans connaître Python
"""

import psycopg2
from pathlib import Path
from contextlib import contextmanager
from loguru import logger
import config.settings as cfg


# Chemin vers le fichier SQL — résolu depuis ce fichier pour être
# indépendant du répertoire de travail courant (cwd).
_SQL_DIR    = Path(__file__).resolve().parent / "sql"
_SCHEMA_SQL = _SQL_DIR / "schema.sql"


def _load_sql(path: Path) -> str:
    """
    Lit un fichier .sql depuis le disque et retourne son contenu.

    Raises:
        FileNotFoundError si le fichier est absent — message explicite
        pour guider le développeur.
    """
    if not path.exists():
        raise FileNotFoundError(
            f"Fichier SQL introuvable : {path}\n"
            f"Vérifie que database/sql/schema.sql existe dans le projet."
        )
    return path.read_text(encoding="utf-8")


def get_connection() -> psycopg2.extensions.connection:
    """Ouvre et retourne une connexion psycopg2 brute."""
    return psycopg2.connect(
        host=cfg.DB_HOST,
        port=cfg.DB_PORT,
        dbname=cfg.DB_NAME,
        user=cfg.DB_USER,
        password=cfg.DB_PASSWORD,
    )


@contextmanager
def managed_connection():
    """
    Context manager pour connexion psycopg2.
    Commit si succès, rollback si exception, fermeture garantie.
    """
    conn = None
    try:
        conn = get_connection()
        logger.debug("Connexion DB ouverte.")
        yield conn
        conn.commit()
        logger.debug("Transaction commitée.")
    except Exception as exc:
        if conn:
            conn.rollback()
            logger.error(f"Transaction rollback : {exc}")
        raise
    finally:
        if conn:
            conn.close()
            logger.debug("Connexion DB fermée.")


def initialize_schema() -> None:
    """
    Lit database/sql/schema.sql et l'exécute contre PostgreSQL.

    Le fichier SQL est idempotent (IF NOT EXISTS / CREATE OR REPLACE)
    → sécurisé à appeler à chaque démarrage de l'application.

    Raises:
        FileNotFoundError : schema.sql absent du disque
        psycopg2.Error    : erreur d'exécution SQL (loggée + re-raise)
    """
    logger.info(f"Chargement du schéma depuis : {_SCHEMA_SQL}")
    sql = _load_sql(_SCHEMA_SQL)

    with managed_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql)

    logger.info("Schéma PostGIS initialisé avec succès.")


def test_connection() -> bool:
    """
    Vérifie la connexion PostgreSQL + la disponibilité de PostGIS.
    Retourne True si tout est OK, False sinon.
    """
    try:
        with managed_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT version();")
                logger.info(f"PostgreSQL : {cur.fetchone()[0]}")

                cur.execute("SELECT PostGIS_Full_Version();")
                logger.info(f"PostGIS    : {cur.fetchone()[0][:80]}...")
        return True
    except Exception as exc:
        logger.error(f"Test de connexion ÉCHOUÉ : {exc}")
        return False
