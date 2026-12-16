#!/usr/bin/env python3
"""
Unit tests for Cost Governance & Retry Controller (Phase 2.3)

Tests for scripts/cost_governance.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Add scripts to path
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from cost_governance import CostGovernor, main, AGENT_LIMITS


class TestCostGovernor(unittest.TestCase):
    """Tests for CostGovernor class."""

    def setUp(self):
        """Set up test environment with temporary database."""
        self.original_env = dict(os.environ)
        os.environ.pop("JIRA_USER_EMAIL", None)
        os.environ.pop("JIRA_API_TOKEN", None)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_metrics.db"
        self.dlq_path = Path(self.temp_dir.name) / "dead_letter_escalations.jsonl"
        p_sub = patch("cost_governance.subprocess.run", return_value=MagicMock(returncode=0))
        self.mock_subprocess_run = p_sub.start()
        self.addCleanup(p_sub.stop)
        p_dlq = patch("cost_governance.DEFAULT_DLQ_PATH", self.dlq_path)
        p_dlq.start()
        self.addCleanup(p_dlq.stop)

    def tearDown(self):
        """Restore environment."""
        os.environ.clear()
        os.environ.update(self.original_env)
        self.temp_dir.cleanup()

    def _create_governor(self):
        """Create a CostGovernor with temp database."""
        return CostGovernor(db_path=self.db_path, dlq_path=self.dlq_path)

    def test_fresh_ticket_within_budget(self):
        """Test that a new ticket returns allowed=True."""
        gov = self._create_governor()
        ok, msg = gov.check_budget("KAN-122", "developer")
        self.assertTrue(ok)
        self.assertIn("Budget OK", msg)

    def test_retry_limit_breached_blocks_execution(self):
        """Test that exceeding max retries returns exit code 2."""
        gov = self._create_governor()
        ticket_id = "KAN-122"
        role = "developer"

        # Increment up to max_retries (3 for developer)
        for i in range(AGENT_LIMITS[role]["max_retries"]):
            count = gov.increment_attempt(ticket_id, role, tokens_used=1000)
            self.assertEqual(count, i + 1)

        # Next check should fail
        ok, msg = gov.check_budget(ticket_id, role)
        self.assertFalse(ok)
        self.assertIn("Exceeded max retries", msg)

    def test_token_cap_breached_blocks_execution(self):
        """Test that exceeding token cap returns not allowed."""
        gov = self._create_governor()
        ticket_id = "KAN-123"
        role = "qa_tester"
        token_cap = AGENT_LIMITS[role]["token_cap"]

        # Use tokens up to cap
        gov.increment_attempt(ticket_id, role, tokens_used=token_cap)

        # Next check should fail
        ok, msg = gov.check_budget(ticket_id, role)
        self.assertFalse(ok)
        self.assertIn("Exceeded token cap", msg)

    def test_escalation_records_jsonl_and_db(self):
        """Test that escalation updates status to ESCALATED and writes to JSONL."""
        gov = self._create_governor()
        ticket_id = "KAN-124"
        role = "code_reviewer"

        # Trigger escalation
        gov.trigger_escalation(ticket_id, role, "Test escalation reason")
        self.mock_subprocess_run.assert_called_once()
        cmd = self.mock_subprocess_run.call_args[0][0]
        self.assertIn("scripts/jira_sha_bind.py", cmd)
        self.assertIn("--ticket-id", cmd)
        self.assertIn(ticket_id, cmd)
        self.assertIn("--event", cmd)
        self.assertIn("ESCALATION_CODE_REVIEWER", cmd)

        # Check DB status
        with gov._get_connection() as conn:
            row = conn.execute(
                "SELECT status FROM agent_retry_tracker WHERE ticket_id = ? AND agent_role = ?",
                (ticket_id, role)
            ).fetchone()
        self.assertEqual(row["status"], "ESCALATED")

        # Check JSONL file (written to db_path.parent)
        esc_file = self.db_path.parent / "escalations.jsonl"
        self.assertTrue(esc_file.exists())
        content = esc_file.read_text().strip()
        record = json.loads(content)
        self.assertEqual(record["ticket_id"], ticket_id)
        self.assertEqual(record["agent_role"], role)
        self.assertEqual(record["reason"], "Test escalation reason")
        self.assertEqual(record["status"], "ESCALATED")

    def test_increment_attempt_accumulates_tokens(self):
        """Test that token usage accumulates correctly."""
        gov = self._create_governor()
        ticket_id = "KAN-125"
        role = "developer"

        gov.increment_attempt(ticket_id, role, tokens_used=5000)
        gov.increment_attempt(ticket_id, role, tokens_used=3000)
        gov.increment_attempt(ticket_id, role, tokens_used=2000)

        with gov._get_connection() as conn:
            row = conn.execute(
                "SELECT total_tokens_consumed FROM agent_retry_tracker WHERE ticket_id = ? AND agent_role = ?",
                (ticket_id, role)
            ).fetchone()
        self.assertEqual(row["total_tokens_consumed"], 10000)

    def test_different_roles_independent(self):
        """Test that different agent roles track independently."""
        gov = self._create_governor()
        ticket_id = "KAN-126"

        gov.increment_attempt(ticket_id, "developer", tokens_used=1000)
        gov.increment_attempt(ticket_id, "qa_tester", tokens_used=500)
        gov.increment_attempt(ticket_id, "developer", tokens_used=2000)

        with gov._get_connection() as conn:
            dev_row = conn.execute(
                "SELECT retry_count, total_tokens_consumed FROM agent_retry_tracker WHERE ticket_id = ? AND agent_role = ?",
                (ticket_id, "developer")
            ).fetchone()
            qa_row = conn.execute(
                "SELECT retry_count, total_tokens_consumed FROM agent_retry_tracker WHERE ticket_id = ? AND agent_role = ?",
                (ticket_id, "qa_tester")
            ).fetchone()

        self.assertEqual(dev_row["retry_count"], 2)
        self.assertEqual(dev_row["total_tokens_consumed"], 3000)
        self.assertEqual(qa_row["retry_count"], 1)
        self.assertEqual(qa_row["total_tokens_consumed"], 500)

    def test_get_status_returns_correct_info(self):
        """Test that get_status returns accurate status info."""
        gov = self._create_governor()
        ticket_id = "KAN-127"
        role = "developer"

        # Fresh ticket
        status = gov.get_status(ticket_id, role)
        self.assertEqual(status["retry_count"], 0)
        self.assertEqual(status["total_tokens"], 0)
        self.assertEqual(status["status"], "NOT_STARTED")
        self.assertTrue(status["allowed"])

        # After some attempts
        gov.increment_attempt(ticket_id, role, tokens_used=5000)
        status = gov.get_status(ticket_id, role)
        self.assertEqual(status["retry_count"], 1)
        self.assertEqual(status["total_tokens"], 5000)
        self.assertEqual(status["status"], "ACTIVE")
        self.assertTrue(status["allowed"])

    def test_reset_ticket_clears_tracker(self):
        """Test that reset clears the retry tracker."""
        gov = self._create_governor()
        ticket_id = "KAN-128"
        role = "developer"

        gov.increment_attempt(ticket_id, role, tokens_used=5000)
        gov.reset_ticket(ticket_id, role)

        status = gov.get_status(ticket_id, role)
        self.assertEqual(status["retry_count"], 0)
        self.assertEqual(status["total_tokens"], 0)
        self.assertEqual(status["status"], "NOT_STARTED")

    def test_record_token_usage_stores_details(self):
        """Test that token_ledger records detailed usage."""
        gov = self._create_governor()
        ticket_id = "KAN-129"
        role = "qa_tester"

        gov.record_token_usage(
            ticket_id=ticket_id,
            agent_role=role,
            model="gpt-4o",
            prompt_tokens=1000,
            completion_tokens=500,
            estimated_cost_usd=0.045,
            session_id="sess-123"
        )

        with gov._get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM token_ledger WHERE ticket_id = ? AND agent_role = ?",
                (ticket_id, role)
            ).fetchone()

        self.assertEqual(row["model"], "gpt-4o")
        self.assertEqual(row["prompt_tokens"], 1000)
        self.assertEqual(row["completion_tokens"], 500)
        self.assertEqual(row["total_tokens"], 1500)
        self.assertEqual(row["estimated_cost_usd"], 0.045)
        self.assertEqual(row["session_id"], "sess-123")

    def test_escalated_ticket_blocks_future_checks(self):
        """Test that once escalated, future checks are blocked."""
        gov = self._create_governor()
        ticket_id = "KAN-130"
        role = "code_reviewer"

        gov.trigger_escalation(ticket_id, role, "Manual escalation")

        ok, msg = gov.check_budget(ticket_id, role)
        self.assertFalse(ok)
        self.assertIn("ESCALATED", msg)

    def test_token_cap_threshold_boundary(self):
        """Test exact token cap boundary."""
        gov = self._create_governor()
        ticket_id = "KAN-131"
        role = "qa_tester"
        token_cap = AGENT_LIMITS[role]["token_cap"]

        # Exactly at cap - should still be allowed for the check
        gov.increment_attempt(ticket_id, role, tokens_used=token_cap)
        ok, msg = gov.check_budget(ticket_id, role)
        self.assertFalse(ok)
        self.assertIn("Exceeded token cap", msg)


class TestCLI(unittest.TestCase):
    """Tests for CLI entry point."""

    def setUp(self):
        self.original_env = dict(os.environ)
        os.environ.pop("JIRA_USER_EMAIL", None)
        os.environ.pop("JIRA_API_TOKEN", None)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_metrics.db"
        self.dlq_path = Path(self.temp_dir.name) / "dead_letter_escalations.jsonl"
        p_sub = patch("cost_governance.subprocess.run", return_value=MagicMock(returncode=0))
        self.mock_subprocess_run = p_sub.start()
        self.addCleanup(p_sub.stop)
        p_dlq = patch("cost_governance.DEFAULT_DLQ_PATH", self.dlq_path)
        p_dlq.start()
        self.addCleanup(p_dlq.stop)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.original_env)
        self.temp_dir.cleanup()

    def _run_cli(self, args: list[str]) -> int:
        """Run CLI with patched DB path."""
        with patch("sys.argv", ["cost_governance.py"] + args):
            return main(db_path=self.db_path)

    def test_cli_check_fresh_ticket(self):
        """Test CLI check command on fresh ticket."""
        result = self._run_cli(["check", "--ticket-id", "KAN-122", "--role", "developer"])
        self.assertEqual(result, 0)

    def test_cli_check_after_retries(self):
        """Test CLI check command after max retries."""
        # Pre-populate DB
        gov = CostGovernor(db_path=self.db_path)
        for _ in range(3):
            gov.increment_attempt("KAN-122", "developer")

        result = self._run_cli(["check", "--ticket-id", "KAN-122", "--role", "developer"])
        self.assertEqual(result, 2)

    def test_cli_record_attempt(self):
        """Test CLI record command."""
        result = self._run_cli(["record", "--ticket-id", "KAN-122", "--role", "developer", "--tokens", "5000"])
        self.assertEqual(result, 0)

    def test_cli_escalate(self):
        """Test CLI escalate command."""
        result = self._run_cli(["escalate", "--ticket-id", "KAN-122", "--role", "developer", "--reason", "Test"])
        self.assertEqual(result, 0)

    def test_cli_status(self):
        """Test CLI status command."""
        result = self._run_cli(["status", "--ticket-id", "KAN-122", "--role", "developer"])
        self.assertEqual(result, 0)

    def test_cli_reset(self):
        """Test CLI reset command."""
        gov = CostGovernor(db_path=self.db_path)
        gov.increment_attempt("KAN-122", "developer", tokens_used=5000)

        result = self._run_cli(["reset", "--ticket-id", "KAN-122", "--role", "developer"])
        self.assertEqual(result, 0)

        # Verify reset
        result = self._run_cli(["status", "--ticket-id", "KAN-122", "--role", "developer"])
        self.assertEqual(result, 0)


class TestCostGovernorV11(unittest.TestCase):
    """Tests for harness_policy.v1.1.yaml 7-role caps, effective_cap, and DLQ (KAN-429)."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_metrics.db"
        self.dlq_path = Path(self.temp_dir.name) / "dead_letter_escalations.jsonl"
        self.policy_path = Path(__file__).parent.parent / "harness_policy.v1.1.yaml"

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_loads_seven_roles_and_tier_caps_with_fallback(self):
        from cost_governance import load_cost_policy
        policy = load_cost_policy(self.policy_path)
        expected_roles = {"reader", "qa_tester", "developer", "code_reviewer", "red_team", "blue_team", "lead_synthesis"}
        self.assertEqual(set(policy["per_role_caps"].keys()), expected_roles)
        self.assertEqual(policy["tier_task_caps"]["tier_1_low"], 30_000)
        self.assertEqual(policy["tier_task_caps"]["tier_2_standard"], 150_000)
        self.assertEqual(policy["tier_task_caps"]["tier_3_high"], 250_000)

        fallback = load_cost_policy(Path(self.temp_dir.name) / "missing.yaml")
        self.assertEqual(set(fallback["per_role_caps"].keys()), expected_roles)

    def test_effective_cap_uses_min_role_and_task_remaining(self):
        gov = CostGovernor(db_path=self.db_path, policy_path=self.policy_path, dlq_path=self.dlq_path)
        # tier_1_low task cap = 30,000; developer role cap = 100,000
        gov.increment_attempt("KAN-458", "qa_tester", tokens_used=20_000)
        self.assertEqual(gov.effective_cap("KAN-458", "developer", tier="tier_1_low"), 10_000)

    def test_readonly_budget_exhausted_returns_partial_without_dlq(self):
        gov = CostGovernor(db_path=self.db_path, policy_path=self.policy_path, dlq_path=self.dlq_path)
        gov.increment_attempt("KAN-458-RO", "reader", tokens_used=15_000)
        res = gov.evaluate_budget("KAN-458-RO", "reader", tier="tier_2_standard")
        self.assertFalse(res["allowed"])
        self.assertEqual(res["error_code"], "READONLY_BUDGET_EXHAUSTED")
        self.assertEqual(res["disposition"], "RETURN_PARTIAL")
        self.assertFalse(res["dlq_written"])
        self.assertFalse(self.dlq_path.exists())

    def test_task_budget_exhausted_writes_nine_field_dlq(self):
        gov = CostGovernor(db_path=self.db_path, policy_path=self.policy_path, dlq_path=self.dlq_path)
        gov.increment_attempt("KAN-458-TASK", "developer", tokens_used=30_000)
        res = gov.evaluate_budget("KAN-458-TASK", "developer", tier="tier_1_low", partial_artifact_ref="plans/p.md", last_evidence_ref="ev-1")
        self.assertFalse(res["allowed"])
        self.assertEqual(res["error_code"], "TASK_BUDGET_EXHAUSTED")
        self.assertTrue(res["dlq_written"])
        record = json.loads(self.dlq_path.read_text(encoding="utf-8").strip())
        for field in ("dlq_id", "task_id", "policy_version", "trigger", "error_code", "partial_artifact_ref", "budget_spent", "last_evidence_ref", "created_at"):
            self.assertIn(field, record)

    def test_no_progress_threshold_two_with_normalized_sha256(self):
        gov = CostGovernor(db_path=self.db_path, policy_path=self.policy_path, dlq_path=self.dlq_path)
        r1 = gov.record_error_and_check_progress("KAN-460", "developer", "2026-12-16T10:00:00Z Error at line 12 0xdeadbeef: boom")
        self.assertEqual(r1["action"], "retry")
        r2 = gov.record_error_and_check_progress("KAN-460", "developer", "2026-12-16T10:05:00Z Error at line 99 0xcafebabe: boom")
        self.assertEqual(r2["action"], "dlq")
        self.assertEqual(r2["error_code"], "NO_PROGRESS_DETECTED")
        self.assertTrue(r2["dlq_written"])

    def test_schema_error_repair_retry_then_dlq(self):
        gov = CostGovernor(db_path=self.db_path, policy_path=self.policy_path, dlq_path=self.dlq_path)
        r1 = gov.record_error_and_check_progress("KAN-460-SCH", "developer", "bad json", is_schema_error=True)
        self.assertEqual(r1["action"], "repair_retry")
        self.assertFalse(r1["dlq_written"])
        r2 = gov.record_error_and_check_progress("KAN-460-SCH", "developer", "bad json", is_schema_error=True)
        self.assertEqual(r2["action"], "dlq")
        self.assertEqual(r2["error_code"], "UNRECOVERABLE_SCHEMA_ERROR")
        self.assertTrue(r2["dlq_written"])


if __name__ == "__main__":
    unittest.main(verbosity=2)