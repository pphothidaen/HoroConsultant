from pathlib import Path
import yaml


def test_deploy_render_workflow_logs_http_status_on_failure():
    wf = yaml.safe_load(Path(".github/workflows/deploy-render.yml").read_text(encoding="utf-8"))
    steps = wf["jobs"]["deploy-and-verify"]["steps"]
    trigger_step = next(s for s in steps if s.get("name") == "Trigger Render deploy")
    run_script = trigger_step["run"]
    assert "%{http_code}" in run_script
    assert "Render deploy trigger failed (HTTP ${http_code})" in run_script
