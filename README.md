# ShiftRoute AI (PS-29)

Shared-cab planning for shift employees: a headcount-driven roster, pooled cab
routing with women's-safety rules, disruption repairs, an admin/night-desk
console and an AI assistant over MCP. FastAPI backend, CP-SAT optimiser,
LangGraph agent, React screens, SQLAlchemy on SQLite or MySQL.

## What it does

- **Roster**: a headcount-driven weekly roster (`WEEK` job) built from
  `shift_requirements`, plus a one-day "propose better shifts" optimiser.
- **Routing**: employees on the same shift wave are pooled into shared cabs
  (sedans and MUVs) chosen by CP-SAT; night trips with a protected rider get
  an escort or are held.
- **Safety**: a separate checker re-validates every trip (no woman first or
  last without an escort, order rules, ride time, consent, eligibility,
  double-booking) and holds anything unsafe.
- **Disruptions**: sickness, cab breakdowns and escort dropouts re-plan only
  what changed; urgent repairs apply at once, the rest wait for approval.
- **People screens**: employees see their cab, change their own status and
  raise tickets; admins and the night desk manage plans, repairs and tickets.
- **Assistant**: a LangGraph agent with approval gates, one MCP server per
  audience, calling the same API with the caller's own token.

## Requirements

- Python 3.11+ (3.12 used in CI)
- A MySQL 8 server (recommended) or plain SQLite for local/demo use
- Optional: Neo4j 5 (proximity graph and distances), OSRM (road distances),
  Azure OpenAI (chat assistant). Everything degrades gracefully when absent.

## Setup

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
```

Fill `.env`:

| Variable | Purpose |
| --- | --- |
| `PII_KEY`, `API_SECRET` | Fernet keys for the PII vault and login tokens |
| `DATABASE_URL` | `mysql+pymysql://user:pass@host:3306/shiftroute`, or empty for SQLite |
| `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD` | Proximity graph; leave blank to use the geographic fallback |
| `AZURE_OPENAI_ENDPOINT/KEY/DEPLOYMENT` | Chat assistant; leave blank to run without chat |
| `DEMO_TODAY`, `DEMO_NOW` | Optional pin of the demo clock; when unset both derive from the loaded roster data |

Generate keys:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### MySQL

`docker-compose.yaml` starts MySQL 8.4 and Neo4j 5 with the credentials in
`.env` (`MYSQL_PASSWORD`, `MYSQL_ROOT_PASSWORD`, `NEO4J_PASSWORD`). With the
containers running:

```bash
python -m scripts.setup_mysql   # creates the database and application user
```

Then set `DATABASE_URL` in `.env`
(`mysql+pymysql://shiftroute:<password>@127.0.0.1:3306/shiftroute`).

### Neo4j (optional)

```bash
python -m scripts.sync_graph    # copies employees and neighbourhood links into the graph
```

Set `solver.neighbor_source: neo4j` and `distance.source: neo4j` in
`config/settings.yaml` to use it. Remote endpoints are opt-in per environment
(`graph.allow_remote_endpoint`, `routing.allow_remote_endpoint`).

## Load demo data and users

```bash
python -m scripts.load_data          # employees, roster, availability CSV/Excel
python -m scripts.create_users       # prints one-time passwords
python -m scripts.demo_reset         # optional: replan and publish the demo day
```

The demo day is derived from the earliest service date in the loaded data, so
the demo never plans an empty day. `load_data --reset` drops all tables.

## Run

```bash
# API on :8000 (serves the built React app at /app)
python -m uvicorn backend.api.main:app --port 8000

# MCP servers for the assistant
python -m mcp_servers.server admin     # :8101
python -m mcp_servers.server employee  # :8102
```

`start.bat` does all three on Windows. Ports come from `config/settings.yaml`
(`mcp.ports`, `api.base_url`).

## Frontend

```bash
cd frontend/react-app
npm ci
npm run build        # output is copied to ../web_dist and served by the API
```

## Tests

```bash
python -m pytest -q
```

CI (`.github/workflows/ci.yml`) runs the suite on SQLite and MySQL and builds
the React app.

## Layout

```
backend/api        FastAPI: auth+sessions, jobs, plans, admin CRUD, chat, exports
backend/db         SQLAlchemy models and engine
backend/domain     policy, eligibility, KPIs, fleet repository, clock
backend/optimiser  waves, routes (CP-SAT), planner, weekly roster, repair, baseline
backend/safety     trip checker and publish transaction
backend/geo        distances (estimate/OSRM/Neo4j) and proximity graph
agent              LangGraph agent, prompts, skills
mcp_servers        MCP tool servers (admin, employee)
scripts            setup, data load, demo reset, CLI helpers
config             settings.yaml (fleet, limits, ports), policy.yaml (rules)
frontend/react-app React screens (admin, night desk, employee)
```

All operational numbers (fleet, seats, rates, windows, limits, ports, timeouts)
live in `config/settings.yaml` and `config/policy.yaml`, or in the database;
nothing is hardcoded in code.
