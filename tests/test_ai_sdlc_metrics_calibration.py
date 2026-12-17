"""Contract tests for the KAN-466 calibration block and recommendation logic.

These tests use a temporary SQLite database only. They must never read or write
the repository metrics database or the global Hermes review telemetry DB.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts.ai_sdlc_metrics import (
    evaluate_calibration,
    generate_report,
    get_db,
    init_db,
    query_gate_calibration,
    query_llm_critic_calibration,
)


def _iso(days: float = 0.0, hours: float = 0.0) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days, hours=hours)).isoformat()


def _insert_gate(
    conn: sqlite3.Connection,
    gate_name: str,
    timestamp: str,
    *,
    result: str = "PASS",
    false_positive: int = 0,
    override_by: str | None = None,
    ticket_id: str = "KAN-466",
) -> None:
    conn.execute(
        """
        INSERT INTO gate_events (
            timestamp, gate_name, gate_mode, tier, result, override_by,
            false_positive_flag, commit_sha, ticket_id, duration_ms
        ) VALUES (?, ?, 'observation', 'Tier 2', ?, ?, ?, ?, ?, 0)
        """,
        (timestamp, gate_name, result, override_by, false_positive,
         "deadbeef", ticket_id),
    )


def _seed_gate_family(
    conn: sqlite3.Connection,
    gate_name: str,
    *,
    days: float,
    false_positive_rate: float,
    sample_count: int = 100,
    ticket_id: str = "KAN-466",
) -> None:
    """Seed a gate family with a deterministic 14-day/observation span."""
    if sample_count <= 0:
        raise ValueError("sample_count must be positive")
    fp_count = round(sample_count * false_positive_rate)
    fp_count = max(0, min(sample_count, fp_count))
    base = datetime.now(timezone.utc)
    for index in range(sample_count):
        # Spread samples across the window; endpoints define observation_days.
        offset_days = days * (index / max(1, sample_count - 1))
        timestamp = (base - timedelta(days=offset_days)).isoformat()
        _insert_gate(
            conn,
            gate_name,
            timestamp,
            false_positive=1 if index < fp_count else 0,
            ticket_id=ticket_id,
        )
    conn.commit()


def _open_db(db_path: Path) -> sqlite3.Connection:
    init_db(db_path)
    return get_db(db_path)


def _metrics(
    *,
    samples: int,
    observation_days: float,
    model_families_covered: int,
    false_positive_rate: float | None,
    human_override_rate: float | None,
) -> dict:
    return {
        "samples": samples,
        "observation_days": observation_days,
        "model_families_covered": model_families_covered,
        "false_positive_rate": false_positive_rate,
        "human_override_rate": human_override_rate,
        "target_mode": "soft",
        "max_mode": "soft",
    }


def _llm(metrics: dict) -> dict:
    return query_llm_critic_calibration(metrics)


def test_query_gate_calibration_tdd_gate_passes_14_days_9_percent_fp_fixture(tmp_path: Path) -> None:
    db_path = tmp_path / "metrics.db"
    conn = _open_db(db_path)
    _seed_gate_family(conn, "tdd_gate_push", days=14, false_positive_rate=0.09)
    conn.close()

    conn = sqlite3.connect(db_path)
    result = query_gate_calibration(conn, "tdd_gate")
    conn.close()

    assert result["samples"] == 100
    assert result["observation_days"] == pytest.approx(14.0)
    assert result["false_positive_rate"] == pytest.approx(0.09)
    assert result["human_override_rate"] == 0.0
    assert result["target_mode"] == "hard"
    assert result["meets_promotion_criteria"] is True


@pytest.mark.parametrize(
    "days,false_positive_rate",
    [
        (13.0, 0.09),
        (14.0, 0.11),
        (0.0, 0.0),
    ],
)
def test_query_gate_calibration_holds_when_criteria_not_met(
    tmp_path: Path, days: float, false_positive_rate: float
) -> None:
    db_path = tmp_path / "metrics.db"
    conn = _open_db(db_path)
    _seed_gate_family(
        conn,
        "tdd_gate_push",
        days=days,
        false_positive_rate=false_positive_rate,
        sample_count=100,
    )
    conn.close()

    conn = sqlite3.connect(db_path)
    result = query_gate_calibration(conn, "tdd_gate")
    conn.close()

    assert result["meets_promotion_criteria"] is False


def test_query_gate_calibration_requires_both_gate_families_for_enforce() -> None:
    # Pure evaluation: both tdd_gate and static_review must meet criteria.
    tdd = {
        "samples": 100,
        "observation_days": 14.0,
        "false_positive_rate": 0.09,
        "human_override_rate": 0.0,
        "target_mode": "hard",
        "meets_promotion_criteria": True,
    }
    static = {
        "samples": 100,
        "observation_days": 14.0,
        "false_positive_rate": 0.09,
        "human_override_rate": 0.0,
        "target_mode": "hard",
        "meets_promotion_criteria": True,
    }
    llm = query_llm_critic_calibration(
        _metrics(
            samples=0,
            observation_days=0.0,
            model_families_covered=0,
            false_positive_rate=None,
            human_override_rate=None,
        )
    )
    result = evaluate_calibration(tdd, static, llm)
    assert result["recommendation"] == "propose_human_enforce"
    assert result["llm_critic"]["target_mode"] == "soft"
    assert result["llm_critic"]["max_mode"] == "soft"


def test_evaluate_calibration_llm_critic_soft_max_at_boundaries() -> None:
    tdd = {
        "samples": 0,
        "observation_days": 0.0,
        "false_positive_rate": None,
        "human_override_rate": None,
        "target_mode": "hard",
        "meets_promotion_criteria": False,
    }
    static = dict(tdd)
    llm = _llm(
        _metrics(
            samples=50,
            observation_days=14.0,
            model_families_covered=2,
            false_positive_rate=0.20,
            human_override_rate=0.15,
        )
    )
    result = evaluate_calibration(tdd, static, llm)
    assert result["recommendation"] == "llm_critic_soft_max"
    assert result["llm_critic"]["meets_promotion_criteria"] is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"samples": 49},
        {"observation_days": 13.0},
        {"model_families_covered": 1},
        {"false_positive_rate": 0.201},
        {"human_override_rate": 0.151},
    ],
)
def test_evaluate_calibration_llm_critic_hold_below_boundary(overrides: dict) -> None:
    tdd = {
        "samples": 0,
        "observation_days": 0.0,
        "false_positive_rate": None,
        "human_override_rate": None,
        "target_mode": "hard",
        "meets_promotion_criteria": False,
    }
    llm = _metrics(
        samples=50,
        observation_days=14.0,
        model_families_covered=2,
        false_positive_rate=0.20,
        human_override_rate=0.15,
    )
    llm.update(overrides)
    result = evaluate_calibration(tdd, tdd, _llm(llm))
    assert result["recommendation"] == "hold_observation"
    assert result["llm_critic"]["meets_promotion_criteria"] is False


def test_evaluate_calibration_demotion_guard_holds_observation() -> None:
    tdd = {
        "samples": 0,
        "observation_days": 0.0,
        "false_positive_rate": None,
        "human_override_rate": None,
        "target_mode": "hard",
        "meets_promotion_criteria": False,
    }
    llm = _llm(
        _metrics(
            samples=20,
            observation_days=14.0,
            model_families_covered=2,
            false_positive_rate=0.31,
            human_override_rate=0.10,
        )
    )
    result = evaluate_calibration(tdd, tdd, llm)
    assert result["llm_critic"]["demotion_guard"]["triggered"] is True
    assert result["recommendation"] == "hold_observation"


def test_generate_report_includes_calibration_block_with_temp_db(tmp_path: Path) -> None:
    db_path = tmp_path / "metrics.db"
    conn = _open_db(db_path)
    conn.execute(
        """
        INSERT INTO task_telemetry (
            timestamp, ticket_id, commit_sha, risk_tier, iteration_count,
            duration_seconds, tokens_consumed, cost_usd, passed_first_try
        ) VALUES (?, 'KAN-466', 'deadbeef', 'Tier 2', 1, 1.0, 0, 0.0, 1)
        """,
        (_iso(),),
    )
    conn.commit()
    _seed_gate_family(conn, "tdd_gate_push", days=14, false_positive_rate=0.09)
    _seed_gate_family(conn, "code_reviewer", days=14, false_positive_rate=0.09)
    conn.close()

    report = generate_report("KAN-466", db_path=db_path)
    calibration = report["calibration"]

    assert calibration["recommendation"] == "propose_human_enforce"
    assert calibration["llm_critic"]["target_mode"] == "soft"
    assert calibration["llm_critic"]["max_mode"] == "soft"
    assert calibration["llm_critic"]["available"] is False
    assert calibration["auto_gate_mode_change"] is False
    assert "KAN-466" in report


def test_cli_report_uses_temp_db_and_emits_calibration(tmp_path: Path) -> None:
    db_path = tmp_path / "cli-metrics.db"
    conn = _open_db(db_path)
    conn.execute(
        """
        INSERT INTO task_telemetry (
            timestamp, ticket_id, commit_sha, risk_tier, iteration_count,
            duration_seconds, tokens_consumed, cost_usd, passed_first_try
        ) VALUES (?, 'KAN-466', 'deadbeef', 'Tier 2', 1, 1.0, 0, 0.0, 1)
        """,
        (_iso(),),
    )
    conn.commit()
    _seed_gate_family(conn, "tdd_gate_push", days=14, false_positive_rate=0.09)
    _seed_gate_family(conn, "code_reviewer", days=14, false_positive_rate=0.09)
    conn.close()

    repo_root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts" / "ai_sdlc_metrics.py"),
            "report",
            "--ticket-id",
            "KAN-466",
            "--json",
            "--db",
            str(db_path),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    calibration = payload["calibration"]
    assert calibration["recommendation"] == "propose_human_enforce"
    assert calibration["llm_critic"]["target_mode"] == "soft"