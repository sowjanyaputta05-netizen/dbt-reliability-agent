from agents.triage import HeuristicTriage, triage_incident
from core.database import session_scope
from core.incident import ingest_artifacts
from core.models import TriageCategory


def test_heuristic_classifies_schema_drift(manifest, run_results):
    with session_scope() as s:
        incidents = ingest_artifacts(s, manifest, run_results)
        stg = next(i for i in incidents if i.model_name == "stg_orders")
        t = triage_incident(s, stg, backend=HeuristicTriage())
        assert t.category == TriageCategory.SCHEMA_DRIFT
        assert t.confidence >= 0.8
        assert t.mode == "heuristic"
        assert t.suggested_actions  # non-empty


def test_heuristic_classifies_unique_violation(manifest, run_results):
    with session_scope() as s:
        incidents = ingest_artifacts(s, manifest, run_results)
        test_inc = next(i for i in incidents if "unique" in i.model_unique_id)
        t = triage_incident(s, test_inc, backend=HeuristicTriage())
        # "Got N results, expect == 0" -> unique_violation by our rule
        assert t.category == TriageCategory.UNIQUE_VIOLATION


def test_unknown_when_nothing_matches(manifest, run_results):
    from core.models import Incident, IncidentStatus

    with session_scope() as s:
        inc = Incident(
            model_unique_id="model.x.y",
            model_name="y",
            resource_type="model",
            status=IncidentStatus.OPEN,
            failure_message="completely opaque unrecognized failure",
            raw_artifact={},
        )
        s.add(inc)
        s.flush()
        t = triage_incident(s, inc, backend=HeuristicTriage())
        assert t.category == TriageCategory.UNKNOWN
        assert t.confidence < 0.5
