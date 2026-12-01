"""Settings: config.json (in git) overlaid with config.local.json (your machine only, git-ignored)."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = {
    "lookback_years": 5,
    "min_trading_days": 60,
    "mcap_var_threshold_pct": 500,
    "circuit_total_full": 100,
    "circuit_streak_full": 4,
    "excel_chart_top": 50,
}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    for name in ("config.json", "config.local.json"):
        p = ROOT / name
        if p.exists():
            cfg.update({k: v for k, v in json.loads(p.read_text(encoding="utf-8")).items() if not k.startswith("_")})
    return cfg
