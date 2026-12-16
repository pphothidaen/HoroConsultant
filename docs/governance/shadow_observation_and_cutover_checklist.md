# 14-Day Shadow Observation & Cutover Readiness Checklist (`KAN-419`)

- **Epic:** `KAN-414` (Risk-Adaptive Harness Policy v1.1.0)
- **Story:** Story 5 (`KAN-419` — Risk-Tier: Tier-2; `KAN-431`, `KAN-432`, `KAN-433`)
- **Day-0 Baseline Recorded:** `2026-12-16T18:27+07:00`
- **Gate Mode:** `HORO_GATE_MODE=observation` (MUST remain `observation` for the full 14-day window; do NOT switch to `enforce` before promotion criteria are met)

---

## 1. Day-0 Shadow Observation Baseline (`KAN-432` / `KAN-464`, `KAN-466`)

1. **`python3 scripts/ai_sdlc_metrics.py report`** (exit `0`):
   - `KAN-122` baseline: `attempts=2`, `total_cost_usd=0.02`, `total_gate_events=21`, `human_interventions=0`, `enforce_fail_time_ms=0`, `total_findings=16`, `total_escapes=0`.
2. **`HORO_GATE_MODE=observation python3 scripts/tdd_gate.py --verify-push --mode observation`** (exit `0`):
   - `[TDD-GATE] Risk Tier: Tier 3 (mode=observation, ticket=)`
   - `[TDD-GATE] [Tier 3] ADR missing: Tier 3 task requires an approved ADR in docs/adr/ citing ticket KAN-419` (logged in observation mode, non-blocking).

---

## 2. Hook Path & Dual-DB Separation Verification (`KAN-433` / `KAN-467`)

- **Git Hooks (`core.hooksPath`):**
  - `git config --show-origin core.hooksPath` → `file:/Users/kimlenglim/Project/HoroConsultant/.git/config	.githooks`
  - Repo `.githooks/` (`commit-msg`, `post-commit`, `post-merge`, `pre-commit`, `pre-commit-jira-check`, `pre-push`, `pre-push-jira-validate`, `prepare-commit-msg`) is strictly isolated from Global Hermes hooks at `~/.hermes/.agents/hooks/` (`post_tool_use.py`, `pre_dispatch.py`, `pre_tool_use.py`, `security_boundary.py`, `ticket_patterns.py`). Neither overwrites `core.hooksPath`.
- **Dual-DB Separation:**
  - Repo metrics SQLite: `metrics/ai_sdlc_metrics.db`
  - Global Hermes telemetry SQLite + JSONL: `~/.hermes/telemetry/review_gates.db` and `~/.hermes/telemetry/review_gates.jsonl`
  - Weekly SLO exporter: `~/.hermes/scripts/weekly_stats_export.py` (with `orchestration_tax_ratio`, `cache_hit_count` exclusion, `false_accept_rate`/`false_reject_rate`, and weekly hysteresis demotion `min_window_samples >= 20`).

---

## 3. GitHub Branch Protection Checklist for `main` (`KAN-433` / `KAN-468`)

- [ ] **Require a pull request before merging** on `main`
- [ ] **Require approvals:** at least `1` human approval (`Kim Leng Lim`, `solo_owner_mode: true`)
- [ ] **Disable bot self-approval:** enforce `forbid_self_approval_roles` (`agent`, `developer`, `lead_agent`, `orchestrator`, `subagent`) — no bot/agent account may approve its own PR
- [ ] **Require status checks to pass before merging** (CI regression suite + `policy_validator.py`)

---

## 4. 14-Day Promotion & Cutover Criteria (to `enforce`)

- `tdd_gate` & `static_review`: `min_observation_days >= 14`, `max_false_positive_rate <= 0.10`
- `llm_critic`: `min_samples >= 50`, `min_time_window_days >= 14`, `min_model_families_covered >= 2`, `max_false_positive_rate <= 0.20`, `max_human_override_rate <= 0.15`, `target_mode: soft`
- Weekly hysteresis demotion guard: demote back to `observation` if `min_window_samples >= 20` and (`FP > 0.30` or `human_override_rate > 0.25`).

---

## 5. Epic v1.2 Candidate Backlog (`KAN-433` / `KAN-469`)

All 5 `reserved_v1_2` blocks in `harness_policy.v1.1.yaml` (currently `enabled: false`, fail-closed if enabled in v1.1) plus intent automation:

1. `reserved_v1_2.ownership` — CODEOWNERS / multi-owner delegation
2. `reserved_v1_2.taint` — Full dynamic taint tracking engine (beyond v1.1 `static_regex`)
3. `reserved_v1_2.deferred_intents` — Deferred intent queue & replay
4. `reserved_v1_2.verifier_eval` — Automated verifier calibration & eval harness
5. `reserved_v1_2.global_breaker` — Cross-task global circuit breaker (beyond v1.1 `soft_alert_only`)
6. `scripts/auto_intent_generator.py` — Automated intent generation integration
