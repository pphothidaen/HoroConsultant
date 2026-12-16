#!/usr/bin/env python3
"""Central Policy Loader Façade & Unified Risk Router (KAN-417 / T3.1)."""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - fallback when PyYAML unavailable
    yaml = None

DEFAULT_POLICY_PATH = Path(__file__).resolve().parent.parent / "harness_policy.v1.1.yaml"

_FALLBACK_ROUTER: Dict[str, Any] = {
    "policy_metadata": {"policy_version": "1.1.0"},
    "router": {
        "precedence": "highest_risk_wins",
        "default_tier": "tier_2_standard",
        "tiers": {
            "tier_1_low": {
                "lane": "fast_path",
                "match_paths": ["*.md", "docs/**", ".gitignore", "*.txt", "docs/fixtures/*.json"],
            },
            "tier_2_standard": {
                "lane": "standard",
                "match_paths": [
                    "project/**", "scripts/**", "tests/**",
                    "package.json", "tsconfig.json", "*.lock",
                    "pyproject.toml", "wrangler.toml",
                ],
            },
            "tier_3_high": {
                "lane": "full_gate",
                "match_paths": [
                    "project/core/**", "scripts/auth*", "docker/**",
                    ".githooks/**", ".github/workflows/**", "feature_list.json",
                    "plans/tdd_state.json", "plans/test_provenance/**",
                    "alias_pool.yaml", "harness_policy*.yaml",
                ],
            },
        },
    },
}

_TIER_ORDER = {"tier_1_low": 1, "tier_2_standard": 2, "tier_3_high": 3}


def load_policy(policy_path: Optional[Path] = None) -> Dict[str, Any]:
    """Load harness_policy.v1.1.yaml with safe embedded fallback."""
    path = Path(policy_path) if policy_path is not None else DEFAULT_POLICY_PATH
    if yaml is None or not path.exists():
        return dict(_FALLBACK_ROUTER)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "router" in data:
            return data
    except Exception:
        pass
    return dict(_FALLBACK_ROUTER)


def _match_glob(path_str: str, pattern: str) -> bool:
    norm = path_str.lstrip("./")
    if pattern.endswith("/**"):
        prefix = pattern[:-3].rstrip("/")
        return norm == prefix or norm.startswith(prefix + "/")
    if "/" not in pattern:
        return fnmatch.fnmatch(Path(norm).name, pattern) and "/" not in norm
    return fnmatch.fnmatch(norm, pattern)


def evaluate_route(
    changed_files: Iterable[str],
    action_intent: str = "mutation",
    policy: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate execution lane and risk tier using highest_risk_wins."""
    cfg = policy if policy is not None else load_policy()
    version = str((cfg.get("policy_metadata") or {}).get("policy_version", "1.1.0"))
    files = [str(f) for f in changed_files if str(f).strip()]

    if action_intent == "readonly" and not files:
        return {
            "lane": "readonly_lane",
            "tier": "readonly",
            "risk_tier_num": 0,
            "matched_rules": [],
            "policy_version": version,
        }

    router = cfg.get("router") or {}
    tiers = router.get("tiers") or _FALLBACK_ROUTER["router"]["tiers"]
    default_tier = str(router.get("default_tier", "tier_2_standard"))

    highest_tier: Optional[str] = None
    matched_rules: List[Dict[str, str]] = []

    for fpath in files:
        for tier_name in ("tier_3_high", "tier_2_standard", "tier_1_low"):
            patterns = (tiers.get(tier_name) or {}).get("match_paths") or []
            for pat in patterns:
                if _match_glob(fpath, pat):
                    matched_rules.append({"file": fpath, "tier": tier_name, "pattern": pat})
                    if highest_tier is None or _TIER_ORDER[tier_name] > _TIER_ORDER[highest_tier]:
                        highest_tier = tier_name
                    break

    chosen = highest_tier or default_tier
    lane = str((tiers.get(chosen) or {}).get("lane", "standard"))
    return {
        "lane": lane,
        "tier": chosen,
        "risk_tier_num": _TIER_ORDER.get(chosen, 2),
        "matched_rules": matched_rules,
        "policy_version": version,
    }


def load_promotion_criteria(policy: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return gate promotion_criteria from harness_policy.v1.1.yaml."""
    cfg = policy if policy is not None else load_policy()
    gates = ((cfg.get("router") or {}).get("gates")) or {}
    return {name: g.get("promotion_criteria") for name, g in gates.items() if isinstance(g, dict) and "promotion_criteria" in g}
