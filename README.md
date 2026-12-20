# GoldenHour

**The first-hour response platform for road-crash emergencies.**

> From crash location to capable care: measure highway access, expose trauma-care gaps, and support evidence-informed hospital dispatch.

GoldenHour is a web application with two parts:

- **Coverage Map:** for every kilometre of highway in a state, shows how long it takes to reach a hospital that can treat serious crash injuries. Each kilometre is coloured green (≤ 30 min), amber (30–60 min) or red (> 60 min), with statistics per district and per highway, a ranked list of *golden-hour gaps*, and a **what-if planner** that shows how coverage would change with a new trauma centre.
- **Dispatch Assistant:** a dispatcher clicks a crash location and picks a severity. GoldenHour returns the **top 3 hospitals** with routes, ranked by travel time, trauma capability and cashless-scheme designation. It also explains when the nearest facility is the wrong choice, and suggests stabilising first when no suitable hospital is within the golden hour.

> **Decision support only.** Capability levels are simplified and are not medical advice. Results are only as good as the hospital data you load; every hospital shows a data-confidence label.

| Coverage map | Dispatch |
|---|---|
| ![Coverage](docs/screenshots/coverage.png) | ![Dispatch](docs/screenshots/dispatch.png) |

*Screenshots use the fictional demo region and are illustrative, not real-world coverage evidence.*

---

## Contents
1. [Problem and solution](#problem-and-solution)
2. [Core capabilities](#core-capabilities)
3. [Routing and map accuracy](#routing-and-map-accuracy)
4. [Quick start](#quick-start)
5. [Real-world data setup](#real-world-data-setup)
6. [Architecture](#architecture)
7. [Configuration](#configuration)
8. [Testing and validation](#testing-and-validation)
9. [Limitations and responsible use](#limitations-and-responsible-use)

Further documentation: [Architecture](docs/ARCHITECTURE.md) · [API reference](docs/API.md) · [Test report](docs/TESTING.md) · OpenAPI spec: `docs/openapi.json`, plus live interactive docs at `/docs` when the server runs.

---

## Problem and solution

A crash victim's outcome can depend on reaching the right level of emergency care quickly. The nearest facility by straight-line distance may not have the required trauma capability, and a highway segment may be far outside a suitable hospital's response window.

GoldenHour addresses two linked planning and operational questions:

- **Where are the highway stretches with poor access to capable emergency care?**
- **For a reported crash, which reachable hospitals are appropriate for the reported severity, and what road route connects them?**

The platform is designed for emergency-response planning and dispatcher decision support. It does not replace emergency medical judgement, ambulance dispatch protocols, or verification by local authorities.

## Core capabilities

| Capability | What it provides | Why it matters |
|---|---|---|
| State/highway coverage | Road segments classified by estimated travel time to qualifying hospitals | Highlights areas outside the target response window |
| District and highway analytics | Coverage summaries, reachable kilometres, and gap percentages | Helps compare underserved regions |
| Golden-hour gap ranking | Ranked low-coverage stretches with map geometry | Focuses infrastructure and service planning |
| What-if trauma-centre planner | Recalculates coverage after proposed hospital locations | Tests potential investments before implementation |
| Severity-aware dispatch | Up to three suitable hospitals ranked by route time, capability, scheme status, and data confidence | Avoids choosing a nearby but unsuitable facility |
| Stabilise-first indication | Identifies a nearby stabilisation option when a capable hospital is beyond the threshold | Makes a potential transfer pathway visible |
| Hospital and user management | Hospital data import/editing, confidence labels, and role-based access | Supports controlled operational data maintenance |

### Hospital capability model

| Level | Simplified criteria | Intended dispatch use |
|---|---|---|
| **L1 — Trauma** | 24×7 emergency, CT, general surgery, plus neurosurgery or orthopaedics | Critical injuries |
| **L2 — Emergency** | 24×7 emergency, X-ray, and general surgery | Serious injuries |
| **L3 — Stabilisation** | 24×7 emergency care | Minor cases or initial stabilisation where appropriate |

These levels are simplified operational labels based on the project rules. They are not a certification of clinical capacity.

## Routing and map accuracy

GoldenHour builds a routable road graph from OpenStreetMap road geometry. The built-in engine respects mapped one-way directions, snaps points to nearby road geometry, and calculates travel time using road-class speed assumptions. An optional OSRM router can provide turn-aware road routes.

**Important map distinction:** a crash or hospital point may not lie exactly on a mapped road. The router estimates a short access hop between the point and the nearest road. That hop is a travel-time assumption, not a road. Dispatch responses expose two separate geometry fields:

- `route_geometry.road`: the road-network route geometry. This is drawn as the solid route line.
- `route_geometry.access`: separate straight-line connectors from the crash/hospital point to the mapped road, drawn as dashed approximate access links.

This prevents estimated off-road connectors from being presented as real roads (including apparent lines across water). It does not guarantee that OpenStreetMap data is complete or that a selected connector is physically traversable. Verify the route and access point before operational use.

## Quick start (5 minutes, demo data)

Requirements: **Python 3.11+**, **Node.js 18+** (for the frontend build). No database server is needed: the quick start uses SQLite.

```bash
# 1. Backend
cd backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp ../.env.example ../.env                              # then edit: set SECRET_KEY, and for the quick start:
#    DATABASE_URL=sqlite:///./data/goldenhour.db
python -m app.cli init-db                               # create tables
python -m app.cli create-user --email admin@example.org --password 'ChooseAStrongOne1' --role admin
python -m app.cli seed-demo                             # load the FICTIONAL demo region + run coverage

# 2. Frontend (build once; the backend serves it)
cd ../frontend
npm ci
npm run build

# 3. Run
cd ../backend
uvicorn app.main:app --port 8000
```

Open **http://localhost:8000** and sign in. More users (dispatchers, planners) can be added on the **Users** page.

**Developing the frontend with hot reload:** run `uvicorn app.main:app --reload --port 8000` in one terminal and `npm run dev` in `frontend/` in another, then open http://localhost:5173 (API calls are proxied to port 8000).

### Roles
| Role | Can do |
|---|---|
| **admin** | Everything: hospitals (add/edit/delete/import), users, settings, coverage runs, dispatch, what-if |
| **dispatcher** | Dispatch assistant and history; view coverage, gaps, hospitals |
| **planner** | View coverage, gaps, hospitals; use the what-if planner |

---

## Real-world data setup

All inputs are open data. Default state: Maharashtra, but any region works.

### 1. Roads (OpenStreetMap)
Download an OpenStreetMap extract (`.osm.pbf`). Geofabrik publishes India by zone, for example the **Western Zone** (which includes Maharashtra): <https://download.geofabrik.de/asia/india.html>. To cut a single state out of a zone you can use `osmium extract` with a boundary polygon (optional).

```bash
python -m app.cli import-roads /path/to/western-zone-latest.osm.pbf
```
- `--detail main` (default) routes on motorway → tertiary roads; `--detail full` adds local roads (slower, more memory).
- `--coverage-classes motorway,trunk,primary` (default) chooses which roads are sampled for the coverage map (national highways are mostly `trunk`/`motorway`, state highways mostly `primary` in OSM).
- Importing roads **deletes old coverage runs** (they refer to the old segments).

### 2. District boundaries (optional, for per-district statistics)
Any GeoJSON file with `Polygon`/`MultiPolygon` features and a district-name property works, e.g. district boundaries from the [Survey of India / data.gov.in](https://data.gov.in) or community datasets. Check the licence of the file you use.
```bash
python -m app.cli import-districts districts.geojson --name-field district
```

### 3. Hospitals
The best source is your state's health department list of hospitals and trauma centres, plus the list of hospitals designated under the **Cashless Treatment of Road Accident Victims Scheme, 2025** (published by the National Health Authority and the state health agencies).

- **CSV** (recommended): fill in `sample_data/hospitals_template.csv` (columns: name, lat, lon, capabilities as yes/no, `scheme_designated` yes/no/unknown, `data_confidence` verified/unverified/low, …) and import it from the **Hospitals** page or with:
  ```bash
  python -m app.cli import-hospitals --csv hospitals.csv
  ```
- **OpenStreetMap hospitals** (a starting list): `python -m app.cli import-hospitals --osm region.osm.pbf`. Their capabilities are unknown, so they come in as *low confidence*; verify and update them.

### 4. Calibrate and compute
1. **Calibrate speeds.** Compare GoldenHour's dispatch times with real drive times for 20–30 routes and set the **speed calibration factor** on the Settings page (typically 1.2–1.4).
2. Run coverage: **Settings → Run coverage now**, or `python -m app.cli run-coverage`.

---

## Configuration

All settings are environment variables, read from `.env` (see [`.env.example`](.env.example)).

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | SQLite file in `data/` | `postgresql+psycopg://user:pass@host:5432/db` recommended |
| `SECRET_KEY` | *(insecure dev value)* | Signs login tokens. **Required** when `ENV=production` |
| `ENV` | `development` | `production` refuses to start without a real `SECRET_KEY` |
| `ACCESS_TOKEN_MINUTES` | `480` | Session length |
| `CORS_ORIGINS` | `http://localhost:5173` | Only needed if the frontend is on another origin |
| `DATA_DIR` | `./data` | Road graph file and demo files |
| `ROUTER` | `builtin` | `builtin` (no extra service) or `osrm` |
| `OSRM_URL` | – | e.g. `http://osrm:5000` when `ROUTER=osrm` |
| `SNAP_MAX_KM` | `15` | Points further than this from any road are rejected |
| `ACCESS_SPEED_KMH` | `20` | Speed assumed for the off-road hop to the nearest road |
| `VITE_TILE_URL` | OSM tile server | Map tiles (build time). Use your own tile provider in production |

Scoring settings (speed factor, penalties, thresholds, coverage level) are stored in the database and edited on the **Settings** page.

---

## Running with PostgreSQL

```bash
createuser goldenhour -P && createdb goldenhour -O goldenhour
# .env: DATABASE_URL=postgresql+psycopg://goldenhour:<password>@localhost:5432/goldenhour
python -m app.cli init-db
```
No PostGIS extension is needed.

---

## Deployment with Docker

```bash
cp .env.example .env        # set POSTGRES_PASSWORD, SECRET_KEY, ADMIN_EMAIL, ADMIN_PASSWORD, ENV=production
docker compose up -d --build
docker compose exec app python -m app.cli create-user            # uses ADMIN_EMAIL / ADMIN_PASSWORD
# put data files in ./osm (mounted read-only at /osm), then:
docker compose exec app python -m app.cli import-roads /osm/region.osm.pbf
docker compose exec app python -m app.cli import-hospitals --csv /osm/hospitals.csv
docker compose exec app python -m app.cli run-coverage
```
The app listens on port 8000 and applies database migrations on start. In production, put it behind a reverse proxy with HTTPS (nginx, Caddy, or a cloud load balancer), and use a tile provider whose usage policy allows your traffic.

**Optional OSRM routing** (for very large regions or turn-level accuracy):
```bash
mkdir -p osm/osrm && cp region.osm.pbf osm/osrm/region.osm.pbf
docker run --rm -v "$PWD/osm/osrm:/data" ghcr.io/project-osrm/osrm-backend:v5.27.1 osrm-extract -p /opt/car.lua /data/region.osm.pbf
docker run --rm -v "$PWD/osm/osrm:/data" ghcr.io/project-osrm/osrm-backend:v5.27.1 osrm-partition /data/region.osrm
docker run --rm -v "$PWD/osm/osrm:/data" ghcr.io/project-osrm/osrm-backend:v5.27.1 osrm-customize /data/region.osrm
# .env: ROUTER=osrm, OSRM_URL=http://osrm:5000
docker compose --profile osrm up -d
```
You still run `import-roads`, because GoldenHour needs it to build the highway segments sampled for coverage.

> The Dockerfile and docker-compose file were written for this project but **could not be run in the development environment** (no Docker daemon was available). Everything they run (migrations, the CLI, uvicorn serving the built frontend) was tested directly. See [docs/TESTING.md](docs/TESTING.md).

---

## Testing and validation

The project includes backend routing, OSM import, API and permissions tests, frontend type/build tests, and browser end-to-end workflows. Run these locally before submission or deployment.

```bash
# Backend unit + API tests (SQLite by default)
cd backend && pip install -r requirements-dev.txt && pytest
# Same tests on PostgreSQL
TEST_DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/goldenhour_test pytest

# Frontend type check + unit tests
cd frontend && npm run build && npm test

# End-to-end browser test (needs a running server with the demo data and the 3 test users in the script header)
python -m playwright install chromium
python e2e/run_e2e.py http://127.0.0.1:8000

# Scale benchmark (synthetic 90,000-junction network)
python backend/scripts/benchmark.py
```

---

## Architecture

GoldenHour combines a React + Leaflet frontend, FastAPI backend, SQLAlchemy persistence, and a road-routing layer built from OpenStreetMap data. SQLite supports local demonstration; PostgreSQL is supported for deployment. Coverage and dispatch calculations run on the backend.

```
Browser (React + Leaflet)
        │ authenticated JSON API
        ▼
FastAPI ─────────────── PostgreSQL / SQLite
  ├── coverage and what-if services
  ├── severity-aware dispatch scoring
  ├── hospital and user management
  └── routing engine ── OSM-derived graph / optional OSRM
```

### Project structure

```
goldenhour/
├── backend/
│   ├── app/
│   │   ├── main.py              FastAPI app, middleware, error handlers, serves the built frontend
│   │   ├── config.py            Settings from environment variables
│   │   ├── db.py, models.py     SQLAlchemy engine and tables
│   │   ├── schemas.py           Request/response validation (Pydantic)
│   │   ├── security.py, deps.py Password hashing, JWT, login rate limiting, role checks
│   │   ├── cli.py               init-db, create-user, import-*, run-coverage, seed-demo
│   │   ├── demo.py              Fictional demo region generator
│   │   ├── api/                 auth, users, hospitals, analysis (coverage, gaps, what-if, dispatch, config)
│   │   ├── routing/             osm_import.py (OSM → graph), engine.py (built-in router + OSRM client)
│   │   └── services/            levels, coverage, dispatch, hospitals_io, districts, network
│   ├── alembic/                 Database migrations
│   ├── scripts/benchmark.py     Scale benchmark
│   └── tests/                   pytest suite
├── frontend/
│   └── src/
│       ├── api/                 Typed API client
│       ├── components/          Layout, map wrapper, shared UI
│       └── pages/               Coverage, Gaps, Dispatch, Hospitals, Settings, Users, Login
├── e2e/run_e2e.py               Playwright end-to-end test
├── docs/                        Architecture, API, test report, OpenAPI spec
├── sample_data/                 Hospital CSV template and the fictional demo hospital list
├── Dockerfile, docker-compose.yml, .env.example
```

---

## How it works

**Hospital capability levels** (from the project brief):

| Level | Criteria | Used for |
|---|---|---|
| L1 Trauma | 24x7 emergency + CT scan + general surgery + (neurosurgery or orthopaedics) | Critical injuries |
| L2 Emergency | 24x7 emergency + X-ray + general surgery | Serious injuries |
| L3 Stabilise | Any 24x7 emergency care | Minor injuries, or stabilising when no L1/L2 is reachable in time |

**Dispatch score** (lowest wins; weights are editable):
`score = travel_minutes × speed_factor + 15 (if not confirmed scheme-designated) + 10 (if low data confidence)`

**Coverage** = share of sampled highway length whose travel time to a qualifying hospital is within the golden-hour threshold (default 60 min, to an L1 hospital).

**Routing.** The built-in engine turns OpenStreetMap roads into a compact graph whose nodes are road junctions, with the road shape stored for drawing. A point is snapped onto the nearest piece of road (not just the nearest junction), and travel time along that partial stretch is counted. Coverage runs one multi-source shortest-path search on the reversed graph, so each road point learns its fastest hospital in a single pass. Details are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Limitations and responsible use

- **Travel times are modelled, not measured.** The built-in engine uses typical speeds per road class and a calibration factor. It does not include live traffic, time-of-day variation, emergency-driving conditions, or incident delays.
- **No ambulance-base data.** Coverage measures *crash site → hospital*. If you have ambulance base locations, the full chain (base → scene → hospital) is a natural extension.
- **Divided highways** mapped as two one-way roads in OSM are sampled twice, which slightly over-weights them in length percentages.
- **Turn restrictions** are not modelled by the built-in router (OSRM does model them).
- **Hospital data quality** is a major risk. Confidence labels communicate record quality, but the platform cannot independently verify facilities, equipment, staffing, beds, or scheme designation.
- **Access connectors** are estimated straight-line links, not verified drivable connections. They are separated visually from the mapped road route.
- **Map accuracy depends on OSM completeness.** Missing, outdated, private, restricted, or incorrectly tagged roads can affect reachability and route geometry.
- **Demo data is fictional.** Included demo results must not be interpreted as a real Maharashtra emergency-coverage assessment.
- **Not for autonomous emergency decisions.** Dispatchers must follow local protocols and verify hospital availability and suitability before transport.
- The login rate limiter is in memory (per server process). For multiple server instances, add a shared limiter (for example at the reverse proxy).
