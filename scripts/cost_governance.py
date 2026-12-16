#!/usr/bin/env python3
"""
Cost Governance & Retry Controller (Phase 2.3)

Prevents runaway token costs and infinite agent repair loops while providing
a deterministic escalation path to human engineers when automated loops fail
to converge.

Features:
- Per-agent retry limits and token caps
- Persistent SQLite tracking (token_ledger, agent_retry_tracker)
- JSONL fallback for escalation records
- CLI: check, record, escalate
- Integration with jira_sha_bind.py for escalation telemetry
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - fallback when PyYAML unavailable
    yaml = None


DB_PATH = Path("plans/ai_sdlc_metrics.db")
DEFAULT_POLICY_PATH = Path("harness_policy.v1.1.yaml")
DEFAULT_DLQ_PATH = Path("plans/dead_letter_escalations.jsonl")

AGENT_LIMITS = {
    "reader": {"max_retries": 2, "token_cap": 15_000},
    "qa_tester": {"max_retries": 3, "token_cap": 50_000},
    "developer": {"max_retries": 3, "token_cap": 100_000},
    "code_reviewer": {"max_retries": 2, "token_cap": 30_000},
    "red_team": {"max_retries": 2, "token_cap": 40_000},
    "blue_team": {"max_retries": 2, "token_cap": 40_000},
    "lead_synthesis": {"max_retries": 2, "token_cap": 30_000},
}

TIER_TASK_CAPS = {
    "tier_1_low": 30_000,
    "tier_2_standard": 150_000,
    "tier_3_high": 250_000,
}


def load_cost_policy(policy_path: Optional[Path] = None) -> Dict[str, Any]:
    """Load cost_governance & error_contract settings from harness_policy.v1.1.yaml with safe fallback."""
    defaults: Dict[str, Any] = {
        "policy_version": "1.1.0",
        "per_role_caps": {k: dict(v) for k, v in AGENT_LIMITS.items()},
        "tier_task_caps": dict(TIER_TASK_CAPS),
        "no_progress_threshold": 2,
        "schema_error_repair_retries": 1,
        "dlq_path": str(DEFAULT_DLQ_PATH),
    }
    path = policy_path if policy_path is not None else DEFAULT_POLICY_PATH
    if yaml is None or not Path(path).exists():
        return defaults
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return defaults
    except Exception:
        return defaults

    meta = raw.get("policy_metadata") or {}
    if isinstance(meta, dict) and meta.get("policy_version"):
        defaults["policy_version"] = str(meta["policy_version"])

    role_caps = raw.get("per_role_caps")
    if isinstance(role_caps, dict):
        merged_roles = dict(defaults["per_role_caps"])
        for role, cfg in role_caps.items():
            if isinstance(cfg, dict) and "token_cap" in cfg and "max_retries" in cfg:
                merged_roles[role] = {
                    "token_cap": int(cfg["token_cap"]),
                    "max_retries": int(cfg["max_retries"]),
                }
        defaults["per_role_caps"] = merged_roles

    tiers = (raw.get("router") or {}).get("tiers") or {}
    if isinstance(tiers, dict):
        for tier_name, tier_cfg in tiers.items():
            if isinstance(tier_cfg, dict) and "per_task_total_cap" in tier_cfg:
                defaults["tier_task_caps"][tier_name] = int(tier_cfg["per_task_total_cap"])

    err = raw.get("error_contract") or {}
    if isinstance(err, dict):
        if "schema_error_repair_retries" in err:
            defaults["schema_error_repair_retries"] = int(err["schema_error_repair_retries"])
        cb = err.get("circuit_breaker") or {}
        if isinstance(cb, dict):
            if "no_progress_threshold" in cb:
                defaults["no_progress_threshold"] = int(cb["no_progress_threshold"])
            dlq = cb.get("dead_letter_queue") or {}
            if isinstance(dlq, dict) and dlq.get("path"):
                defaults["dlq_path"] = str(dlq["path"])

    return defaults


def normalize_error_signature(error_text: str) -> str:
    """Normalize error text (strip line numbers, timestamps, memory addresses, lowercase) and return SHA-256."""
    text = error_text or ""
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b", "", text)
    text = re.sub(r"\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b", "", text)
    text = re.sub(r"0x[0-9a-fA-F]+", "", text)
    text = re.sub(r"\bline\s+\d+\b", "line", text, flags=re.IGNORECASE)
    text = re.sub(r":\d+\b", ":", text)
    text = re.sub(r"\s+", " ", text.strip().lower())
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class CostGovernor:
    """Manages retry checkpoints, enforces consumption caps, and coordinates escalation."""

    def __init__(
        self,
        db_path: Path = DB_PATH,
        policy_path: Optional[Path] = None,
        dlq_path: Optional[Path] = None,
    ):
        self.db_path = db_path
        self.policy = load_cost_policy(policy_path)
        self.role_limits: Dict[str, Dict[str, int]] = self.policy["per_role_caps"]
        self.tier_task_caps: Dict[str, int] = self.policy["tier_task_caps"]
        self.dlq_path = Path(dlq_path) if dlq_path is not None else Path(self.policy["dlq_path"])
        self._init_tables()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_tables(self) -> None:
        """Initialize cost governance tables if they don't exist."""
        with self._get_connection() as conn:
            conn.execute("""
            CREATE TABLE IF NOT EXISTS token_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                ticket_id TEXT NOT NULL,
                agent_role TEXT NOT NULL,
                model TEXT NOT NULL,
                prompt_tokens INTEGER DEFAULT 0,
                completion_tokens INTEGER DEFAULT 0,
                total_tokens INTEGER DEFAULT 0,
                estimated_cost_usd REAL DEFAULT 0.0,
                session_id TEXT
            );
            """)
            conn.execute("""
            CREATE TABLE IF NOT EXISTS agent_retry_tracker (
                ticket_id TEXT NOT NULL,
                agent_role TEXT NOT NULL,
                retry_count INTEGER DEFAULT 0,
                max_retries INTEGER NOT NULL,
                total_tokens_consumed INTEGER DEFAULT 0,
                token_cap INTEGER NOT NULL,
                status TEXT DEFAULT 'ACTIVE',
                last_updated DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (ticket_id, agent_role)
            );
            """)
            conn.execute("""
            CREATE TABLE IF NOT EXISTS error_progress_tracker (
                ticket_id TEXT NOT NULL,
                agent_role TEXT NOT NULL,
                last_error_sig TEXT,
                consecutive_count INTEGER DEFAULT 0,
                schema_repair_retries INTEGER DEFAULT 0,
                last_updated DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (ticket_id, agent_role)
            );
            """)
            conn.commit()

    def check_budget(self, ticket_id: str, agent_role: str) -> Tuple[bool, str]:
        """
        Validates whether an agent has remaining retries and token budget.

        Returns:
            (allowed, message): allowed=False means budget exceeded or escalated
        """
        limits = AGENT_LIMITS.get(agent_role, {"max_retries": 3, "token_cap": 50_000})

        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT retry_count, total_tokens_consumed, status FROM agent_retry_tracker WHERE ticket_id = ? AND agent_role = ?",
                (ticket_id, agent_role)
            ).fetchone()

            if not row:
                return True, "Budget OK (First invocation)"

            if row["status"] == "ESCALATED":
                return False, f"Ticket {ticket_id} is already in ESCALATED state for role {agent_role}."

            if row["retry_count"] >= limits["max_retries"]:
                return False, f"Exceeded max retries ({row['retry_count']}/{limits['max_retries']}) for role {agent_role}."

            if row["total_tokens_consumed"] >= limits["token_cap"]:
                return False, f"Exceeded token cap ({row['total_tokens_consumed']}/{limits['token_cap']}) for role {agent_role}."

        return True, "Budget OK"

    def increment_attempt(self, ticket_id: str, agent_role: str, tokens_used: int = 0) -> int:
        """
        Records an attempt and accumulates token usage.

        Returns:
            Current retry count after increment
        """
        limits = AGENT_LIMITS.get(agent_role, {"max_retries": 3, "token_cap": 50_000})

        with self._get_connection() as conn:
            conn.execute("""
            INSERT INTO agent_retry_tracker (ticket_id, agent_role, retry_count, max_retries, total_tokens_consumed, token_cap, status)
            VALUES (?, ?, 1, ?, ?, ?, 'ACTIVE')
            ON CONFLICT(ticket_id, agent_role) DO UPDATE SET
                retry_count = retry_count + 1,
                total_tokens_consumed = total_tokens_consumed + excluded.total_tokens_consumed,
                last_updated = CURRENT_TIMESTAMP;
            """, (ticket_id, agent_role, limits["max_retries"], tokens_used, limits["token_cap"]))
            conn.execute("""
            CREATE TABLE IF NOT EXISTS error_progress_tracker (
                ticket_id TEXT NOT NULL,
                agent_role TEXT NOT NULL,
                last_error_sig TEXT,
                consecutive_count INTEGER DEFAULT 0,
                schema_repair_retries INTEGER DEFAULT 0,
                last_updated DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (ticket_id, agent_role)
            );
            """)
            conn.commit()

            row = conn.execute(
                "SELECT retry_count FROM agent_retry_tracker WHERE ticket_id = ? AND agent_role = ?",
                (ticket_id, agent_role)
            ).fetchone()
            return row["retry_count"]

    def record_token_usage(
        self,
        ticket_id: str,
        agent_role: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        estimated_cost_usd: float = 0.0,
        session_id: Optional[str] = None
    ) -> None:
        """Records detailed token usage to token_ledger."""
        total = prompt_tokens + completion_tokens
        with self._get_connection() as conn:
            conn.execute("""
            INSERT INTO token_ledger (ticket_id, agent_role, model, prompt_tokens, completion_tokens, total_tokens, estimated_cost_usd, session_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (ticket_id, agent_role, model, prompt_tokens, completion_tokens, total, estimated_cost_usd, session_id))
            conn.execute("""
            CREATE TABLE IF NOT EXISTS error_progress_tracker (
                ticket_id TEXT NOT NULL,
                agent_role TEXT NOT NULL,
                last_error_sig TEXT,
                consecutive_count INTEGER DEFAULT 0,
                schema_repair_retries INTEGER DEFAULT 0,
                last_updated DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (ticket_id, agent_role)
            );
            """)
            conn.commit()

    def trigger_escalation(self, ticket_id: str, agent_role: str, reason: str) -> None:
        """
        Flags the ticket as ESCALATED in local DB, records telemetry, and notifies Jira.
        """
        limits = AGENT_LIMITS.get(agent_role, {"max_retries": 3, "token_cap": 50_000})
        
        with self._get_connection() as conn:
            # Ensure row exists (upsert) then mark ESCALATED
            conn.execute("""
            INSERT INTO agent_retry_tracker (ticket_id, agent_role, retry_count, max_retries, total_tokens_consumed, token_cap, status)
            VALUES (?, ?, 0, ?, 0, ?, 'ESCALATED')
            ON CONFLICT(ticket_id, agent_role) DO UPDATE SET
                status = 'ESCALATED',
                last_updated = CURRENT_TIMESTAMP;
            """, (ticket_id, agent_role, limits["max_retries"], limits["token_cap"]))
            conn.execute("""
            CREATE TABLE IF NOT EXISTS error_progress_tracker (
                ticket_id TEXT NOT NULL,
                agent_role TEXT NOT NULL,
                last_error_sig TEXT,
                consecutive_count INTEGER DEFAULT 0,
                schema_repair_retries INTEGER DEFAULT 0,
                last_updated DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (ticket_id, agent_role)
            );
            """)
            conn.commit()

        # Log escalation event to JSONL fallback (relative to db_path)
        esc_file = self.db_path.parent / "escalations.jsonl"
        esc_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "ticket_id": ticket_id,
            "agent_role": agent_role,
            "reason": reason,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "max_retries": limits["max_retries"],
            "token_cap": limits["token_cap"],
            "status": "ESCALATED",
        }
        with open(esc_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(payload) + "\n")

        print(f"\n[COST-GOVERNANCE ESCALATION] {ticket_id} ({agent_role}): {reason}")
        print("[ACTION REQUIRED] Autonomous loop halted. Escalating to human engineer.")

        # Sync label to Jira via existing jira_sha_bind.py
        try:
            subprocess.run([
                sys.executable, "scripts/jira_sha_bind.py",
                "--ticket-id", ticket_id,
                "--event", f"ESCALATION_{agent_role.upper()}"
            ], capture_output=True, timeout=10)
        except Exception:
            pass  # Best effort

    def get_status(self, ticket_id: str, agent_role: str) -> Dict:
        """Returns current budget status for a ticket/role."""
        limits = AGENT_LIMITS.get(agent_role, {"max_retries": 3, "token_cap": 50_000})
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT retry_count, total_tokens_consumed, status FROM agent_retry_tracker WHERE ticket_id = ? AND agent_role = ?",
                (ticket_id, agent_role)
            ).fetchone()

            if not row:
                return {
                    "ticket_id": ticket_id,
                    "agent_role": agent_role,
                    "retry_count": 0,
                    "max_retries": limits["max_retries"],
                    "total_tokens": 0,
                    "token_cap": limits["token_cap"],
                    "status": "NOT_STARTED",
                    "allowed": True,
                    "message": "Budget OK (First invocation)"
                }

            allowed, msg = self.check_budget(ticket_id, agent_role)
            return {
                "ticket_id": ticket_id,
                "agent_role": agent_role,
                "retry_count": row["retry_count"],
                "max_retries": limits["max_retries"],
                "total_tokens": row["total_tokens_consumed"],
                "token_cap": limits["token_cap"],
                "status": row["status"],
                "allowed": allowed,
                "message": msg
            }

    def reset_ticket(self, ticket_id: str, agent_role: str) -> None:
        """Resets retry tracker for a ticket/role (use with caution)."""
        with self._get_connection() as conn:
            conn.execute(
                "DELETE FROM agent_retry_tracker WHERE ticket_id = ? AND agent_role = ?",
                (ticket_id, agent_role)
            )
            conn.commit()

    def get_task_tokens_consumed(self, ticket_id: str) -> int:
        """Return total tokens consumed across all roles for ticket_id."""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(total_tokens_consumed), 0) AS total FROM agent_retry_tracker WHERE ticket_id = ?",
                (ticket_id,),
            ).fetchone()
            return int(row["total"]) if row else 0

    def effective_cap(self, ticket_id: str, agent_role: str, tier: str = "tier_2_standard") -> int:
        """Compute effective_cap = max(0, min(role_remaining, task_remaining))."""
        limits = self.role_limits.get(agent_role, AGENT_LIMITS.get(agent_role, {"max_retries": 3, "token_cap": 50_000}))
        role_cap = int(limits["token_cap"])
        task_cap = int(self.tier_task_caps.get(tier, TIER_TASK_CAPS["tier_2_standard"]))

        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT total_tokens_consumed FROM agent_retry_tracker WHERE ticket_id = ? AND agent_role = ?",
                (ticket_id, agent_role),
            ).fetchone()
        role_used = int(row["total_tokens_consumed"]) if row else 0
        task_used = self.get_task_tokens_consumed(ticket_id)
        return max(0, min(role_cap - role_used, task_cap - task_used))

    def write_dlq_record(
        self,
        ticket_id: str,
        trigger: str,
        error_code: str,
        budget_spent: int,
        partial_artifact_ref: Optional[str] = None,
        last_evidence_ref: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Append a 9-field DLQ escalation record to plans/dead_letter_escalations.jsonl."""
        record = {
            "dlq_id": f"dlq_{uuid.uuid4().hex[:12]}",
            "task_id": ticket_id,
            "policy_version": self.policy["policy_version"],
            "trigger": trigger,
            "error_code": error_code,
            "partial_artifact_ref": partial_artifact_ref,
            "budget_spent": int(budget_spent),
            "last_evidence_ref": last_evidence_ref,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        self.dlq_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.dlq_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
        return record

    def evaluate_budget(
        self,
        ticket_id: str,
        agent_role: str,
        tier: str = "tier_2_standard",
        partial_artifact_ref: Optional[str] = None,
        last_evidence_ref: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Evaluate role + task budget with READONLY_BUDGET_EXHAUSTED vs TASK_BUDGET_EXHAUSTED."""
        limits = self.role_limits.get(agent_role, AGENT_LIMITS.get(agent_role, {"max_retries": 3, "token_cap": 50_000}))
        role_cap = int(limits["token_cap"])
        max_retries = int(limits["max_retries"])
        task_cap = int(self.tier_task_caps.get(tier, TIER_TASK_CAPS["tier_2_standard"]))

        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT retry_count, total_tokens_consumed, status FROM agent_retry_tracker WHERE ticket_id = ? AND agent_role = ?",
                (ticket_id, agent_role),
            ).fetchone()
        role_used = int(row["total_tokens_consumed"]) if row else 0
        retries = int(row["retry_count"]) if row else 0
        task_used = self.get_task_tokens_consumed(ticket_id)
        role_remaining = max(0, role_cap - role_used)
        task_remaining = max(0, task_cap - task_used)
        eff_cap = max(0, min(role_remaining, task_remaining))

        if agent_role == "reader" and role_remaining <= 0:
            return {
                "allowed": False,
                "error_code": "READONLY_BUDGET_EXHAUSTED",
                "disposition": "RETURN_PARTIAL",
                "dlq_written": False,
                "effective_cap": 0,
            }

        if task_remaining <= 0:
            self.write_dlq_record(
                ticket_id=ticket_id,
                trigger="breaker_tripped",
                error_code="TASK_BUDGET_EXHAUSTED",
                budget_spent=task_used,
                partial_artifact_ref=partial_artifact_ref,
                last_evidence_ref=last_evidence_ref,
            )
            return {
                "allowed": False,
                "error_code": "TASK_BUDGET_EXHAUSTED",
                "disposition": "dlq",
                "dlq_written": True,
                "effective_cap": 0,
            }

        if retries >= max_retries:
            self.write_dlq_record(
                ticket_id=ticket_id,
                trigger="max_retries_exhausted",
                error_code="MAX_RETRIES_EXHAUSTED",
                budget_spent=task_used,
                partial_artifact_ref=partial_artifact_ref,
                last_evidence_ref=last_evidence_ref,
            )
            return {
                "allowed": False,
                "error_code": "MAX_RETRIES_EXHAUSTED",
                "disposition": "dlq",
                "dlq_written": True,
                "effective_cap": eff_cap,
            }

        if role_remaining <= 0:
            self.write_dlq_record(
                ticket_id=ticket_id,
                trigger="breaker_tripped",
                error_code="TASK_BUDGET_EXHAUSTED",
                budget_spent=task_used,
                partial_artifact_ref=partial_artifact_ref,
                last_evidence_ref=last_evidence_ref,
            )
            return {
                "allowed": False,
                "error_code": "TASK_BUDGET_EXHAUSTED",
                "disposition": "dlq",
                "dlq_written": True,
                "effective_cap": 0,
            }

        return {
            "allowed": True,
            "error_code": None,
            "disposition": "allow",
            "dlq_written": False,
            "effective_cap": eff_cap,
        }

    def record_error_and_check_progress(
        self,
        ticket_id: str,
        agent_role: str,
        error_text: str,
        is_schema_error: bool = False,
        partial_artifact_ref: Optional[str] = None,
        last_evidence_ref: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Track normalized error signatures (no_progress_threshold=2) and schema repair retries (1)."""
        threshold = int(self.policy["no_progress_threshold"])
        max_schema_retries = int(self.policy["schema_error_repair_retries"])
        sig = normalize_error_signature(error_text)

        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT last_error_sig, consecutive_count, schema_repair_retries FROM error_progress_tracker WHERE ticket_id = ? AND agent_role = ?",
                (ticket_id, agent_role),
            ).fetchone()

            if is_schema_error:
                schema_retries = (int(row["schema_repair_retries"]) if row else 0) + 1
                conn.execute(
                    """
                    INSERT INTO error_progress_tracker (ticket_id, agent_role, last_error_sig, consecutive_count, schema_repair_retries)
                    VALUES (?, ?, ?, 1, ?)
                    ON CONFLICT(ticket_id, agent_role) DO UPDATE SET
                        schema_repair_retries = excluded.schema_repair_retries,
                        last_error_sig = excluded.last_error_sig,
                        last_updated = CURRENT_TIMESTAMP;
                    """,
                    (ticket_id, agent_role, sig, schema_retries),
                )
                conn.commit()
                if schema_retries > max_schema_retries:
                    self.write_dlq_record(
                        ticket_id=ticket_id,
                        trigger="unrecoverable_schema_error",
                        error_code="UNRECOVERABLE_SCHEMA_ERROR",
                        budget_spent=self.get_task_tokens_consumed(ticket_id),
                        partial_artifact_ref=partial_artifact_ref,
                        last_evidence_ref=last_evidence_ref,
                    )
                    return {
                        "action": "dlq",
                        "error_code": "UNRECOVERABLE_SCHEMA_ERROR",
                        "dlq_written": True,
                        "schema_repair_retries": schema_retries,
                    }
                return {
                    "action": "repair_retry",
                    "error_code": None,
                    "dlq_written": False,
                    "schema_repair_retries": schema_retries,
                }

            consecutive = (int(row["consecutive_count"]) + 1) if (row and row["last_error_sig"] == sig) else 1
            conn.execute(
                """
                INSERT INTO error_progress_tracker (ticket_id, agent_role, last_error_sig, consecutive_count, schema_repair_retries)
                VALUES (?, ?, ?, ?, 0)
                ON CONFLICT(ticket_id, agent_role) DO UPDATE SET
                    last_error_sig = excluded.last_error_sig,
                    consecutive_count = excluded.consecutive_count,
                    last_updated = CURRENT_TIMESTAMP;
                """,
                (ticket_id, agent_role, sig, consecutive),
            )
            conn.commit()

        if consecutive >= threshold:
            self.write_dlq_record(
                ticket_id=ticket_id,
                trigger="no_progress_detected",
                error_code="NO_PROGRESS_DETECTED",
                budget_spent=self.get_task_tokens_consumed(ticket_id),
                partial_artifact_ref=partial_artifact_ref,
                last_evidence_ref=last_evidence_ref,
            )
            return {
                "action": "dlq",
                "error_code": "NO_PROGRESS_DETECTED",
                "signature": sig,
                "consecutive_count": consecutive,
                "dlq_written": True,
            }

        return {
            "action": "retry",
            "error_code": None,
            "signature": sig,
            "consecutive_count": consecutive,
            "dlq_written": False,
        }


def main(argv: list[str] | None = None, db_path: Optional[Path] = None) -> int:
    """CLI entry point."""
    if argv is None:
        argv = sys.argv[1:]

    parser = argparse.ArgumentParser(
        description="Cost Governance & Retry Controller (Phase 2.3)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Check budget before running agent
  python3 scripts/cost_governance.py check --ticket-id KAN-122 --role developer

  # Record token usage after agent attempt
  python3 scripts/cost_governance.py record --ticket-id KAN-122 --role developer --tokens 14500

  # Trigger escalation manually
  python3 scripts/cost_governance.py escalate --ticket-id KAN-122 --role developer --reason "Exceeded 3 repair attempts"

  # Show current status
  python3 scripts/cost_governance.py status --ticket-id KAN-122 --role developer

  # Reset budget for a ticket (admin)
  python3 scripts/cost_governance.py reset --ticket-id KAN-122 --role developer
        """
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_p = subparsers.add_parser("check", help="Check if agent has budget to run")
    check_p.add_argument("--ticket-id", required=True)
    check_p.add_argument("--role", required=True, choices=list(AGENT_LIMITS.keys()))

    record_p = subparsers.add_parser("record", help="Record an agent attempt with token usage")
    record_p.add_argument("--ticket-id", required=True)
    record_p.add_argument("--role", required=True, choices=list(AGENT_LIMITS.keys()))
    record_p.add_argument("--tokens", type=int, default=0, help="Tokens used in this attempt")

    escalate_p = subparsers.add_parser("escalate", help="Trigger manual escalation")
    escalate_p.add_argument("--ticket-id", required=True)
    escalate_p.add_argument("--role", required=True, choices=list(AGENT_LIMITS.keys()))
    escalate_p.add_argument("--reason", required=True)

    status_p = subparsers.add_parser("status", help="Show current budget status")
    status_p.add_argument("--ticket-id", required=True)
    status_p.add_argument("--role", required=True, choices=list(AGENT_LIMITS.keys()))

    reset_p = subparsers.add_parser("reset", help="Reset budget for ticket/role (admin)")
    reset_p.add_argument("--ticket-id", required=True)
    reset_p.add_argument("--role", required=True, choices=list(AGENT_LIMITS.keys()))

    args = parser.parse_args(argv)

    gov = CostGovernor(db_path=db_path) if db_path else CostGovernor()

    if args.command == "check":
        ok, msg = gov.check_budget(args.ticket_id, args.role)
        if not ok:
            print(f"[BUDGET EXCEEDED] {msg}")
            return 2
        print(f"[BUDGET OK] {msg}")
        return 0

    elif args.command == "record":
        count = gov.increment_attempt(args.ticket_id, args.role, args.tokens)
        print(f"[ATTEMPT RECORDED] Current retry count: {count}")
        return 0

    elif args.command == "escalate":
        gov.trigger_escalation(args.ticket_id, args.role, args.reason)
        return 0

    elif args.command == "status":
        status = gov.get_status(args.ticket_id, args.role)
        print(f"Ticket: {status['ticket_id']}")
        print(f"Role: {status['agent_role']}")
        print(f"Retries: {status['retry_count']}/{status['max_retries']}")
        print(f"Tokens: {status['total_tokens']}/{status['token_cap']}")
        print(f"Status: {status['status']}")
        print(f"Allowed: {status['allowed']}")
        print(f"Message: {status['message']}")
        return 0 if status['allowed'] else 2

    elif args.command == "reset":
        gov.reset_ticket(args.ticket_id, args.role)
        print(f"[RESET] Budget cleared for {args.ticket_id} ({args.role})")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))