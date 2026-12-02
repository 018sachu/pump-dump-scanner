"""Settings: config.json (in git) overlaid with config.local.json (your machine only, git-ignored)."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = {
    "lookback_years": 5,
    "min_trading_days": 60,
    "weights": {"pump_dump": 25, "circuits": 15, "volume": 15, "mcap": 5, "size": 5, "promoter": 15, "surveillance": 10,
                "fundamentals": 10},
    "promoter_drop_full_pp": 10,
    "pump_full_multiple": 3.0,
    "dump_full_drop": 0.5,
    "circuits_full_weighted": 30,
    "streak_full": 5,
    "volume_spike_multiple": 5,
    "volume_spikes_full": 8,
    "delivery_gap_full": 25,
    "mcap_var_threshold_pct": 500,
    "levels": {"critical_top_pct": 2, "high_next_pct": 8, "medium_next_pct": 20,
               "critical_min_score": 40, "high_min_score": 25, "medium_min_score": 12},
    "excel_chart_top": 50,
}


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))  # deep copy
    for name in ("config.json", "config.local.json"):
        p = ROOT / name
        if p.exists():
            for k, v in json.loads(p.read_text(encoding="utf-8")).items():
                if k.startswith("_"):
                    continue
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update({kk: vv for kk, vv in v.items() if not kk.startswith("_")})
                else:
                    cfg[k] = v
    return cfg
