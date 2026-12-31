"""Settings: config.json (in git) overlaid with config.local.json (your machine only, git-ignored)."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = {
    "lookback_years": 5,
    "min_trading_days": 60,
    "weights": {"pump_dump": 20, "mcap": 20, "circuits": 15, "crash_now": 10, "volume": 10, "surveillance": 10,
                "fundamentals": 10, "size": 5},
    "promoter_drop_full_pp": 10,
    "pump_full_multiple": 3.0,
    "dump_full_drop": 0.5,
    "circuits_full_weighted": 60,
    "streak_full_move": 0.5,
    "band_weights": {"2": 0.5, "5": 1, "10": 1.5, "20": 3},
    "volume_spike_multiple": 5,
    "volume_spikes_full": 40,
    "delivery_gap_full": 25,
    "mcap_swing_full_multiple": 6,
    "crash_full_drop": 0.5,
    "crash_full_streak_loss": 0.36,
    "pump_now_full_rise": 1.0,
    "pump_now_full_streak_gain": 0.44,
    "levels_per_exchange": True,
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
