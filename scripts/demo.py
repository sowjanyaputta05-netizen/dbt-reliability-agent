"""End-to-end demo of the dbt Reliability Agent.

Walks through every stage of the pipeline against the bundled sample
artifacts. Designed to run without any external services — Slack and
GitHub calls fall back to no-op / dry-run when credentials are missing.
"""
from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.remediation import propose_patches
from agents.triage import HeuristicTriage, triage_incident
from agents.vector_store import IncidentVectorStore
from core import lineage
from core.database import drop_db, init_db, session_scope
from core.incident import ingest_artifacts, load_json
from core.models import IncidentStatus, PatchStatus, Approval, ApprovalChannel, ApprovalDecision, PullRequestRecord
from core.audit import Actions, log_event, list_events
from integrations.github_client import open_pr
from integrations.slack_client import build_incident_blocks

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def banner(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def main() -> int:
    # Fresh DB each run so the demo is reproducible.
    drop_db()
    init_db()

    manifest = load_json(FIXTURES / "manifest.json")
    run_results = load_json(FIXTURES / "run_results.json")
    store = IncidentVectorStore()

    banner("1. Ingest artifacts")
    with session_scope() as session:
        incidents = ingest_artifacts(session, manifest, run_results)
        print(f"Created {len(incidents)} incident(s):")
        for inc in incidents:
            print(f"  - {inc.model_name} [{inc.resource_type}] -> {inc.failure_message[:80]}")

        banner("2. Triage (heuristic mode)")
        triages = {}
        for inc in incidents:
            t = triage_incident(session, inc, backend=HeuristicTriage())
            triages[inc.id] = t
            print(f"  - {inc.model_name}: {t.category.value} "
                  f"(conf={t.confidence:.0%}, mode={t.mode})")

        banner("3. Compute blast radius")
        for inc in incidents:
            br = lineage.run_for_incident(session, manifest, inc)
            print(f"  - {inc.model_name}: severity={br.severity}, "
                  f"downstream={len(br.downstream_models)}, exposures={len(br.impacted_exposures)}, "
                  f"metrics={len(br.impacted_metrics)}, depth={br.depth}")

        banner("4. Propose patches")
        all_patches = {}
        for inc in incidents:
            patches = propose_patches(session, inc, triages[inc.id])
            all_patches[inc.id] = patches
            for p in patches:
                print(f"  - {inc.model_name}: status={p.status.value} ({p.description})")

        banner("5. Vector store: institutional learning")
        for inc in incidents:
            t = triages[inc.id]
            store.upsert_incident(
                inc.id,
                failure_message=inc.failure_message,
                model_name=inc.model_name,
                category=t.category.value,
                root_cause=t.root_cause,
            )
        print(f"  backend={store.backend}  total_indexed={store.count()}")
        sample = incidents[0]
        nearby = store.query(sample.failure_message, k=3)
        print(f"  nearest to '{sample.model_name}':")
        for s in nearby:
            print(f"    score={s.score} model={s.metadata.get('model_name')} category={s.metadata.get('category')}")

        banner("6. Slack Block Kit message preview (first incident)")
        t = triages[sample.id]
        blocks = build_incident_blocks(
            sample, t, sample.blast_radius, all_patches.get(sample.id, [])
        )
        print(textwrap.indent(json.dumps(blocks[:4], indent=2), "  "))

        banner("7. Human-in-the-loop: approve incident 1")
        first_patch = next(
            (p for p in all_patches[sample.id] if p.status == PatchStatus.VALIDATED),
            None,
        )
        if first_patch is None:
            print("  No validated patch to approve — skipping approval.")
        else:
            session.add(
                Approval(
                    incident_id=sample.id,
                    patch_id=first_patch.id,
                    approver="demo@local",
                    channel=ApprovalChannel.CLI,
                    decision=ApprovalDecision.APPROVED,
                    comment="Looks safe in the demo.",
                )
            )
            sample.status = IncidentStatus.APPROVED
            log_event(
                session,
                action=Actions.APPROVAL_GRANTED,
                actor="demo@local",
                incident_id=sample.id,
                payload={"channel": "cli", "patch_id": first_patch.id},
            )
            pr = open_pr(sample, t, sample.blast_radius, first_patch)
            print(f"  PR result: ok={pr.ok} dry_run={pr.dry_run} branch={pr.branch} url={pr.url}")
            if pr.ok and not pr.dry_run:
                session.add(PullRequestRecord(
                    incident_id=sample.id, patch_id=first_patch.id,
                    repo="(env)", number=pr.number or 0, url=pr.url or "",
                    branch=pr.branch or "",
                ))
                first_patch.status = PatchStatus.APPLIED
                sample.status = IncidentStatus.PR_OPENED

        banner("8. Audit trail (last 15 events)")
        events = list_events(session, limit=15)
        for e in events:
            print(f"  {e.timestamp.isoformat()} {e.action:30s} by {e.actor:14s} incident={e.incident_id}")

    print("\nDone. Start the API with: uvicorn api.main:app --reload --port 8000\n"
          "Then open http://localhost:8000/dashboard")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
