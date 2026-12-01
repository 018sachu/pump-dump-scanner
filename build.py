"""
Build the website's data and the Excel report from store/daily/.

    python build.py

Writes site/api/v1/:
    meta.json                     as-of date, data coverage, thresholds, counts per risk level
    scores.json                   one row per stock (the main table)
    stocks/<SYMBOL>.json          full analysis of one stock (+ weekly chart data)
    exports/pump_dump_report.xlsx the Excel report (same layout as the desktop scanner)
    exports/scores.csv            the main table as CSV
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from datetime import date, timedelta

import pandas as pd

from scanner import nse
from scanner.analysis import analyze_all, load_fundamentals
from scanner.config import ROOT, load_config
from scanner.report import write_structured_excel

API = ROOT / "site" / "api" / "v1"
FUNDAMENTALS = ROOT / "inputs" / "fundamentals.csv"


def file_key(symbol: str) -> str:
    """Safe file name for a symbol (e.g. M&M -> M_M)."""
    return re.sub(r"[^A-Z0-9-]", "_", symbol.upper())


def table_row(r: dict) -> dict:
    m, c, d = r.get("mcap_analysis", {}), r.get("circuit_analysis", {}), r.get("delivery_analysis", {})
    return {
        "symbol": r["symbol"], "file": file_key(r["symbol"]), "name": r.get("company", ""),
        "series": r.get("series"), "score": r["risk_score"], "level": r["risk_label"],
        "mcap_score": r["mcap_score"], "circuit_score": r["circuit_score"], "promoter_score": r["promoter_score"],
        "mcap_var_pct": None if m.get("error") else m.get("mcap_var_pct"),
        "mcap_cr": r.get("current_mcap_cr"), "close": r.get("last_close"),
        "circuits": c.get("total", 0), "upper": c.get("upper", 0), "lower": c.get("lower", 0),
        "circuits_1y": r.get("circuits_1y", 0), "streak": c.get("max_streak", 0),
        "streak_type": c.get("max_streak_type"), "last_circuit": c.get("last_circuit_date"),
        "promoter_pct": r.get("promoter_holding"), "deliv_pct": d.get("latest_year_avg"),
        "price_var_pct": r.get("price_analysis", {}).get("overall_var_pct"),
    }


def dump(path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False), encoding="utf-8")


def clean(o):
    """NaN -> None and numpy scalars -> Python, so the JSON is valid."""
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [clean(v) for v in o]
    if hasattr(o, "item"):
        o = o.item()
    if isinstance(o, float) and o != o:
        return None
    return o


def main() -> int:
    cfg = load_config()
    days = nse.stored_days()
    if not days:
        print("store/daily is empty: run `python fetch_nse.py --backfill` first")
        return 1
    end = days[-1]
    start = end - timedelta(days=int(cfg["lookback_years"] * 365.25))
    panel = nse.load_days(start, end)
    print(f"loaded {panel['date'].nunique()} trading days ({start} .. {end}), {len(panel):,} rows")

    fundamentals = {}
    if FUNDAMENTALS.exists():
        fundamentals = load_fundamentals(FUNDAMENTALS)
        print(f"promoter holding for {len(fundamentals)} symbols from {FUNDAMENTALS.relative_to(ROOT)}")

    results, meta = analyze_all(panel, nse.load_names(), fundamentals, cfg)
    scored = sorted((r for r in results if "risk_score" in r), key=lambda r: (-r["risk_score"], r["symbol"]))
    skipped = [r for r in results if "risk_score" not in r]
    print(f"scored {len(scored)} stocks, skipped {len(skipped)}")

    if API.exists():
        shutil.rmtree(API)
    rows = [table_row(r) for r in scored]
    levels = {lv: sum(1 for r in rows if r["level"] == lv) for lv in ("CRITICAL", "HIGH", "MEDIUM", "LOW")}
    meta.update(built=date.today().isoformat(), stocks=len(rows), skipped=len(skipped), levels=levels,
                fundamentals_loaded=len(fundamentals),
                thresholds={k: cfg[k] for k in ("mcap_var_threshold_pct", "circuit_total_full",
                                                 "circuit_streak_full", "min_trading_days", "lookback_years")})
    dump(API / "meta.json", clean(meta))
    dump(API / "scores.json", clean(rows))
    for r in scored:
        dump(API / "stocks" / f"{file_key(r['symbol'])}.json", clean(r))

    exports = API / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).drop(columns=["file"]).to_csv(exports / "scores.csv", index=False)
    write_structured_excel(scored + skipped, str(exports / "pump_dump_report.xlsx"),
                           global_mcap_start=meta["mcap_data_from"], global_circuit_start=meta["circuit_data_from"],
                           global_circuit_end=meta["as_of"], chart_top=cfg["excel_chart_top"])
    print(f"as of {meta['as_of']}: {levels}")
    print(f"wrote {API}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
