"""Unit tests for TDD State Transition Gate Enforcer — scripts/tdd_gate.py."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import tdd_gate
from tdd_gate import (
    ALLOWED_TRANSITIONS,
    check_green_state,
    check_red_state,
    verify_transition,
)


def test_allowed_transitions_structure():
    """Verify standard transition graph completeness."""
    assert "TDD_RED_INTEGRATION" in ALLOWED_TRANSITIONS["Backlog"]
    assert "TDD_GREEN_INTEGRATION" in ALLOWED_TRANSITIONS["TDD RED"]
    assert "Review" in ALLOWED_TRANSITIONS["TDD GREEN"]
    assert "Done" in ALLOWED_TRANSITIONS["Review"]
    assert ALLOWED_TRANSITIONS["Done"] == []


def test_verify_transition_invalid_jump():
    """Verify illegal transitions are rejected."""
    ok, msg = verify_transition("Backlog", "Done", "KAN-105")
    assert not ok
    assert "Invalid transition" in msg

    ok, msg = verify_transition("TDD RED", "Review", "KAN-105")
    assert not ok
    assert "Invalid transition" in msg


def test_verify_transition_unknown_status():
    """Verify unhandled or misspelled statuses fail gracefully."""
    ok, msg = verify_transition("UnknownState", "TDD RED", "KAN-105")
    assert not ok
    assert "Unknown source status" in msg


@patch("subprocess.run")
def test_check_red_state_blocked_when_tests_pass(mock_run):
    """TDD RED must fail if all tests already pass."""
    mock_run.return_value = MagicMock(returncode=0, stdout="All passed")
    ok, msg = check_red_state("tests/dummy.py")
    assert not ok
    assert "Integration tests now pass" in msg or "requires failing" in msg


@patch("subprocess.run")
def test_check_red_state_approved_when_tests_fail(mock_run, tmp_path, monkeypatch):
    """TDD RED approved when tests produce non-zero exit code."""
    monkeypatch.setattr(tdd_gate, "TEST_BASELINE_MANIFEST", str(tmp_path / "baseline_hashes.json"))
    mock_run.return_value = MagicMock(returncode=1, stdout="1 failed")
    ok, msg = check_red_state("tests/dummy.py")
    assert ok
    assert "Failing unit test verified" in msg or "Failing test verified" in msg


@patch("subprocess.run")
def test_check_green_state_blocked_when_tests_fail(mock_run):
    """TDD GREEN must fail if any test is failing."""
    mock_run.return_value = MagicMock(returncode=1, stdout="1 failed")
    ok, msg = check_green_state("KAN-105", "tests/dummy.py")
    assert not ok
    assert "Integration tests failed" in msg or "Unit tests failed" in msg or "requires all tests to pass" in msg


@patch("subprocess.run")
@patch("glob.glob")
def test_check_green_state_blocked_missing_manifest(mock_glob, mock_run):
    """TDD GREEN requires provenance manifest to exist."""
    mock_run.return_value = MagicMock(returncode=0, stdout="All passed")
    mock_glob.return_value = []
    ok, msg = check_green_state("KAN-105", "tests/dummy.py")
    assert not ok
    assert "Missing test provenance manifest" in msg


@patch("subprocess.run")
@patch("glob.glob")
def test_check_green_state_approved(mock_glob, mock_run):
    """TDD GREEN approved when tests pass and provenance manifest is present."""
    mock_run.return_value = MagicMock(returncode=0, stdout="All passed")
    mock_glob.return_value = ["plans/test_provenance/ticket-kan-105-label-governance-001.json"]
    ok, msg = check_green_state("KAN-105", "tests/dummy.py")
    assert ok
    assert "All tests passed and provenance manifest verified" in msg


def test_policy_loader_evaluate_route_tiers_and_highest_risk_wins():
    """KAN-417 T3.1: central policy_loader enforces highest_risk_wins and JSON separation."""
    from policy_loader import evaluate_route

    assert evaluate_route(["README.md"])["tier"] == "tier_1_low"
    assert evaluate_route(["docs/fixtures/sample.json"])["tier"] == "tier_1_low"
    assert evaluate_route(["package.json"])["tier"] == "tier_2_standard"
    assert evaluate_route(["tests/test_tdd_gate.py"])["tier"] == "tier_2_standard"
    assert evaluate_route(["README.md", "project/core/engine.py"])["tier"] == "tier_3_high"
    assert evaluate_route([], action_intent="readonly")["lane"] == "readonly_lane"


def test_tdd_gate_detect_risk_tier_delegates_to_policy_loader():
    """KAN-417 T3.1: tdd_gate.detect_risk_tier uses central policy_loader."""
    from tdd_gate import detect_risk_tier

    assert detect_risk_tier(["docs/guide.md"]) == "Tier 1"
    assert detect_risk_tier(["tests/test_tdd_gate.py"]) == "Tier 2"
    assert detect_risk_tier(["project/core/code_reviewer.py"]) == "Tier 3"
