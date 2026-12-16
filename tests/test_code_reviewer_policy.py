#!/usr/bin/env python3
"""Unit tests for code_reviewer.py v1.1 policy loading and volume_cap (KAN-417 / ST3.3.1)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from project.core.code_reviewer import cap_and_prioritize_findings, load_reviewer_policy


def test_load_reviewer_policy_defaults_and_override():
    pol = load_reviewer_policy()
    assert pol["volume_cap"] == 8
    assert pol["severity_weights"]["CRITICAL"] == 5
    assert pol["severity_weights"]["SECURITY_HIGH"] == 4
    assert pol["priority_override"] == ["CRITICAL", "SECURITY_HIGH"]
    assert pol["mode_terminology"]["hard"] == "enforce"


def test_cap_and_prioritize_preserves_critical_and_security_high():
    findings = [{"id": i, "severity": "LOW"} for i in range(10)]
    findings.append({"id": "crit", "severity": "CRITICAL"})
    findings.append({"id": "sec", "severity": "SECURITY_HIGH"})
    capped = cap_and_prioritize_findings(findings)
    assert len(capped) == 8
    assert capped[0]["id"] == "crit"
    assert capped[1]["id"] == "sec"
