"""Headless tests for the scanner's analysis and report code.

Run with:  python -m pytest -q

Tkinter and kiteconnect are stubbed so the tests run without a display,
a Zerodha account, or network access.
"""
import datetime
import importlib.util
import os
import sqlite3
import sys
import types

import pandas as pd
import pytest
from openpyxl import load_workbook

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_scanner():
    # Stub tkinter (not needed for the logic under test, and often missing on CI).
    if "tkinter" not in sys.modules:
        tk = types.ModuleType("tkinter")
        tk.Tk = type("Tk", (), {})
        for sub in ("ttk", "filedialog", "messagebox"):
            m = types.ModuleType(f"tkinter.{sub}")
            setattr(tk, sub, m)
            sys.modules[f"tkinter.{sub}"] = m
        sys.modules["tkinter"] = tk
    if "kiteconnect" not in sys.modules:
        kc = types.ModuleType("kiteconnect")
        kc.KiteConnect = object
        sys.modules["kiteconnect"] = kc
    spec = importlib.util.spec_from_file_location(
        "scanner", os.path.join(ROOT, "pump_dump_scanner_v30.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


S = _load_scanner()


def _trading_days(n, start=datetime.date(2024, 1, 1)):
    days, d = [], start
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d += datetime.timedelta(days=1)
    return days


def _price_df(days):
    rows = [{"date": pd.Timestamp(d), "open": 10 + i, "high": 11 + i, "low": 9 + i,
             "close": 10 + i, "volume": 1000} for i, d in enumerate(days)]
    return pd.DataFrame(rows)


@pytest.fixture
def pr_db(tmp_path):
    days = _trading_days(120)
    conn = sqlite3.connect(tmp_path / "pr.db")
    conn.execute("CREATE TABLE mcap_daily (date TEXT, symbol TEXT, security_name TEXT, series TEXT, mcap_rs REAL)")
    conn.execute("CREATE TABLE circuit_hits (date TEXT, symbol TEXT, hi_lo_flag TEXT)")
    # Insert in reverse order to prove the analysis doesn't rely on row order.
    for i, d in reversed(list(enumerate(days))):
        conn.execute("INSERT INTO mcap_daily VALUES (?,?,?,?,?)",
                     (d.isoformat(), "ABC", "Abc Ltd", "EQ", (100 + i) * 1e7))
    # 3 upper circuits on consecutive trading days (Fri, Mon, Tue) -> streak 3,
    # then Thu after a gap day (Wed) -> new streak.
    fri = next(d for d in days if d.weekday() == 4)
    idx = days.index(fri)
    for d in (days[idx], days[idx + 1], days[idx + 2], days[idx + 4]):
        conn.execute("INSERT INTO circuit_hits VALUES (?,?,?)", (d.isoformat(), "ABC", "H"))
    conn.commit()
    yield conn, days
    conn.close()


def test_mcap_current_is_latest_date_even_if_rows_unordered(pr_db):
    conn, days = pr_db
    res = S.analyze_mcap_history(conn, "ABC", days[0].isoformat(), days[-1].isoformat())
    assert res["current_date"] == days[-1].isoformat()
    assert res["current_mcap_cr"] == 219.0
    assert res["overall_trough_mcap"] == 100.0


def test_circuit_streak_uses_trading_days(pr_db):
    conn, days = pr_db
    res = S.analyze_circuit_history(conn, "ABC", days[0].isoformat(), days[-1].isoformat(), days)
    assert res["total"] == 4
    assert res["upper"] == 4
    assert res["max_streak"] == 3          # Fri-Mon-Tue; the Thu hit after a gap is separate
    assert res["max_streak_type"] == "Upper"


def test_delivery_handles_nse_date_format(tmp_path):
    conn = sqlite3.connect(tmp_path / "deliv.db")
    conn.execute("CREATE TABLE bhav (SYMBOL TEXT, DATE1 TEXT, DELIV_PER REAL)")
    conn.executemany("INSERT INTO bhav VALUES (?,?,?)", [
        ("ABC", " 02-Jan-2024", 40.0), ("ABC", " 03-Jan-2024", 60.0), ("ABC", " 05-Jan-2020", 99.0)])
    res = S.analyze_delivery_history(conn, "ABC", "2023-01-01", "2024-12-31")
    assert res["latest_year_avg"] == 50.0
    assert [y["year"] for y in res["yearly_avg"]] == [2024]


def test_risk_score_bands():
    full = S.compute_risk_score(
        {"overall_peak_mcap": 600, "overall_trough_mcap": 100},
        {"total": 100, "max_streak": 4},
        {"promoter_holding_pct": 85}, None, 500)
    assert full["risk_score"] == 100 and full["risk_label"] == "CRITICAL"
    none = S.compute_risk_score({"error": "x"}, {"error": "x"}, {}, None, 500)
    assert none["risk_score"] == 0 and none["risk_label"] == "LOW"
    half = S.compute_risk_score(
        {"overall_peak_mcap": 350, "overall_trough_mcap": 100},  # 250% of 500 -> 20 pts
        {"total": 50, "max_streak": 2},                           # 10 + 10
        {"promoter_holding_pct": 75}, None, 500)                  # 10
    assert half["risk_score"] == 50 and half["risk_label"] == "HIGH"


def test_full_pipeline_writes_report_including_skipped(pr_db, tmp_path):
    conn, days = pr_db
    df = _price_df(days)
    res = S.compute_all_signals(df, "ABC", "Abc Ltd", conn, None, {"ABC": {"promoter_holding_pct": 72}}, 500)
    assert res["circuit_analysis"]["max_streak"] == 3
    results = [res, {"symbol": "XYZ", "company": "", "error": "Not found on NSE"}]
    out = tmp_path / "report.xlsx"
    saved = S.write_structured_excel(results, str(out))
    assert saved == str(out)
    wb = load_workbook(out)
    assert {"Summary", "Mcap", "Circuits", "High Low", "Delivery", "Skipped"} <= set(wb.sheetnames)
    assert wb["Summary"].cell(3, 1).value == "ABC"
    assert wb["Skipped"].cell(2, 1).value == "XYZ"
    assert wb["Data Availability"].column_dimensions["A"].width <= 60


def test_fundamentals_symbol_normalisation(tmp_path):
    p = tmp_path / "fund.csv"
    p.write_text("NSE Code,Promoter holding\nabc-EQ,74.5\nXYZ,\n")
    assert S.load_fundamentals_file(str(p)) == {"ABC": {"promoter_holding_pct": 74.5}}
