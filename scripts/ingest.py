"""CLI: ingest dbt artifacts and run the full triage / lineage / patch flow.

Usage:
    python scripts/ingest.py \
        --manifest path/to/manifest.json \
        --run-results path/to/run_results.json [--project-root path/to/dbt_project]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# allow `python scripts/ingest.py` from project root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.remediation import propose_patches
from agents.triage import triage_incident
from agents.vector_store import IncidentVectorStore
from core import lineage
from core.database import init_db, session_scope
from core.incident import ingest_artifacts, load_json
from integrations.slack_client import post_incident


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--run-results", required=True)
    parser.add_argument("--project-root", default=None,
                        help="Optional path to the dbt project for reading model SQL")
    parser.add_argument("--no-slack", action="store_true")
    args = parser.parse_args()

    manifest = load_json(args.manifest)
    run_results = load_json(args.run_results)
    project_root = Path(args.project_root) if args.project_root else None

    init_db()
    store = IncidentVectorStore()
    summary = []

    with session_scope() as session:
        incidents = ingest_artifacts(session, manifest, run_results)
        for inc in incidents:
            triage = triage_incident(session, inc)
            lineage.run_for_incident(session, manifest, inc)
            patches = propose_patches(
                session, inc, triage, project_root=project_root
            )
            session.flush()
            store.upsert_incident(
                inc.id,
                failure_message=inc.failure_message,
                model_name=inc.model_name,
                category=triage.category.value,
                root_cause=triage.root_cause,
            )

            slack_resp = None
            if not args.no_slack:
                slack_resp = post_incident(inc, triage, inc.blast_radius, patches)

            summary.append({
                "incident": inc.model_name,
                "category": triage.category.value,
                "confidence": round(triage.confidence, 2),
                "patches": len(patches),
                "blast_radius": inc.blast_radius.severity if inc.blast_radius else None,
                "slack": "ok" if slack_resp else "skipped",
            })

    print(json.dumps({"created": len(summary), "incidents": summary}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
