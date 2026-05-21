#!/usr/bin/env bash
# Run the bundled sample_dbt_project (DuckDB, no warehouse required),
# capture the failures it produces, and ingest them into DRA.
#
# Usage:
#   ./scripts/run_sample.sh
#
# This script is idempotent — re-running it will refresh artifacts and
# ingest again (DRA's ingest is itself idempotent per invocation_id).

set -e

PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SAMPLE_DIR="$PROJECT_ROOT/sample_dbt_project"

echo "==> 1/4  Ensuring dbt-duckdb is installed"
python -m pip install --quiet 'dbt-duckdb>=1.7,<2.0'

echo "==> 2/4  Compiling dbt project (so manifest.json is written even on failure)"
cd "$SAMPLE_DIR"
DBT_PROFILES_DIR=. dbt compile --quiet || true

echo "==> 3/4  Running dbt — broken model will fail, that's the point"
# We use `dbt build` so models + tests both run; '|| true' so the script
# doesn't abort when dbt exits non-zero.
DBT_PROFILES_DIR=. dbt build || true

cd "$PROJECT_ROOT"

if [[ ! -f "$SAMPLE_DIR/target/manifest.json" || ! -f "$SAMPLE_DIR/target/run_results.json" ]]; then
  echo "ERROR: dbt did not produce target/manifest.json or target/run_results.json" >&2
  exit 1
fi

echo "==> 4/4  Ingesting failed artifacts into DRA"
python "$PROJECT_ROOT/scripts/ingest.py" \
  --manifest      "$SAMPLE_DIR/target/manifest.json" \
  --run-results   "$SAMPLE_DIR/target/run_results.json" \
  --project-root  "$SAMPLE_DIR"

echo
echo "Done. Open http://localhost:8000/dashboard to see the incidents."
