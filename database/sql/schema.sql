-- ============================================================
-- schema.sql
-- Tunisie Telecom Coverage Scraper — DDL complet
--
-- USAGE :
--   Exécution manuelle :
--     psql -U postgres -d tt_coverage -f database/sql/schema.sql
--
--   Exécution depuis Python :
--     connection.py lit et exécute ce fichier au démarrage
--     (voir initialize_schema() dans connection.py)
--
-- ORDRE D'EXÉCUTION :
--   1. Extensions PostGIS
--   2. Table principale
--   3. Index standard
--   4. Index spatial GIST
--   5. Index JSONB GIN
--   6. Vue enrichie
--
-- IDEMPOTENCE :
--   Tous les statements utilisent IF NOT EXISTS / CREATE OR REPLACE
--   → Sécurisé à relancer plusieurs fois sans erreur ni perte de données
-- ============================================================


-- ============================================================
-- SECTION 1 : EXTENSIONS
-- ============================================================
-- PostGIS : ajoute les types géospatiaux (GEOMETRY, GEOGRAPHY)
--           et les fonctions ST_* à PostgreSQL
-- postgis_topology : support des topologies (réseaux, adjacences)
--                    optionnel pour ce POC mais recommandé pour
--                    des analyses réseau télécom futures
-- ============================================================

CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS postgis_topology;


-- ============================================================
-- SECTION 2 : TABLE PRINCIPALE
-- ============================================================
--
-- coverage_eligibility
-- --------------------
-- Stocke un enregistrement de couverture par zone géographique
-- et par jour de scraping.
--
-- COLONNES :
--
--   id
--     Clé primaire auto-incrémentée. Type SERIAL = INTEGER avec
--     séquence automatique. Suffit pour ce volume de données.
--
--   area_zone
--     Nom lisible de la zone géographique tel que retourné par
--     l'autocomplétion du site (ex: "Oualegh, Djerba").
--     VARCHAR(255) couvre tous les noms de localités tunisiennes.
--
--   latitude / longitude
--     Coordonnées WGS84 en degrés décimaux (standard GPS).
--     Stockées comme DOUBLE PRECISION (64-bit IEEE 754) pour
--     conserver une précision de ~1.1mm à l'équateur.
--     Gardées séparément en plus de `geom` pour :
--       - Compatibilité avec des outils ne supportant pas PostGIS
--       - Lisibilité directe sans appel de fonction ST_*
--       - Exports CSV/Excel sans transformation
--
--   geom
--     Colonne PostGIS de type GEOMETRY(Point, 4326).
--     SRID 4326 = WGS84, le système de référence GPS universel.
--     GENERATED ALWAYS AS (...) STORED signifie que PostgreSQL
--     calcule automatiquement cette colonne depuis longitude +
--     latitude à chaque INSERT/UPDATE — aucune valeur à fournir.
--     ST_MakePoint(longitude, latitude) : attention à l'ordre —
--     PostGIS/GeoJSON utilisent (X=longitude, Y=latitude),
--     contrairement à l'usage courant (lat, lon).
--
--   eligibility_offer
--     JSONB (Binary JSON) stockant les flags d'éligibilité par
--     type d'offre. Exemple :
--       {"4G": true, "5G": false, "ADSL": true, "FTTH": false}
--     Avantages de JSONB vs JSON :
--       - Stockage binaire → lectures plus rapides
--       - Support des index GIN → requêtes sur clés/valeurs
--       - Déduplication des clés, tri interne
--     Avantages de JSONB vs colonnes séparées (col_4g, col_5g...) :
--       - Schema flexible : nouvelles offres sans ALTER TABLE
--       - Requêtes : WHERE eligibility_offer @> '{"4G": true}'
--
--   scraped_at
--     Timestamp avec fuseau horaire (TIMESTAMPTZ) de la collecte.
--     DEFAULT NOW() = heure PostgreSQL serveur en UTC si
--     timezone=UTC dans postgresql.conf (recommandé).
--     Toujours stocker en UTC, convertir à l'affichage.
--
-- CONTRAINTE uq_area_daily :
--     Un seul enregistrement par (zone, jour calendaire).
--     scraped_at::date extrait la date sans l'heure.
--     Sur conflit, l'INSERT fait un UPSERT (DO UPDATE dans le
--     repository.py) — les données du jour sont écrasées par
--     les plus récentes, pas dupliquées.
-- ============================================================

CREATE TABLE IF NOT EXISTS coverage_eligibility (

    id                  SERIAL                  PRIMARY KEY,

    area_zone           VARCHAR(255)            NOT NULL,

    latitude            DOUBLE PRECISION        NOT NULL
                            CONSTRAINT chk_latitude
                            CHECK (latitude BETWEEN -90 AND 90),

    longitude           DOUBLE PRECISION        NOT NULL
                            CONSTRAINT chk_longitude
                            CHECK (longitude BETWEEN -180 AND 180),

    geom                GEOMETRY(Point, 4326)   GENERATED ALWAYS AS (
                            ST_SetSRID(
                                ST_MakePoint(longitude, latitude),
                                4326
                            )
                        ) STORED,

    eligibility_offer   JSONB                   NOT NULL
                            DEFAULT '{}',

    scraped_at          TIMESTAMPTZ             NOT NULL
                            DEFAULT NOW(),

    CONSTRAINT uq_area_daily
        UNIQUE (area_zone, (scraped_at::date))

);

-- Commentaires de table et colonnes (visibles dans pgAdmin / DBeaver)
COMMENT ON TABLE  coverage_eligibility
    IS 'Éligibilité couverture télécom Tunisie Telecom par zone géographique';
COMMENT ON COLUMN coverage_eligibility.id
    IS 'Clé primaire auto-incrémentée';
COMMENT ON COLUMN coverage_eligibility.area_zone
    IS 'Nom de la localité tel que retourné par le site';
COMMENT ON COLUMN coverage_eligibility.latitude
    IS 'Latitude WGS84 en degrés décimaux [-90, 90]';
COMMENT ON COLUMN coverage_eligibility.longitude
    IS 'Longitude WGS84 en degrés décimaux [-180, 180]';
COMMENT ON COLUMN coverage_eligibility.geom
    IS 'Point PostGIS SRID 4326 — calculé automatiquement depuis (longitude, latitude)';
COMMENT ON COLUMN coverage_eligibility.eligibility_offer
    IS 'Map offre → éligibilité. Ex: {"4G": true, "5G": false, "ADSL": true}';
COMMENT ON COLUMN coverage_eligibility.scraped_at
    IS 'Timestamp UTC de la collecte';


-- ============================================================
-- SECTION 3 : INDEX STANDARD
-- ============================================================
--
-- idx_coverage_area
--   B-tree sur area_zone.
--   Optimise : WHERE area_zone = 'Oualegh, Djerba'
--   Complexité : O(log n) au lieu de O(n) sans index.
--
-- idx_coverage_scraped
--   B-tree descendant sur scraped_at.
--   Optimise : ORDER BY scraped_at DESC (requête la plus fréquente)
--   et les filtres de plage de dates : WHERE scraped_at > '2026-01-01'
-- ============================================================

CREATE INDEX IF NOT EXISTS idx_coverage_area
    ON coverage_eligibility (area_zone);

CREATE INDEX IF NOT EXISTS idx_coverage_scraped
    ON coverage_eligibility (scraped_at DESC);


-- ============================================================
-- SECTION 4 : INDEX SPATIAL GIST
-- ============================================================
--
-- idx_coverage_geom
--   GiST (Generalized Search Tree) sur la colonne géométrique.
--   OBLIGATOIRE pour que les fonctions PostGIS soient performantes.
--   Sans cet index, ST_DWithin / ST_Intersects font un full scan.
--
--   Optimise :
--     ST_DWithin(geom, point, rayon)   -- zones dans un rayon
--     ST_Intersects(geom, polygone)    -- zones dans un polygone
--     ST_Within(geom, polygone)        -- zones contenues dans
--
--   Complexité avec index : O(log n)
--   Complexité sans index : O(n) — inacceptable à grande échelle
-- ============================================================

CREATE INDEX IF NOT EXISTS idx_coverage_geom
    ON coverage_eligibility USING GIST (geom);


-- ============================================================
-- SECTION 5 : INDEX JSONB GIN
-- ============================================================
--
-- idx_coverage_offers
--   GIN (Generalized Inverted Index) sur le champ JSONB.
--   Permet des recherches sur le contenu du JSON sans full scan.
--
--   Optimise :
--     WHERE eligibility_offer @> '{"4G": true}'
--       → toutes les zones avec 4G
--     WHERE eligibility_offer ? '5G'
--       → toutes les zones ayant une clé 5G (peu importe la valeur)
--     WHERE eligibility_offer @> '{"4G": true, "FTTH": true}'
--       → zones avec 4G ET FTTH
-- ============================================================

CREATE INDEX IF NOT EXISTS idx_coverage_offers
    ON coverage_eligibility USING GIN (eligibility_offer);


-- ============================================================
-- SECTION 6 : VUE ENRICHIE
-- ============================================================
--
-- v_coverage_eligibility
--   Vue de lecture seule qui expose toutes les colonnes plus :
--
--   geom_wkt
--     Géométrie en format texte WKT (Well-Known Text).
--     Ex: "POINT(10.8512 33.8765)"
--     Lisible par humains, importable dans QGIS / ArcGIS.
--
--   geom_geojson
--     Géométrie en format GeoJSON (standard web cartographie).
--     Ex: {"type":"Point","coordinates":[10.8512,33.8765]}
--     Directement utilisable par Leaflet, Mapbox, D3.js.
--
--   offer_4g / offer_5g / offer_adsl / offer_ftth
--     Extraction des offres clés depuis le JSONB sous forme de
--     colonnes texte séparées. Facilite les filtres dans DBeaver
--     et les exports sans connaître la syntaxe JSONB.
--     NULL si la clé n'existe pas pour cette zone.
--
--   CREATE OR REPLACE : mise à jour sans DROP/CREATE séquentiel.
-- ============================================================

CREATE OR REPLACE VIEW v_coverage_eligibility AS
SELECT
    id,
    area_zone,
    latitude,
    longitude,
    ST_AsText(geom)             AS geom_wkt,
    ST_AsGeoJSON(geom)::json    AS geom_geojson,
    eligibility_offer,
    eligibility_offer ->> '4G'      AS offer_4g,
    eligibility_offer ->> '5G'      AS offer_5g,
    eligibility_offer ->> 'ADSL'    AS offer_adsl,
    eligibility_offer ->> 'FTTH'    AS offer_ftth,
    scraped_at
FROM coverage_eligibility
ORDER BY scraped_at DESC;

COMMENT ON VIEW v_coverage_eligibility
    IS 'Vue enrichie : ajoute WKT, GeoJSON et colonnes offres extraites du JSONB';