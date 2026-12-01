"""Tests for parsing, analysis, scoring and the build. Run: python -m pytest -q

The fixtures in tests/fixtures/ are small slices in exactly the layout NSE publishes
(including its padded headers/values and the older PR-zip variant without an Mcap file).
"""
import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest
from openpyxl import load_workbook

from scanner import nse
from scanner.analysis import analyze_all, analyze_circuits, compute_risk_score, load_fundamentals, one_row_per_day
from scanner.config import DEFAULTS

FX = Path(__file__).parent / "fixtures"
CFG = dict(DEFAULTS)


# ── parsing real NSE layouts ────────────────────────────────────────────

def test_parse_bhavdata_keeps_equities_and_handles_dash_delivery():
    df = nse.parse_bhavdata((FX / "sec_bhavdata_full_30112026.csv").read_bytes())
    assert set(df["series"]) == {"EQ", "BE"}                 # the GS bond is dropped
    row = df.set_index("symbol").loc["20MICRONS"]
    assert row["close"] == 182.23 and row["high"] == 184.99 and row["deliv_pct"] == 56.39
    assert pd.isna(df.set_index("symbol").loc["21STCENMGM", "deliv_pct"])   # "-" in the file


def test_bhavdata_date_reads_date_inside_file():
    # On holidays NSE serves the previous day's file under the holiday's name; DATE1 tells them apart.
    assert nse.bhavdata_date((FX / "sec_bhavdata_full_30112026.csv").read_bytes()) == date(2026, 11, 30)


def test_read_pr_zip_new_layout():
    bh, mcap = nse.read_pr_zip((FX / "PR301126.zip").read_bytes())
    assert list(bh["symbol"]) == ["A2ZINFRA", "21STCENMGM"]   # bond dropped
    assert list(bh["band"]) == ["H", "L"]
    m = mcap.set_index("symbol")["mcap_cr"]
    assert m["360ONE"] == pytest.approx(53609.815375)          # Rs -> crore
    assert mcap.set_index("symbol").loc["20MICRONS", "name"] == "20 MICRONS LTD"


def test_parsers_accept_non_utf8_bytes():
    # Seen in NSE's file for 2022-08-08: a stray 0x90 byte in a company name.
    bad = b"SYMBOL,SERIES,SECURITY,HIGH/LOW\nABC,EQ,AB\x90C LTD,H\n"
    assert list(nse.parse_bandhits(bad)["symbol"]) == ["ABC"]


def test_read_pr_zip_old_layout_without_mcap():
    bh, mcap = nse.read_pr_zip((FX / "PR040121.zip").read_bytes())
    assert mcap is None
    assert list(bh["symbol"]) == ["21STCENMGM"] and list(bh["band"]) == ["H"]


def test_combine_and_store_roundtrip(tmp_path):
    bhav = nse.parse_bhavdata((FX / "sec_bhavdata_full_30112026.csv").read_bytes())
    bh, mcap = nse.read_pr_zip((FX / "PR301126.zip").read_bytes())
    day = nse.combine_day(bhav, bh, mcap)
    nse.write_day(date(2026, 11, 30), day, root=tmp_path)
    nse.write_day(date(2026, 11, 30), day, root=tmp_path)   # deterministic bytes, no error on rewrite
    back = nse.load_days(date(2026, 1, 1), date(2026, 12, 31), root=tmp_path).set_index("symbol")
    assert back.loc["A2ZINFRA", "band"] == "H"
    assert back.loc["21STCENMGM", "band"] == "L"
    assert back.loc["360ONE", "band"] == ""
    assert back.loc["20MICRONS", "mcap_cr"] == pytest.approx(643.03, abs=0.01)
    assert pd.isna(back.loc["M&M", "mcap_cr"])                # not in the Mcap file
    assert nse.names_from(mcap, bh)["A2ZINFRA"] == "A2Z INFRA ENGINEERING LTD"


# ── analysis & scoring ──────────────────────────────────────────────────

def _calendar(n, start=date(2024, 1, 1)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(pd.Timestamp(d))
        d += timedelta(days=1)
    return out


def _panel(days, bands=None, mcap=True, symbol="ABC"):
    bands = bands or {}
    return pd.DataFrame([{
        "symbol": symbol, "series": "EQ", "close": 10 + i, "high": 11 + i, "low": 9 + i,
        "deliv_pct": 50.0, "mcap_cr": (100 + i) if mcap else float("nan"),
        "band": bands.get(i, ""), "date": d} for i, d in enumerate(days)])


def test_circuit_streak_counts_consecutive_trading_days_only():
    days = _calendar(30)
    g = _panel(days, bands={3: "H", 4: "H", 5: "H", 7: "H", 8: "L"})
    res = analyze_circuits(g, {d: i for i, d in enumerate(days)})
    assert (res["total"], res["upper"], res["lower"]) == (5, 4, 1)
    assert res["max_streak"] == 3 and res["max_streak_type"] == "Upper"


def test_streak_not_broken_by_holiday():
    # Market calendar skips a holiday: hits on the days either side are consecutive trading days.
    days = _calendar(10)
    market = [d for i, d in enumerate(days) if i != 4]          # day 4 was a holiday
    g = _panel(market, bands={3: "H", 4: "H"})                  # positions 3 and 4 straddle the holiday
    res = analyze_circuits(g, {d: i for i, d in enumerate(market)})
    assert res["max_streak"] == 2


def test_risk_score_bands():
    full = compute_risk_score({"overall_peak_mcap": 600, "overall_trough_mcap": 100},
                              {"total": 100, "max_streak": 4}, 85, CFG)
    assert full["risk_score"] == 100 and full["risk_label"] == "CRITICAL"
    none = compute_risk_score({"error": "x"}, {"error": "x"}, None, CFG)
    assert none["risk_score"] == 0 and none["risk_label"] == "LOW"
    half = compute_risk_score({"overall_peak_mcap": 350, "overall_trough_mcap": 100},
                              {"total": 50, "max_streak": 2}, 75, CFG)
    assert half["risk_score"] == 50 and half["risk_label"] == "HIGH"


def test_one_row_per_day_prefers_eq_series():
    d = pd.Timestamp("2024-01-02")
    p = pd.DataFrame([{"symbol": "X", "series": "BE", "close": 1, "date": d},
                      {"symbol": "X", "series": "EQ", "close": 2, "date": d}])
    assert one_row_per_day(p)["close"].tolist() == [2]


def test_analyze_all_skips_inactive_and_short_history():
    days = _calendar(80)
    active = _panel(days, bands={10: "H", 11: "H"})
    gone = _panel(days[:40], symbol="OLD")                       # stopped trading long ago
    young = _panel(days[-20:], symbol="NEW")                     # only 20 days of history
    results, meta = analyze_all(pd.concat([active, gone, young]), {"ABC": "Abc Ltd"}, {"ABC": 72.0}, CFG)
    by = {r["symbol"]: r for r in results}
    assert set(by) == {"ABC", "NEW"}
    assert "error" in by["NEW"]
    abc = by["ABC"]
    assert abc["company"] == "Abc Ltd" and abc["promoter_score"] == 10
    assert abc["circuit_analysis"]["max_streak"] == 2
    assert abc["mcap_analysis"]["current_mcap_cr"] == 179                # latest day, not max
    assert meta["as_of"] == str(days[-1].date())


def test_fundamentals_symbol_normalisation(tmp_path):
    p = tmp_path / "fund.csv"
    p.write_text("NSE Code,Promoter holding\nabc-EQ,74.5\nXYZ,\n")
    assert load_fundamentals(p) == {"ABC": 74.5}


# ── full build ──────────────────────────────────────────────────────────

def test_build_writes_site_data_and_excel(tmp_path, monkeypatch):
    import build
    store = tmp_path / "daily"
    days = _calendar(80)
    panel = pd.concat([_panel(days, bands={5: "H", 6: "H", 7: "H"}), _panel(days, symbol="M&M")])
    for d, g in panel.groupby("date"):
        nse.write_day(d.date(), g.drop(columns="date"), root=store)
    monkeypatch.setattr(nse, "DAILY", store)
    monkeypatch.setattr(nse.stored_days, "__defaults__", (store,))
    monkeypatch.setattr(nse.load_days, "__defaults__", (store,))
    monkeypatch.setattr(nse, "NAMES", tmp_path / "names.json")
    monkeypatch.setattr(nse.load_names, "__defaults__", (tmp_path / "names.json",))
    monkeypatch.setattr(build, "API", tmp_path / "api")
    monkeypatch.setattr(build, "FUNDAMENTALS", tmp_path / "none.csv")
    assert build.main() == 0
    api = tmp_path / "api"
    scores = json.loads((api / "scores.json").read_text())
    assert [s["symbol"] for s in scores][0] == "ABC"                     # higher score first
    assert (api / "stocks" / "M_M.json").exists()                        # safe file name for M&M
    meta = json.loads((api / "meta.json").read_text())
    assert meta["stocks"] == 2 and meta["as_of"] == str(days[-1].date())
    wb = load_workbook(api / "exports" / "pump_dump_report.xlsx")
    assert wb["Summary"].cell(3, 1).value == "ABC"
    assert (api / "exports" / "scores.csv").read_text().startswith("symbol,")
