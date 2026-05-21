from core.database import session_scope
from core.incident import ingest_artifacts, find_failed_results
from core.models import Incident, IncidentStatus


def test_finds_failed_results(run_results):
    failed = find_failed_results(run_results)
    statuses = {r["status"] for r in failed}
    assert {"error", "fail"} <= statuses
    # 'skipped' is not a failure
    assert all(r["status"] != "skipped" for r in failed)


def test_creates_one_incident_per_failure(manifest, run_results):
    with session_scope() as s:
        created = ingest_artifacts(s, manifest, run_results)
        assert len(created) == 2  # error + fail
        names = {i.model_name for i in created}
        assert "stg_orders" in names
        assert {i.status for i in created} == {IncidentStatus.OPEN}


def test_idempotent_on_same_invocation(manifest, run_results):
    with session_scope() as s:
        first = ingest_artifacts(s, manifest, run_results)
        second = ingest_artifacts(s, manifest, run_results)
        assert len(first) == 2
        assert len(second) == 0  # duplicates skipped
        assert s.query(Incident).count() == 2
