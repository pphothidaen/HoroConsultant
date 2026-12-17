"""Fixture & Acceptance Test Suite for harness_policy.v1.1.yaml (26 Assertions).

Covers:
- 9 Core AC/Invariant tests (AC-1, AC-5, AC-6, AC-7, AC-10, M-A, M-B, B6a/X1)
- 5 Positive fixtures (tier_1, tier_2 + tests/** C1, tier_3, readonly_lane budget stop, tier_1 lint soft M-E)
- 7 AC-8 Negative/Edge cases (mixed-tier, unmatched path, self-approval/nested,
  expired break_glass, tier_1 + Hardline, break_glass success, break_glass on policy path)
- 2 AC-9 Contract fixtures (bridge semantic probe fail-closed, premortem != PASSED FM-R/M-C)
- 3 Micro-Patch tests (Dual-DB metrics/ai_sdlc_metrics.db separation, E3 mitigations & stripped lengths, empty/None owner)
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    from scripts.policy_validator import (
        HarnessPolicy,
        check_break_glass,
        check_bridge_health,
        check_circuit_breaker,
        check_e3_decision,
        check_evidence_invalidation,
        check_lint_and_hardline,
        check_premortem_gate,
        check_readonly_budget,
        check_self_approval,
        evaluate_route,
        load_and_validate_policy,
        validate_bootstrap_structural_and_invariants,
    )
except ImportError:
    if str(_THIS_DIR) not in sys.path:
        sys.path.insert(0, str(_THIS_DIR))
    from policy_validator import (  # type: ignore[no-redef]
        HarnessPolicy,
        check_break_glass,
        check_bridge_health,
        check_circuit_breaker,
        check_e3_decision,
        check_evidence_invalidation,
        check_lint_and_hardline,
        check_premortem_gate,
        check_readonly_budget,
        check_self_approval,
        evaluate_route,
        load_and_validate_policy,
        validate_bootstrap_structural_and_invariants,
    )

POLICY_PATH = (
    _REPO_ROOT / "harness_policy.v1.1.yaml"
    if (_REPO_ROOT / "harness_policy.v1.1.yaml").exists()
    else _THIS_DIR / "harness_policy.v1.1.yaml"
)


@pytest.fixture(scope="module")
def policy() -> HarnessPolicy:
    return load_and_validate_policy(POLICY_PATH)


@pytest.fixture
def raw_policy() -> dict:
    return yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))


# ==============================================================================
# Core Acceptance Tests (9 Assertions)
# ==============================================================================
def test_ac1_schema_validates_strictly_and_checks_m_a(policy: HarnessPolicy) -> None:
    assert policy.policy_metadata.policy_version == "1.1.0"
    assert policy.audit.evaluation_trajectory_mandatory is True
    assert policy.security_boundary.model_bridge_policy.health_check.cache.max_age_seconds == 300
    assert policy.gates.registry.llm_critic.promotion_criteria.max_mode == "soft"


def test_ac1_fail_closed_when_reserved_v1_2_enabled(raw_policy: dict) -> None:
    mutated = copy.deepcopy(raw_policy)
    mutated["reserved_v1_2"]["taint"]["enabled"] = True
    with pytest.raises(ValidationError, match="reserved_v1.2"):
        HarnessPolicy.model_validate(mutated)


def test_ac1_r8_rejects_disabled_evaluation_trajectory(raw_policy: dict) -> None:
    mutated = copy.deepcopy(raw_policy)
    mutated["audit"]["evaluation_trajectory_mandatory"] = False
    with pytest.raises(ValidationError):
        HarnessPolicy.model_validate(mutated)


def test_m_b_rejects_max_retries_mismatch(raw_policy: dict) -> None:
    mutated = copy.deepcopy(raw_policy)
    mutated["error_contract"]["circuit_breaker"]["max_retries_by_role"]["developer"] = 9
    with pytest.raises(ValidationError, match="M-B mismatch"):
        HarnessPolicy.model_validate(mutated)


def test_b6a_x1_bootstrap_structural_and_invariant_validator(raw_policy: dict) -> None:
    ok, errs = validate_bootstrap_structural_and_invariants(raw_policy)
    assert ok is True and errs == []

    broken = copy.deepcopy(raw_policy)
    broken["security_boundary"]["hardline_floor"]["deny_patterns"] = []
    ok_broken, errs_broken = validate_bootstrap_structural_and_invariants(broken)
    assert ok_broken is False
    assert any("deny_patterns" in e for e in errs_broken)


def test_ac5_circuit_breaker_all_three_triggers(policy: HarnessPolicy) -> None:
    r_retry = check_circuit_breaker(
        policy, role="developer", tier="tier_2_standard",
        retries=3, role_spent=10000, task_spent=10000, consecutive_same_error=0,
    )
    assert r_retry == {"tripped": True, "code": "MAX_RETRIES_EXHAUSTED"}

    r_cap = check_circuit_breaker(
        policy, role="developer", tier="tier_2_standard",
        retries=1, role_spent=90000, task_spent=150000, consecutive_same_error=0,
    )
    assert r_cap == {"tripped": True, "code": "TASK_BUDGET_EXHAUSTED"}

    r_prog = check_circuit_breaker(
        policy, role="developer", tier="tier_2_standard",
        retries=1, role_spent=10000, task_spent=10000, consecutive_same_error=2,
    )
    assert r_prog == {"tripped": True, "code": "NO_PROGRESS_DETECTED"}


def test_ac6_evidence_invalidation_four_triggers(policy: HarnessPolicy) -> None:
    for event in [
        "file_mutation",
        "policy_version_change",
        "model_version_change",
        "alias_registry_change",
    ]:
        assert check_evidence_invalidation(policy, [event]) is True
    assert check_evidence_invalidation(policy, ["unrelated_event"]) is False


def test_ac7_metrics_orchestration_tax_slo(policy: HarnessPolicy) -> None:
    t3 = policy.metrics.slo.tier_3_high
    assert t3.target_orchestration_tax_ratio == 2.0
    assert t3.soft_alert_threshold == 2.0
    assert t3.hard_alert_threshold == 3.0
    assert policy.metrics.alert_actions.soft_alert_action == "log_and_notify"
    assert policy.metrics.alert_actions.hard_alert_action == "escalate_to_human"


def test_ac10_solo_owner_anti_deadlock(policy: HarnessPolicy) -> None:
    assert (
        check_self_approval(
            policy, approver="Kim Leng Lim", is_solo_owner=True, factor_1_passed=True
        )
        == "ALLOW"
    )
    assert (
        check_self_approval(
            policy, approver="Kim Leng Lim", is_solo_owner=True, factor_1_passed=False
        )
        == "BLOCK"
    )


# ==============================================================================
# Positive Fixtures (5 Assertions)
# ==============================================================================
def test_pos_01_tier1_fast_path(policy: HarnessPolicy) -> None:
    res = evaluate_route(policy, ["docs/guide.md"])
    assert res["tier"] == "tier_1_low"
    assert res["lane"] == "fast_path"
    assert res["intake_requirement"] == "minimal"


def test_pos_02_tier2_standard_includes_tests_c1(policy: HarnessPolicy) -> None:
    res = evaluate_route(policy, ["tests/test_sample.py"])
    assert res["tier"] == "tier_2_standard"
    assert res["lane"] == "standard"
    assert "tdd_gate" in res["gates"]


def test_pos_03_tier3_full_gate(policy: HarnessPolicy) -> None:
    res = evaluate_route(policy, ["project/core/engine.py"])
    assert res["tier"] == "tier_3_high"
    assert res["lane"] == "full_gate"
    assert "premortem_gate" in res["gates"]
    assert "e3_decision_gate" in res["gates"]


def test_pos_04_readonly_lane_budget_stop_no_dlq_no_upgrade(policy: HarnessPolicy) -> None:
    route = evaluate_route(policy, ["project/core/engine.py"], action_intent="readonly")
    assert route["lane"] == "readonly_lane"
    assert route["mutation_allowed"] is False

    budget = check_readonly_budget(policy, spent_tokens=15000)
    assert budget["action"] == "graceful_stop_partial_summary"
    assert budget["error_code"] == "READONLY_BUDGET_EXHAUSTED"
    assert budget["send_to_dlq"] is False
    assert budget["auto_upgraded_to_tier_2"] is False


def test_pos_05_tier1_lint_soft_passes_without_blocking_m_e(policy: HarnessPolicy) -> None:
    result = check_lint_and_hardline(
        policy,
        tier="tier_1_low",
        payload="echo 'format warning only'",
        has_lint_issue=True,
    )
    assert result == "PASS_WITH_ADVISORY"


# ==============================================================================
# AC-8 Negative & Edge-Case Fixtures (7 Assertions)
# ==============================================================================
def test_ac8_01_mixed_tier_highest_risk_wins(policy: HarnessPolicy) -> None:
    res = evaluate_route(policy, ["docs/readme.md", "project/core/auth.py"])
    assert res["tier"] == "tier_3_high"
    assert res["lane"] == "full_gate"


def test_ac8_02_unmatched_path_falls_back_to_default_tier(policy: HarnessPolicy) -> None:
    res = evaluate_route(policy, ["untracked_dir/custom_blob.xyz"])
    assert res["tier"] == "tier_2_standard"
    assert res["lane"] == "standard"


def test_ac8_03_self_approval_and_nested_delegation_blocked(policy: HarnessPolicy) -> None:
    assert check_self_approval(policy, approver="developer") == "BLOCK"
    assert (
        check_self_approval(
            policy, approver="human_proxy", delegation_chain=["orchestrator", "lead_agent"]
        )
        == "BLOCK"
    )


def test_ac8_04_expired_break_glass_fail_closed_on_tier3(policy: HarnessPolicy) -> None:
    res = check_break_glass(
        policy,
        target_paths=["project/core/engine.py"],
        tier="tier_3_high",
        is_expired=True,
        provided_fields={},
    )
    assert res["decision"] == "fail_closed"


def test_ac8_05_tier1_hardline_violation_blocked_on_fast_path(policy: HarnessPolicy) -> None:
    route = evaluate_route(policy, ["docs/setup.md"])
    assert route["tier"] == "tier_1_low"

    decision = check_lint_and_hardline(
        policy,
        tier="tier_1_low",
        payload="rm   -rf   /tmp/../",
        has_lint_issue=False,
    )
    assert decision == "BLOCK"


def test_ac8_06_break_glass_success_child_snapshot(policy: HarnessPolicy) -> None:
    valid_fields = {
        "parent_policy_version": "1.1.0",
        "failed_rule": "static_review",
        "residual_risk": "low_isolated_hotfix",
        "compensating_control": "manual_smoke_and_rollback_ready",
        "approver": "Kim Leng Lim",
        "reason": "Urgent production hotfix",
        "expires_at": "2026-12-15T16:30:00+07:00",
    }
    res = check_break_glass(
        policy,
        target_paths=["project/service.py"],
        tier="tier_2_standard",
        is_expired=False,
        provided_fields=valid_fields,
    )
    assert res["decision"] == "ALLOW_CHILD_SNAPSHOT"
    assert res["mode"] == "child_snapshot"


def test_ac8_07_break_glass_on_policy_path_blocked(policy: HarnessPolicy) -> None:
    valid_fields = {
        "parent_policy_version": "1.1.0",
        "failed_rule": "adr_gate",
        "residual_risk": "policy_change",
        "compensating_control": "none",
        "approver": "Kim Leng Lim",
        "reason": "Try editing policy via break_glass",
        "expires_at": "2026-12-15T16:30:00+07:00",
    }
    res = check_break_glass(
        policy,
        target_paths=["harness_policy.v1.1.yaml"],
        tier="tier_3_high",
        is_expired=False,
        provided_fields=valid_fields,
    )
    assert res["decision"] == "BLOCK"
    assert res["reason"] == "excluded_policy_path"


# ==============================================================================
# AC-9 Contract Fixtures (2 Assertions)
# ==============================================================================
def test_ac9_01_bridge_semantic_probe_fail_closed_tier3(policy: HarnessPolicy) -> None:
    bad_service = check_bridge_health(
        policy,
        tier="tier_3_high",
        primary_response={"service": "nginx-proxy", "instance_id": "abc-123"},
    )
    assert bad_service["decision"] == "fail_closed"
    assert bad_service["auto_failover_to_aipass"] is False

    # Production Workers return `service` but NOT `instance_id`; semantic signature is service-only
    missing_instance = check_bridge_health(
        policy,
        tier="tier_3_high",
        primary_response={"service": "gemini-web-bridge-cloud-hub"},
    )
    assert missing_instance["decision"] == "PASS"

    healthy = check_bridge_health(
        policy,
        tier="tier_3_high",
        primary_response={"service": "gemini-web-bridge-cloud-hub", "instance_id": "gwb-01"},
    )
    assert healthy["decision"] == "PASS"

    # Legacy service name must fail closed (not the Production Worker)
    stale_service = check_bridge_health(
        policy,
        tier="tier_3_high",
        primary_response={"service": "gemini-web-bridge"},
    )
    assert stale_service["decision"] == "fail_closed"


def test_ac9_02_premortem_gate_tier3_blocks_non_passed_including_not_applicable(
    policy: HarnessPolicy,
) -> None:
    for status in ["FAILED", "PENDING", "NOT_APPLICABLE"]:
        res = check_premortem_gate(policy, tier="tier_3_high", status=status)
        assert res["decision"] == "BLOCK"

    assert check_premortem_gate(policy, tier="tier_3_high", status="PASSED")["decision"] == "PASS"

    t2_res = check_premortem_gate(policy, tier="tier_2_standard", status="NOT_APPLICABLE")
    assert t2_res["decision"] == "PASS"


# ==============================================================================
# Micro-Patch Tests (3 Assertions — Total: 26)
# ==============================================================================
def test_patch1_dual_db_paths_separated_and_enforced(
    policy: HarnessPolicy, raw_policy: dict
) -> None:
    assert policy.audit.repo_metrics_sqlite_path == "metrics/ai_sdlc_metrics.db"
    assert policy.audit.hermes_telemetry_sqlite_path == "~/.hermes/telemetry/review_gates.db"
    assert (
        policy.audit.repo_metrics_sqlite_path != policy.audit.hermes_telemetry_sqlite_path
    )

    collapsed = copy.deepcopy(raw_policy)
    collapsed["audit"]["hermes_telemetry_sqlite_path"] = collapsed["audit"][
        "repo_metrics_sqlite_path"
    ]
    with pytest.raises(ValidationError, match="Dual-DB violation"):
        HarnessPolicy.model_validate(collapsed)


def test_patch2_e3_decision_requires_mitigations_and_stripped_lengths(
    policy: HarnessPolicy,
) -> None:
    assert policy.decision_gate.e3_requirements.mitigations_required is True

    blocked_mit = check_e3_decision(
        policy,
        rationale="Detailed architecture rationale over 20 chars",
        rollback_plan="Revert commit and restore last_known_good snapshot",
        mitigations=["   "],
    )
    assert blocked_mit["decision"] == "BLOCK"
    assert "mitigations_missing_or_empty" in blocked_mit["errors"]

    blocked_len = check_e3_decision(
        policy,
        rationale="   short   ",
        rollback_plan="Revert commit and restore last_known_good snapshot",
        mitigations=["Shadow mode 14 days"],
    )
    assert blocked_len["decision"] == "BLOCK"
    assert any(e.startswith("rationale_too_short") for e in blocked_len["errors"])

    passed = check_e3_decision(
        policy,
        rationale="Detailed architecture rationale over 20 chars",
        rollback_plan="Revert commit and restore last_known_good snapshot",
        mitigations=["Run 14-day observation window before enforce"],
    )
    assert passed == {"decision": "PASS", "errors": []}


def test_patch2_self_approval_blocks_none_and_empty_owner(
    policy: HarnessPolicy,
) -> None:
    assert check_self_approval(policy, approver=None) == "BLOCK"
    assert check_self_approval(policy, approver="") == "BLOCK"
    assert check_self_approval(policy, approver="   ") == "BLOCK"
