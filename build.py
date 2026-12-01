"""
Build the website's data and the Excel report from store/daily/.

    python build.py

Writes site/api/v1/:
    meta.json                     as-of date, coverage, settings, counts per level, factor labels
    scores.json                   one row per stock (ranked), with factor points, reasons and change vs last build
    stocks/<SYMBOL>.json          full analysis of one stock (+ weekly chart data)
    exports/pump_dump_report.xlsx the Excel report
    exports/scores.csv            the ranked list as CSV
and store/scores/<date>.csv.gz    the day's ranking, so the next build can show what changed.
"""
from __future__ import annotations

import gzip
import json
import re
import shutil
import sys
from datetime import timedelta

import pandas as pd

from scanner import nse
from scanner.analysis import FACTOR_LABELS, FACTORS, LEVELS, analyze_all, load_fundamentals
from scanner.config import ROOT, load_config
from scanner.report import write_structured_excel

API = ROOT / "site" / "api" / "v1"
FUNDAMENTALS = ROOT / "inputs" / "fundamentals.csv"
SCORES = ROOT / "store" / "scores"
KEEP_SCORE_FILES = 60
LEVEL_RANK = {lv: i for i, lv in enumerate(reversed(LEVELS))}  # LOW 0 .. CRITICAL 3


def file_key(symbol: str) -> str:
    """Safe file name for a symbol (e.g. M&M -> M_M)."""
    return re.sub(r"[^A-Z0-9-]", "_", symbol.upper())


# ── score history (for "what changed since the last update") ─────────────
def save_scores(date: str, scored: list[dict], root=None) -> None:
    root = root or SCORES
    root.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame([{"symbol": r["symbol"], "score": r["risk_score"], "level": r["risk_label"], "rank": r["rank"]}
                       for r in scored])
    with open(root / f"{date}.csv.gz", "wb") as fh, gzip.GzipFile(fileobj=fh, mode="wb", mtime=0, filename="") as gz:
        gz.write(df.to_csv(index=False, lineterminator="\n").encode())
    for old in sorted(root.glob("*.csv.gz"))[:-KEEP_SCORE_FILES]:
        old.unlink()


def previous_scores(before: str, root=None) -> tuple[str | None, dict]:
    root = root or SCORES
    files = sorted(p for p in root.glob("*.csv.gz") if p.name[:10] < before) if root.exists() else []
    if not files:
        return None, {}
    df = pd.read_csv(files[-1])
    return files[-1].name[:10], {s: (sc, lv, rk) for s, sc, lv, rk in zip(df["symbol"], df["score"], df["level"], df["rank"])}


def change_of(r: dict, prev: dict) -> dict:
    p = prev.get(r["symbol"])
    if p is None:
        return {"status": "new_listing" if prev else None}
    sc, lv, rk = p
    up = LEVEL_RANK[r["risk_label"]] - LEVEL_RANK.get(lv, 0)
    status = None
    if up > 0 and r["risk_label"] in ("CRITICAL", "HIGH"):
        status = "newly_flagged" if LEVEL_RANK.get(lv, 0) < LEVEL_RANK["HIGH"] else "escalated"
    elif up < 0:
        status = "eased"
    return {"status": status, "prev_level": lv, "prev_score": float(sc), "score_change": round(r["risk_score"] - float(sc), 1),
            "rank_change": int(rk) - r["rank"]}


# ── output rows ──────────────────────────────────────────────────────────
def table_row(r: dict) -> dict:
    c, d, pd_ = r.get("circuit_analysis", {}), r.get("delivery_analysis", {}), r.get("pump_dump", {})
    chart = r.get("chart", {})
    row = {
        "symbol": r["symbol"], "file": file_key(r["symbol"]), "name": r.get("company", ""), "series": r.get("series"),
        "rank": r["rank"], "score": r["risk_score"], "level": r["risk_label"], "factors": r["factors"],
        "reasons": [x["text"] for x in r["reasons"][:3]], "reason_factors": [x["factor"] for x in r["reasons"][:3]],
        "mcap_cr": r.get("current_mcap_cr"), "close": r.get("last_close"),
        "circuits_12m": c.get("last_12m", 0), "circuits": c.get("total", 0), "streak": c.get("max_streak", 0),
        "pump_multiple": pd_.get("multiple"), "drop_pct": pd_.get("drop_pct"),
        "volume_spikes_12m": r.get("volume_detail", {}).get("volume_spike_days_12m"),
        "promoter_pct": r.get("promoter_holding"), "deliv_pct": d.get("latest_year_avg"),
        "change": r.get("change", {}),
    }
    if r["risk_label"] in ("CRITICAL", "HIGH") and chart.get("close"):
        row["spark"] = [v for v in chart["close"][-52:]]  # ~1 year of weekly closes for the card sparkline
    return row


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
        print(f"promoter holding for {len(fundamentals)} symbols from inputs/fundamentals.csv")
    names = nse.load_names()

    corp = nse.load_corp_actions()
    print(f"{len(corp)} split/bonus/consolidation records loaded")
    results, meta = analyze_all(panel, names, fundamentals, cfg, corp_actions=corp)
    scored = sorted((r for r in results if "risk_score" in r), key=lambda r: r["rank"])
    skipped = [r for r in results if "risk_score" not in r]
    print(f"scored {len(scored)} stocks, skipped {len(skipped)}")

    # what changed since the previous trading day's ranking (computed once if there's no saved one)
    prev_date, prev = previous_scores(meta["as_of"])
    if prev_date is None and panel["date"].nunique() > cfg["min_trading_days"]:
        before = panel[panel["date"] < panel["date"].max()]
        p_results, p_meta = analyze_all(before, names, fundamentals, cfg, detail=False, corp_actions=corp)
        save_scores(p_meta["as_of"], [r for r in p_results if "risk_score" in r])
        prev_date, prev = previous_scores(meta["as_of"])
        print(f"computed the previous ranking ({prev_date}) for day-over-day changes")
    for r in scored:
        r["change"] = change_of(r, prev)
    save_scores(meta["as_of"], scored)

    if API.exists():
        shutil.rmtree(API)
    rows = [table_row(r) for r in scored]
    levels = {lv: sum(1 for r in rows if r["level"] == lv) for lv in LEVELS}
    changes = {k: sum(1 for r in rows if r["change"].get("status") == k) for k in ("newly_flagged", "escalated", "eased")}
    meta.update(stocks=len(rows), skipped=len(skipped), levels=levels, changes=changes, compared_with=prev_date,
                fundamentals_loaded=len(fundamentals), factor_labels=FACTOR_LABELS, factor_order=FACTORS,
                settings={k: cfg[k] for k in ("weights", "levels", "lookback_years", "min_trading_days",
                                              "pump_full_multiple", "dump_full_drop", "volume_spike_multiple",
                                              "mcap_var_threshold_pct")})
    dump(API / "meta.json", clean(meta))
    dump(API / "scores.json", clean(rows))
    for r in scored:
        dump(API / "stocks" / f"{file_key(r['symbol'])}.json", clean(r))

    exports = API / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    flat = pd.DataFrame([{
        "rank": x["rank"], "symbol": x["symbol"], "name": x["name"], "series": x["series"], "score": x["score"],
        "level": x["level"], **{f"{FACTOR_LABELS[k]} pts": x["factors"][k] for k in FACTORS},
        "why": " | ".join(x["reasons"]), "mcap_cr": x["mcap_cr"], "close": x["close"],
        "circuits_12m": x["circuits_12m"], "change": x["change"].get("status") or ""} for x in rows])
    flat.to_csv(exports / "scores.csv", index=False)
    write_structured_excel(scored + skipped, str(exports / "pump_dump_report.xlsx"),
                           global_mcap_start=meta["mcap_data_from"], global_circuit_start=meta["circuit_data_from"],
                           global_circuit_end=meta["as_of"], chart_top=cfg["excel_chart_top"])
    print(f"as of {meta['as_of']}: {levels}; changes vs {prev_date}: {changes}")
    print(f"wrote {API}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
