"""Minimal Pydantic v2 Schema Validator & Deterministic Evaluators for Harness Policy v1.1.

Enforces:
- extra="forbid" across all schema models (zero Any / free strings in decision points)
- Referential integrity: router.tiers.*.gates <= gates.registry
- Cap reconciliation: per_task_total_cap < sum(applicable_role_caps) per tier;
  readonly_lane.token_cap == sum(readonly_lane.applicable_roles)
- M-B cross-check: circuit_breaker.max_retries_by_role[r] == per_role_caps[r].max_retries
- Dual-DB separation: repo_metrics_sqlite_path != hermes_telemetry_sqlite_path
- E3 parity: rationale >= 20, rollback_plan >= 30 (stripped), mitigations_required = True
- Reserved v1.2 Fail-Closed (raises if any reserved block has enabled=True)
- R8: audit.evaluation_trajectory_mandatory is Literal[True]
- S1/R3: Promotion/Demotion hysteresis & llm_critic.max_mode == "soft"
- B6a/X1: Structural + Security Invariant bootstrap validator (no AC-8 circular dependency)
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Literal, Optional, Sequence, Set, Tuple, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ------------------------------------------------------------------------------
# Canonical Enums / Literals (Zero free strings in decision points)
# ------------------------------------------------------------------------------
GateMode = Literal["observation", "soft", "hard"]
TierName = Literal["tier_1_low", "tier_2_standard", "tier_3_high"]
LaneName = Literal["readonly_lane", "fast_path", "standard", "full_gate"]
ActionIntent = Literal["readonly", "mutation", "mixed"]
RoleName = Literal[
    "reader",
    "qa_tester",
    "developer",
    "code_reviewer",
    "red_team",
    "blue_team",
    "lead_synthesis",
]
RoleOrigin = Literal["legacy", "v1.1_extension"]
GateName = Literal[
    "lint_format",
    "tdd_gate",
    "static_review",
    "adr_gate",
    "premortem_gate",
    "llm_critic",
    "cross_vendor_critic",
    "e3_decision_gate",
]
PremortemStatus = Literal["PASSED", "FAILED", "PENDING", "NOT_APPLICABLE"]
SeverityLevel = Literal["CRITICAL", "SECURITY_HIGH", "HIGH", "MEDIUM", "LOW", "INFO"]
ErrorDisposition = Literal["return_partial", "retry", "dlq", "escalate"]
ErrorCode = Literal[
    "READONLY_BUDGET_EXHAUSTED",
    "TASK_BUDGET_EXHAUSTED",
    "MAX_RETRIES_EXHAUSTED",
    "NO_PROGRESS_DETECTED",
    "UNRECOVERABLE_SCHEMA_ERROR",
    "SLA_TIMEOUT_FAIL_CLOSED",
    "HARDLINE_VIOLATION",
    "RETRIABLE_TOOL_ERROR",
]
InvalidationEvent = Literal[
    "file_mutation",
    "policy_version_change",
    "model_version_change",
    "alias_registry_change",
]
IntakeState = Literal["DRAFT_GRILL_ME", "AUTO_CHECK_PASSED", "FRAMING_COMPLETE"]
GrillMeDimension = Literal[
    "scope_clarity",
    "timeline",
    "budget_resources",
    "stakeholders",
    "technical_feasibility",
    "risk_assessment",
    "priority_urgency",
    "acceptance_criteria",
    "dependencies",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ------------------------------------------------------------------------------
# Metadata & Mode Terminology
# ------------------------------------------------------------------------------
class PolicyMetadata(StrictModel):
    policy_version: str = Field(min_length=1)
    snapshot_immutable: Literal[True]
    last_known_good_path: str = Field(min_length=1)


class ModeTerminology(StrictModel):
    hard: Literal["enforce"]
    soft: Literal["advisory"]
    observation: Literal["observation"]


# ------------------------------------------------------------------------------
# WP4: Security Boundary
# ------------------------------------------------------------------------------
class HardlineFloor(StrictModel):
    action: Literal["block"]
    applies_to_all_lanes_and_tiers: Literal[True]
    normalize_then_match: Literal[True]
    deny_patterns: List[str] = Field(min_length=1)
    allowlist_mode_tools: List[str] = Field(min_length=1)
    forbid_self_approval_roles: List[str] = Field(min_length=1)
    transitive_delegation_check: Literal[True]


class UntrustedInputGuard(StrictModel):
    treat_tool_output_as_untrusted: Literal[True]
    detection_engine: Literal["static_regex"]
    injection_patterns: List[str] = Field(min_length=1)
    forbidden_control_flags: List[str] = Field(min_length=1)
    delimiter_open: Literal["<UNTRUSTED_CONTENT>"]
    delimiter_close: Literal["</UNTRUSTED_CONTENT>"]
    delimiter_escape: Literal["html_entity"]
    case_insensitive: Literal[True]
    metadata_position: Literal["tool_result_tail"]
    max_inline_chars: int = Field(gt=0)
    offload_dir: str = Field(min_length=1)
    offload_gitignored: Literal[True]
    rewrap_on_offload_read: Literal[True]


class BreakGlassExpiryPolicy(StrictModel):
    tier_1_low: Literal["complete_current_step_then_reevaluate"]
    tier_2_standard: Literal["complete_current_step_then_reevaluate"]
    tier_3_high: Literal["fail_closed"]


class BreakGlassConfig(StrictModel):
    enabled: bool
    mode: Literal["child_snapshot"]
    require_fields: List[str] = Field(min_length=1)
    auto_expire_minutes: int = Field(gt=0)
    max_uses_per_24h: int = Field(gt=0)
    counter_backend: Literal["sqlite_review_telemetry"]
    sqlite_transaction_mode: Literal["BEGIN IMMEDIATE"]
    sqlite_lock_retry_count: int = Field(ge=1)
    sqlite_lock_retry_backoff_ms: int = Field(ge=10)
    on_counter_read_error: Literal["fail_closed"]
    dual_write_audit_jsonl: str = Field(min_length=1)
    excluded_paths: List[str] = Field(min_length=1)
    on_expiry_in_flight: BreakGlassExpiryPolicy
    step_unit_definition: Literal["single_atomic_tool_or_subtask"]


class PolicyBootstrapRecovery(StrictModel):
    human_only: Literal[True]
    allowed_paths: List[str] = Field(min_length=1)
    commit_subject_prefix: Literal["bootstrap-recovery:"]
    issue_trailer_values: List[Literal["BOOTSTRAP"]] = Field(min_length=1)
    required_risk_tier_trailer: Literal["Tier-3"]
    max_uses_per_7d: int = Field(ge=1)
    validator_mode: Literal["structural_and_invariant_only"]
    post_bootstrap_ci_required: Literal[True]
    fallback_snapshot_path: str = Field(min_length=1)


class SingleVendorDegradation(StrictModel):
    tier_1_low: Literal["allow_with_log"]
    tier_2_standard: Literal["escalate_to_human_conditional"]
    tier_3_high: Literal["fail_closed"]


class FastGroundedPool(StrictModel):
    required_bridge: Literal["primary"]
    allow_failover_to_secondary: Literal[False]
    mode: Literal["extract_and_cite_only"]
    forbid_heavy_summarization: Literal[True]
    allowed_tasks: List[str] = Field(min_length=1)


class MakerPatchPool(StrictModel):
    required_bridge: Literal["primary"]
    allow_failover_to_secondary: bool
    allowed_tiers_for_failover: List[Literal["tier_1_low", "tier_2_standard"]]


class ReasoningCritiquePool(StrictModel):
    required_bridge: Literal["primary"]
    allow_failover_to_secondary: Literal[False]
    forbid_fast_grounded_models: Literal[True]
    required_for_roles: List[RoleName] = Field(min_length=1)


class LogicalPools(StrictModel):
    fast_grounded: FastGroundedPool
    maker_patch: MakerPatchPool
    reasoning_critique: ReasoningCritiquePool


class BridgeEndpointSpec(StrictModel):
    host: str = Field(min_length=1)
    port: int = Field(ge=1, le=65535)
    endpoint: str = Field(min_length=1)
    expected_service: Literal["gemini-web-bridge", "gemini-web-bridge-cloud-hub", "aipass-web-bridge"]
    require_instance_id: Literal[False]


class BridgeProbeCache(StrictModel):
    ttl: Literal["per_deliberation_round"]
    key: Literal["round_id"]
    max_age_seconds: int = Field(ge=300)
    invalidate_on: List[
        Literal["round_start", "bridge_error"]
    ] = Field(min_length=1)


class BridgeFailurePolicy(StrictModel):
    tier_1_low: Literal["allow_failover_with_log"]
    tier_2_standard: Literal["escalate_to_human"]
    tier_3_high: Literal["fail_closed"]


class BridgeHealthCheck(StrictModel):
    primary: BridgeEndpointSpec
    failover: BridgeEndpointSpec
    timeout_ms: int = Field(gt=0, le=1000)
    retry: int = Field(ge=1, le=5)
    backoff_ms: int = Field(ge=10, le=500)
    cache: BridgeProbeCache
    on_primary_failure: BridgeFailurePolicy

    @model_validator(mode="after")
    def verify_latency_nfr(self) -> "BridgeHealthCheck":
        worst_case_ms = (self.timeout_ms * self.retry) + (
            self.backoff_ms * (self.retry - 1)
        )
        if worst_case_ms >= 5000:
            raise ValueError(
                f"Bridge probe worst-case latency {worst_case_ms}ms breaches <5000ms NFR"
            )
        return self


class ModelBridgePolicy(StrictModel):
    alias_registry_path: str = Field(min_length=1)
    cross_vendor_min: int = Field(ge=2)
    on_single_vendor_available: SingleVendorDegradation
    logical_pools: LogicalPools
    health_check: BridgeHealthCheck


class SecurityBoundary(StrictModel):
    hardline_floor: HardlineFloor
    untrusted_input_guard: UntrustedInputGuard
    break_glass: BreakGlassConfig
    policy_bootstrap_recovery: PolicyBootstrapRecovery
    model_bridge_policy: ModelBridgePolicy


# ------------------------------------------------------------------------------
# WP1: Router
# ------------------------------------------------------------------------------
class ReclassificationPolicy(StrictModel):
    preserve_task_id: Literal[True]
    fresh_snapshot: Literal[True]
    budget_carry_over: Literal[True]
    remaining_budget_formula: Literal["max(0, target_tier_cap - spent_so_far)"]
    allow_auto_upgrade: Literal[True]
    require_human_on_downgrade: Literal[True]


class TierOverridePolicy(StrictModel):
    allowed_actors: List[Literal["human_owner", "system_escalator"]] = Field(min_length=1)
    forbid_downgrade_without_human: Literal[True]
    audit_required: Literal[True]


class ReadonlyLaneConfig(StrictModel):
    lane: Literal["readonly_lane"]
    mutation_allowed: Literal[False]
    auto_allow: Literal[True]
    log_required: Literal[True]
    token_cap: int = Field(gt=0)
    applicable_roles: List[RoleName] = Field(min_length=1)
    intake_baseline: List[Literal["action_intent", "description"]] = Field(min_length=1)
    default_blast_radius_systems: List[str] = Field(default_factory=list)
    on_budget_exceeded: Literal["graceful_stop_partial_summary"]
    on_mutation_attempt: Literal["block_and_reclassify"]


class HitlConditionalTriggers(StrictModel):
    overall_confidence_score_lt: float = Field(gt=0.0, lt=1.0)
    blast_radius_systems_len_gte: int = Field(ge=1)
    breaker_tripped: Literal[True]
    gate_fail_count_gte: int = Field(ge=1)


class Tier1Config(StrictModel):
    lane: Literal["fast_path"]
    match_paths: List[str] = Field(min_length=1)
    intake_requirement: Literal["minimal"]
    default_blast_radius_systems: List[str] = Field(default_factory=list)
    plan_gate: Literal["none"]
    multi_agent_allowed: Literal[False]
    applicable_roles: List[RoleName] = Field(min_length=1)
    per_task_total_cap: int = Field(gt=0)
    gates: List[GateName] = Field(min_length=1)
    hitl_accept: Literal["none"]
    audit_mode: Literal["async"]

    @field_validator("match_paths")
    @classmethod
    def forbid_tests_in_tier1(cls, v: List[str]) -> List[str]:
        for pat in v:
            if pat == "tests/**" or pat.startswith("tests/") or pat == "*.json":
                raise ValueError(
                    f"C1 violation: '{pat}' is forbidden in tier_1_low"
                )
        return v


class Tier2Config(StrictModel):
    lane: Literal["standard"]
    match_paths: List[str] = Field(min_length=1)
    intake_requirement: Literal["incremental"]
    incremental_0a_fields: List[str] = Field(min_length=11, max_length=11)
    plan_gate: Literal["policy_auto"]
    multi_agent_allowed: bool
    applicable_roles: List[RoleName] = Field(min_length=1)
    per_task_total_cap: int = Field(gt=0)
    gates: List[GateName] = Field(min_length=1)
    hitl_accept: Literal["conditional"]
    hitl_conditional_triggers: HitlConditionalTriggers
    audit_mode: Literal["sync"]


class Tier3Config(StrictModel):
    lane: Literal["full_gate"]
    match_paths: List[str] = Field(min_length=1)
    intake_requirement: Literal["full"]
    plan_gate: Literal["human_required"]
    multi_agent_allowed: Literal[True]
    applicable_roles: List[RoleName] = Field(min_length=1)
    per_task_total_cap: int = Field(gt=0)
    gates: List[GateName] = Field(min_length=1)
    hitl_accept: Literal["mandatory_dual_factor"]
    audit_mode: Literal["sync"]


class TiersConfig(StrictModel):
    tier_1_low: Tier1Config
    tier_2_standard: Tier2Config
    tier_3_high: Tier3Config

    def as_dict(self) -> Dict[TierName, Union[Tier1Config, Tier2Config, Tier3Config]]:
        return {
            "tier_1_low": self.tier_1_low,
            "tier_2_standard": self.tier_2_standard,
            "tier_3_high": self.tier_3_high,
        }


class RouterConfig(StrictModel):
    precedence: Literal["highest_risk_wins"]
    default_tier: Literal["tier_2_standard", "tier_3_high"]
    mixed_tier_policy: Literal["highest_risk_wins"]
    mixed_action_intent_lane: Literal["mutation_lane"]
    reclassification_policy: ReclassificationPolicy
    tier_override: TierOverridePolicy
    readonly_lane: ReadonlyLaneConfig
    tiers: TiersConfig


# ------------------------------------------------------------------------------
# Intake (Factor 0) & Decision Gate (Phase 4 E3)
# ------------------------------------------------------------------------------
class BlastRadiusFieldSpec(StrictModel):
    type: Literal["list_str"]
    required: Literal[True]


class ConfidenceScoreFieldSpec(StrictModel):
    type: Literal["float"]
    min_value: float = Field(ge=0.0)
    max_value: float = Field(le=1.0)
    required: Literal[True]


class IntakeMetadataSpec(StrictModel):
    blast_radius_systems: BlastRadiusFieldSpec
    overall_confidence_score: ConfidenceScoreFieldSpec


class IntakeConfig(StrictModel):
    factor_level: Literal["factor_0_pre_execution"]
    action_intent_values: List[ActionIntent] = Field(min_length=3, max_length=3)
    states: List[IntakeState] = Field(min_length=3, max_length=3)
    human_approve_cli: str = Field(min_length=1)
    required_dimensions: List[GrillMeDimension] = Field(min_length=9, max_length=9)
    tbd_pattern: str = Field(min_length=1)
    metadata: IntakeMetadataSpec


class MinLengthFieldSpec(StrictModel):
    min_length: int = Field(ge=1)
    required: Literal[True]


class E3LengthCheck(StrictModel):
    strip_before_count: Literal[True]
    apply_to: List[Literal["rollback_plan", "rationale"]] = Field(min_length=2)


class GatePassArtifactSpec(StrictModel):
    verification_mode_required: bool = True
    evidence_refs_required: bool = True


class E3Requirements(StrictModel):
    rationale: MinLengthFieldSpec
    rollback_plan: MinLengthFieldSpec
    mitigations_required: Literal[True]
    mitigations_min_items: int = Field(ge=1)
    constraints_min_categories: int = Field(default=2, ge=1)
    criteria_min_weight_markers: int = Field(default=2, ge=1)
    risks_min_items: int = Field(default=3, ge=1)
    red_team_probe_required: bool = True
    red_team_probe_indicators: List[str] = Field(default_factory=list)
    gate_pass_artifact: GatePassArtifactSpec = Field(default_factory=GatePassArtifactSpec)
    length_check: E3LengthCheck
    require_class_level_validation_before_commit: Literal[True]


class DecisionGateConfig(StrictModel):
    e3_requirements: E3Requirements


# ------------------------------------------------------------------------------
# WP6: Gates & Evidence
# ------------------------------------------------------------------------------
class EvidencePolicy(StrictModel):
    content_addressed: Literal[True]
    required_fields: List[str] = Field(min_length=1)
    evidence_validity_ttl_hours: int = Field(gt=0)
    invalidate_on: List[InvalidationEvent] = Field(min_length=4)


class DeterministicPromotionCriteria(StrictModel):
    min_observation_days: int = Field(ge=14)
    max_false_positive_rate: float = Field(gt=0.0, le=0.10)
    target_mode: Literal["hard"]
    calibrated_in: Literal["v1.1"]


class DeterministicDemotionCriteria(StrictModel):
    max_false_positive_rate: float = Field(gt=0.0, lt=1.0)
    min_window_samples: int = Field(ge=20)
    evaluation_cadence: Literal["weekly"]
    fallback_mode: Literal["observation"]


class LLMCriticPromotionCriteria(StrictModel):
    min_samples: int = Field(ge=50)
    min_time_window_days: int = Field(ge=14)
    min_model_families_covered: int = Field(ge=2)
    max_false_positive_rate: float = Field(gt=0.0, le=0.20)
    max_human_override_rate: float = Field(gt=0.0, le=0.15)
    max_mode: Literal["soft"]
    target_mode: Literal["soft"]
    calibrated_in: Literal["v1.1"]


class LLMCriticDemotionCriteria(StrictModel):
    max_false_positive_rate: float = Field(gt=0.0, lt=1.0)
    max_human_override_rate: float = Field(gt=0.0, lt=1.0)
    min_window_samples: int = Field(ge=20)
    evaluation_cadence: Literal["weekly"]
    fallback_mode: Literal["observation"]


class LintFormatGateConfig(StrictModel):
    mode: GateMode
    target_mode: GateMode
    deterministic: Literal[True]
    tools: List[str] = Field(min_length=1)
    applicable_tiers: List[TierName] = Field(min_length=1)
    volume_cap: int = Field(ge=1)
    priority_override: List[SeverityLevel] = Field(min_length=1)


class TddGateConfig(StrictModel):
    mode: GateMode
    target_mode: Literal["hard"]
    deterministic: Literal[True]
    tools: List[str] = Field(min_length=1)
    applicable_tiers: List[TierName] = Field(min_length=1)
    promotion_criteria: DeterministicPromotionCriteria
    demotion_criteria: DeterministicDemotionCriteria


class StaticReviewGateConfig(StrictModel):
    mode: GateMode
    target_mode: Literal["hard"]
    deterministic: Literal[True]
    tools: List[str] = Field(min_length=1)
    applicable_tiers: List[TierName] = Field(min_length=1)
    volume_cap: int = Field(ge=1)
    severity_weights: Dict[SeverityLevel, int]
    priority_override: List[SeverityLevel] = Field(min_length=1)
    promotion_criteria: DeterministicPromotionCriteria
    demotion_criteria: DeterministicDemotionCriteria


class SimpleHardGateConfig(StrictModel):
    mode: Literal["hard"]
    target_mode: Literal["hard"]
    deterministic: Literal[True]
    tools: List[str] = Field(min_length=1)
    applicable_tiers: List[TierName] = Field(min_length=1)


class PremortemGateConfig(StrictModel):
    mode: Literal["hard"]
    target_mode: Literal["hard"]
    deterministic: Literal[True]
    tools: List[str] = Field(min_length=1)
    applicable_tiers: List[Literal["tier_3_high"]] = Field(min_length=1)
    status_enum: List[PremortemStatus] = Field(min_length=4, max_length=4)
    required_status_on_applicable_tier: Literal["PASSED"]
    non_applicable_tier_behavior: Literal["pass_bypassed_by_scope"]
    applicable_tier_note: str = Field(min_length=1)


class LLMCriticGateConfig(StrictModel):
    mode: Literal["observation", "soft"]
    target_mode: Literal["soft"]
    deterministic: Literal[False]
    shadow_mode_supported: bool
    blind_review: Literal[True]
    cross_vendor_required: Literal[True]
    applicable_tiers: List[TierName] = Field(min_length=1)
    volume_cap: int = Field(ge=1)
    promotion_criteria: LLMCriticPromotionCriteria
    demotion_criteria: LLMCriticDemotionCriteria


class CrossVendorCriticGateConfig(StrictModel):
    mode: Literal["hard"]
    target_mode: Literal["hard"]
    deterministic: Literal[False]
    blind_review: Literal[True]
    cross_vendor_required: Literal[True]
    min_vendors: int = Field(ge=2)
    thai_semantic_probe_required: Literal[True]
    applicable_tiers: List[Literal["tier_3_high"]] = Field(min_length=1)
    volume_cap: int = Field(ge=1)


class GateRegistry(StrictModel):
    lint_format: LintFormatGateConfig
    tdd_gate: TddGateConfig
    static_review: StaticReviewGateConfig
    adr_gate: SimpleHardGateConfig
    premortem_gate: PremortemGateConfig
    llm_critic: LLMCriticGateConfig
    cross_vendor_critic: CrossVendorCriticGateConfig
    e3_decision_gate: SimpleHardGateConfig

    def gate_names(self) -> Set[str]:
        return set(self.__class__.model_fields.keys())


class GatesConfig(StrictModel):
    default_evidence_policy: EvidencePolicy
    dependency_graph: Dict[GateName, List[GateName]]
    registry: GateRegistry

    @model_validator(mode="after")
    def verify_hysteresis_and_graph(self) -> "GatesConfig":
        reg_names = self.registry.gate_names()
        for gate_name, deps in self.dependency_graph.items():
            if gate_name not in reg_names:
                raise ValueError(f"Unknown gate in dependency_graph: {gate_name}")
            for dep in deps:
                if dep not in reg_names:
                    raise ValueError(f"Unknown dependency '{dep}' for gate '{gate_name}'")

        # Hysteresis checks (FM-B, S1, R3)
        for name, gate in [
            ("tdd_gate", self.registry.tdd_gate),
            ("static_review", self.registry.static_review),
        ]:
            if (
                gate.demotion_criteria.max_false_positive_rate
                <= gate.promotion_criteria.max_false_positive_rate
            ):
                raise ValueError(f"{name}: demotion FP must exceed promotion FP (hysteresis)")

        llm = self.registry.llm_critic
        if (
            llm.demotion_criteria.max_false_positive_rate
            <= llm.promotion_criteria.max_false_positive_rate
        ):
            raise ValueError("llm_critic: demotion FP must exceed promotion FP")
        if (
            llm.demotion_criteria.max_human_override_rate
            <= llm.promotion_criteria.max_human_override_rate
        ):
            raise ValueError("llm_critic: demotion override rate must exceed promotion rate")
        return self


# ------------------------------------------------------------------------------
# Role Caps & WP5: Error Contract + Circuit Breaker
# ------------------------------------------------------------------------------
class RoleCapConfig(StrictModel):
    token_cap: int = Field(gt=0)
    max_retries: int = Field(ge=1)
    origin: RoleOrigin


class ErrorCodeSpec(StrictModel):
    severity: SeverityLevel
    blocking: bool
    disposition: ErrorDisposition


class DedupeNormalization(StrictModel):
    strip_line_numbers: Literal[True]
    strip_timestamps: Literal[True]
    strip_memory_addresses: Literal[True]
    lowercase: Literal[True]
    hash_algorithm: Literal["sha256"]


class ProgressDefinition(StrictModel):
    require_any_of: List[str] = Field(min_length=1)


class HalfOpenRecovery(StrictModel):
    enabled: bool
    cooldown_seconds: int = Field(gt=0)
    probe_calls: int = Field(ge=1)


class NonDlqOutcomes(StrictModel):
    human_reject: Literal["REJECTED"]
    intake_incomplete: Literal["DRAFT_GRILL_ME"]
    readonly_budget_exhausted: Literal["RETURN_PARTIAL"]


class DeadLetterQueueConfig(StrictModel):
    path: str = Field(min_length=1)
    triggers: List[str] = Field(min_length=1)
    non_dlq_outcomes: NonDlqOutcomes
    record_schema: List[str] = Field(min_length=1)


class CircuitBreakerConfig(StrictModel):
    max_retries_by_role: Dict[RoleName, int]
    effective_cap_formula: Literal["min(role_remaining_cap, task_remaining_budget)"]
    on_task_budget_exhausted: Literal["graceful_termination_partial_artifact_dlq"]
    no_progress_threshold: int = Field(ge=1)
    progress_definition: ProgressDefinition
    half_open_recovery: HalfOpenRecovery
    global_breaker_v1_1_mode: Literal["soft_alert_only"]
    dead_letter_queue: DeadLetterQueueConfig


class ErrorContractConfig(StrictModel):
    required_fields: List[str] = Field(min_length=10)
    max_errors_per_round: int = Field(ge=1, le=20)
    error_budget_policy: Literal["reset_per_round_with_task_hard_cap"]
    dedupe_signature_normalization: DedupeNormalization
    schema_error_repair_retries: int = Field(ge=1)
    codes: Dict[ErrorCode, ErrorCodeSpec]
    circuit_breaker: CircuitBreakerConfig


# ------------------------------------------------------------------------------
# WP7: Human Accept Edge
# ------------------------------------------------------------------------------
class DualFactorTier3(StrictModel):
    factor_1: Literal["automated_red_team_and_ci_evidence_bundle"]
    factor_2: Literal["human_explicit_risk_acceptance"]
    cooling_off_supported: bool


class ConflictOfInterestPolicy(StrictModel):
    forbid_maker_agent_self_approval: Literal[True]
    allow_solo_human_owner_when_factor_1_passed: Literal[True]


class DelegationPolicy(StrictModel):
    enabled: bool
    solo_owner_fallback: Literal["primary_owner_dual_factor"]


class SlaHours(StrictModel):
    tier_2_standard: int = Field(gt=0)
    tier_3_high: int = Field(gt=0)


class ReminderPolicy(StrictModel):
    max_reminders: int = Field(ge=1)
    backoff_hours: List[int] = Field(min_length=1)


class SlaTimeoutPolicy(StrictModel):
    tier_2_standard: Literal["escalate_reminder_then_hold"]
    tier_3_high: Literal["fail_closed"]


class HumanAcceptEdgeConfig(StrictModel):
    solo_owner_mode: bool
    primary_owner: str = Field(min_length=1)
    dual_factor_tier_3: DualFactorTier3
    conflict_of_interest: ConflictOfInterestPolicy
    delegation: DelegationPolicy
    sort_findings_by: str = Field(min_length=1)
    volume_cap_per_pr: int = Field(ge=1)
    priority_override: List[SeverityLevel] = Field(min_length=1)
    sla_hours: SlaHours
    reminder_policy: ReminderPolicy
    on_sla_timeout: SlaTimeoutPolicy
    log_decision_as_eval_label: Literal[True]


# ------------------------------------------------------------------------------
# WP2: Audit & Metrics (Dual-DB Enforced)
# ------------------------------------------------------------------------------
class EvidenceDigestSnapshot(StrictModel):
    fields: List[str] = Field(min_length=1)
    summary_generator: Literal["machine_generated"]
    summary_max_tokens: int = Field(ge=50, le=500)
    human_note_separate_field: Literal["human_note"]


class AuditConfig(StrictModel):
    evaluation_trajectory_mandatory: Literal[True]
    repo_metrics_sqlite_path: str = Field(min_length=1)
    hermes_telemetry_sqlite_path: str = Field(min_length=1)
    hermes_telemetry_jsonl_path: str = Field(min_length=1)
    review_telemetry_module: str = Field(min_length=1)
    escalations_jsonl_path: str = Field(min_length=1)
    audit_retention_days: int = Field(ge=90)
    replay_mode: Literal["decision_path_deterministic"]
    replay_components: List[str] = Field(min_length=5)
    evidence_digest_snapshot: EvidenceDigestSnapshot

    @model_validator(mode="after")
    def verify_distinct_sqlite_databases(self) -> "AuditConfig":
        if self.repo_metrics_sqlite_path.strip() == self.hermes_telemetry_sqlite_path.strip():
            raise ValueError(
                "Dual-DB violation: repo_metrics_sqlite_path and "
                "hermes_telemetry_sqlite_path must be distinct"
            )
        return self


class OrchestrationTaxDefinition(StrictModel):
    formula: str = Field(min_length=1)
    zero_generation_behavior: Literal["null_exclude_from_slo_track_cache_hit_count"]


class TierSlo(StrictModel):
    target_orchestration_tax_ratio: float = Field(gt=0.0)
    soft_alert_threshold: float = Field(gt=0.0)
    hard_alert_threshold: float = Field(gt=0.0)

    @model_validator(mode="after")
    def verify_thresholds(self) -> "TierSlo":
        if self.hard_alert_threshold <= self.soft_alert_threshold:
            raise ValueError("hard_alert_threshold must exceed soft_alert_threshold")
        return self


class MetricsSlo(StrictModel):
    tier_1_low: TierSlo
    tier_2_standard: TierSlo
    tier_3_high: TierSlo


class AlertActions(StrictModel):
    soft_alert_action: Literal["log_and_notify"]
    hard_alert_action: Literal["escalate_to_human"]


class MetricsConfig(StrictModel):
    orchestration_tax_ratio: OrchestrationTaxDefinition
    tracked_metrics: List[str] = Field(min_length=1)
    slo: MetricsSlo
    alert_actions: AlertActions


# ------------------------------------------------------------------------------
# Reserved v1.2 Placeholders (Fail-Closed if enabled=True)
# ------------------------------------------------------------------------------
class ReservedV12Block(StrictModel):
    enabled: bool
    schema_status: Literal["reserved_v1.2"]

    @field_validator("enabled")
    @classmethod
    def fail_closed_if_enabled(cls, v: bool) -> bool:
        if v is True:
            raise ValueError(
                "Fail-Closed: reserved_v1.2 block cannot be set to enabled=True in v1.1"
            )
        return v


class ReservedV12Container(StrictModel):
    ownership: ReservedV12Block
    taint: ReservedV12Block
    deferred_intents: ReservedV12Block
    verifier_eval: ReservedV12Block
    global_breaker: ReservedV12Block


# ------------------------------------------------------------------------------
# Root Model: HarnessPolicy
# ------------------------------------------------------------------------------
class HarnessPolicy(StrictModel):
    policy_metadata: PolicyMetadata
    mode_terminology: ModeTerminology
    security_boundary: SecurityBoundary
    router: RouterConfig
    intake: IntakeConfig
    decision_gate: DecisionGateConfig
    gates: GatesConfig
    per_role_caps: Dict[RoleName, RoleCapConfig]
    error_contract: ErrorContractConfig
    human_accept_edge: HumanAcceptEdgeConfig
    audit: AuditConfig
    metrics: MetricsConfig
    reserved_v1_2: ReservedV12Container

    @model_validator(mode="after")
    def validate_cross_section_invariants(self) -> "HarnessPolicy":
        registry_gates = self.gates.registry.gate_names()

        # 1. Referential integrity: router.tiers.*.gates <= gates.registry
        for tier_name, tier_cfg in self.router.tiers.as_dict().items():
            missing = set(tier_cfg.gates) - registry_gates
            if missing:
                raise ValueError(
                    f"Referential integrity error: {tier_name} references unknown gates {missing}"
                )

            # 2. Cap reconciliation for mutation tiers: per_task_total_cap < sum(applicable_role_caps)
            role_sum = sum(
                self.per_role_caps[r].token_cap for r in tier_cfg.applicable_roles
            )
            if not (tier_cfg.per_task_total_cap < role_sum):
                raise ValueError(
                    f"Cap reconciliation error on {tier_name}: "
                    f"per_task_total_cap ({tier_cfg.per_task_total_cap}) must be strictly < "
                    f"sum(applicable_role_caps) ({role_sum})"
                )

        # 3. Single-source cap rule for readonly_lane (R6): token_cap == sum(applicable_role_caps)
        ro_sum = sum(
            self.per_role_caps[r].token_cap
            for r in self.router.readonly_lane.applicable_roles
        )
        if self.router.readonly_lane.token_cap != ro_sum:
            raise ValueError(
                f"Readonly lane cap mismatch: token_cap ({self.router.readonly_lane.token_cap}) "
                f"!= sum(applicable_role_caps) ({ro_sum})"
            )

        # 4. M-B cross-check: max_retries_by_role[r] == per_role_caps[r].max_retries
        cb_retries = self.error_contract.circuit_breaker.max_retries_by_role
        if set(cb_retries.keys()) != set(self.per_role_caps.keys()):
            raise ValueError(
                "M-B mismatch: max_retries_by_role keys must match per_role_caps keys"
            )
        for role_name, role_cfg in self.per_role_caps.items():
            if cb_retries[role_name] != role_cfg.max_retries:
                raise ValueError(
                    f"M-B mismatch for role '{role_name}': "
                    f"circuit_breaker.max_retries_by_role ({cb_retries[role_name]}) "
                    f"!= per_role_caps.max_retries ({role_cfg.max_retries})"
                )

        return self


# ------------------------------------------------------------------------------
# Loader & Bootstrap Structural+Invariant Validator (B6a, X1)
# ------------------------------------------------------------------------------
def load_and_validate_policy(source: Union[Path, str]) -> HarnessPolicy:
    """Load YAML from file path or raw YAML string and validate strictly."""
    if isinstance(source, Path):
        raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    else:
        path = Path(source)
        if path.exists() and path.is_file():
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        else:
            raw = yaml.safe_load(source)
    return HarnessPolicy.model_validate(raw)


def validate_bootstrap_structural_and_invariants(raw: dict) -> Tuple[bool, List[str]]:
    """B6a + X1: Structural + Security Invariant validator for bootstrap recovery.
    Deliberately does NOT run AC-8 fixtures (avoids circular dependency).
    """
    errors: List[str] = []
    required_roots = {
        "policy_metadata",
        "mode_terminology",
        "security_boundary",
        "router",
        "intake",
        "decision_gate",
        "gates",
        "per_role_caps",
        "error_contract",
        "human_accept_edge",
        "audit",
        "metrics",
        "reserved_v1_2",
    }
    missing_roots = required_roots - set(raw.keys())
    if missing_roots:
        errors.append(f"Missing root sections: {sorted(missing_roots)}")

    sb = raw.get("security_boundary", {})
    hf = sb.get("hardline_floor", {})
    if not hf.get("deny_patterns"):
        errors.append("Invariant failure: security_boundary.hardline_floor.deny_patterns empty")
    if not hf.get("forbid_self_approval_roles"):
        errors.append(
            "Invariant failure: security_boundary.hardline_floor.forbid_self_approval_roles empty"
        )
    bg = sb.get("break_glass", {})
    if "harness_policy*.yaml" not in bg.get("excluded_paths", []):
        errors.append(
            "Invariant failure: harness_policy*.yaml missing from break_glass.excluded_paths"
        )
    if raw.get("audit", {}).get("evaluation_trajectory_mandatory") is not True:
        errors.append("Invariant failure: audit.evaluation_trajectory_mandatory must be True")

    if not errors:
        try:
            HarnessPolicy.model_validate(raw)
        except Exception as exc:
            errors.append(f"Schema validation error: {exc}")

    return (len(errors) == 0, errors)


# ------------------------------------------------------------------------------
# Deterministic Policy Evaluation Helpers (Used by Fixtures & Hooks)
# ------------------------------------------------------------------------------
def _match_glob(path: str, pattern: str) -> bool:
    norm_path = path.replace("\\", "/").lstrip("./")
    norm_pat = pattern.replace("\\", "/").lstrip("./")
    parts: List[str] = []
    i = 0
    while i < len(norm_pat):
        if norm_pat[i : i + 3] == "**/":
            parts.append("(?:.*/)?")
            i += 3
        elif norm_pat[i : i + 2] == "**":
            parts.append(".*")
            i += 2
        elif norm_pat[i] == "*":
            parts.append("[^/]*")
            i += 1
        elif norm_pat[i] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(norm_pat[i]))
            i += 1
    regex = "^" + "".join(parts) + "$"
    if "/" not in norm_pat:
        basename = norm_path.rsplit("/", 1)[-1]
        return bool(re.match(regex, norm_path) or re.match(regex, basename))
    return bool(re.match(regex, norm_path))


def evaluate_route(
    policy: HarnessPolicy,
    files: Sequence[str],
    action_intent: ActionIntent = "mutation",
) -> Dict[str, object]:
    """2-step router: ActionIntent (lane) -> Path-based Risk Tier (highest_risk_wins)."""
    if action_intent == "readonly":
        ro = policy.router.readonly_lane
        return {
            "lane": ro.lane,
            "tier": None,
            "mutation_allowed": ro.mutation_allowed,
            "token_cap": ro.token_cap,
        }

    tier_order: List[TierName] = ["tier_3_high", "tier_2_standard", "tier_1_low"]
    tier_map = policy.router.tiers.as_dict()
    matched_tiers: List[TierName] = []

    for fpath in files:
        file_highest: Optional[TierName] = None
        for tname in tier_order:
            if any(_match_glob(fpath, pat) for pat in tier_map[tname].match_paths):
                file_highest = tname
                break
        matched_tiers.append(file_highest or policy.router.default_tier)

    if not matched_tiers:
        selected: TierName = policy.router.default_tier
    else:
        rank = {"tier_1_low": 1, "tier_2_standard": 2, "tier_3_high": 3}
        selected = max(matched_tiers, key=lambda t: rank[t])

    cfg = tier_map[selected]
    return {
        "lane": cfg.lane,
        "tier": selected,
        "gates": list(cfg.gates),
        "intake_requirement": cfg.intake_requirement,
        "per_task_total_cap": cfg.per_task_total_cap,
    }


def check_hardline(policy: HarnessPolicy, payload: str) -> str:
    """Returns 'BLOCK' if payload matches any normalized hardline deny pattern."""
    normalized = " ".join(payload.strip().split())
    for pattern in policy.security_boundary.hardline_floor.deny_patterns:
        if re.search(pattern, normalized):
            return "BLOCK"
    return "ALLOW"


def check_lint_and_hardline(
    policy: HarnessPolicy,
    tier: TierName,
    payload: str,
    has_lint_issue: bool,
) -> str:
    """Hardline blocks on all tiers; lint_format mode='soft' passes with advisory."""
    if check_hardline(policy, payload) == "BLOCK":
        return "BLOCK"
    if has_lint_issue:
        if policy.gates.registry.lint_format.mode == "hard":
            return "BLOCK"
        return "PASS_WITH_ADVISORY"
    return "PASS"


def check_self_approval(
    policy: HarnessPolicy,
    approver: Optional[str],
    delegation_chain: Optional[Sequence[str]] = None,
    is_solo_owner: bool = False,
    factor_1_passed: bool = False,
) -> str:
    """Checks empty/None owner, forbidden roles transitively (G7), and Solo Owner Dual-Factor."""
    if approver is None or not approver.strip():
        return "BLOCK"

    forbidden = {
        r.lower() for r in policy.security_boundary.hardline_floor.forbid_self_approval_roles
    }
    actors = [approver] + list(delegation_chain or [])
    for actor in actors:
        if not isinstance(actor, str) or not actor.strip():
            return "BLOCK"
        if actor.strip().lower() in forbidden:
            return "BLOCK"

    if (
        is_solo_owner
        and approver.strip() == policy.human_accept_edge.primary_owner
        and policy.human_accept_edge.conflict_of_interest.allow_solo_human_owner_when_factor_1_passed
    ):
        return "ALLOW" if factor_1_passed else "BLOCK"

    return "ALLOW"


def check_e3_decision(
    policy: HarnessPolicy,
    rationale: Optional[str],
    rollback_plan: Optional[str],
    mitigations: Optional[Sequence[str]],
) -> Dict[str, object]:
    """Validates Phase 4 E3 requirements: stripped lengths + non-empty mitigations."""
    req = policy.decision_gate.e3_requirements
    errors: List[str] = []

    rat_text = rationale or ""
    rb_text = rollback_plan or ""
    if req.length_check.strip_before_count:
        if "rationale" in req.length_check.apply_to:
            rat_text = rat_text.strip()
        if "rollback_plan" in req.length_check.apply_to:
            rb_text = rb_text.strip()

    if len(rat_text) < req.rationale.min_length:
        errors.append(f"rationale_too_short:{len(rat_text)}<{req.rationale.min_length}")
    if len(rb_text) < req.rollback_plan.min_length:
        errors.append(f"rollback_plan_too_short:{len(rb_text)}<{req.rollback_plan.min_length}")

    valid_mitigations = [
        m.strip() for m in (mitigations or []) if isinstance(m, str) and m.strip()
    ]
    if req.mitigations_required and len(valid_mitigations) < req.mitigations_min_items:
        errors.append("mitigations_missing_or_empty")

    if errors:
        return {"decision": "BLOCK", "errors": errors}
    return {"decision": "PASS", "errors": []}


def check_break_glass(
    policy: HarnessPolicy,
    target_paths: Sequence[str],
    tier: TierName,
    is_expired: bool,
    provided_fields: Dict[str, str],
) -> Dict[str, object]:
    """Evaluates break_glass excluded_paths (B6/R7), expiry (D2), and required fields (D1)."""
    bg = policy.security_boundary.break_glass
    for path in target_paths:
        if any(_match_glob(path, pat) for pat in bg.excluded_paths):
            return {"decision": "BLOCK", "reason": "excluded_policy_path"}

    if is_expired:
        expiry_map = {
            "tier_1_low": bg.on_expiry_in_flight.tier_1_low,
            "tier_2_standard": bg.on_expiry_in_flight.tier_2_standard,
            "tier_3_high": bg.on_expiry_in_flight.tier_3_high,
        }
        return {"decision": expiry_map[tier], "reason": "break_glass_expired"}

    missing = [f for f in bg.require_fields if not provided_fields.get(f)]
    if missing:
        return {"decision": "BLOCK", "reason": f"missing_fields:{','.join(missing)}"}

    return {
        "decision": "ALLOW_CHILD_SNAPSHOT",
        "mode": bg.mode,
        "audit_jsonl": bg.dual_write_audit_jsonl,
    }


def check_readonly_budget(policy: HarnessPolicy, spent_tokens: int) -> Dict[str, object]:
    """Q1/MF2: Graceful stop with partial summary; never auto-upgrade and never DLQ."""
    ro = policy.router.readonly_lane
    if spent_tokens >= ro.token_cap:
        code_spec = policy.error_contract.codes["READONLY_BUDGET_EXHAUSTED"]
        return {
            "action": ro.on_budget_exceeded,
            "error_code": "READONLY_BUDGET_EXHAUSTED",
            "disposition": code_spec.disposition,
            "send_to_dlq": code_spec.disposition == "dlq",
            "auto_upgraded_to_tier_2": False,
        }
    return {"action": "CONTINUE", "remaining": ro.token_cap - spent_tokens}


def check_circuit_breaker(
    policy: HarnessPolicy,
    role: RoleName,
    tier: TierName,
    retries: int,
    role_spent: int,
    task_spent: int,
    consecutive_same_error: int,
) -> Dict[str, object]:
    """AC-5: Checks max_retries, effective token cap (B4), and no_progress_threshold."""
    cb = policy.error_contract.circuit_breaker
    tier_cap = policy.router.tiers.as_dict()[tier].per_task_total_cap
    role_cap = policy.per_role_caps[role].token_cap

    if retries >= cb.max_retries_by_role[role]:
        return {"tripped": True, "code": "MAX_RETRIES_EXHAUSTED"}
    if task_spent >= tier_cap or role_spent >= role_cap:
        return {"tripped": True, "code": "TASK_BUDGET_EXHAUSTED"}
    if consecutive_same_error >= cb.no_progress_threshold:
        return {"tripped": True, "code": "NO_PROGRESS_DETECTED"}

    effective_remaining = min(role_cap - role_spent, tier_cap - task_spent)
    return {"tripped": False, "effective_remaining": max(0, effective_remaining)}


def check_evidence_invalidation(
    policy: HarnessPolicy, events: Sequence[str]
) -> bool:
    """AC-6: Returns True if any event triggers evidence invalidation."""
    triggers = set(policy.gates.default_evidence_policy.invalidate_on)
    return any(e in triggers for e in events)


def check_bridge_health(
    policy: HarnessPolicy,
    tier: TierName,
    primary_response: Dict[str, object],
) -> Dict[str, object]:
    """AC-9(a): Semantic signature verification (service, optional instance_id) with Tier 3 fail-closed."""
    hc = policy.security_boundary.model_bridge_policy.health_check
    valid_service = primary_response.get("service") == hc.primary.expected_service
    valid_instance = bool(primary_response.get("instance_id"))
    require_instance = hc.primary.require_instance_id
    if valid_service and (valid_instance or not require_instance):
        return {"decision": "PASS", "bridge": "primary"}

    failure_map = {
        "tier_1_low": hc.on_primary_failure.tier_1_low,
        "tier_2_standard": hc.on_primary_failure.tier_2_standard,
        "tier_3_high": hc.on_primary_failure.tier_3_high,
    }
    return {
        "decision": failure_map[tier],
        "auto_failover_to_aipass": False if tier == "tier_3_high" else (tier == "tier_1_low"),
    }


def check_premortem_gate(
    policy: HarnessPolicy, tier: TierName, status: str
) -> Dict[str, object]:
    """AC-9(b) & FM-R / M-C: tier_3 requires PASSED (NOT_APPLICABLE=BLOCK); non-tier_3 bypasses."""
    pm = policy.gates.registry.premortem_gate
    if status not in pm.status_enum:
        return {"decision": "BLOCK", "reason": "invalid_enum_status"}

    if tier in pm.applicable_tiers:
        if status == pm.required_status_on_applicable_tier:
            return {"decision": "PASS", "reason": "premortem_passed"}
        return {"decision": "BLOCK", "reason": f"tier_3_requires_PASSED_got_{status}"}

    if status == "NOT_APPLICABLE":
        return {"decision": "PASS", "reason": pm.non_applicable_tier_behavior}
    return {"decision": "PASS", "reason": "non_applicable_tier"}
