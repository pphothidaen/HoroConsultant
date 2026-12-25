#!/usr/bin/env python3
"""Wave 3 (KAN-498 / G1): Verify LayeredCodeReviewer.evaluate() preserves CRITICAL/SECURITY_HIGH under volume_cap."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from project.core.code_reviewer import LayeredCodeReviewer, MAX_FINDINGS_CAP  # noqa: E402


def test_evaluate_uses_cap_and_prioritize_findings_preserving_critical(monkeypatch) -> None:
    reviewer = LayeredCodeReviewer(target_files=[], ticket_id="KAN-498", mode="observation")

    # Inject 7 LOW findings followed by 3 CRITICAL/SECURITY_HIGH findings (total 10 > cap 8)
    injected = [
        {"tool": "radon_cc", "file": f"f{i}.py", "line": i + 1, "severity": "LOW", "message": f"low {i}"}
        for i in range(7)
    ] + [
        {"tool": "bandit", "file": "auth.py", "line": 10, "severity": "CRITICAL", "message": "crit 1"},
        {"tool": "bandit", "file": "auth.py", "line": 20, "severity": "SECURITY_HIGH", "message": "sec high 1"},
        {"tool": "bandit", "file": "auth.py", "line": 30, "severity": "CRITICAL", "message": "crit 2"},
    ]

    monkeypatch.setattr(reviewer, "run_radon_complexity", lambda: reviewer.findings.extend(injected))
    monkeypatch.setattr(reviewer, "run_bandit_security", lambda: None)
    monkeypatch.setattr(reviewer, "record_telemetry", lambda: None)
    monkeypatch.setattr(reviewer, "record_gate", lambda: None)

    exit_code, returned = reviewer.evaluate()
    assert exit_code == 0
    assert len(returned) == MAX_FINDINGS_CAP
    severities = [f["severity"] for f in returned]
    assert severities.count("CRITICAL") == 2
    assert severities.count("SECURITY_HIGH") == 1
