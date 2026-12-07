-- Schema of data/obcine.db, built by obcina_agent/build_db.py from the
-- dashboard's static data files. Prices are stored only as individual
-- transactions; every average is computed by SQL (see the views at the end).

PRAGMA foreign_keys = ON;

-- 12 SURS statistical regions (from public/data/SR.geojson).
CREATE TABLE regions (
    region_id INTEGER PRIMARY KEY,               -- SR_ID, 1..12
    name      TEXT    NOT NULL UNIQUE,           -- e.g. 'Osrednjeslovenska'
    area_km2  REAL    NOT NULL CHECK (area_km2 > 0)
);

-- One row per municipality (obcina). The hub every other table joins to.
CREATE TABLE municipalities (
    municipality_id INTEGER PRIMARY KEY,
    name            TEXT    NOT NULL UNIQUE,     -- display name, e.g. 'Cerklje na Gorenjskem'
    name_key        TEXT    NOT NULL UNIQUE,     -- lookup key, e.g. 'CERKLJE NA GORENJSKEM'
    region_id       INTEGER NOT NULL REFERENCES regions (region_id),
    lat             REAL    NOT NULL CHECK (lat BETWEEN 45.4 AND 46.9),  -- approximate centre
    lon             REAL    NOT NULL CHECK (lon BETWEEN 13.3 AND 16.7)
);

-- Abbreviated spellings found in the sources, mapped to the full name.
CREATE TABLE municipality_aliases (
    alias_key       TEXT    PRIMARY KEY,         -- e.g. 'SV. TROJICA V SLOV. GORICAH'
    municipality_id INTEGER NOT NULL REFERENCES municipalities (municipality_id)
);

-- Fact table: one row per real-estate transaction (GURS data via the dashboard).
CREATE TABLE transactions (
    transaction_id  INTEGER PRIMARY KEY,         -- id from transactions.json
    municipality_id INTEGER NOT NULL REFERENCES municipalities (municipality_id),
    sale_year       INTEGER NOT NULL CHECK (sale_year BETWEEN 2000 AND 2030),
    price_per_m2    REAL    NOT NULL CHECK (price_per_m2 > 0),   -- EUR per m2
    area_m2         REAL    NOT NULL CHECK (area_m2 > 0),
    property_type   TEXT    NOT NULL,            -- 'stanovanje' (apartment), 'hisa', 'poslovni', ...
    lat             REAL,
    lon             REAL
);

CREATE INDEX idx_transactions_municipality_year ON transactions (municipality_id, sale_year);
CREATE INDEX idx_transactions_year ON transactions (sale_year);

-- Average monthly salaries per municipality (SURS via the dashboard; year not documented).
CREATE TABLE salaries (
    municipality_id INTEGER PRIMARY KEY REFERENCES municipalities (municipality_id),
    avg_gross_eur   REAL NOT NULL CHECK (avg_gross_eur > 0),
    avg_net_eur     REAL NOT NULL CHECK (avg_net_eur > 0),
    source_note     TEXT NOT NULL
);

-- Access to services for the municipality's latest sale year (OpenStreetMap via the dashboard).
-- Medians are distances in metres from sold apartments to the nearest point of interest;
-- shares are the fraction of sold apartments within the given radius.
CREATE TABLE accessibility (
    municipality_id        INTEGER PRIMARY KEY REFERENCES municipalities (municipality_id),
    reference_year         INTEGER NOT NULL,
    sample_count           INTEGER NOT NULL CHECK (sample_count >= 0),
    median_school_m        REAL CHECK (median_school_m >= 0),
    median_grocery_m       REAL CHECK (median_grocery_m >= 0),
    median_pharmacy_m      REAL CHECK (median_pharmacy_m >= 0),
    median_healthcare_m    REAL CHECK (median_healthcare_m >= 0),
    median_park_m          REAL CHECK (median_park_m >= 0),
    median_bus_stop_m      REAL CHECK (median_bus_stop_m >= 0),
    median_motorway_geom_m REAL CHECK (median_motorway_geom_m >= 0),   -- straight line
    median_motorway_drive_m REAL CHECK (median_motorway_drive_m >= 0), -- by road
    share_school_500m      REAL CHECK (share_school_500m BETWEEN 0 AND 1),
    share_school_1000m     REAL CHECK (share_school_1000m BETWEEN 0 AND 1),
    share_grocery_500m     REAL CHECK (share_grocery_500m BETWEEN 0 AND 1),
    share_grocery_1000m    REAL CHECK (share_grocery_1000m BETWEEN 0 AND 1),
    share_pharmacy_1000m   REAL CHECK (share_pharmacy_1000m BETWEEN 0 AND 1),
    share_pharmacy_2000m   REAL CHECK (share_pharmacy_2000m BETWEEN 0 AND 1)
);

-- Provenance: what each source file contributed to this build.
CREATE TABLE load_log (
    source        TEXT    PRIMARY KEY,           -- path relative to the repository root
    rows_read     INTEGER NOT NULL,
    rows_loaded   INTEGER NOT NULL,
    rows_rejected INTEGER NOT NULL,
    sha256        TEXT    NOT NULL,
    CHECK (rows_read = rows_loaded + rows_rejected)
);

-- Apartment prices per municipality and year.
CREATE VIEW v_municipality_year AS
SELECT
    t.municipality_id,
    m.name                         AS municipality,
    t.sale_year,
    COUNT(*)                       AS n_transactions,
    ROUND(AVG(t.price_per_m2), 2)  AS avg_price_per_m2,
    ROUND(AVG(t.area_m2), 2)       AS avg_area_m2
FROM transactions AS t
JOIN municipalities AS m ON m.municipality_id = t.municipality_id
WHERE t.property_type = 'stanovanje'
GROUP BY t.municipality_id, t.sale_year;

-- One row per municipality: apartment prices 2021-2025, salary, region and
-- the dashboard's affordability ratio and reliability thresholds.
-- LEFT JOINs keep municipalities that have no apartment sale in the period.
CREATE VIEW v_municipality_summary AS
WITH prices AS (
    SELECT
        municipality_id,
        COUNT(*)          AS n_transactions,
        AVG(price_per_m2) AS avg_price_per_m2,
        AVG(area_m2)      AS avg_area_m2
    FROM transactions
    WHERE property_type = 'stanovanje'
      AND sale_year BETWEEN 2021 AND 2025
    GROUP BY municipality_id
)
SELECT
    m.municipality_id,
    m.name                                        AS municipality,
    r.name                                        AS region,
    COALESCE(p.n_transactions, 0)                 AS n_transactions,
    ROUND(p.avg_price_per_m2, 2)                  AS avg_price_per_m2,
    ROUND(p.avg_area_m2, 2)                       AS avg_area_m2,
    s.avg_net_eur,
    s.avg_gross_eur,
    ROUND(p.avg_price_per_m2 / s.avg_net_eur, 2)  AS affordability_ratio,
    CASE
        WHEN COALESCE(p.n_transactions, 0) >= 15 THEN 'high'
        WHEN COALESCE(p.n_transactions, 0) >= 5  THEN 'medium'
        ELSE 'low'
    END                                           AS reliability
FROM municipalities AS m
JOIN regions AS r        ON r.region_id = m.region_id
LEFT JOIN prices AS p    ON p.municipality_id = m.municipality_id
LEFT JOIN salaries AS s  ON s.municipality_id = m.municipality_id;
