from pathlib import Path
import ast
import re

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/hardening-cleanup-sprint.yml"


def _extract_python(run: str) -> str:
    """Extract the embedded Python from the report-generation step."""
    heredoc = re.search(r"python3\s+-\s+<<'PY'\n(.*?)\nPY\n?", run, re.S)
    if heredoc:
        return heredoc.group(1)

    inline = re.search(r"python3\s+-c\s+'(.*)'", run, re.S)
    if inline:
        return inline.group(1).replace("\\n", "\n")

    pytest.fail("workflow report step must use python3 - <<'PY' or python3 -c")
    return ""


def test_hardening_cleanup_sprint_report_python_compiles():
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = doc["jobs"]["hardening-cleanup-sprint"]["steps"]
    step = next(
        s for s in steps
        if s.get("name") == "Generate Hardening/Cleanup Sprint Report"
    )
    code = _extract_python(step["run"])

    # The old implementation had an extra closing ')' and escaped string newlines.
    ast.parse(code)

    assert "HARDENING_CLEANUP_SPRINT_REPORT.md" in code
    assert "datetime.now" in code