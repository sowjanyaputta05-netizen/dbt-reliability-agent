# dbt Reliability Agent (DRA)

An end-to-end, approval-gated incident management system for dbt pipelines.

> **Ingest → Triage → Propose → Validate → Approve → PR**

DRA watches your dbt runs, opens a structured incident for every failure,
classifies the root cause (LLM or heuristic), computes the lineage-aware
**blast radius**, proposes a concrete SQL patch, runs static safety checks,
asks a human to approve via API / Slack / dashboard, and — only on approval —
opens a GitHub Pull Request. Every action is recorded in an immutable audit
log.

## Architecture

```
dbt run failure
        │
        ▼
┌───────────────────────┐    ┌──────────────────────────┐
│ core/incident.py      │ ─► │ core/lineage.py          │
│ ingest manifest +     │    │ BFS blast radius          │
│ run_results           │    │ (models / exposures /     │
│                       │    │  metrics, severity)      │
└──────────┬────────────┘    └──────────────┬───────────┘
           │                                 │
           ▼                                 ▼
┌──────────────────────┐         ┌──────────────────────┐
│ agents/triage.py     │         │ agents/remediation.py│
│ Heuristic | LLM      │ ──────► │ SQL patch proposal   │
│ category + confidence│         │ + validator/safety   │
└──────────┬───────────┘         └──────────┬───────────┘
           │                                 │
           ▼                                 ▼
                   ┌──────────────────────────────┐
                   │ api/ (FastAPI)               │
                   │  /incidents  /audit  /slack  │
                   └──────────────┬───────────────┘
                                  │
            ┌─────────────────────┼─────────────────────┐
            ▼                     ▼                     ▼
       Slack Block Kit       Dashboard HTML         REST API
       (approve / reject)    (read-only viewer)     (CI / scripts)
                                  │
                       human approval lands
                                  ▼
                   ┌──────────────────────────────┐
                   │ integrations/github_client.py│
                   │  open PR with structured body│
                   └──────────────┬───────────────┘
                                  ▼
                    ┌────────────────────────────┐
                    │ audit_event (immutable)    │
                    └────────────────────────────┘
```

`agents/vector_store.py` (ChromaDB w/ TF-IDF fallback) indexes every past
incident so future triage can look up similar prior failures.

## Project layout

```
dbt-reliability-agent/
├── core/
│   ├── models.py          # SQLAlchemy ORM
│   ├── database.py        # engine + session
│   ├── incident.py        # dbt artifact ingestion
│   ├── lineage.py         # BFS blast radius
│   └── audit.py           # immutable event log
├── agents/
│   ├── triage.py          # dual-mode (Heuristic + Claude)
│   ├── remediation.py     # SQL patch builders
│   └── vector_store.py    # similarity search
├── validator/
│   ├── safety.py          # static SQL safety checks
│   └── dbt_runner.py      # optional dbt compile/test
├── integrations/
│   ├── slack_client.py    # Block Kit + signature verification
│   └── github_client.py   # PR creation
├── api/
│   ├── main.py            # FastAPI app
│   └── routes/
│       ├── incidents.py
│       ├── audit.py
│       └── slack.py       # interactivity webhook
├── dashboard/
│   └── index.html         # read-only single-file viewer
├── scripts/
│   ├── ingest.py          # CLI runner
│   └── demo.py            # end-to-end demo
├── tests/                 # pytest suite + fixtures
├── requirements.txt
├── .env.example
└── README.md
```

## Quick start

```bash
# 1. Create a virtualenv and install
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. Copy env template
cp .env.example .env       # fill in keys you actually need

# 3. Run the end-to-end demo (no external services required)
python scripts/demo.py

# 4. Start the API + dashboard
uvicorn api.main:app --reload --port 8000
# open http://localhost:8000/dashboard

# 5. Ingest your own dbt artifacts
python scripts/ingest.py \
  --manifest path/to/target/manifest.json \
  --run-results path/to/target/run_results.json \
  --project-root path/to/your/dbt_project
```

## Try it with the bundled sample dbt project

Don't have a dbt project handy? A minimal one is included under
`sample_dbt_project/` (DuckDB-backed, no warehouse needed). It contains:

- `stg_customers` — a working staging model
- `stg_orders` — intentionally broken (references a non-existent column)
- `dim_customers`, `fct_orders` — downstream models so blast radius is interesting
- A `schema.yml` with `unique` / `not_null` / `relationships` tests

Run the whole loop with one command (with `uvicorn` already serving on :8000):

```bash
./scripts/run_sample.sh
```

The script installs `dbt-duckdb`, runs `dbt build` against the sample project
(captures the failure), and ingests the resulting `manifest.json` +
`run_results.json` into DRA. Refresh the dashboard and you'll see real
incidents — schema drift on `stg_orders`, plus any failed tests — with
blast radius, proposed patches, and an audit trail.

## Configuration (.env)

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Enables LLM triage mode. |
| `ANTHROPIC_MODEL` | Claude model id (default `claude-sonnet-4-5`). |
| `TRIAGE_MODE` | `heuristic` (default) or `llm`. |
| `DATABASE_URL` | SQLite by default; switch to Postgres for prod. |
| `CHROMA_DIR` | Persistent vector store path. |
| `SLACK_BOT_TOKEN` / `SLACK_SIGNING_SECRET` / `SLACK_CHANNEL_ID` | Slack alerts + signed interactivity. |
| `GITHUB_TOKEN` / `GITHUB_REPO` / `GITHUB_BASE_BRANCH` | PR creation target. |
| `DBT_PROJECT_DIR` / `DBT_PROFILES_DIR` | Optional dbt compile/test validation. |
| `API_SECRET_KEY` | Reserved for HMAC-protected endpoints. |
| `DASHBOARD_BASE_URL` | Public URL used in Slack "Open in dashboard" buttons. |

Any integration whose env var is missing degrades gracefully: Slack becomes
a no-op, GitHub returns a dry-run result, LLM triage falls back to
heuristic, the vector store uses an in-memory TF-IDF index.

## Capabilities at a glance

| Capability | Where |
|---|---|
| Automated incident detection | `core/incident.py` (parses manifest + run_results) |
| AI triage (LLM + heuristic) | `agents/triage.py` |
| Lineage-aware blast radius | `core/lineage.py` (BFS over `child_map`) |
| SQL patch proposals | `agents/remediation.py` |
| Static safety validation | `validator/safety.py` |
| Optional dbt compile/test | `validator/dbt_runner.py` |
| Human-in-the-loop approval | `api/routes/incidents.py`, `api/routes/slack.py` |
| GitHub PR creation | `integrations/github_client.py` |
| Slack Block Kit alerts | `integrations/slack_client.py` |
| Immutable audit trail | `core/audit.py` (`audit_event` table) |
| Institutional learning | `agents/vector_store.py` (ChromaDB / TF-IDF) |
| Read-only dashboard | `dashboard/index.html` |

## Differentiation

- **End-to-end loop:** most tools stop at alerting; DRA goes all the way to PR.
- **dbt-native:** speaks manifest, models, tests, lineage, compile.
- **Approval-gated:** zero auto-apply. Every decision stored with approver,
  channel, timestamp, comment.
- **Dual-mode agent:** deterministic heuristics for reproducible tests;
  LLM for richer reasoning when available.
- **Lineage-first:** blast radius is a first-class object on every incident.

## Tests

```bash
pip install -r requirements.txt
pytest -v
```

The test suite uses an isolated SQLite DB and the bundled
`tests/fixtures/{manifest,run_results}.json` to exercise ingestion, triage,
lineage, remediation, safety, and the FastAPI routes.

## Security notes

* Patches are **never** executed by DRA. The only side-effects come from
  GitHub PR creation, which is gated by explicit human approval.
* Slack webhook handler verifies `X-Slack-Signature` when
  `SLACK_SIGNING_SECRET` is set.
* Audit log is append-only (no `update`/`delete` helpers exposed).
* CORS in `api/main.py` is permissive for local dev — tighten before
  deploying.

## License

MIT — see LICENSE.
