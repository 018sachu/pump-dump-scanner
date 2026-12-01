"""
NSE/BSE Pump & Dump Scanner v19.8 (Final Clean Version)
=======================================================
Complete, self-contained script with 40/40/20 scoring,
5-year analysis, charts, UI thresholds, and clean formatting.
"""

import os
import sys
import sqlite3
import threading
import traceback
import datetime
import time
import queue
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

try:
    import pandas as pd
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    from openpyxl.chart import LineChart, Reference
    from kiteconnect import KiteConnect
except ImportError as e:
    KiteConnect = None
    missing_lib = str(e).split("'")[1] if "'" in str(e) else "a required library"
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror(
        "Missing Library", 
        f"The library '{missing_lib}' is not installed.\n"
        "Please run:\n"
        "pip install pandas openpyxl kiteconnect"
    )
    sys.exit()

# ═══════════════════════════════════════════════════════════════════════
#  CONSTANTS & CORE HELPERS
# ═══════════════════════════════════════════════════════════════════════
LOOKBACK_YEARS = 5
MIN_TRADING_DAYS = 60

def get_kite(api_key: str, access_token: str):
    if KiteConnect is None: 
        raise RuntimeError("kiteconnect not installed.")
    kite = KiteConnect(api_key=api_key)
    kite.set_access_token(access_token)
    return kite

def resolve_instruments(kite, symbols: list, exchange: str) -> dict:
    all_inst = kite.instruments(exchange)
    inst_df = pd.DataFrame(all_inst)
    inst_df["tradingsymbol"] = inst_df["tradingsymbol"].str.upper().str.strip()
    sym_upper = [s.upper().strip() for s in symbols]
    filtered = inst_df[inst_df["tradingsymbol"].isin(sym_upper)].sort_values("segment")
    
    result = {}
    for _, row in filtered.iterrows():
        sym = row["tradingsymbol"]
        if sym not in result:
            result[sym] = {
                "token": int(row["instrument_token"]), 
                "name": str(row.get("name", "") or "")
            }
    return result

def fetch_daily_history(kite, instrument_token: int, to_date: datetime.date, years: int, log_fn=None) -> pd.DataFrame:
    from_date = to_date - datetime.timedelta(days=int(years * 365.25) + 5)
    all_data = []
    current_from = from_date
    
    while current_from < to_date:
        current_to = min(current_from + datetime.timedelta(days=365), to_date)
        try:
            data = kite.historical_data(instrument_token, current_from, current_to, interval="day")
            if data: 
                all_data.extend(data)
            time.sleep(0.4)
        except Exception as e:
            # Auth/permission errors will fail for every chunk and every symbol -
            # stop immediately instead of logging the same failure hundreds of times.
            if type(e).__name__ in ("TokenException", "PermissionException"):
                raise
            # Surface the real reason a chunk failed (rate limit, permission,
            # invalid range, etc.) instead of silently discarding it - a swallowed
            # error here is indistinguishable from "this stock has no older data".
            if log_fn:
                log_fn(f"      [WARN] chunk {current_from}→{current_to} failed: {e}")
        current_from = current_to + datetime.timedelta(days=1)
        
    if not all_data: 
        return pd.DataFrame()
        
    df = pd.DataFrame(all_data).drop_duplicates(subset=['date'])
    df["date"] = pd.to_datetime(df["date"]).dt.normalize()
    df = df.sort_values("date").reset_index(drop=True)
    return df.dropna(subset=["close", "volume"]).reset_index(drop=True)

# ═══════════════════════════════════════════════════════════════════════
#  DATABASE & FILE PARSING HELPERS
# ═══════════════════════════════════════════════════════════════════════
def get_db_universe_from_mcap(conn: sqlite3.Connection, mcap_max_cr: float = None) -> tuple:
    latest_date = conn.execute("SELECT MAX(date) FROM mcap_daily").fetchone()[0]
    if not latest_date: 
        return pd.DataFrame(columns=["tradingsymbol", "company", "mcap_cr"]), None
        
    q = "SELECT symbol, security_name, mcap_rs FROM mcap_daily WHERE date = ? AND series = 'EQ'"
    df = pd.read_sql_query(q, conn, params=(latest_date,))
    df["mcap_cr"] = df["mcap_rs"] / 1e7
    
    if mcap_max_cr: 
        df = df[df["mcap_cr"] <= mcap_max_cr]
        
    df = df.rename(columns={"symbol": "tradingsymbol", "security_name": "company"})
    return df[["tradingsymbol", "company", "mcap_cr"]].drop_duplicates(subset=["tradingsymbol"]), latest_date

def build_universe_from_mcap(mcap_path: str, bhav_path: str, mcap_max_cr: float) -> tuple:
    mcap_df = pd.read_csv(mcap_path)
    mcap_df.columns = [c.strip().lower() for c in mcap_df.columns]
    mcap_df["isin"] = mcap_df["isin"].astype(str).str.strip().str.upper()
    mcap_df["mcap"] = pd.to_numeric(mcap_df["mcap"], errors="coerce")
    
    bhav_df = pd.read_csv(bhav_path)
    bhav_df.columns = [c.strip().upper() for c in bhav_df.columns]
    symbol_col = next((c for c in bhav_df.columns if c in ("SYMBOL", "TCKRSYMB")), "SYMBOL")
    isin_col = next((c for c in bhav_df.columns if c in ("ISIN", "ISIN_CODE")), "ISIN")
    
    bhav_df = bhav_df[[symbol_col, isin_col]].rename(columns={symbol_col: "tradingsymbol", isin_col: "isin"})
    bhav_df["isin"] = bhav_df["isin"].astype(str).str.strip().str.upper()
    bhav_df["tradingsymbol"] = bhav_df["tradingsymbol"].astype(str).str.strip().str.upper()
    
    merged = mcap_df.merge(bhav_df, on="isin", how="left").rename(columns={"mcap": "mcap_cr"})
    if "company" not in merged.columns:
        merged["company"] = ""
    if mcap_max_cr: 
        merged = merged[merged["mcap_cr"] <= mcap_max_cr]
        
    merged = merged.dropna(subset=["tradingsymbol"]).drop_duplicates(subset=["tradingsymbol"])
    return merged[["tradingsymbol", "company", "isin", "mcap_cr"]], 0

def _normalize_symbol(sym: str) -> str:
    """Strip common NSE/BSE series suffixes and whitespace so symbols from
    different sources (Kite tradingsymbol vs a fundamentals CSV) actually match."""
    s = str(sym).strip().upper()
    for suffix in ("-EQ", "-BE", "-SM", "-ST", "-BZ", "-BL"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
    return s.strip()

def load_fundamentals_file(path: str) -> dict:
    df = pd.read_csv(path)
    df.columns = [c.strip() for c in df.columns]
    col_map = {c.lower().strip(): c for c in df.columns}
    
    def find_col(*cands): 
        return next((col_map[c] for c in cands if c in col_map), None)
        
    sym_col = find_col("nse code", "nse symbol", "symbol")
    promoter_col = find_col("promoter holding", "promoter holding %")
    
    if not sym_col or not promoter_col: 
        raise ValueError("Fundamentals CSV needs Symbol and Promoter holding columns.")
        
    df[sym_col] = df[sym_col].apply(_normalize_symbol)
    df[promoter_col] = pd.to_numeric(df[promoter_col], errors="coerce")
    df = df.dropna(subset=[sym_col, promoter_col]).drop_duplicates(subset=[sym_col])
    
    return {row[sym_col]: {"promoter_holding_pct": float(row[promoter_col])} for _, row in df.iterrows()}

# ═══════════════════════════════════════════════════════════════════════
#  40/40/20 SCORING LOGIC
# ═══════════════════════════════════════════════════════════════════════
def compute_risk_score(mcap_analysis: dict, circuit_analysis: dict, fund_info: dict, current_mcap_cr: float, mcap_var_threshold: float) -> dict:
    mcap_score, circ_score, promoter_score = 0, 0, 0
    mcap_var_pct = 0

    if mcap_analysis and not mcap_analysis.get("error"):
        peak = mcap_analysis.get("overall_peak_mcap")
        trough = mcap_analysis.get("overall_trough_mcap")
        if peak is not None and trough is not None and trough > 0:
            mcap_var_pct = ((peak - trough) / trough) * 100
            if mcap_var_threshold > 0:
                # Proportional credit: a stock at 90% of the threshold gets 90% of
                # the 40 points, instead of the old all-or-nothing cutoff that gave
                # 0 points to anything just under the threshold.
                mcap_score = min(40.0, (mcap_var_pct / mcap_var_threshold) * 40.0)
                mcap_score = max(0.0, mcap_score)

    if circuit_analysis and not circuit_analysis.get("error"):
        total_hits = circuit_analysis.get("total", 0)
        max_streak = circuit_analysis.get("max_streak", 0)
        # Full 40 only when BOTH total circuit hits >= 100 AND longest streak
        # >= 4 days. Short of that, each leg still earns proportional credit
        # (20 pts max each, split evenly) instead of dropping straight to 0 -
        # the two components naturally sum to 40 once both thresholds are met.
        total_component = min(20.0, (total_hits / 100) * 20.0)
        streak_component = min(20.0, (max_streak / 4) * 20.0)
        circ_score = total_component + streak_component
        circ_score = min(40.0, max(0.0, circ_score))
            
    # Promoter holding tiered scoring:
    #   70% <= holding <= 80%  -> 10 points
    #   holding > 80%          -> 20 points
    #   holding < 70% / N/A    -> 0 points
    promoter_holding = fund_info.get("promoter_holding_pct")
    if promoter_holding is not None:
        if promoter_holding > 80:
            promoter_score = 20
        elif promoter_holding >= 70:
            promoter_score = 10
        else:
            promoter_score = 0

    total_score = round(mcap_score + circ_score + promoter_score, 1)
    
    if total_score >= 70: label = "CRITICAL"
    elif total_score >= 45: label = "HIGH"
    elif total_score >= 25: label = "MEDIUM"
    else: label = "LOW"
    
    summary = (
        f"Score: {total_score}/100 ({label}). "
        f"Mcap Var: {round(mcap_score)}/40, "
        f"Circuits: {round(circ_score)}/40, "
        f"Promoter Holding: {round(promoter_score)}/20."
    )
    return {
        "risk_score": total_score, "risk_label": label, "summary_text": summary,
        "promoter_score": promoter_score,
    }

# ═══════════════════════════════════════════════════════════════════════
#  5-YEAR ANALYSIS & MAIN DATA COMPUTATION
# ═══════════════════════════════════════════════════════════════════════
def get_symbol_mcap_data_range(db_conn, symbol: str) -> dict:
    """Earliest/latest date this symbol actually has Mcap records for in the
    database, unbounded by the 5-year analysis window - i.e. 'since when has
    Mcap been captured for this stock'."""
    if not db_conn:
        return {}
    try:
        q = "SELECT MIN(date), MAX(date) FROM mcap_daily WHERE symbol = ? AND series = 'EQ'"
        row = db_conn.execute(q, (symbol,)).fetchone()
        if not row or not row[0]:
            return {}
        return {"first_date": row[0], "last_date": row[1]}
    except Exception:
        return {}

def get_global_mcap_data_start(db_conn):
    """Earliest date across the WHOLE mcap_daily table - when the database
    itself started capturing Mcap data."""
    if not db_conn:
        return None
    try:
        return db_conn.execute("SELECT MIN(date) FROM mcap_daily").fetchone()[0]
    except Exception:
        return None

def get_symbol_circuit_data_range(db_conn, symbol: str) -> dict:
    """Earliest/latest date this symbol actually has circuit_hits records for
    in the database, unbounded by the 5-year analysis window - i.e. 'since
    when has circuit data been captured for this stock'."""
    if not db_conn:
        return {}
    try:
        q = "SELECT MIN(date), MAX(date) FROM circuit_hits WHERE symbol = ?"
        row = db_conn.execute(q, (symbol,)).fetchone()
        if not row or not row[0]:
            return {}
        return {"first_date": row[0], "last_date": row[1]}
    except Exception:
        return {}

def get_global_circuit_data_start(db_conn):
    """Earliest date across the WHOLE circuit_hits table - when the database
    itself started capturing circuit data."""
    if not db_conn:
        return None
    try:
        return db_conn.execute("SELECT MIN(date) FROM circuit_hits").fetchone()[0]
    except Exception:
        return None

def get_global_circuit_data_end(db_conn):
    """Latest date across the WHOLE circuit_hits table."""
    if not db_conn:
        return None
    try:
        return db_conn.execute("SELECT MAX(date) FROM circuit_hits").fetchone()[0]
    except Exception:
        return None

def analyze_mcap_history(db_conn, symbol: str, date_from: str, date_to: str) -> dict:
    if not db_conn: return {"error": "No PR History DB"}
    try:
        q = ("SELECT date, mcap_rs FROM mcap_daily WHERE symbol = ? AND date BETWEEN ? AND ? "
             "AND series = 'EQ' ORDER BY date")
        df = pd.read_sql_query(q, db_conn, params=(symbol, date_from, date_to))
        df["mcap_cr"] = pd.to_numeric(df["mcap_rs"], errors='coerce') / 1e7
        df["date"] = pd.to_datetime(df["date"], errors='coerce')
        df = df.dropna(subset=["mcap_cr", "date"]).sort_values("date").reset_index(drop=True)
        
        if len(df) < 20: 
            return {"error": "Not enough Mcap data"}
        
        peak_row = df.loc[df["mcap_cr"].idxmax()]
        trough_row = df.loc[df["mcap_cr"].idxmin()]
        current_row = df.iloc[-1]
        
        peak_val = peak_row['mcap_cr']
        trough_val = trough_row['mcap_cr']
        current_val = current_row['mcap_cr']
        
        var_pct = ((peak_val - trough_val) / trough_val) * 100 if trough_val > 0 else 0
        peak_change = ((current_val - peak_val) / peak_val) * 100 if peak_val > 0 else 0
        trough_change = ((current_val - trough_val) / trough_val) * 100 if trough_val > 0 else 0
        
        df['year'] = df['date'].dt.year
        yearly_stats = df.groupby('year')['mcap_cr'].agg(['idxmax', 'idxmin'])
        
        yearly_results = []
        for y, s in yearly_stats.iterrows():
            yearly_results.append({
                "year": y, 
                "peak_mcap": round(df.loc[s['idxmax']]['mcap_cr'], 2),
                "peak_date": str(df.loc[s['idxmax']]['date'].date()),
                "trough_mcap": round(df.loc[s['idxmin']]['mcap_cr'], 2),
                "trough_date": str(df.loc[s['idxmin']]['date'].date())
            })
            
        return {
            "current_mcap_cr": round(current_val, 2), 
            "current_date": str(current_row['date'].date()),
            "overall_peak_mcap": round(peak_val, 2), 
            "peak_date": str(peak_row['date'].date()),
            "overall_trough_mcap": round(trough_val, 2), 
            "trough_date": str(trough_row['date'].date()),
            "mcap_var_pct": round(var_pct, 1), 
            "peak_change_pct": round(peak_change, 1), 
            "trough_change_pct": round(trough_change, 1),
            "yearly_mcap": sorted(yearly_results, key=lambda x: x['year'], reverse=True)
        }
    except Exception as e: 
        return {"error": str(e)}

def analyze_circuit_history(db_conn, symbol, date_from, date_to, trading_days=None):
    """Count circuit hits and the longest run of same-direction hits.

    trading_days: optional sorted list of datetime.date the stock actually
    traded (taken from the Kite price history). When given, a streak continues
    only if the next hit is on the very next trading day, so holidays don't
    break a streak and a gap of one trading day (e.g. Mon -> Wed) does.
    Without it, the old "within 3 calendar days" rule is used."""
    if not db_conn: return {"error": "No PR DB"}
    try:
        q = "SELECT date, hi_lo_flag FROM circuit_hits WHERE symbol = ? AND date BETWEEN ? AND ? ORDER BY date"
        df = pd.read_sql_query(q, db_conn, params=(symbol, date_from, date_to))
        if df.empty: 
            return {"total": 0, "upper": 0, "lower": 0, "max_streak": 0,
                    "first_circuit_date": None, "last_circuit_date": None}

        # First/last dates the scrip actually hit a circuit within the scanned
        # window - purely informational, does not feed into scoring.
        first_circuit_date = str(df['date'].iloc[0])[:10]
        last_circuit_date = str(df['date'].iloc[-1])[:10]

        counts = df['hi_lo_flag'].value_counts().to_dict()
        max_streak, cur_streak = 0, 0
        max_streak_type, prev_date, prev_type = None, None, None
        day_index = {d: i for i, d in enumerate(trading_days)} if trading_days else {}
        
        def _is_next_day(prev, cur):
            if prev in day_index and cur in day_index:
                return day_index[cur] - day_index[prev] == 1
            return (cur - prev).days <= 3
        
        for _, row in df.iterrows():
            d = pd.Timestamp(row['date']).date()
            flag = row['hi_lo_flag']
            
            if prev_date and flag == prev_type and _is_next_day(prev_date, d):
                cur_streak += 1
            else:
                cur_streak = 1
                
            if cur_streak > max_streak: 
                max_streak = cur_streak
                max_streak_type = flag
                
            prev_date, prev_type = d, flag
            
        streak_label = "Upper" if max_streak_type == "H" else "Lower" if max_streak_type else "N/A"
        return {
            "total": len(df), "upper": counts.get("H", 0), "lower": counts.get("L", 0), 
            "max_streak": max_streak, "max_streak_type": streak_label,
            "first_circuit_date": first_circuit_date, "last_circuit_date": last_circuit_date
        }
    except Exception as e: 
        return {"error": str(e)}

def analyze_price_history(df: pd.DataFrame) -> dict:
    if df is None or df.empty: return {"error": "No price data"}
    
    df_copy = df.copy()
    df_copy["date"] = pd.to_datetime(df_copy["date"])
    overall_high_row = df_copy.loc[df_copy["high"].idxmax()]
    overall_low_row = df_copy.loc[df_copy["low"].idxmin()]
    
    df_copy['year'] = df_copy['date'].dt.year
    yearly_highs = df_copy.groupby('year')['high'].idxmax()
    yearly_lows = df_copy.groupby('year')['low'].idxmin()
    
    yearly_results = []
    for year in sorted(df_copy['year'].unique(), reverse=True):
        high_row = df_copy.loc[yearly_highs[year]]
        low_row = df_copy.loc[yearly_lows[year]]
        var_pct = ((high_row['high'] - low_row['low']) / low_row['low'] * 100) if low_row['low'] > 0 else 0
        yearly_results.append({
            "year": year, 
            "high": round(high_row['high'], 2), 
            "high_date": str(high_row['date'].date()),
            "low": round(low_row['low'], 2), 
            "low_date": str(low_row['date'].date()), 
            "var_pct": round(var_pct, 1)
        })
        
    overall_var_pct = ((overall_high_row['high'] - overall_low_row['low']) / overall_low_row['low'] * 100) if overall_low_row['low'] > 0 else 0
    return {
        "overall_high": round(overall_high_row['high'], 2), 
        "overall_high_date": str(overall_high_row['date'].date()),
        "overall_low": round(overall_low_row['low'], 2), 
        "overall_low_date": str(overall_low_row['date'].date()),
        "overall_var_pct": round(overall_var_pct, 1), 
        "yearly_prices": yearly_results
    }

def analyze_delivery_history(deliv_conn, symbol, date_from, date_to):
    if not deliv_conn: return {"error": "No Delivery DB", "latest_year_avg": None}
    try:
        # Filter dates in pandas, not SQL: NSE bhavcopies store DATE1 as e.g.
        # "01-Jan-2024", which a text BETWEEN '2021-..' AND '2026-..' never matches.
        q = "SELECT DATE1, DELIV_PER FROM bhav WHERE SYMBOL=? AND DELIV_PER IS NOT NULL"
        df = pd.read_sql_query(q, deliv_conn, params=(symbol,))
        df["DATE1"] = pd.to_datetime(df["DATE1"].astype(str).str.strip(), errors='coerce')
        df["DELIV_PER"] = pd.to_numeric(df["DELIV_PER"], errors='coerce')
        df = df.dropna(subset=["DATE1", "DELIV_PER"])
        df = df[(df["DATE1"] >= pd.Timestamp(date_from)) & (df["DATE1"] <= pd.Timestamp(date_to))]
        if df.empty: 
            return {"error": "No data", "latest_year_avg": None}
            
        df['year'] = df['DATE1'].dt.year
        yearly_avg = df.groupby('year')['DELIV_PER'].mean().round(2)
        
        return {
            "yearly_avg": [{"year": y, "avg_deliv_pct": a} for y, a in sorted(yearly_avg.items(), reverse=True)],
            "latest_year_avg": float(yearly_avg.iloc[-1]) if not yearly_avg.empty else None
        }
    except Exception as e: 
        return {"error": str(e), "latest_year_avg": None}

def compute_all_signals(df: pd.DataFrame, symbol: str, company: str, db_conn, deliv_conn, fund_lookup, mcap_var_threshold: float) -> dict:
    date_from = str(df['date'].iloc[0].date())
    date_to = str(df['date'].iloc[-1].date())
    fund_info = fund_lookup.get(_normalize_symbol(symbol), {})
    
    mcap_analysis = analyze_mcap_history(db_conn, symbol, date_from, date_to)
    trading_days = sorted({ts.date() for ts in df['date']})
    circuit_analysis = analyze_circuit_history(db_conn, symbol, date_from, date_to, trading_days)
    delivery_analysis = analyze_delivery_history(deliv_conn, symbol, date_from, date_to)
    mcap_data_range = get_symbol_mcap_data_range(db_conn, symbol)
    circuit_data_range = get_symbol_circuit_data_range(db_conn, symbol)
    
    risk_score = compute_risk_score(mcap_analysis, circuit_analysis, fund_info, mcap_analysis.get("current_mcap_cr"), mcap_var_threshold)
    
    return {
        "symbol": symbol, "company": company, "last_close": round(df['close'].iloc[-1], 2),
        "current_mcap_cr": mcap_analysis.get("current_mcap_cr"), 
        "date_from": date_from, "date_to": date_to,
        "promoter_holding": fund_info.get("promoter_holding_pct"),
        **risk_score, 
        "mcap_analysis": mcap_analysis, 
        "circuit_analysis": circuit_analysis,
        "price_analysis": analyze_price_history(df), 
        "delivery_analysis": delivery_analysis,
        "mcap_data_range": mcap_data_range,
        "circuit_data_range": circuit_data_range
    }

# ═══════════════════════════════════════════════════════════════════════
#  EXCEL REPORTING (with Charts)
# ═══════════════════════════════════════════════════════════════════════
def write_structured_excel(results: list, out_path: str, global_mcap_start=None, global_circuit_start=None, global_circuit_end=None):
    wb = Workbook()
    h_fill = PatternFill("solid", start_color="1F4E79")
    h_font = Font(bold=True, color="FFFFFF")
    RISK_FILLS = {"CRITICAL": "F4A6A6", "HIGH": "FBD9A0", "MEDIUM": "FFF3B0", "LOW": "C6E8C6"}
    
    sorted_results = sorted([r for r in results if r.get('risk_score') is not None], key=lambda x: x['risk_score'], reverse=True)
    
    # --- Summary Sheet ---
    ws_summary = wb.active
    ws_summary.title = "Summary"
    
    if sorted_results:
        scan_period = f"Scan Period: {sorted_results[0].get('date_from')} to {sorted_results[0].get('date_to')}"
        ws_summary.cell(1, 1, scan_period).font = Font(bold=True, italic=True)
        
    summary_cols = [
        ("Symbol", "symbol", 14), ("Company", "company", 25), 
        ("Risk Score", "risk_score", 12), ("Risk Level", "risk_label", 12),
        ("Summary", "summary_text", 75), ("Last Close", "last_close", 12), 
        ("Current Mcap (Cr)", "current_mcap_cr", 15),
        ("5Y Mcap High", "mcap_analysis.overall_peak_mcap", 14), 
        ("5Y Mcap Low", "mcap_analysis.overall_trough_mcap", 14),
        ("Mcap Variation %", "mcap_analysis.mcap_var_pct", 16),
        ("5Y High", "price_analysis.overall_high", 12), 
        ("5Y High Date", "price_analysis.overall_high_date", 14),
        ("5Y Low", "price_analysis.overall_low", 12),
        ("5Y Low Date", "price_analysis.overall_low_date", 14),
        ("5Y High/Low % Var", "price_analysis.overall_var_pct", 16), 
        ("5Y Total Circuits", "circuit_analysis.total", 15),
        ("Latest Yr Avg Delivery %", "delivery_analysis.latest_year_avg", 20),
        ("Promoter Holding %", "promoter_holding", 16)
    ]
    
    header_row = 2
    for c, (label, _, w) in enumerate(summary_cols, 1): 
        ws_summary.cell(header_row, c, label).fill = h_fill
        ws_summary.cell(header_row, c, label).font = h_font
        ws_summary.column_dimensions[get_column_letter(c)].width = w
        
    for r_idx, res in enumerate(sorted_results, header_row + 1):
        fill_color = RISK_FILLS.get(res.get("risk_label"))
        fill = PatternFill("solid", start_color=fill_color) if fill_color else None
        
        for c_idx, (_, key, _) in enumerate(summary_cols, 1):
            val = res
            for k in key.split('.'):
                if isinstance(val, dict): 
                    val = val.get(k)
                else: 
                    val = None
                    break
                    
            if not isinstance(val, (int, float, str, type(None))):
                val = str(val)
                
            cell = ws_summary.cell(r_idx, c_idx, val)
            if fill and key in ("risk_score", "risk_label"): 
                cell.fill = fill
            if key == "summary_text": 
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                
        ws_summary.row_dimensions[r_idx].height = 60
        
    ws_summary.freeze_panes = "A3"
    
    # --- Mcap Sheet (with Chart) ---
    ws_mcap = wb.create_sheet("Mcap")
    mcap_headers = [
        "Symbol", "Company", "Current Mcap (Cr)", "Current Date", "Peak Mcap (Cr)", "Peak Date", 
        "Trough Mcap (Cr)", "Trough Date", "Mcap Variation %", "Change from Peak %", "Change from Trough %"
    ]
    
    for c, h in enumerate(mcap_headers, 1): 
        ws_mcap.cell(1, c, h).fill = h_fill
        ws_mcap.cell(1, c, h).font = h_font
        
    chart_data_sheet = wb.create_sheet("_ChartData")
    chart_data_sheet.sheet_state = 'hidden'
    
    for r, res in enumerate(sorted_results, 2):
        d = res.get("mcap_analysis", {})
        if d.get("error"):
            # Still show the symbol + reason instead of leaving a blank row that
            # looks like the data went missing.
            ws_mcap.cell(r, 1, res.get('symbol'))
            ws_mcap.cell(r, 2, res.get('company'))
            ws_mcap.cell(r, 3, f"N/A - {d.get('error')}")
            continue
        
        row_data = [
            res.get('symbol'), res.get('company'), d.get('current_mcap_cr'), d.get('current_date'),
            d.get('overall_peak_mcap'), d.get('peak_date'), d.get('overall_trough_mcap'), d.get('trough_date'),
            d.get('mcap_var_pct'), d.get('peak_change_pct'), d.get('trough_change_pct')
        ]
        for c, val in enumerate(row_data, 1): 
            ws_mcap.cell(r, c, val)
            
        yearly_data = sorted(d.get("yearly_mcap", []), key=lambda x: x['year'])
        if len(yearly_data) >= 2:
            start_row = chart_data_sheet.max_row + 1
            chart_data_sheet.cell(start_row, 1, res.get('symbol'))
            chart_data_sheet.cell(start_row, 2, "Year")
            chart_data_sheet.cell(start_row, 3, "Peak Mcap")
            
            for i, yd in enumerate(yearly_data):
                chart_data_sheet.cell(start_row + i + 1, 2, yd['year'])
                chart_data_sheet.cell(start_row + i + 1, 3, yd['peak_mcap'])
                
            chart = LineChart()
            chart.title = f"{res.get('symbol')} - Yearly Mcap"
            chart.style = 13
            chart.y_axis.title = "Mcap (Cr)"
            chart.x_axis.title = "Year"
            
            data = Reference(chart_data_sheet, min_col=3, max_col=3, min_row=start_row, max_row=start_row + len(yearly_data))
            cats = Reference(chart_data_sheet, min_col=2, min_row=start_row + 1, max_row=start_row + len(yearly_data))
            chart.add_data(data, titles_from_data=True)
            chart.set_categories(cats)
            
            ws_mcap.add_chart(chart, f"M{r}")
            ws_mcap.row_dimensions[r].height = 150
            
    # --- Mcap Peak-Trough Dates Sheet ---
    ws_mcap_dates = wb.create_sheet("Mcap Peak-Trough Dates")

    all_first_dates = [r.get("mcap_data_range", {}).get("first_date")
                        for r in sorted_results if r.get("mcap_data_range", {}).get("first_date")]
    all_last_dates = [r.get("mcap_data_range", {}).get("last_date")
                       for r in sorted_results if r.get("mcap_data_range", {}).get("last_date")]
    # Prefer the true database-wide MIN(date) over mcap_daily (passed in as
    # global_mcap_start); it reflects the whole table, not just scanned symbols.
    db_start = global_mcap_start or (min(all_first_dates) if all_first_dates else "N/A")
    db_end = max(all_last_dates) if all_last_dates else "N/A"

    ws_mcap_dates.cell(1, 1, f"Mcap data has been captured in the database since: {db_start} (through {db_end})").font = Font(bold=True, italic=True)

    dates_headers = [
        "Symbol", "Company", "Highest Mcap Captured (Cr)", "Date of Highest Mcap",
        "Lowest Mcap Captured (Cr)", "Date of Lowest Mcap",
        "Mcap Data Captured From", "Mcap Data Captured To"
    ]
    dates_header_row = 2
    for c, h in enumerate(dates_headers, 1):
        ws_mcap_dates.cell(dates_header_row, c, h).fill = h_fill
        ws_mcap_dates.cell(dates_header_row, c, h).font = h_font

    for r, res in enumerate(sorted_results, dates_header_row + 1):
        d = res.get("mcap_analysis", {})
        rng = res.get("mcap_data_range", {})
        if d.get("error"):
            ws_mcap_dates.cell(r, 1, res.get('symbol'))
            ws_mcap_dates.cell(r, 2, res.get('company'))
            ws_mcap_dates.cell(r, 3, f"N/A - {d.get('error')}")
            continue

        row_data = [
            res.get('symbol'), res.get('company'),
            d.get('overall_peak_mcap'), d.get('peak_date'),
            d.get('overall_trough_mcap'), d.get('trough_date'),
            rng.get('first_date'), rng.get('last_date')
        ]
        for c, val in enumerate(row_data, 1):
            ws_mcap_dates.cell(r, c, val)

    ws_mcap_dates.freeze_panes = "A3"

    # --- Circuits ---
    ws_circ = wb.create_sheet("Circuits")
    headers = ["Symbol", "Total Circuits (5Y)", "Upper", "Lower", "Longest Streak", "Streak Type",
               "First Circuit Date", "Last Circuit Date"]
    for c, h in enumerate(headers, 1): 
        ws_circ.cell(1, c, h).fill = h_fill
        ws_circ.cell(1, c, h).font = h_font
    for r, res in enumerate(sorted_results, 2):
        d = res.get("circuit_analysis", {})
        values = [res["symbol"], d.get("total"), d.get("upper"), d.get("lower"), d.get("max_streak"), d.get("max_streak_type"),
                  d.get("first_circuit_date"), d.get("last_circuit_date")]
        for c, v in enumerate(values, 1):
            ws_circ.cell(r, c, v)

    # --- Data Availability (Mcap + Circuits) ---
    ws_avail = wb.create_sheet("Data Availability")

    all_mcap_first = [r.get("mcap_data_range", {}).get("first_date")
                       for r in sorted_results if r.get("mcap_data_range", {}).get("first_date")]
    all_mcap_last = [r.get("mcap_data_range", {}).get("last_date")
                      for r in sorted_results if r.get("mcap_data_range", {}).get("last_date")]
    all_circ_first = [r.get("circuit_data_range", {}).get("first_date")
                       for r in sorted_results if r.get("circuit_data_range", {}).get("first_date")]
    all_circ_last = [r.get("circuit_data_range", {}).get("last_date")
                      for r in sorted_results if r.get("circuit_data_range", {}).get("last_date")]

    # Prefer the true database-wide MIN/MAX (passed in) over just the scanned
    # symbols, since it reflects the whole table, not only what was scanned.
    mcap_db_start = global_mcap_start or (min(all_mcap_first) if all_mcap_first else "N/A")
    mcap_db_end = max(all_mcap_last) if all_mcap_last else "N/A"
    circ_db_start = global_circuit_start or (min(all_circ_first) if all_circ_first else "N/A")
    circ_db_end = global_circuit_end or (max(all_circ_last) if all_circ_last else "N/A")

    ws_avail.cell(1, 1, f"Mcap data captured in database since: {mcap_db_start} (through {mcap_db_end})").font = Font(bold=True, italic=True)
    ws_avail.cell(2, 1, f"Circuit data captured in database since: {circ_db_start} (through {circ_db_end})").font = Font(bold=True, italic=True)

    avail_headers = [
        "Symbol", "Company",
        "Mcap Data Captured From", "Mcap Data Captured To",
        "Circuit Data Captured From", "Circuit Data Captured To"
    ]
    avail_header_row = 4
    for c, h in enumerate(avail_headers, 1):
        ws_avail.cell(avail_header_row, c, h).fill = h_fill
        ws_avail.cell(avail_header_row, c, h).font = h_font

    for r, res in enumerate(sorted_results, avail_header_row + 1):
        mrng = res.get("mcap_data_range", {})
        crng = res.get("circuit_data_range", {})
        row_data = [
            res.get('symbol'), res.get('company'),
            mrng.get('first_date'), mrng.get('last_date'),
            crng.get('first_date'), crng.get('last_date')
        ]
        for c, val in enumerate(row_data, 1):
            ws_avail.cell(r, c, val)

    ws_avail.freeze_panes = f"A{avail_header_row + 1}"
    for c in range(1, len(avail_headers) + 1):
        ws_avail.column_dimensions[get_column_letter(c)].width = 22

    # --- High Low (wide: years as columns) ---
    ws_price = wb.create_sheet("High Low")
    price_years = sorted({y["year"] for res in sorted_results
                           for y in res.get("price_analysis", {}).get("yearly_prices", [])}, reverse=True)
    price_year_col = {y: i + 4 for i, y in enumerate(price_years)}  # col 1=Symbol, 2=Metric, 3=Overall

    price_headers = ["Symbol", "Metric", "Overall"] + [str(y) for y in price_years]
    for c, h in enumerate(price_headers, 1):
        ws_price.cell(1, c, h).fill = h_fill
        ws_price.cell(1, c, h).font = h_font

    r = 2
    for res in sorted_results:
        d = res.get("price_analysis", {})
        if d.get("error"):
            ws_price.cell(r, 1, res['symbol'])
            ws_price.cell(r, 2, d['error'])
            r += 1
            continue

        yearly = d.get("yearly_prices", [])
        rows_spec = [
            ("High", "overall_high", "high"),
            ("High Date", "overall_high_date", "high_date"),
            ("Low", "overall_low", "low"),
            ("Low Date", "overall_low_date", "low_date"),
            ("Var %", "overall_var_pct", "var_pct"),
        ]
        for metric_label, overall_key, year_key in rows_spec:
            ws_price.cell(r, 1, res["symbol"])
            ws_price.cell(r, 2, metric_label)
            ws_price.cell(r, 3, d.get(overall_key))
            for y in yearly:
                c = price_year_col.get(y["year"])
                if c:
                    ws_price.cell(r, c, y[year_key])
            r += 1
            
    # --- Delivery (wide: years as columns) ---
    ws_deliv = wb.create_sheet("Delivery")
    deliv_years = sorted({y["year"] for res in sorted_results
                           for y in res.get("delivery_analysis", {}).get("yearly_avg", [])}, reverse=True)
    deliv_year_col = {y: i + 2 for i, y in enumerate(deliv_years)}  # col 1=Symbol

    deliv_headers = ["Symbol"] + [str(y) for y in deliv_years]
    for c, h in enumerate(deliv_headers, 1):
        ws_deliv.cell(1, c, h).fill = h_fill
        ws_deliv.cell(1, c, h).font = h_font

    r = 2
    for res in sorted_results:
        d = res.get("delivery_analysis", {})
        ws_deliv.cell(r, 1, res["symbol"])
        if d.get("error"):
            ws_deliv.cell(r, 2, d['error'])
        else:
            for y in d.get("yearly_avg", []):
                c = deliv_year_col.get(y["year"])
                if c:
                    ws_deliv.cell(r, c, y["avg_deliv_pct"])
        r += 1

    # --- Skipped (symbols that could not be scored) ---
    # Previously these were silently left out of the report entirely.
    skipped = [r for r in results if r.get('risk_score') is None]
    if skipped:
        ws_skip = wb.create_sheet("Skipped")
        for c, h in enumerate(["Symbol", "Company", "Reason"], 1):
            ws_skip.cell(1, c, h).fill = h_fill
            ws_skip.cell(1, c, h).font = h_font
        for r, res in enumerate(skipped, 2):
            ws_skip.cell(r, 1, res.get('symbol'))
            ws_skip.cell(r, 2, res.get('company'))
            ws_skip.cell(r, 3, res.get('error') or "Unknown")

    # --- Formatting ---
    # Rows above the header hold long one-line titles; don't let them blow up
    # column A's width.
    first_data_row = {"Mcap Peak-Trough Dates": 2, "Data Availability": 4}
    for sheet in wb:
        if sheet.title == "_ChartData": continue
        if sheet.title == "Summary": 
            sheet.column_dimensions['E'].width = 75
        else:
            start = first_data_row.get(sheet.title, 1)
            for col in sheet.iter_cols(min_row=start):
                max_length = 0
                column = col[0].column_letter
                for cell in col:
                    if cell.value is not None:
                        max_length = max(max_length, len(str(cell.value)))
                sheet.column_dimensions[column].width = min(max_length + 2, 60)
                
    return _save_workbook(wb, out_path)

def _save_workbook(wb, out_path: str) -> str:
    """Save the workbook; if the target is locked (typically because it's
    still open in Excel), save next to it with a timestamp instead of losing
    the whole scan. Returns the path actually written."""
    try:
        wb.save(out_path)
        return out_path
    except PermissionError:
        base, ext = os.path.splitext(out_path)
        alt = f"{base}_{datetime.datetime.now():%Y%m%d_%H%M%S}{ext or '.xlsx'}"
        wb.save(alt)
        return alt

# ═══════════════════════════════════════════════════════════════════════
#  GUI CLASS
# ═══════════════════════════════════════════════════════════════════════
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"Pump & Dump Scanner v19.8 ({LOOKBACK_YEARS}-Year Analysis)")
        self.configure(bg="#F0F4F8")
        self.geometry("700x750")
        self.minsize(660, 600)
        self.vars = {}
        
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True)
        self.tab_setup = tk.Frame(self.notebook, bg="#F0F4F8")
        self.tab_run = tk.Frame(self.notebook, bg="#F0F4F8")
        
        self.notebook.add(self.tab_setup, text="  Setup  ")
        self.notebook.add(self.tab_run, text="  Run & Log  ")
        
        setup_canvas = tk.Canvas(self.tab_setup, bg="#F0F4F8", highlightthickness=0)
        setup_vsb = tk.Scrollbar(self.tab_setup, orient="vertical", command=setup_canvas.yview)
        setup_canvas.configure(yscrollcommand=setup_vsb.set)
        
        setup_canvas.pack(side="left", fill="both", expand=True)
        setup_vsb.pack(side="right", fill="y")
        
        self.setup_inner = tk.Frame(setup_canvas, bg="#F0F4F8")
        setup_window = setup_canvas.create_window((0, 0), window=self.setup_inner, anchor="nw")
        
        def _on_configure(event):
            setup_canvas.configure(scrollregion=setup_canvas.bbox("all"))
            
        self.setup_inner.bind("<Configure>", _on_configure)
        setup_canvas.bind("<Configure>", lambda e: setup_canvas.itemconfig(setup_window, width=e.width))
        setup_canvas.bind_all("<MouseWheel>", lambda e: setup_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))
        
        # Linux sends Button-4/5 instead of MouseWheel.
        setup_canvas.bind_all("<Button-4>", lambda e: setup_canvas.yview_scroll(-1, "units"))
        setup_canvas.bind_all("<Button-5>", lambda e: setup_canvas.yview_scroll(1, "units"))
        
        # Tkinter is not thread-safe: the scan runs in a worker thread, so every
        # UI update it makes is queued here and applied by the main thread.
        self._ui_queue = queue.Queue()
        self.after(100, self._drain_ui_queue)
        
        self._build_ui()

    def _drain_ui_queue(self):
        try:
            while True:
                fn, args = self._ui_queue.get_nowait()
                try:
                    fn(*args)
                except Exception:
                    traceback.print_exc()
        except queue.Empty:
            pass
        self.after(100, self._drain_ui_queue)

    def _ui(self, fn, *args):
        """Run fn(*args) on the Tk main thread (safe to call from any thread)."""
        if threading.current_thread() is threading.main_thread():
            fn(*args)
        else:
            self._ui_queue.put((fn, args))

    def _row_entry(self, label, key, row, show=None, width=48):
        tk.Label(self.setup_inner, text=label, bg="#F0F4F8", font=("Arial", 9, "bold")).grid(row=row, column=0, sticky="w", padx=8, pady=4)
        var = tk.StringVar()
        self.vars[key] = var
        tk.Entry(self.setup_inner, textvariable=var, width=width, show=show).grid(row=row, column=1, columnspan=2, sticky="w", padx=8, pady=4)

    def _row_file(self, label, key, row, kind="open"):
        tk.Label(self.setup_inner, text=label, bg="#F0F4F8", font=("Arial", 9, "bold")).grid(row=row, column=0, sticky="w", padx=8, pady=4)
        var = tk.StringVar()
        self.vars[key] = var
        tk.Entry(self.setup_inner, textvariable=var, width=38).grid(row=row, column=1, sticky="w", padx=8, pady=4)
        tk.Button(self.setup_inner, text="Browse…", command=lambda: self._browse(key, kind)).grid(row=row, column=2, sticky="w", padx=8, pady=4)

    def _build_ui(self):
        s = self.setup_inner
        tk.Label(s, text="NSE/BSE Pump & Dump Scanner", bg="#F0F4F8", font=("Arial", 13, "bold")).grid(row=0, column=0, columnspan=3, pady=(10, 2))
        
        self._row_entry("Kite API Key:", "api_key", 2)
        self._row_entry("Kite Access Token:", "access_token", 3, show="*")
        
        tk.Label(s, text="Exchange:", bg="#F0F4F8", font=("Arial", 9, "bold")).grid(row=4, column=0, sticky="w", padx=8, pady=4)
        self.vars["exchange"] = tk.StringVar(value="NSE")
        ttk.Combobox(s, textvariable=self.vars["exchange"], values=["NSE", "BSE"], width=8, state="readonly").grid(row=4, column=1, sticky="w", padx=8, pady=4)
        
        tk.Label(s, text="── Scan Mode ──", bg="#F0F4F8", font=("Arial", 9, "bold"), fg="#1F4E79").grid(row=5, column=0, columnspan=3, pady=(10, 2))
        self.vars["mode"] = tk.StringVar(value="single")
        mf = tk.Frame(s, bg="#F0F4F8")
        mf.grid(row=6, column=0, columnspan=3, sticky="w", padx=8)
        
        modes = [("Single scrip", "single"), ("Symbols CSV", "csv"), ("Mcap + Bhavcopy", "mcap"), ("PR Database", "db")]
        for text, val in modes:
            tk.Radiobutton(mf, text=text, variable=self.vars["mode"], value=val, bg="#F0F4F8").pack(side="left", padx=4)
            
        self._row_entry("Single scrip symbol:", "single_symbol", 7)
        self._row_file("Symbols CSV:", "sym_path", 8)
        
        tk.Label(s, text="── Optional Inputs & Thresholds ──", bg="#F0F4F8", font=("Arial", 9, "bold"), fg="#1F4E79").grid(row=9, column=0, columnspan=3, pady=(10, 2))
        self._row_entry("Max Mcap to scan (Cr):", "mcap_max", 10, width=16)
        
        # New Field
        self._row_entry("Mcap Var Threshold (%):", "mcap_var_thresh", 11, width=16)
        self.vars["mcap_var_thresh"].set("500")
        
        self._row_file("Mcap CSV:", "mcap_path", 12)
        self._row_file("Bhavcopy CSV:", "bhav_path", 13)
        self._row_file("PR History DB (pr_history.db):", "db_path", 14)
        self._row_file("Delivery DB (nse_bhav.db):", "deliv_db_path", 15)
        self._row_file("Fundamentals CSV (for Promoter Holding):", "fund_path", 16)
        self._row_file("Output Excel path:", "out_path", 17, "save")
        
        default_out = os.path.join(os.path.expanduser("~"), "Desktop", "pump_dump_report_5Y.xlsx")
        self.vars["out_path"].set(default_out)
        
        self.run_btn = tk.Button(s, text="▶  Run Scanner", font=("Arial", 11, "bold"), bg="#C00000", fg="white", command=self._run)
        self.run_btn.grid(row=21, column=0, columnspan=3, pady=(10, 14))
        
        # Log tab setup
        r = self.tab_run
        tk.Label(r, text="Scan Progress", bg="#F0F4F8", font=("Arial", 11, "bold")).grid(row=0, column=0, columnspan=3, pady=10)
        self.progress = ttk.Progressbar(r, mode="indeterminate", length=460)
        self.progress.grid(row=1, column=0, columnspan=3, padx=12)
        
        self.status_var = tk.StringVar(value="Ready")
        tk.Label(r, textvariable=self.status_var, bg="#F0F4F8").grid(row=2, column=0, columnspan=3)
        
        lf = tk.Frame(r)
        lf.grid(row=4, column=0, columnspan=3, padx=12, pady=12, sticky="nsew")
        r.grid_rowconfigure(4, weight=1)
        r.grid_columnconfigure(0, weight=1)
        
        self.log_box = tk.Text(lf, height=14, width=72, state="disabled", font=("Courier", 9), bg="#1A1A2E", fg="#00FF99", wrap="word")
        sb = tk.Scrollbar(lf, command=self.log_box.yview)
        self.log_box.config(yscrollcommand=sb.set)
        self.log_box.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    def _browse(self, k, ki):
        if ki == "save":
            path = filedialog.asksaveasfilename(defaultextension=".xlsx")
        else:
            path = filedialog.askopenfilename()
        if path:
            self.vars[k].set(path)

    def _log(self, m):
        self._ui(self._log_now, m)

    def _log_now(self, m):
        self.log_box.config(state="normal")
        self.log_box.insert("end", m + "\n")
        self.log_box.see("end")
        self.log_box.config(state="disabled")

    def _status(self, m):
        self._ui(self.status_var.set, m)

    def _finish_run(self):
        self.progress.stop()
        self.run_btn.config(state="normal")

    def _run(self):
        if not self.vars["api_key"].get().strip() or not self.vars["access_token"].get().strip():
            return messagebox.showerror("Missing", "Kite API Key/Token required.")
        problem = self._validate_inputs()
        if problem:
            return messagebox.showerror("Check inputs", problem)
        
        self.notebook.select(self.tab_run)
        self.log_box.config(state="normal")
        self.log_box.delete("1.0", tk.END)
        self.log_box.config(state="disabled")
        self.run_btn.config(state="disabled")
        self.progress.start(10)
        
        threading.Thread(target=self._worker, daemon=True).start()

    def _validate_inputs(self):
        """Return an error message for obviously bad input, or None."""
        g = lambda k: self.vars[k].get().strip()
        for key, label in (("mcap_max", "Max Mcap"), ("mcap_var_thresh", "Mcap Var Threshold")):
            if g(key):
                try:
                    if float(g(key)) <= 0:
                        return f"{label} must be a positive number."
                except ValueError:
                    return f"{label} must be a number (got '{g(key)}')."
        mode = g("mode")
        if mode == "single" and not g("single_symbol"):
            return "Enter a symbol for Single scrip mode."
        if mode == "csv" and not os.path.isfile(g("sym_path")):
            return "Symbols CSV file not found."
        if mode == "mcap" and not (os.path.isfile(g("mcap_path")) and os.path.isfile(g("bhav_path"))):
            return "Mcap + Bhavcopy mode needs both the Mcap CSV and the Bhavcopy CSV."
        if mode == "db" and not os.path.isfile(g("db_path")):
            return "PR Database mode needs the PR History DB file."
        if not g("out_path"):
            return "Choose an output Excel path."
        return None

    def _worker(self):
        db_conn, deliv_conn = None, None
        try:
            params = {k: v.get().strip() for k, v in self.vars.items()}
            mcap_max_cr = float(params["mcap_max"]) if params["mcap_max"] else None
            mcap_var_thresh = float(params.get("mcap_var_thresh") or 500)
            
            self._log("Connecting to Kite...")
            kite = get_kite(params["api_key"], params["access_token"])
            self._log("✅ Connected")
            
            global_mcap_start = None
            global_circuit_start = None
            global_circuit_end = None
            if os.path.isfile(params.get("db_path", "")):
                self._log("Opening PR history DB...")
                db_conn = sqlite3.connect(params["db_path"], check_same_thread=False)
                global_mcap_start = get_global_mcap_data_start(db_conn)
                if global_mcap_start:
                    self._log(f"    Mcap data available in this database since: {global_mcap_start}")
                else:
                    self._log("    [WARN] Could not determine earliest Mcap date in database.")

                global_circuit_start = get_global_circuit_data_start(db_conn)
                global_circuit_end = get_global_circuit_data_end(db_conn)
                if global_circuit_start:
                    self._log(f"    Circuit data available in this database since: {global_circuit_start}")
                else:
                    self._log("    [WARN] Could not determine earliest circuit date in database.")
                
            if os.path.isfile(params.get("deliv_db_path", "")):
                self._log("Opening Delivery DB...")
                deliv_conn = sqlite3.connect(params["deliv_db_path"], check_same_thread=False)
                
            fund_lookup = {}
            if os.path.isfile(params.get("fund_path", "")):
                try:
                    self._log("Loading Fundamentals CSV...")
                    fund_lookup = load_fundamentals_file(params["fund_path"])
                    self._log(f"    Loaded promoter-holding data for {len(fund_lookup)} symbols")
                except Exception as e:
                    self._log(f"[WARN] Could not load fundamentals: {e}")
                    
            symbol_list = []
            mode = params["mode"]
            
            if mode == "single":
                symbol_list = [params["single_symbol"].upper()]
            elif mode == "csv":
                symbol_list = pd.read_csv(params["sym_path"], header=None).iloc[:, 0].dropna().astype(str).str.strip().str.upper().tolist()
                if symbol_list and symbol_list[0] in ("SYMBOL", "SYMBOLS", "TRADINGSYMBOL"):
                    symbol_list = symbol_list[1:]  # header row
            elif mode == "mcap":
                universe, _ = build_universe_from_mcap(params["mcap_path"], params["bhav_path"], mcap_max_cr)
                symbol_list = universe['tradingsymbol'].tolist()
            elif mode == "db" and db_conn:
                universe, _ = get_db_universe_from_mcap(db_conn, mcap_max_cr)
                symbol_list = universe['tradingsymbol'].tolist()
                
            if not symbol_list:
                self._log("[ERROR] No symbols to scan.")
                return
                
            symbol_list = list(dict.fromkeys(s for s in symbol_list if s))
            token_map = resolve_instruments(kite, symbol_list, params["exchange"])
            not_found = [s for s in symbol_list if s not in token_map]
            if not_found:
                shown = ", ".join(not_found[:20]) + (" ..." if len(not_found) > 20 else "")
                self._log(f"[WARN] {len(not_found)} symbol(s) not found on {params['exchange']}: {shown}")
            if not token_map:
                self._log("[ERROR] None of the symbols were found on Kite.")
                return
            self._log(f"Analysis window: {LOOKBACK_YEARS} years ending today")
            results = []
            
            for idx, (sym, info) in enumerate(token_map.items(), 1):
                self._status(f"Processing {sym} ({idx}/{len(token_map)})")
                self._log(f"  [{idx}/{len(token_map)}] {sym} ... fetching {LOOKBACK_YEARS} years")
                try:
                    df = fetch_daily_history(kite, info["token"], datetime.date.today(), LOOKBACK_YEARS, log_fn=self._log)
                    if df is None or len(df) < MIN_TRADING_DAYS:
                        results.append({"symbol": sym, "company": info["name"], "error": "Insufficient data"})
                        continue
                    
                    # ~250 trading days/year is the rough expectation for a stock
                    # that's been listed the full lookback window (200/yr used as a
                    # conservative floor). A big shortfall usually means the fetch
                    # got cut off, not that the stock is new.
                    expected_days = LOOKBACK_YEARS * 200
                    if len(df) < expected_days * 0.5:
                        self._log(f"    [WARN] only {len(df)} trading days returned (expected ~{expected_days}+). "
                                   f"Check the [WARN] chunk failures above - likely a historical-data API limit or rate limit, not a new listing.")
                        
                    self._log(f"    Analyzing {len(df)} trading days...")
                    all_res = compute_all_signals(df, sym, info["name"], db_conn, deliv_conn, fund_lookup, mcap_var_thresh)
                    results.append(all_res)
                    
                    if all_res.get("error"):
                        self._log(f"    [WARN] {all_res['error']}")
                    else:
                        self._log(f"    Score: {all_res.get('risk_score')}/100 [{all_res.get('risk_label')}]")
                        
                except Exception as e:
                    if type(e).__name__ in ("TokenException", "PermissionException"):
                        raise  # bad/expired token: no point trying the other symbols
                    results.append({"symbol": sym, "company": info["name"], "error": str(e)})
                    self._log(f"    [FATAL ERROR] for {sym}: {e}\n{traceback.format_exc()}")
                    
            self._status("Writing Excel report…")
            for s in not_found:
                results.append({"symbol": s, "company": "", "error": f"Not found on {params['exchange']}"})
            saved_path = write_structured_excel(results, params['out_path'], global_mcap_start=global_mcap_start,
                                    global_circuit_start=global_circuit_start, global_circuit_end=global_circuit_end)
            if saved_path != params['out_path']:
                self._log(f"[WARN] {params['out_path']} is locked (open in Excel?) - saved a copy instead.")
            
            if fund_lookup:
                matched = sum(1 for r in results if r.get("promoter_holding") is not None)
                scanned = sum(1 for r in results if not r.get("error"))
                if scanned:
                    self._log(f"\nFundamentals match: {matched}/{scanned} scanned symbols matched promoter-holding data.")
                    if matched < scanned * 0.5:
                        self._log("[WARN] Less than half matched - check that the Fundamentals CSV's Symbol column "
                                   "uses the same tradingsymbols as NSE/BSE (no extra suffixes, correct spelling).")
            
            self._log(f"\n✅  Done! Report saved to: {saved_path}")
            self._status("Done!")
            self._ui(messagebox.showinfo, "Complete", f"Report saved!\n\n{saved_path}")
            
        except Exception as e:
            self._log(f"\n[WORKER ERROR] {e}\n{traceback.format_exc()}")
            self._status("Error — check log")
            self._ui(messagebox.showerror, "Error", str(e))
        finally:
            if db_conn: db_conn.close()
            if deliv_conn: deliv_conn.close()
            self._ui(self._finish_run)

if __name__ == "__main__":
    App().mainloop()
