"""Tests for parsing, analysis, scoring and the build. Run: python -m pytest -q

The fixtures in tests/fixtures/ are small slices in exactly the layout NSE publishes
(including its padded headers/values and the older PR-zip variant without an Mcap file).
"""
import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from openpyxl import load_workbook

from scanner import nse
from scanner import fundamentals as fx
from scanner.analysis import (adjust_prices, analyze_all, factor_circuits, factor_crash_now, real_circuits, circuit_streaks, factor_mcap, factor_fundamentals, factor_promoter,
                              factor_pump_dump, factor_size, factor_surveillance, factor_volume, load_fundamentals,
                              load_fundamentals_table, one_row_per_day)
from scanner.config import load_config

FX = Path(__file__).parent / "fixtures"
CFG = load_config()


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


def _panel(days, closes=None, bands=None, symbol="ABC", series="EQ", volume=None, deliv=50.0, mcap=True):
    bands = bands or {}
    closes = closes if closes is not None else [10 + i * 0.01 for i in range(len(days))]
    rows = []
    for i, d in enumerate(days):
        c = closes[i]
        prev, hit = closes[i - 1] if i else c, bands.get(i, "")
        rows.append({"symbol": symbol, "series": series, "close": c,
                     "high": prev * 1.05 if hit == "H" else c * 1.01, "low": prev * 0.95 if hit == "L" else c * 0.99,
                     "deliv_pct": deliv(i) if callable(deliv) else deliv,
                     "mcap_cr": c * 10 if mcap else float("nan"), "band": bands.get(i, ""),
                     "prev_close": closes[i - 1] if i else float("nan"),
                     "volume": volume(i) if callable(volume) else (volume if volume is not None else 1000),
                     "turnover_lacs": 1.0, "trades": 10, "date": d})
    return pd.DataFrame(rows)


def test_price_factor_reads_nse_purpose_text():
    assert nse.price_factor("BONUS 1:1") == 0.5
    assert nse.price_factor("BONUS 3:2") == pytest.approx(0.4)
    assert nse.price_factor("FVSPLT FRM RS 10 TO RS 2") == pytest.approx(0.2)
    assert nse.price_factor("FV SPLT FRM RS10 TO RE1") == pytest.approx(0.1)
    assert nse.price_factor("FV CONSOLIDATION FRM RE 1 TO RS 10") == pytest.approx(10)
    assert nse.price_factor("BONUS 1:1 / DIV RS 5") == 0.5
    for p in ("INTDIV - RS 15 PER SH", "INTEREST PAYMENT", "RIGHTS 1:5 @ PREMIUM RS 10"):
        assert nse.price_factor(p) is None


def test_parse_corp_actions_keeps_share_count_changes(tmp_path):
    raw = (b"SERIES,SYMBOL,SECURITY,RECORD_DT,BC_STRT_DT,BC_END_DT,EX_DT,ND_STRT_DT,ND_END_DT,PURPOSE\n"
           b"EQ,SPAL,S. P. Apparels,2026-12-10,,,2026-12-10,,,FVSPLT FRM RS 10 TO RS 2\n"
           b"BL,SPAL,S. P. Apparels,2026-12-10,,,2026-12-10,,,FVSPLT FRM RS 10 TO RS 2\n"
           b"EQ,TECHM,Tech Mahindra,2026-10-23,,,2026-10-23,,,INTDIV - RS 15 PER SH\n"
           b"EQ,RELIANCE,Reliance,28-OCT-2024,,,28-OCT-2024,,,BONUS 1:1\n"
           b"N1,1003SCL32,Bond,2026-12-04,,,2026-12-04,,,INTEREST PAYMENT\n")
    df = nse.parse_corp_actions(raw)
    assert sorted(zip(df["symbol"], df["ex_date"], df["factor"])) == [("RELIANCE", "2024-10-28", 0.5), ("SPAL", "2026-12-10", 0.2)]
    path = tmp_path / "ca.csv"
    assert nse.save_corp_actions(df, path) == 2 and nse.save_corp_actions(df, path) == 0   # no duplicates
    assert len(nse.load_corp_actions(path)) == 2


def test_bonus_is_adjusted_not_read_as_a_crash():
    days = _calendar(200)
    closes = [100 + i * 0.1 for i in range(150)] + [57.5 + i * 0.05 for i in range(50)]    # 1:1 bonus on day 150
    g = _panel(days, closes=closes, mcap=False)
    raw = factor_pump_dump(adjust_prices(g), days[-1], 25, CFG)
    a = adjust_prices(g, [(str(days[150].date()), 0.5, "BONUS 1:1")])
    assert a.attrs["corporate_actions"] == [{"date": str(days[150].date()), "factor": 0.5, "purpose": "BONUS 1:1"}]
    assert a["adj_close"].iloc[149] == pytest.approx(closes[149] / 2)
    assert a["adj_volume"].iloc[0] == 2000                                                # volume scaled up too
    assert factor_pump_dump(a, days[-1], 25, CFG)[1].get("drop_pct", 0) < 5
    assert raw[1]["drop_pct"] > 40                                                        # unadjusted: fake crash


def test_postponed_action_is_not_applied_and_market_cap_safety_net():
    days = _calendar(60)
    closes = [100.0] * 60
    a = adjust_prices(_panel(days, closes=closes), [(str(days[30].date()), 0.5, "BONUS 1:1")])
    assert a.attrs["corporate_actions"] == [] and (a["adj_factor"] == 1).all()          # no gap: not applied
    g = _panel(days, closes=[100.0] * 30 + [20.0] * 30)                                   # 1:5 split, not in NSE's list
    g["mcap_cr"] = 1000.0                                                                 # market cap unchanged
    a = adjust_prices(g)
    assert a.attrs["corporate_actions"][0]["factor"] == pytest.approx(0.2)
    assert a["adj_close"].iloc[0] == pytest.approx(20)
    crash = _panel(days, closes=[100.0] * 30 + [20.0] * 30)                               # real crash: Mcap falls too
    assert adjust_prices(crash).attrs["corporate_actions"] == []


def test_pump_and_dump_shape_scores_and_explains():
    days = _calendar(200)
    closes = [10.0] * 60 + [10 + i * 0.5 for i in range(60)] + [40 - i * 0.3 for i in range(80)]  # 4x up, then -60%
    g = adjust_prices(_panel(days, closes=closes))
    pts, det, reasons = factor_pump_dump(g, days[-1], 25, CFG)
    assert pts == pytest.approx(25, abs=0.5)
    assert det["multiple"] > 3 and det["drop_pct"] > 50
    assert "then fell" in reasons[0][1]
    flat = adjust_prices(_panel(days, closes=[10.0] * 200))
    assert factor_pump_dump(flat, days[-1], 25, CFG)[0] == 0


def test_circuit_streak_counts_consecutive_trading_days_only():
    days = _calendar(30)
    g = _panel(days, closes=[10 * 1.05 ** i for i in range(30)], bands={3: "H", 4: "H", 5: "H", 7: "H", 8: "L"})
    pts, det, reasons = factor_circuits(g, days[-1], {d: i for i, d in enumerate(days)}, 25, CFG)
    assert (det["total"], det["upper"], det["lower"]) == (5, 4, 1)
    assert det["max_streak"] == 3 and det["max_streak_type"] == "Upper"
    assert det["last_12m"] == 5 and pts > 0
    assert any("3 upper circuits in a row" in t for _, t in reasons)


def test_streak_not_broken_by_holiday():
    days = _calendar(10)
    market = [d for i, d in enumerate(days) if i != 4]          # day 4 was a holiday
    g = _panel(market, bands={3: "H", 4: "H"})                  # positions 3 and 4 straddle the holiday
    _, det, _ = factor_circuits(g, market[-1], {d: i for i, d in enumerate(market)}, 25, CFG)
    assert det["max_streak"] == 2


def test_old_circuits_count_less_than_recent_ones():
    days = _calendar(800)
    idx = {d: i for i, d in enumerate(days)}
    zig = [10.5 if i % 2 == 0 else 10.0 for i in range(800)]              # every circuit is a real +5% close
    old = _panel(days, closes=zig, bands={i: "H" for i in range(0, 40, 2)})          # 20 circuits ~3 years ago
    new = _panel(days, closes=zig, bands={i: "H" for i in range(700, 740, 2)})       # 20 circuits in the last year
    assert factor_circuits(new, days[-1], idx, 25, CFG)[0] > factor_circuits(old, days[-1], idx, 25, CFG)[0]


def test_volume_spikes_and_low_delivery_rallies():
    days = _calendar(300)
    spikes = set(range(250, 290, 4))                                     # 10 spike days in the last year
    closes, c = [], 10.0
    for i in range(300):
        c *= 1.06 if i in spikes else 1.0
        closes.append(c)
    g = adjust_prices(_panel(days, closes=closes, volume=lambda i: 20000 if i in spikes else 1000,
                             deliv=lambda i: 10.0 if i in spikes else 60.0))
    pts, det, reasons = factor_volume(g, days[-1], 20, CFG)
    assert det["volume_spike_days_12m"] == 10
    assert det["delivery_on_up_days"] == 10.0 and det["delivery_usual"] == 60.0
    assert pts == pytest.approx(20 * (0.8 * np.log1p(10) / np.log1p(40) + 0.2), abs=0.1)
    assert len(reasons) == 2
    no_volume = adjust_prices(_panel(days, volume=float("nan")))
    assert factor_volume(no_volume, days[-1], 20, CFG)[0] == 0


def test_mcap_swing_is_log_scaled_and_uses_price_without_mcap():
    days = _calendar(100)
    g = adjust_prices(_panel(days, closes=[10.0] * 50 + [60.0] * 50))
    g["mcap_cr"] = [100.0] * 50 + [600.0] * 50
    assert factor_mcap(g, days[-1], 20, CFG)[0] == pytest.approx(20)
    g["mcap_cr"] = [100.0] * 50 + [600.0 ** 0.5 * 10] * 50                    # sqrt(6)x: half the log distance
    assert factor_mcap(g, days[-1], 20, CFG)[0] == pytest.approx(10)
    g["mcap_cr"] = np.nan                                                    # BSE-only: price stands in
    pts, det, reasons = factor_mcap(g, days[-1], 20, CFG)
    assert pts > 0 and det["basis"] == "price" and reasons[0][1].startswith("Share price moved")


def test_crash_under_way():
    days = _calendar(100)
    idx = {d: i for i, d in enumerate(days)}
    p = _panel(days, closes=[100.0] * 95 + [100 * 0.8 ** k for k in range(1, 6)], bands={i: "L" for i in range(95, 100)})
    p["low"] = p["close"]                                                    # five real 20% lower circuits
    g = adjust_prices(p)
    pts, det, reasons = factor_crash_now(g, days[-1], idx, 10, CFG)
    assert pts == pytest.approx(10) and det["lower_streak_30d"] == 5 and len(reasons) == 2
    calm = adjust_prices(_panel(days, closes=[100.0] * 100, bands={i: "L" for i in range(5)}))   # old streak only
    assert factor_crash_now(calm, days[-1], idx, 10, CFG)[0] == 0


def test_wider_circuit_bands_score_higher():
    days = _calendar(100)
    idx = {d: i for i, d in enumerate(days)}

    def crash(band, n=2):
        closes = [100.0] * (100 - n)
        for _ in range(n):
            closes.append(closes[-1] * (1 - band / 100))
        p = _panel(days, closes=closes, bands={i: "L" for i in range(100 - n, 100)})
        p["high"] = p["low"] = p["close"]
        p["prev_close"] = [100.0] + closes[:-1]
        return adjust_prices(p)
    circ = {b: factor_circuits(crash(b), days[-1], idx, 15, CFG) for b in (2, 5, 10, 20)}
    now = {b: factor_crash_now(crash(b), days[-1], idx, 10, CFG) for b in (2, 5, 10, 20)}
    assert circ[2][0] < circ[5][0] < circ[10][0] < circ[20][0] and now[2][0] < now[5][0] < now[10][0] < now[20][0]
    assert now[20][1]["lower_streak_loss_pct"] == 36.0 and "20% band" in now[20][2][1][1]
    assert circ[20][1]["bands_12m"] == {"20": 2}


def test_pump_under_way_and_flat_price_circuits():
    days = _calendar(100)
    idx = {d: i for i, d in enumerate(days)}
    closes = [100.0] * 98 + [120.0, 144.0]
    pump = _panel(days, closes=closes, bands={98: "H", 99: "H"})
    pump["high"] = pump["low"] = pump["close"]
    pts, det, reasons = factor_crash_now(adjust_prices(pump), days[-1], idx, 10, CFG)
    assert det["side"] == "pump" and det["upper_streak_gain_pct"] == 44.0 and pts == pytest.approx(5 + 5 * 0.44)
    assert "2 upper circuits in a row" in reasons[1][1] and "+44%" in reasons[1][1]
    # listed as hitting the band every day while the price stays put: no streak, no points
    flat = adjust_prices(_panel(days, closes=[0.18] * 100, bands={i: "H" for i in range(50, 100)}))
    assert factor_crash_now(flat, days[-1], idx, 10, CFG)[0] == 0
    pts, det, reasons = factor_circuits(flat, days[-1], idx, 15, CFG)
    assert pts == 0 and det["total"] == 50 and not any("in a row" in x for _, x in reasons)
    # wobbling by one paisa for months: the ups and downs cancel out
    wobble = adjust_prices(_panel(days, closes=[0.19 if i % 2 else 0.18 for i in range(100)], bands={i: "H" for i in range(50, 100)}))
    assert not any("in a row" in x and "50 upper" in x for _, x in factor_circuits(wobble, days[-1], idx, 15, CFG)[2])
    assert factor_crash_now(wobble, days[-1], idx, 10, CFG)[1]["upper_streak_gain_pct"] < 6


def test_flexible_band_hits_follow_the_price():
    """F&O stocks have no fixed band: NSE listed CUPID as an 'upper' hit on two days it crashed (Dec 2026)."""
    g = pd.DataFrame([
        ("L", 20.0, 90.0, 80.0, 80.0, 100.0),           # real 20% lower circuit
        ("H", 0.0, 381.85, 273.0, 292.05, 379.30),      # CUPID 30 Dec 2026
        ("H", 0.0, 292.05, 198.15, 198.15, 292.05),     # CUPID 31 Dec 2026
        ("H", 0.0, 102.0, 97.0, 98.0, 100.0),           # +2% by chance, but traded 3% down: no 2% band
    ], columns=["band", "x", "high", "low", "close", "prev_close"]).assign(symbol="CUPID")
    flag, band = real_circuits(g)
    assert list(flag) == ["L", "L", "L", ""]                                 # the crash days are lower circuits
    assert list(band[1:3]) == [0, 0]
    g = g.iloc[1:3].assign(circuit_band=band, date=_calendar(2))
    g["band"] = flag
    st = circuit_streaks(g, {d: i for i, d in enumerate(g["date"])})
    gap = pd.DataFrame([("", 215.0, 210.0, 212.76, 212.0), ("H", 29.72, 26.90, 29.72, 212.76)],       # demerger
                       columns=["band", "high", "low", "close", "prev_close"]).assign(symbol="X")
    assert list(real_circuits(gap)[0]) == ["", ""]
    assert list(st["run"]) == [1, 2] and 1 - np.exp(-st["move"].iloc[-1]) == pytest.approx(1 - 198.15 / 379.30)


def test_size():
    pts, _, reasons = factor_size("SM", 80.0, 5.0, 5)
    assert pts == 5 and len(reasons) == 3
    assert factor_size("EQ", 50000.0, 2500.0, 5)[0] == 0


def test_surveillance_flags_score_and_explain():
    pts, det, reasons = factor_surveillance({"asm_long": 2, "sms": 0}, "EQ", 15)
    assert pts == 15                                                       # 8 + 10 raw, capped
    texts = " | ".join(t for _, t in reasons)
    assert "long-term Additional Surveillance Measure (ASM), stage 2" in texts and "unsolicited SMS" in texts
    assert factor_surveillance(None, "BE", 15)[0] == 3                      # trade-for-trade only
    assert factor_surveillance(None, "EQ", 15)[0] == 0


def test_parse_surveillance_file():
    raw = (b"ScripCode,Symbol,Nse Exclusive,Status,Series,GSM,Long_Term_Additional_Surveillance_Measure (Long Term ASM),"
           b"Unsolicited_SMS,Insolvency_Resolution_Process(IRP),Short_Term_Additional_Surveillance_Measure (Short Term ASM),"
           b"Default,ICA,Filler4,Filler5,Pledge,Add-on_PB,Total Pledge,Social Media Platforms,ESM\n"
           b"NA,CLEAN,N,A,EQ,100,100,100,100,100,100,100,,,100,100,100,100,100\n"
           b"NA,SHADY,N,A,BE,1,2,0,100,100,100,100,,,100,100,100,100,100\n")
    df = fx.parse_surveillance(raw)
    assert list(df["symbol"]) == ["SHADY"]
    assert (df.loc[0, "gsm"], df.loc[0, "asm_long"], df.loc[0, "sms"]) == (1, 2, 0)


def test_shareholding_matching_and_change(tmp_path):
    (tmp_path / "sh.csv").write_text(
        '"COMPANY","PROMOTER & PROMOTER GROUP (A)","PUBLIC (B)","AS ON DATE"\n'
        '"Abc Engg & Infra Limited","74.10","25.90","30-SEP-2026"\n'
        '"Abc Engg & Infra Limited","70.00","30.00","31-MAR-2026"\n'
        '"Abc Engg & Infra Limited","75.00","25.00","30-SEP-2025"\n'
        '"Unknown Company Ltd","50","50","30-SEP-2026"\n', encoding="utf-8")
    out, stats = fx.load_shareholding({"ABCENG": "ABC ENGINEERING AND INFRASTRUCTURE LTD"}, tmp_path)
    assert stats["matched"] == 1 and stats["companies"] == 2
    assert out["ABCENG"]["latest_pct"] == 74.1 and out["ABCENG"]["change_pp"] == pytest.approx(-0.9)


def test_promoter_trades_and_selling_score(tmp_path):
    hdr = ('"SYMBOL","COMPANY NAME","NAME(S) OF PROMOTER AND/OR PERSONS IN PROMOTER GROUP",'
           '"SHARES ACQUIRED / DISPOSED -% OF TOTAL EQUITY SHARE CAPITAL OF TC","SHARES ACQUIRED / DISPOSED - TRANSACTION TYPE",'
           '"DATE OF CREDIT/DEBIT OF SHARES IN DEPOSITORY ACCOUNT1/TRANSFER OF PHYSICAL SHARES","BROADCASTE DATE AND TIME"\n')
    rows = ['"XYZ","Xyz Ltd","A","6.00","Sale of Shares - market","10-Jun-2026","12-Jun-2026 02:00"',
            '"XYZ","Xyz Ltd","A","1.00","Acquisition of shares - market","20-Jun-2026","22-Jun-2026 02:00"',
            '"XYZ","Xyz Ltd","B","5.00","Sale of Shares - offmarket","20-Jun-2026","22-Jun-2026 02:00"',
            '"XYZ","Xyz Ltd","C","2.00","Sale of Shares - Pledge Invocation","01-Jul-2026","02-Jul-2026 02:00"',
            '"XYZ","Xyz Ltd","A","9.00","Sale of Shares - market","10-Jun-2024","12-Jun-2024 02:00"']   # too old
    (tmp_path / "t.csv").write_text(hdr + "\n".join(rows) + "\n", encoding="utf-8")
    trades = fx.load_promoter_trades(tmp_path)
    summ = fx.promoter_trade_summary(trades, "2026-12-01")["XYZ"]
    assert (summ["sold_pct"], summ["bought_pct"], summ["net_sold_pct"], summ["pledge_invoked_pct"]) == (6.0, 1.0, 5.0, 2.0)
    pts, det, reasons = factor_promoter(None, None, 15, CFG, summ, peak_date="2026-06-01")
    assert det["selling_pp"] == 7.0
    texts = [t for _, t in reasons]
    assert any("Promoters sold 5.0% of the company on the market (Jun 2026), around the price peak" == t for t in texts)
    assert any("pledged promoter shares" in t for t in texts)
    far = factor_promoter(None, None, 15, CFG, summ, peak_date="2023-01-01")[0]
    assert pts > far > 0                                                    # selling near the peak counts more


def test_one_row_per_day_prefers_eq_series():
    d = pd.Timestamp("2024-01-02")
    p = pd.DataFrame([{"symbol": "X", "series": "BE", "close": 1, "date": d},
                      {"symbol": "X", "series": "EQ", "close": 2, "date": d}])
    assert one_row_per_day(p)["close"].tolist() == [2]


def _market(n_stocks=100, n_days=300):
    days = _calendar(n_days)
    frames = []
    for k in range(n_stocks):
        bands = {i: "H" for i in range(n_days - 2 * k - 1, n_days, 2)} if k < 30 else {}
        frames.append(_panel(days, closes=[10.5 if i % 2 else 10.0 for i in range(n_days)], symbol=f"S{k:03d}", bands=bands))
    return days, pd.concat(frames, ignore_index=True)


def test_levels_are_relative_with_minimum_scores():
    days, panel = _market()
    results, meta = analyze_all(panel, {}, {}, CFG, detail=False)
    by = {lv: [r for r in results if r["risk_label"] == lv] for lv in ("CRITICAL", "HIGH", "MEDIUM", "LOW")}
    assert len(results) == 100 and [r["rank"] for r in sorted(results, key=lambda r: r["rank"])] == list(range(1, 101))
    assert len(by["CRITICAL"]) <= 2 and len(by["CRITICAL"]) + len(by["HIGH"]) <= 10
    assert all(r["risk_score"] >= CFG["levels"]["critical_min_score"] for r in by["CRITICAL"])
    assert all(r["risk_score"] < CFG["levels"]["medium_min_score"] or r["rank"] > 30 for r in by["LOW"])
    top = min(results, key=lambda r: r["rank"])
    assert top["symbol"] in ("S028", "S029") and top["reasons"]           # rounded scores can tie
    assert max(results, key=lambda r: r["factors"]["circuits"])["symbol"] == "S029"   # most circuits scores highest


def test_analyze_all_skips_inactive_and_short_history():
    days = _calendar(80)
    active = _panel(days, bands={10: "H", 11: "H"})
    gone = _panel(days[:40], symbol="OLD")
    young = _panel(days[-20:], symbol="NEW")
    results, meta = analyze_all(pd.concat([active, gone, young]), {"ABC": "Abc Ltd"}, {"ABC": 72.0}, CFG)
    by = {r["symbol"]: r for r in results}
    assert set(by) == {"ABC", "NEW"} and "error" in by["NEW"]
    abc = by["ABC"]
    assert abc["company"] == "Abc Ltd" and "promoter" not in abc["factors"]
    assert abc["promoter_notes"] == ["Promoters hold 72.0%, leaving a small free float"]    # shown, not scored
    assert abc["circuit_analysis"]["max_streak"] == 2
    assert meta["as_of"] == str(days[-1].date())


def test_price_vs_fundamentals(tmp_path):
    p = tmp_path / "f.csv"
    p.write_text("Name,NSE Code,Sales,Price to Earning,Industry PE,EPS,Price to book value,Profit growth 3Years,"
                 "YOY Quarterly profit growth,Cash from operations to net profit,Market Capitalization,Promoter holding\n"
                 "Hype Ltd,HYPE,0.4,,25,-1.2,20,-30,-50,,900,72\n"
                 "Solid Ltd,SOLID,5000,18,22,40,3,15,10,1.1,9000,50\n")
    table = load_fundamentals_table(p)
    assert table["HYPE"]["sales"] == 0.4 and table["SOLID"]["pe"] == 18
    pts, _, reasons = factor_fundamentals(table["HYPE"], 900.0, 1.5, 10)
    texts = " | ".join(t for _, t in reasons)
    assert pts == 8 and "Almost no sales" in texts and "loss-making" in texts and "book value" in texts
    assert factor_fundamentals(table["SOLID"], 9000.0, 0.1, 10)[0] == 0
    assert factor_fundamentals(None, 100.0, 2.0, 10)[0] == 0
    assert load_fundamentals(p) == {"HYPE": 72.0, "SOLID": 50.0}


def _zip(name, text):
    import io, zipfile
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name, text)
    return b.getvalue()


def test_isin_from_both_bhavcopy_formats():
    udiff = _zip("BhavCopy.csv", "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,ClsPric\n"
                                 "2026-12-01,2026-12-01,CM,NSE,STK,1,INE144J01027,20MICRONS,EQ,180\n"
                                 "2026-12-01,2026-12-01,CM,NSE,STK,2,IN0020200104,SGBJUN28,GB,12500\n")
    old = _zip("cm04JAN2021bhav.csv", "SYMBOL,SERIES,OPEN,CLOSE,TIMESTAMP,TOTALTRADES,ISIN,\n"
                                      "20MICRONS,EQ,40.55,39.8,04-JAN-2021,1314,INE144J01027,\n")
    assert nse.parse_isin_bhavcopy(udiff).values.tolist() == [["20MICRONS", "EQ", "INE144J01027"]]
    assert nse.parse_isin_bhavcopy(old).values.tolist() == [["20MICRONS", "EQ", "INE144J01027"]]
    assert nse.isin_bhavcopy_path(date(2024, 7, 8)).endswith("BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip")
    assert nse.isin_bhavcopy_path(date(2021, 1, 4)) == "/content/historical/EQUITIES/2021/JAN/cm04JAN2021bhav.csv.zip"


def test_symbol_changes_linked_by_isin(tmp_path):
    path = tmp_path / "isin.csv"
    pairs = lambda rows: pd.DataFrame(rows, columns=["symbol", "isin"])
    # OLDNAME renamed to NEWNAME (same ISIN); SPLITCO changed ISIN after a split (same symbol);
    # TWIN1/TWIN2 share an ISIN but traded side by side (not a rename).
    for d in _calendar(40, date(2025, 1, 1))[:20]:
        nse.update_isin_map(d.date(), pairs([("OLDNAME", "INE000A01011"), ("SPLITCO", "INE000B01011"),
                                             ("TWIN1", "INE000C01011"), ("TWIN2", "INE000C01011")]), path)
    for d in _calendar(40, date(2025, 1, 1))[20:]:
        nse.update_isin_map(d.date(), pairs([("NEWNAME", "INE000A01011"), ("SPLITCO", "INE000B01029"),
                                             ("TWIN1", "INE000C01011"), ("TWIN2", "INE000C01011")]), path)
    m = nse.load_isin_map(path)
    aliases, former = nse.symbol_aliases(m)
    assert aliases == {"OLDNAME": "NEWNAME"} and former == {"NEWNAME": ["OLDNAME"]}
    assert nse.current_isin(m)["SPLITCO"] == "INE000B01029"


def test_fundamentals_found_by_isin_after_symbol_change(tmp_path):
    p = tmp_path / "f.csv"
    p.write_text("Name,NSE Code,ISIN Code,Sales,Market Capitalization\nRenamed Ltd,OLDNAME,INE000A01011,0.2,500\n")
    days = _calendar(80)
    panel = _panel(days, symbol="NEWNAME")
    results, _ = analyze_all(panel, {}, {}, CFG, fundamentals_table=load_fundamentals_table(p),
                             isins={"NEWNAME": "INE000A01011"}, former_symbols={"NEWNAME": ["OLDNAME"]})
    r = results[0]
    assert r["isin"] == "INE000A01011" and r["former_symbols"] == ["OLDNAME"]
    assert r["fundamentals"]["sales"] == 0.2 and r["factors"]["fundamentals"] > 0


def test_bse_bhavcopy_both_formats_and_delivery():
    from scanner import bse
    udiff = ("TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,"
             "FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,"
             "TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd\n"
             "2026-12-01,2026-12-01,CM,BSE,STK,500002,INE117A01022,ABB,A,,,,,ABB INDIA LIMITED,7255,7390,7250,7315,7315,7255,,7339,,,11540,84613561,1410\n"
             "2026-12-01,2026-12-01,CM,BSE,STK,543210,INE999Z01011,TINYCO,XT,,,,,TINY CO LTD,10,10.5,10,10.5,10.5,10,,10.5,,,500,5250,7\n"
             "2026-12-01,2026-12-01,CM,BSE,STK,975000,INE111A07011,SOMEBOND,F,,,,,SOME NCD,100,100,100,100,100,100,,100,,,1,100,1\n").encode()
    b, d = bse.parse_bhav(udiff)
    assert d == date(2026, 12, 1) and list(b["code"]) == ["500002", "543210"]        # NCD (ISIN type 07) dropped
    old = _zip("EQ_ISINCODE_040122.CSV", "SC_CODE,SC_NAME,SC_GROUP,SC_TYPE,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,NO_TRADES,"
               "NO_OF_SHRS,NET_TURNOV,TDCLOINDI,ISIN_CODE,TRADING_DATE,FILLER2,FILLER3\n"
               "500002,ABB LTD.    ,A ,Q,2220.10,2236.75,2190.00,2219.70,2213.50,2202.70,2111,12662,28037583.00,,INE117A01022,04-Jan-22,,\n")
    b2, d2 = bse.parse_bhav(old)
    assert d2 == date(2022, 1, 4) and b2.loc[0, "name"] == "ABB LTD." and b2.loc[0, "volume"] == 12662
    deliv = _zip("SCBSEALL0112.TXT", "DATE|SCRIP CODE|DELIVERY QTY|DELIVERY VAL|DAY'S VOLUME|DAY'S TURNOVER|DELV. PER.\n"
                 "01122026|543210|0000000000000400|0|0000000000000500|0|080.00\n")
    dv = bse.parse_delivery(deliv)
    day = bse.combine_day(b, dv, nse_isins={"INE117A01022"})                       # ABB also trades on NSE
    assert list(day["symbol"]) == ["BSE:543210"]
    row = day.iloc[0]
    assert row["deliv_pct"] == 80.0 and row["band"] == "H" and row["series"] == "XT"     # +5% close at high


def test_bse_circuit_detection():
    from scanner import bse
    day = pd.DataFrame({"prev_close": [100, 100, 100, 100, 2.0], "close": [120, 80, 104, 110, 2.10],
                        "high": [120, 101, 106, 110, 2.10], "low": [99, 80, 99, 100, 2.0]})
    assert list(bse.detect_circuits(day)) == ["H", "L", "", "H", "H"]   # 20% up, 20% down, normal, 10% up, 5% up


def test_bse_only_split_detected_from_price_band():
    days = _calendar(60)
    g = _panel(days, closes=[100.0] * 30 + [10.0] * 30, symbol="BSE:TINYCO", mcap=False)   # 1:10 split
    a = adjust_prices(g)
    assert a.attrs["corporate_actions"][0]["factor"] == pytest.approx(0.1)
    assert a["adj_close"].iloc[0] == pytest.approx(10)
    nse_stock = adjust_prices(_panel(days, closes=[100.0] * 30 + [10.0] * 30, mcap=False))
    assert nse_stock.attrs["corporate_actions"] == []                     # NSE rule unchanged


def test_fundamentals_by_bse_code(tmp_path):
    p = tmp_path / "f.csv"
    p.write_text("Name,BSE Code,NSE Code,ISIN Code,Sales,Market Capitalization\nTiny Co,543210,,,0.3,60\n")
    days = _calendar(80)
    results, _ = analyze_all(_panel(days, symbol="BSE:TINYCO", mcap=False), {}, {}, CFG,
                             fundamentals_table=load_fundamentals_table(p), bse_codes={"BSE:TINYCO": "543210"})
    r = results[0]
    assert r["fundamentals"]["sales"] == 0.3 and r["current_mcap_cr"] == 60.0       # market cap from the file
    assert any("Micro-cap" in x["text"] for x in r["reasons"])


def test_fundamentals_symbol_normalisation(tmp_path):
    p = tmp_path / "fund.csv"
    p.write_text("NSE Code,Promoter holding\nabc-EQ,74.5\nXYZ,\n")
    assert load_fundamentals(p) == {"ABC": 74.5}


def test_upgrade_adds_volume_to_old_day_files(tmp_path):
    d = date(2026, 11, 30)
    old = nse.parse_bhavdata((FX / "sec_bhavdata_full_30112026.csv").read_bytes())
    v1 = old.assign(band="", mcap_cr=float("nan"))[["symbol", "series", "close", "high", "low", "deliv_pct", "mcap_cr", "band"]]
    nse.write_day(d, v1, root=tmp_path)                                   # a file saved before v2
    assert nse.needs_upgrade(d, tmp_path)
    assert pd.isna(nse.read_day(d, tmp_path)["volume"]).all()
    n = nse.upgrade_day(d, old, root=tmp_path)
    assert n == 5 and not nse.needs_upgrade(d, tmp_path)
    back = nse.read_day(d, tmp_path).set_index("symbol")
    assert back.loc["20MICRONS", "volume"] == 43393 and back.loc["20MICRONS", "prev_close"] == 178.83


# ── full build ──────────────────────────────────────────────────────────

def test_build_writes_site_data_changes_and_excel(tmp_path, monkeypatch):
    import build
    store = tmp_path / "daily"
    days, panel = _market(n_stocks=60, n_days=120)
    panel = pd.concat([panel, _panel(days, symbol="M&M")])
    for d, g in panel.groupby("date"):
        nse.write_day(d.date(), g.drop(columns="date"), root=store)
    monkeypatch.setattr(nse.stored_days, "__defaults__", (store,))
    monkeypatch.setattr(nse.load_days, "__defaults__", (store,))
    monkeypatch.setattr(nse.read_day, "__defaults__", (store,))
    monkeypatch.setattr(nse.load_names, "__defaults__", (tmp_path / "names.json",))
    monkeypatch.setattr(build, "API", tmp_path / "api")
    monkeypatch.setattr(build, "SCORES", tmp_path / "scores")
    monkeypatch.setattr(build, "FUNDAMENTALS", tmp_path / "none.csv")
    for name in ("SHAREHOLDING_DIR", "PROMOTER_TRADES_DIR", "SURVEILLANCE_DIR"):
        monkeypatch.setattr(fx, name, tmp_path / name.lower())
    monkeypatch.setattr(fx, "EQUITY_LIST", tmp_path / "equity_list.csv")
    monkeypatch.setattr(nse, "CORP_ACTIONS", tmp_path / "ca.csv")
    monkeypatch.setattr(nse, "ISIN_MAP", tmp_path / "isin_map.csv")
    from scanner import bse
    monkeypatch.setattr(bse, "BSE_DAILY", tmp_path / "bse_daily")
    monkeypatch.setattr(bse, "BSE_SCRIPS", tmp_path / "bse_scrips.csv")
    assert build.main() == 0
    api = tmp_path / "api"
    scores = json.loads((api / "scores.json").read_text())
    assert scores[0]["rank"] == 1 and scores[0]["reasons"]
    assert (api / "stocks" / "M_M.json").exists()
    meta = json.loads((api / "meta.json").read_text())
    assert meta["stocks"] == 61 and meta["compared_with"] == str(days[-2].date())
    assert len(list((tmp_path / "scores").glob("*.csv.gz"))) == 2          # yesterday (computed) + today
    wb = load_workbook(api / "exports" / "pump_dump_report.xlsx")
    assert wb["Summary"].cell(3, 2).value == scores[0]["symbol"]
    assert (api / "exports" / "scores.csv").read_text().startswith("rank,symbol,")
