# Data: `data/obcine.db`

A SQLite database built from the static data files of the original dashboard.
The MCP server reads it in read-only mode. The database file is not committed
(see `.gitignore`); rebuild it with one command.

## Build and validate

```bash
uv run python -m obcina_agent.build_db
uv run python -m obcina_agent.validate_db
```

`build_db` writes to `data/obcine.db.tmp` and renames it to `data/obcine.db`
only when every insert and constraint check succeeds, so a failed build never
leaves a half-written database behind. It prints how many rows each source
contributed and why any row was rejected.

`validate_db` runs 13 checks and writes [`reports/validation.md`](../reports/validation.md).
Hard checks fail the command (exit code 1); warnings document known data issues.

## Sources

| Source file | What it contains | Loaded into |
| --- | --- | --- |
| `public/data/transactions.json` | 25,488 real-estate transactions (GURS via the dashboard) | `transactions` |
| `src/data/realEstateData.ts` | Average gross and net monthly salary per municipality (SURS) | `salaries` |
| `src/data/municipalityAccessibilityLatest.ts` | Distances from sold apartments to services (OpenStreetMap) | `accessibility` |
| `src/data/municipalityCoordinates.ts` | Approximate centre of each municipality | `municipalities` |
| `public/data/SR.geojson` | Polygons of the 12 statistical regions | `regions`, and `municipalities.region_id` |

The coordinates file is the master list of municipalities. Each municipality's
region is found by testing which region polygon contains its centre
(point-in-polygon, ray casting). Every centre falls in exactly one region,
otherwise the build stops.

## Tables

```
regions 1 ──< municipalities 1 ──< transactions
                     │ 1
                     ├──< municipality_aliases
                     ├──1 salaries
                     └──1 accessibility
load_log (one row per source file, no relations)
```

| Table | Rows | Key | Contents |
| --- | ---: | --- | --- |
| `regions` | 12 | `region_id` (SR_ID) | Region name, area in km² |
| `municipalities` | 196 | `municipality_id` | Display name, upper-case `name_key` for lookups, `region_id`, centre lat/lon |
| `municipality_aliases` | 3 | `alias_key` | Abbreviated spellings (`SV. TROJICA V SLOV. GORICAH`) mapped to the full name |
| `transactions` | 25,480 | `transaction_id` | `sale_year`, `price_per_m2` (EUR), `area_m2`, `property_type`, lat/lon |
| `salaries` | 196 | `municipality_id` | `avg_gross_eur`, `avg_net_eur` per month, `source_note` |
| `accessibility` | 196 | `municipality_id` | Median distances in metres and shares within a radius, for `reference_year` |
| `load_log` | 5 | `source` | Rows read, loaded and rejected per source file, and its SHA-256 |

`property_type` values: `stanovanje` (apartment, 99.4 % of rows), `hisa` (house),
`poslovni` (commercial), `garaza` (garage), `klet_shramba` (cellar or storage), `drugo` (other).

Averages are not stored. Only individual transactions are stored, and every
average is computed by SQL, so there is one source of truth.

## Views

| View | One row per | Contents |
| --- | --- | --- |
| `v_municipality_year` | municipality and year | Apartment sales only: count, average price per m², average area |
| `v_municipality_summary` | municipality (all 196) | Apartments sold 2021–2025: count, average price per m², average area, salary, region, `affordability_ratio` (price per m² ÷ net monthly salary) and `reliability` (`high` ≥ 15 sales, `medium` ≥ 5, `low` below 5) |

The summary view uses `LEFT JOIN`, so a municipality with no apartment sale in
2021–2025 (Mirna Peč) still appears, with `n_transactions = 0` and NULL prices.

## Known issues

These are reported as warnings in `reports/validation.md`.

- **Rejected transactions.** 8 transactions have an empty municipality name and are not loaded.
- **Abbreviated duplicates.** `realEstateData.ts` lists Sveta Trojica and Sveti Jurij
  v Slovenskih goricah twice, once abbreviated, with different salaries. The full-name
  row is kept. Sales recorded under the abbreviated name are merged into the full name.
- **Coverage.** 196 of Slovenia's 212 municipalities appear in the sources.
- **Sparse early years.** 757 transactions are from 2007–2020, most of them from 2020.
  Treat 2021–2025 as the reliable period.
- **Identical rows.** 220 transactions repeat another row in every field except the id.
  They are kept, because identical flats in one building can sell for the same price.
- **Dropped columns.** `rooms` is empty in every row. `medianRailStopM` equals
  `medianBusStopM` in 160 of 198 rows, which looks like a bug in the original pipeline.
  Neither column is loaded.
- **Salary year.** The salary source does not say which year the averages are for.
- **Dashboard differences.** For 4 municipalities (Brezovica, Idrija, Ljubljana,
  Slovenj Gradec) the dashboard's precomputed counts differ slightly from the
  transactions file. The database follows the transactions file.
- **Display names.** Names are title-cased from the upper-case source keys, so a few
  differ from the official spelling (`Novo Mesto` instead of `Novo mesto`). Look up
  municipalities by `name_key` or case-insensitively.
