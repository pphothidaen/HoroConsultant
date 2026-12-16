# ADR-014 — Adopt Harness Policy v1.1 as SSOT via Strangler Fig with Shadow-First Slices

**ADR Number:** 014
**Title:** Adopt `harness_policy.v1.1.yaml` as Single Source of Truth through Strangler Fig slices, shadow-first
**Date:** 2026-12-15
**Status:** Accepted
**Authors:** Hermes Orchestrator (executor)
**Reviewers:** Kim Leng Lim (Solo Owner — Architect + Business Owner)
**Supersedes:** none
**Superseded-by:** none

---

## Context

- **Problem:** Hardcoded governance values in Hermes hooks, AI-SDLC scripts, and bridge/model policy diverge from the ratified `harness_policy.v1.1.yaml`. Story 1 (`KAN-415`) delivered the baseline, validator, 26 assertions, and fail-closed CI wiring, but no consumer has been switched yet.
- **Current State:** Worktree `HoroConsultant-kan-415` @ `64517791` is clean with both policy files at SHA-256 `9a823a9b51827bb3869bf71f2cee879dd49ce1506d23a065a36f5b439e9b9d7f`. CI dry-runs block `reserved_v1_2.ownership.enabled: true` and duplicate Dual-DB paths with exit=1. Prod Gemini bridge is `4.7.44` with `extension_status: DISCONNECTED`; aipass is `0.7.34` CONNECTED; local `:8765/healthz` is DOWN.
- **Trigger:** Cross-functional review `KAN-414-cross-functional-review.md` (APPROVED by Kim Leng Lim, 2026-12-15) selected Option B: Strangler Fig slices with observation-first enable/observe/contract. E3 gate passed 5/5.

## Decision

**We will:** roll out v1.1 as SSOT in ordered slices, each with a façade or additive change, a shadow/observation phase, explicit exit criteria, and a contract-removal step last. No slice may change enforcement before its observation window; `reserved_v1_2` remains deferred to Epic v1.2.

| Slice | Scope | Mode | Exit criteria | Rollback |
|---|---|---|---|---|
| S0 — Enabler | Policy loader façade + shadow comparator | observation | loads v1.1, diffs vs snapshot, never blocks hooks | delete façade, no consumers |
| S1 — S2 ADR + telemetry (KAN-418, KAN-443) | Tier 3 ADR; 6 FM-H event types; atomic counters; webhook/Grafana | observation | 6 types in Literal and `get_metrics`; `BEGIN IMMEDIATE` retry; webhook fires | additive revert, no behavior change |
| S2 — S2 bootstrap (KAN-425, KAN-446/447/448) | `jira_sha_bind.py` 4-condition BOOTSTRAP + 3 unit tests | enforce in pre-push for bootstrap commits only | 3 mandatory tests pass, legacy suite green | revert patch; bootstrap unavailable (safe) |
| S3 — S3 router/security (KAN-417) | Policy loader façade, `readonly_lane`, `hardline_floor`, `untrusted_input_guard` in Hermes hooks; upgrade reviewers | shadow → enforce per lane | 14d shadow FP ≤ 0.10, then per-lane enforce with dual-factor | lane back to advisory; last_known_good |
| S4 — S4 cost/bridge (KAN-416) | 7 roles + `effective_cap`, error contract + DLQ, bridge probe + round cache | shadow → enforce | caps match AC-9, L1/L2 probe passes, cache TTL 300s | legacy caps; bypass cache |

## Alternatives Considered

| Alternative | Pros | Cons | Why Not Selected |
|---|---|---|---|
| Big-bang replace | Fewest commits, fastest | No observation window, high blast radius, hard to attribute regressions | Rejected by CFR Option A (4.6 total) |
| Strangler slices (selected) | Reversible per slice, additive first, measurable shadow | More slices and coordination overhead | Selected: 8.7 total |
| Parallel fork forever | Zero migration risk | Two sources of truth, drift guaranteed | Rejected: 6.3 total |
| Defer all | Zero immediate risk | Hardcoded risk compounds; v1.2 grows | Rejected: 8.0 total but no progress |

## Consequences

### Positive
- Every slice keeps a legacy fallback until contract removal, so any slice can be withdrawn without a big-bang revert.
- Telemetry gains 6 FM-H event types (`break_glass_issued`, `break_glass_expired`, `bootstrap_recovery_executed`, `readonly_budget_exhausted`, `bridge_probe_failed`, `gate_auto_demoted`) in both `log_event` and `get_metrics`, enabling observability before enforcement.
- Bridge and model drift become observable via probe failures instead of silent fallback.

### Negative
- S1 touches a script outside the git repo (`~/.hermes/scripts/review_telemetry.py`), so it needs ADR/evidence trails outside commit history.
- Interpreter constraint: the module uses `Path | str` annotations and requires Python ≥ 3.10; system Python 3.9 raises `TypeError` at import. All execution must use the project venv (3.11.15) or an explicit pin.
- More slices mean more ADR/evidence overhead and a longer path to full enforcement.

### Neutral
- No new runtime dependency; venv already provides pydantic 2.13.4, pyyaml 6.0.3, pytest 9.1.1.
- `reserved_v1_2` remains out of scope.

## Implementation Plan

| Step | Action | Owner | Verification |
|---|---|---|---|
| 1 | This ADR accepted and linked to KAN-414/KAN-418 | lead_ba | ADR status Accepted; Jira comment with evidence |
| 2 | Extend `review_telemetry.py` Literal + `get_metrics` with 6 FM-H events (KAN-443) | developer_api | import under Python 3.11; Literal count 13; `MISSING_FROM_LITERAL: []` |
| 3 | Add atomic `BEGIN IMMEDIATE` counters and webhook/Grafana wiring (KAN-442/445) | devops | counter increment under concurrency; webhook test receipt |
| 4 | Patch `jira_sha_bind.py` bootstrap conditions + 3 tests (KAN-447/448/446) | developer_core | pytest legacy + 3 new; stubbed diff-tree cases |
| 5 | Add policy loader façade + shadow comparator (S0) | developer_core | loads v1.1, diff vs snapshot, no hook blocking |
| 6 | Enforce S3/S4 lanes after observation windows | lead_ba + devops | shadow FP ≤ 0.10; per-lane dual-factor; re-run 26/26 |

## Verification Criteria (Gate Requirements)

- [x] ADR accepted by human owner before TDD starts (Tier 3 rule).
- [x] `review_telemetry.py` imports under Python 3.11 with 13 Literal values and all 6 new types present in `get_metrics`.
- [ ] 6 new event types are emitted and queryable via `get_metrics()` in a staging DB.
- [x] Atomic counter increments survive concurrent writers (BEGIN IMMEDIATE + bounded retry). Verified: smoke test on temp DB — used 1 → 2 → 3, `allowed=False` at 3 > limit 2, dual-write audit JSONL = 3 lines.
- [ ] Webhook/Grafana receipt for at least 4 critical events.
- [x] `jira_sha_bind.py`: 3 mandatory bootstrap tests pass and legacy suite stays green. Verified: 46 passed (17 legacy jira_sha_bind + 3 new KAN-446/447/448 + 26 policy). Bootstrap accepted only if ALL 4 conditions hold (subject prefix, Issue: BOOTSTRAP, Risk-Tier: Tier-3, policy-only diff via `git diff-tree`).
- [ ] 26/26 policy suite still green after each slice.
- [ ] No dual-DB path reachable; duplicate-DB dry run still exits 1.

## Risk Tier Classification

**Tier:** 3 (Core/Security/Model Promotion) — requires accepted ADR before TDD, dual-factor owner sign-off, and fail-closed degrade policy.

## Related Artifacts

- **Jira Ticket:** KAN-414 (Epic), KAN-418 (S2), KAN-443 (T2.2.1), KAN-425 (T2.3), KAN-417 (S3), KAN-416 (S4)
- **Commit SHA:** `2e4ca7fc` (this ADR, baseline for S1, on `feat/KAN-418-adr-telemetry-fmh`)
- **Branch:** `feat/KAN-418-adr-telemetry-fmh` (to be created from `64517791`)
- **Cross-functional Review:** `KAN-414-cross-functional-review.md` (APPROVED)
- **Plan:** `plans/plan.md` (Sprint: Risk-Adaptive Harness Policy v1.1 — Story 1 section; Story 2/3/4 to be appended)
- **Policy snapshot:** `harness_policy.v1.1.yaml` / `harness_policy.last_known_good.yaml` (SHA-256 `9a823a9b…9d7f`)

## Appendix: ADR Lifecycle

```mermaid
stateDiagram-v2
    [*] --> Proposed: Draft created
    Proposed --> Accepted: Human reviewer approves (Tier 3: mandatory)
    Accepted --> Superseded: New ADR replaces this one
    Accepted --> Rejected: Human reviewer rejects
    Rejected --> [*]
    Superseded --> [*]
```
