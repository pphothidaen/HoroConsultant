# Harness Policy v1.1 — Compact Decision Log & Assumptions

## Layer 1: Risk-Adaptive Router & Lanes
- **2-Step Routing (B2, M1):** แยก `action_intent` (`readonly | mutation | mixed`) ออกจาก Path-based Risk Tier (`tier_1_low`, `tier_2_standard`, `tier_3_high`); `mixed` เข้า `mutation_lane` ทันที
- **Readonly Lane (M2, Q1, R6, M-D):** ล็อก `token_cap: 15000` ผูก single-role `reader` (ใช้ `origin: "v1.1_extension"` ใน enum แต่เป็น **new role** สำหรับงานอ่านอย่างเดียว) เมื่อเกินงบให้หยุดแบบ `graceful_stop_partial_summary` (`READONLY_BUDGET_EXHAUSTED`, ไม่เข้า DLQ, ห้าม auto-upgrade เป็น `tier_2`)
- **Path Classification (C1, Q2):** `tests/**` อยู่ใน `tier_2_standard` เสมอ (รักษา Frozen Test Hashing); `plans/test_provenance/**`, `feature_list.json`, `harness_policy*.yaml` อยู่ใน `tier_3_high`; ย้ายไฟล์ config (`package.json`, `tsconfig.json`, `*.lock`) ขึ้น `tier_2_standard` และเปิดให้ data fixtures เฉพาะ `docs/fixtures/*.json` ใน `tier_1_low`
- **Re-classification (B2b–c, X2):** เมื่อ `readonly_lane` เรียก mutation tool ให้ Block + Re-classify ด้วย `task_id` เดิม, snapshot ใหม่, และ carry-over งบด้วยสูตร `max(0, target_tier_cap - spent_so_far)`; auto-upgrade ทำได้เองแต่ห้าม auto-downgrade โดยไม่มีมนุษย์อนุมัติ

## Layer 2: Security Boundary, Break-Glass & Bridge Policy
- **Hardline Floor (D3, R2):** บล็อกทุก lane/tier รวม `tier_1_low` แยกขาดจาก `lint_format` (`mode: "soft"`)
- **Inline Untrusted Guard (B3, M6, MF3):** ใช้ static regex + max inline `30000` chars + offload ไป `plans/offloaded_inputs` (gitignored) + wrap `<UNTRUSTED_CONTENT>` ด้วย `html_entity` escape แบบ `case_insensitive: true` ท้าย tool result เพื่อคง KV-Cache prefix; ไม่ใช้ LLM classifier ใน v1.1
- **Break-Glass Child Snapshot (D1, D2, B1, B6, X3, R7):** นับโควตา 2 ครั้ง/24 ชม. แบบ atomic (`BEGIN IMMEDIATE`) ใน SQLite (`~/.hermes/telemetry/review_gates.db`) retry 3x100ms ก่อน fail-closed และ dual-write ลง `plans/break_glass_audit.jsonl` + 90-day replay audit; ห้ามใช้กับ `harness_policy*.yaml`; หมดอายุกลางงาน -> Tier 3 `fail_closed`, Tier 1–2 จบ atomic step ปัจจุบันแล้วประเมินใหม่
- **Bootstrap Recovery (B6, X1, MF4, M7):** human-only, แก้ได้เฉพาะ `harness_policy*.yaml`, `max_uses_per_7d: 2`, fallback `harness_policy.last_known_good.yaml`, ใช้ structural+invariant validator (ไม่รัน AC-8 เพื่อตัด circular dependency), commit ต้องขึ้นต้น `bootstrap-recovery:` พร้อม `Issue: BOOTSTRAP` และ `Risk-Tier: Tier-3`
- **Model & Bridge Probe (D8, N2, N3, S3, R1, M-A):** อ้าง Logical Pools (`fast_grounded`, `maker_patch`, `reasoning_critique`) + `cross_vendor_min: 2` ผ่าน `alias_pool.yaml`; probe port `8765/healthz` (`gemini-web-bridge`) และ `8766/registry` (`aipass-web-bridge`) + `instance_id` ด้วย `timeout_ms: 800, retry: 3, backoff_ms: 100` (worst-case 2.6s < NFR 5s) และ cache ต่อ round ด้วย `max_age_seconds: 300` (ตัด `agent_spawn` ออกจาก `invalidate_on`)

## Layer 3: Intake (Factor 0), E3 Decision Gate & Staged Gates
- **Separation of Phases (B7, MF1, F2, F3, F4, F5, F7, Micro-Patch 2):** `intake` (Factor 0) ถือ 9 มิติ `grill-me v3.2.0` + `blast_radius_systems: list[str]` + `overall_confidence_score` (ฟิลด์เดียว ห้าม alias `confidence`); ย้าย `rationale` (>=20), `rollback_plan` (>=30, `strip_before_count: true`) และ `mitigations_required: true` (`mitigations_min_items: 1`) ไป `decision_gate.e3_requirements` (Phase 4) เพื่อไม่ให้ `init` ติดบล็อก
- **Staged Gates & Hysteresis (C3, Q4, S1, S2, S6, R3, R4, M-C):**
  - ใช้ `mode_terminology` ระดับ root (`hard <-> enforce`, `soft <-> advisory`, `observation <-> observation`)
  - Deterministic (`tdd_gate`, `static_review`): เริ่ม `observation` -> promote `hard` ที่ `14d + FP <= 0.10` (v1.1 calibrated target), demote ที่ `FP > 0.20 + 20 samples` รายสัปดาห์
  - `llm_critic`: `max_mode: "soft"` เท่านั้น (promote `50 samples + 14d + 2 model families + FP <= 0.20 + override <= 0.15`; demote `FP > 0.30 OR override > 0.25 + 20 samples` รายสัปดาห์)
  - `premortem_gate`: บังคับเฉพาะ `tier_3_high` (ต้องคืน `PASSED`/`FAILED` เท่านั้น; `NOT_APPLICABLE` บน Tier 3 = error state BLOCK; นอก Tier 3 = PASS by scope)
- **Evidence Validity vs Retention (B5, N1):** Validity TTL `72h` สำหรับการอนุมัติใหม่ (invalidate บน `file_mutation`, `policy_version_change`, `model_version_change`, `alias_registry_change`); Audit Retention `90d` เก็บ machine-generated digest (`<= 200` tokens) + `human_note` แยก

## Layer 4: Role Caps, Error Contract & Circuit Breaker
- **Cap Reconciliation (B4, D5, F1, M8, Q2, M-B):** `per_task_total_cap` ต่ำกว่าผลรวม `applicable_roles` ทุก mutation tier (`tier_1`: 30k < 100k; `tier_2`: 150k < 180k; `tier_3`: 250k < 290k) และบังคับ `circuit_breaker.max_retries_by_role[r] == per_role_caps[r].max_retries` ทุก role
- **Error & DLQ Semantics (D6, D7, N10, S4):** Reset `max_errors_per_round: 8` ต่อรอบภายใต้ Task Hard Cap; schema error ซ่อมได้ 1 ครั้งก่อนส่ง DLQ; `human_reject` -> `REJECTED`, `intake_incomplete` -> `DRAFT_GRILL_ME`, `READONLY_BUDGET_EXHAUSTED` -> `RETURN_PARTIAL`; Global Cost/Failure Breaker เป็น `soft_alert_only` ใน v1.1

## Layer 5: Human Accept Edge, Dual-DB Audit & Scope Exclusions
- **Solo Owner Anti-Deadlock (Q6, AC-10, Micro-Patch 2):** Tier 3 ใช้ Dual-Factor (Factor 1 Automated Red-Team + CI Evidence Bundle, Factor 2 Human Explicit Risk Acceptance โดย `Kim Leng Lim`) พร้อม guard บล็อก `approver=None/""`
- **Dual-DB Separation (Micro-Patch 1 — Runtime Verified):** แยก Repo Metrics DB (`metrics/ai_sdlc_metrics.db` ตาม `scripts/ai_sdlc_metrics.py`) ออกจาก Global Hermes Telemetry DB (`~/.hermes/telemetry/review_gates.db` ตาม `~/.hermes/scripts/review_telemetry.py`) อย่างเด็ดขาดและบังคับผ่าน Pydantic validator
- **Evaluation Invariant & SLO (N6, N7, N8, R5, R8):** `audit.evaluation_trajectory_mandatory` ถูกล็อกเป็น `Literal[True]` ใน Pydantic validator; `orchestration_tax_ratio` คืน `null` เมื่อ `generation_tokens == 0`; SLO Tier 3 target/soft = `2.0` (`log_and_notify`), hard = `3.0` (`escalate_to_human`)
- **Out-of-Scope Notes (Q3, Q6):**
  - `scripts/auto_intent_generator.py` และ `plans/escapes_ledger.jsonl` (Phase 3.2 closed-loop incident triage) อยู่นอกขอบเขต v1.1 Core และเป็น candidate ของ v1.2
  - `reserved_v1_2` (`ownership`, `taint`, `deferred_intents`, `verifier_eval`, `global_breaker`) ล็อก `enabled: false` (Fail-Closed หากถูกเปิดก่อนมี runtime)
  - การแก้โค้ด `scripts/jira_sha_bind.py` แยกเป็น Follow-up Ticket #1 (`KAN-425`)

## Traceability Index
- **Decisions:** D1–D8 | **Blocking:** B1–B7 | **Non-blocking:** N1–N10 | **Cross-cutting:** X1–X4
- **Micro-fixes & Locks:** MF1–MF4, M1–M8, F1–F7, C1–C3, Q1–Q6, S1–S9, R1–R8, FM-R, M-A–M-E, Micro-Patch 1–2
