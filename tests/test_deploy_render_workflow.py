from pathlib import Path
import yaml


def _workflow():
    return yaml.safe_load(Path(".github/workflows/deploy-render.yml").read_text(encoding="utf-8"))


def _steps():
    return _workflow()["jobs"]["deploy-and-verify"]["steps"]


def test_deploy_render_workflow_logs_http_status_on_failure():
    steps = _steps()
    trigger_step = next(s for s in steps if s.get("name") == "Trigger Render deploy")
    run_script = trigger_step["run"]
    assert "%{http_code}" in run_script
    assert "Render deploy trigger failed (HTTP ${http_code})" in run_script


def test_deploy_render_workflow_pins_checkout_before_secret_sync():
    steps = _steps()
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout["uses"] == "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
    sync = next(s for s in steps if s.get("name") == "Sync Doppler secrets to Render env vars")
    assert steps.index(checkout) < steps.index(sync)


def test_deploy_render_workflow_explains_suspended_service_400():
    steps = _steps()
    trigger_step = next(s for s in steps if s.get("name") == "Trigger Render deploy")
    run_script = trigger_step["run"]
    assert "cannot deploy suspended service" in run_script
    assert "resume" in run_script.lower()
    assert "un-suspend" in run_script.lower()
    assert "Render Dashboard" in run_script