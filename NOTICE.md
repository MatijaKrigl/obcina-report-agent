# Notice

This repository holds two projects with different owners: the agent project
(this fork's own work) and the dashboard it builds on. The data comes from
public sources with their own licenses.

## Covered by the MIT License

[`LICENSE`](LICENSE) covers the agent project:

- `obcina_agent/`, `evals/` (including `evals/results/`), `skills/`, `tests/`
- `Dockerfile`, `.dockerignore`, `render.yaml`, `.github/workflows/`,
  `pyproject.toml`, `uv.lock`, `.python-version`, `.env.example`
- `README.md`, `NOTICE.md`, `data/README.md`, `reports/`

## Not covered: the dashboard

The React dashboard comes from the group project
[dashboard-insights-slovenia](https://github.com/ursakumeljfaks/dashboard-insights-slovenia)
by Timen Bobnar, Matija Krigl, Urša Kumelj and Ciril Bohak. It is `src/`,
`public/`, `scripts/`, `index.html` and the Node.js files at the top level
(`package.json`, the lockfiles and the Vite, Vitest, TypeScript, Tailwind,
PostCSS, ESLint, Playwright and shadcn/ui configuration). That repository has
no license, so its authors keep all rights to it. Ask them before reusing it.

## Not covered: the data

The data files in `public/data/` and `src/data/`, and the SQLite database
`data/obcine.db` built from them, contain data from these sources:

| Data | Source | License |
| --- | --- | --- |
| Real-estate transactions, 2007-2025 | Surveying and Mapping Authority of the Republic of Slovenia (GURS), real estate market records | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| Statistical regions | GURS, register of spatial units | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| Average monthly salaries per municipality | Statistical Office of the Republic of Slovenia (SURS) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| Points of interest and distances to services | © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, via the Overpass API | [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) |

GURS asks that every publication of its data names GURS, the type of data and
the time the data refers to ([terms](https://www.e-prostor.gov.si/en/access-to-geodetic-data/)).
Data derived from OpenStreetMap, such as the `accessibility` table, stays under
the ODbL and must credit OpenStreetMap contributors.
