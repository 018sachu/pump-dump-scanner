"""Per-stock analysis and the 40/40/20 risk score, computed from the daily store."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

SERIES_PRIORITY = {"EQ": 0, "BE": 1, "BZ": 2, "SM": 3, "ST": 4}


# ═══════════════════════════════════════════════════════════════════════
#  SCORING (unchanged rules from the desktop version, thresholds in config.json)
# ═══════════════════════════════════════════════════════════════════════
def compute_risk_score(mcap: dict, circ: dict, promoter_pct: float | None, cfg: dict) -> dict:
    mcap_score = circ_score = promoter_score = 0.0

    # Mcap variation: proportional, full 40 at the threshold.
    if mcap and not mcap.get("error"):
        peak, trough = mcap.get("overall_peak_mcap"), mcap.get("overall_trough_mcap")
        thr = cfg["mcap_var_threshold_pct"]
        if peak is not None and trough and trough > 0 and thr > 0:
            var_pct = (peak - trough) / trough * 100
            mcap_score = max(0.0, min(40.0, var_pct / thr * 40.0))

    # Circuits: 20 for total hits + 20 for the longest streak, each proportional.
    if circ and not circ.get("error"):
        total_c = min(20.0, circ.get("total", 0) / cfg["circuit_total_full"] * 20.0)
        streak_c = min(20.0, circ.get("max_streak", 0) / cfg["circuit_streak_full"] * 20.0)
        circ_score = max(0.0, min(40.0, total_c + streak_c))

    # Promoter holding: >80% -> 20, 70-80% -> 10, else / unknown -> 0.
    if promoter_pct is not None:
        promoter_score = 20.0 if promoter_pct > 80 else 10.0 if promoter_pct >= 70 else 0.0

    total = round(mcap_score + circ_score + promoter_score, 1)
    label = "CRITICAL" if total >= 70 else "HIGH" if total >= 45 else "MEDIUM" if total >= 25 else "LOW"
    summary = (f"Score: {total}/100 ({label}). Mcap Var: {round(mcap_score)}/40, "
               f"Circuits: {round(circ_score)}/40, Promoter Holding: {round(promoter_score)}/20.")
    return {"risk_score": total, "risk_label": label, "summary_text": summary,
            "mcap_score": round(mcap_score, 1), "circuit_score": round(circ_score, 1),
            "promoter_score": promoter_score}


# ═══════════════════════════════════════════════════════════════════════
#  FUNDAMENTALS (optional promoter-holding CSV)
# ═══════════════════════════════════════════════════════════════════════
def normalize_symbol(sym: str) -> str:
    s = str(sym).strip().upper()
    for suffix in ("-EQ", "-BE", "-SM", "-ST", "-BZ", "-BL"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
    return s.strip()


def load_fundamentals(path: Path) -> dict:
    """CSV with a symbol column (NSE Code / NSE Symbol / Symbol) and Promoter holding (%) -> {SYMBOL: pct}."""
    df = pd.read_csv(path)
    df.columns = [c.strip() for c in df.columns]
    cols = {c.lower(): c for c in df.columns}
    sym = next((cols[c] for c in ("nse code", "nse symbol", "symbol") if c in cols), None)
    pro = next((cols[c] for c in ("promoter holding", "promoter holding %", "promoter holding (%)") if c in cols), None)
    if not sym or not pro:
        raise ValueError("Fundamentals CSV needs a Symbol (or NSE Code) column and a Promoter holding column.")
    df[sym] = df[sym].map(normalize_symbol)
    df[pro] = pd.to_numeric(df[pro], errors="coerce")
    df = df.dropna(subset=[sym, pro]).drop_duplicates(subset=[sym])
    return {s: float(p) for s, p in zip(df[sym], df[pro])}


# ═══════════════════════════════════════════════════════════════════════
#  PER-STOCK ANALYSIS
# ═══════════════════════════════════════════════════════════════════════
def _d(ts) -> str:
    return str(pd.Timestamp(ts).date())


def one_row_per_day(panel: pd.DataFrame) -> pd.DataFrame:
    """If a symbol traded in two series on one day (rare), keep the main one."""
    p = panel.assign(_prio=panel["series"].map(SERIES_PRIORITY).fillna(9))
    p = p.sort_values(["symbol", "date", "_prio"]).drop_duplicates(["symbol", "date"])
    return p.drop(columns="_prio").reset_index(drop=True)


def analyze_mcap(g: pd.DataFrame) -> dict:
    m = g.dropna(subset=["mcap_cr"])
    if len(m) < 20:
        return {"error": "Not enough Mcap data"}
    peak = m.loc[m["mcap_cr"].idxmax()]
    trough = m.loc[m["mcap_cr"].idxmin()]
    cur = m.iloc[-1]
    pv, tv, cv = peak["mcap_cr"], trough["mcap_cr"], cur["mcap_cr"]
    yearly = []
    for y, yg in m.groupby(m["date"].dt.year):
        hi, lo = yg.loc[yg["mcap_cr"].idxmax()], yg.loc[yg["mcap_cr"].idxmin()]
        yearly.append({"year": int(y), "peak_mcap": round(hi["mcap_cr"], 2), "peak_date": _d(hi["date"]),
                       "trough_mcap": round(lo["mcap_cr"], 2), "trough_date": _d(lo["date"])})
    return {
        "current_mcap_cr": round(cv, 2), "current_date": _d(cur["date"]),
        "overall_peak_mcap": round(pv, 2), "peak_date": _d(peak["date"]),
        "overall_trough_mcap": round(tv, 2), "trough_date": _d(trough["date"]),
        "mcap_var_pct": round((pv - tv) / tv * 100, 1) if tv > 0 else 0,
        "peak_change_pct": round((cv - pv) / pv * 100, 1) if pv > 0 else 0,
        "trough_change_pct": round((cv - tv) / tv * 100, 1) if tv > 0 else 0,
        "yearly_mcap": sorted(yearly, key=lambda x: x["year"], reverse=True),
    }


def analyze_circuits(g: pd.DataFrame, day_index: dict) -> dict:
    """Totals and the longest run of same-direction circuits on consecutive *market* trading days."""
    hits = g[g["band"].isin(["H", "L"])]
    res = {"total": int(len(hits)), "upper": int((hits["band"] == "H").sum()),
           "lower": int((hits["band"] == "L").sum()), "max_streak": 0, "max_streak_type": "N/A",
           "first_circuit_date": None, "last_circuit_date": None, "hits": []}
    if hits.empty:
        return res
    best, best_type, cur, prev_i, prev_f = 0, None, 0, None, None
    for ts, flag in zip(hits["date"], hits["band"]):
        i = day_index[ts]
        cur = cur + 1 if (prev_i is not None and i - prev_i == 1 and flag == prev_f) else 1
        if cur > best:
            best, best_type = cur, flag
        prev_i, prev_f = i, flag
    res.update(max_streak=best, max_streak_type="Upper" if best_type == "H" else "Lower",
               first_circuit_date=_d(hits["date"].iloc[0]), last_circuit_date=_d(hits["date"].iloc[-1]),
               hits=[[_d(t), f] for t, f in zip(hits["date"], hits["band"])])
    return res


def analyze_price(g: pd.DataFrame) -> dict:
    hi = g.loc[g["high"].idxmax()]
    lo = g.loc[g["low"].idxmin()]
    yearly = []
    for y, yg in g.groupby(g["date"].dt.year):
        h, l = yg.loc[yg["high"].idxmax()], yg.loc[yg["low"].idxmin()]
        yearly.append({"year": int(y), "high": round(h["high"], 2), "high_date": _d(h["date"]),
                       "low": round(l["low"], 2), "low_date": _d(l["date"]),
                       "var_pct": round((h["high"] - l["low"]) / l["low"] * 100, 1) if l["low"] > 0 else 0})
    return {"overall_high": round(hi["high"], 2), "overall_high_date": _d(hi["date"]),
            "overall_low": round(lo["low"], 2), "overall_low_date": _d(lo["date"]),
            "overall_var_pct": round((hi["high"] - lo["low"]) / lo["low"] * 100, 1) if lo["low"] > 0 else 0,
            "yearly_prices": sorted(yearly, key=lambda x: x["year"], reverse=True)}


def analyze_delivery(g: pd.DataFrame) -> dict:
    d = g.dropna(subset=["deliv_pct"])
    if d.empty:
        return {"error": "No delivery data", "latest_year_avg": None, "yearly_avg": []}
    yearly = d.groupby(d["date"].dt.year)["deliv_pct"].mean().round(2)
    return {"yearly_avg": [{"year": int(y), "avg_deliv_pct": float(a)} for y, a in sorted(yearly.items(), reverse=True)],
            "latest_year_avg": float(yearly.iloc[-1])}


def weekly_chart(g: pd.DataFrame) -> dict:
    """Weekly points (last value of each week) for the website charts - small enough for one JSON per stock."""
    w = g.set_index("date").resample("W-FRI").agg({"close": "last", "mcap_cr": "last"}).dropna(how="all")
    return {"t": [d.strftime("%Y-%m-%d") for d in w.index],
            "close": [None if pd.isna(v) else round(float(v), 2) for v in w["close"]],
            "mcap": [None if pd.isna(v) else round(float(v), 1) for v in w["mcap_cr"]]}


def analyze_all(panel: pd.DataFrame, names: dict, fundamentals: dict, cfg: dict,
                recent_days: int = 5) -> tuple[list[dict], dict]:
    """Analyse every stock in the panel that traded in the last `recent_days` market days.

    Returns (results, meta). Each result has the same shape the Excel report and website use."""
    panel = one_row_per_day(panel)
    calendar = sorted(panel["date"].unique())
    day_index = {pd.Timestamp(t): i for i, t in enumerate(calendar)}
    recent = set(pd.Timestamp(t) for t in calendar[-recent_days:])
    results = []
    for sym, g in panel.groupby("symbol", sort=True):
        g = g.sort_values("date").reset_index(drop=True)
        if pd.Timestamp(g["date"].iloc[-1]) not in recent:
            continue  # delisted / suspended / not trading any more
        base = {"symbol": sym, "company": names.get(sym, ""), "series": g["series"].iloc[-1]}
        if len(g) < cfg["min_trading_days"]:
            results.append({**base, "error": f"Only {len(g)} trading days (needs {cfg['min_trading_days']})"})
            continue
        mcap = analyze_mcap(g)
        circ = analyze_circuits(g, day_index)
        promoter = fundamentals.get(normalize_symbol(sym))
        m_rows = g.dropna(subset=["mcap_cr"])
        res = {
            **base,
            "last_close": round(float(g["close"].iloc[-1]), 2),
            "current_mcap_cr": mcap.get("current_mcap_cr"),
            "date_from": _d(g["date"].iloc[0]), "date_to": _d(g["date"].iloc[-1]),
            "trading_days": int(len(g)),
            "promoter_holding": promoter,
            **compute_risk_score(mcap, circ, promoter, cfg),
            "mcap_analysis": mcap, "circuit_analysis": circ,
            "price_analysis": analyze_price(g), "delivery_analysis": analyze_delivery(g),
            "mcap_data_range": ({"first_date": _d(m_rows["date"].iloc[0]), "last_date": _d(m_rows["date"].iloc[-1])}
                                if not m_rows.empty else {}),
            "circuit_data_range": ({"first_date": circ["first_circuit_date"], "last_date": circ["last_circuit_date"]}
                                   if circ["total"] else {}),
            "chart": weekly_chart(g),
        }
        one_year_ago = calendar[-1] - pd.Timedelta(days=365)
        res["circuits_1y"] = sum(1 for d, _ in circ["hits"] if pd.Timestamp(d) >= one_year_ago)
        results.append(res)
    m_all = panel.dropna(subset=["mcap_cr"])
    meta = {
        "as_of": _d(calendar[-1]) if calendar else None,
        "window_from": _d(calendar[0]) if calendar else None,
        "trading_days": len(calendar),
        "mcap_data_from": _d(m_all["date"].min()) if not m_all.empty else None,
        "circuit_data_from": _d(calendar[0]) if calendar else None,
    }
    return results, meta
