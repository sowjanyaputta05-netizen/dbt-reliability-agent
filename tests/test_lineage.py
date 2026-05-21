from core import lineage
from core.database import session_scope
from core.incident import ingest_artifacts


def test_blast_radius_finds_downstream_models(manifest, run_results):
    report = lineage.compute_blast_radius(
        manifest, "model.demo_project.stg_orders"
    )
    names = {m["name"] or m["unique_id"] for m in report.downstream_models}
    assert "fct_orders" in names
    assert "rev_by_day" in names
    # exposure should be downstream of fct_orders -> rev_by_day -> exec_dashboard
    exposure_names = {e["name"] for e in report.impacted_exposures}
    assert "exec_dashboard" in exposure_names
    # metric should be present
    metric_names = {m["name"] for m in report.impacted_metrics}
    assert "gross_revenue" in metric_names


def test_severity_escalates_with_exposures(manifest):
    report = lineage.compute_blast_radius(
        manifest, "model.demo_project.stg_orders"
    )
    assert report.severity in {"high", "critical"}


def test_persist_blast_radius(manifest, run_results):
    with session_scope() as s:
        incidents = ingest_artifacts(s, manifest, run_results)
        inc = next(i for i in incidents if i.model_name == "stg_orders")
        row = lineage.run_for_incident(s, manifest, inc)
        assert row.severity in {"medium", "high", "critical"}
        assert len(row.downstream_models) >= 1
