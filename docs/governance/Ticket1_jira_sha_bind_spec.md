# Follow-up Implementation Ticket #1: Patch `scripts/jira_sha_bind.py` for Bootstrap Recovery

## Context & Scope
- **Jira Tracking:** `KAN-425` (Subtasks: `KAN-447`, `KAN-448`, `KAN-446`) under Story 2 (`KAN-418`)
- **Status:** Out-of-scope for Policy Schema Baseline v1.1 (`KAN-415`); executed in Story 2 Runtime Integration
- **Dependency:** `harness_policy.v1.1.yaml` (`security_boundary.policy_bootstrap_recovery`)
- **Goal:** อนุญาตให้ Human Owner กู้คืนไฟล์ `harness_policy*.yaml` ในกรณีฉุกเฉินโดยไม่ติดบล็อก Jira Ticket binding ใน `.githooks/pre-push` โดยไม่เปิดช่องโหว่ให้ข้าม Jira tracking ในงานปกติ

## Functional Contract (Must Enforce All 4 Conditions Simultaneously)
ใน `scripts/jira_sha_bind.py` ฟังก์ชันตรวจสอบ Commit Trailers ให้ยอมรับ `Issue: BOOTSTRAP` **ก็ต่อเมื่อเงื่อนไขครบทั้ง 4 ข้อ**:
1. Commit subject ขึ้นต้นด้วย `"bootstrap-recovery:"` (exact prefix)
2. มี Trailer `Issue: BOOTSTRAP` (ไม่อนุญาต `Issue: NONE`)
3. มี Trailer `Risk-Tier: Tier-3`
4. รายชื่อไฟล์ที่เปลี่ยนทั้งหมดใน commit diff (`git diff-tree --no-commit-id --name-only -r <sha>`) ทุกไฟล์ต้อง match เฉพาะ `harness_policy*.yaml` เท่านั้น (และต้องมีอย่างน้อย 1 ไฟล์)

หากขาดข้อใดข้อหนึ่ง -> **BLOCK (exit code 1 ใน enforce mode)** และบันทึกเหตุการณ์ลง `plans/provenance_ledger.jsonl`

## Post-Bootstrap CI Gate
- CI workflow ต้องรัน `pytest tests/test_harness_policy_v1_1.py` (26 assertions) และ `scripts/verify_agent_evals.py` หลัง bootstrap commit ทุกครั้ง

## Required Unit Tests (3 Mandatory Cases in `tests/test_jira_sha_bind.py`)
1. **`test_bootstrap_recovery_valid_policy_only_commit_passes`**
   - Subject: `bootstrap-recovery: restore valid schema`
   - Trailers: `Issue: BOOTSTRAP`, `Risk-Tier: Tier-3`
   - Diff files: `["harness_policy.v1.1.yaml"]`
   - Expected: **PASS** (exit 0) + logged as bootstrap event
2. **`test_bootstrap_trailer_on_normal_commit_blocked`**
   - Subject: `feat: update core logic`
   - Trailers: `Issue: BOOTSTRAP`, `Risk-Tier: Tier-3`
   - Diff files: `["harness_policy.v1.1.yaml"]`
   - Expected: **BLOCK** (exit 1 in enforce mode)
3. **`test_bootstrap_recovery_touching_non_policy_file_blocked`**
   - Subject: `bootstrap-recovery: hotfix policy and app`
   - Trailers: `Issue: BOOTSTRAP`, `Risk-Tier: Tier-3`
   - Diff files: `["harness_policy.v1.1.yaml", "project/core/engine.py"]`
   - Expected: **BLOCK** (exit 1 in enforce mode)
