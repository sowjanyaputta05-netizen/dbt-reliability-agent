"""Integration test for the FastAPI app — exercises the approve path end-to-end.

Uses FastAPI's TestClient so we don't actually bind to a port.
"""
from fastapi.testclient import TestClient

from agents.remediation import propose_patches
from agents.triage import HeuristicTriage, triage_incident
from api.main import app
from core import lineage
from core.database import session_scope
from core.incident import ingest_artifacts


client = TestClient(app)


def _seed(manifest, run_results) -> str:
    """Create incidents, triage + propose patches, return the first id."""
    with session_scope() as s:
        incidents = ingest_artifacts(s, manifest, run_results)
        for inc in incidents:
            t = triage_incident(s, inc, backend=HeuristicTriage())
            lineage.run_for_incident(s, manifest, inc)
            propose_patches(s, inc, t)
        return incidents[0].id


def test_list_incidents(manifest, run_results):
    _seed(manifest, run_results)
    r = client.get("/incidents")
    assert r.status_code == 200
    data = r.json()
    assert data["count"] >= 1
    payload = data["incidents"][0]
    assert "triage" in payload
    assert "blast_radius" in payload
    assert "patches" in payload


def test_approve_creates_dry_run_pr(manifest, run_results):
    inc_id = _seed(manifest, run_results)
    r = client.post(
        f"/incidents/{inc_id}/approve",
        json={"approver": "test@local", "channel": "api"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["approval"]["decision"] == "approved"
    # No GITHUB_TOKEN in tests, so PR is a dry run.
    assert body["pr"]["dry_run"] is True
    assert body["incident_status"] == "approved"


def test_audit_endpoint_returns_events(manifest, run_results):
    _seed(manifest, run_results)
    r = client.get("/audit")
    assert r.status_code == 200
    events = r.json()["events"]
    actions = {e["action"] for e in events}
    assert "incident.created" in actions
    assert "triage.ran" in actions
    assert "patch.proposed" in actions
