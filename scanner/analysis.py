"""Per-stock analysis, the eight-factor risk score and plain-English reasons.

Score (0-100), weights in config.json ("weights"):

    pump_dump     20  price multiplied within ~6 months, then crashed (or is still at the peak)
    mcap          20  how many times market cap moved between its 2-year low and high (log scale);
                      BSE-only stocks have no market-cap history, so their adjusted price is used
    circuits      15  recency-weighted circuit count + strongest recent same-direction streak, both
                      weighted by price band (a 20% circuit counts far more than a 2% or 5% one)
    crash_now     10  a pump or crash under way (the stronger one): move from the 60-day low / high +
                      the size of this month's upper / lower circuit streak
    volume        10  volume spikes vs the stock's own normal + rallies on unusually low delivery %
    surveillance  10  NSE's own measures: GSM, ASM, ESM, trade-for-trade, unsolicited SMS /
                      social-media tips, heavy pledging, very few traders
    fundamentals  10  price far ahead of the business: tiny sales vs market cap, PE far above the
                      industry, a big rally while losing money / profits falling, weak cash flow
                      (from a Screener-style export in inputs/fundamentals.csv)
    size           5  micro-cap, penny price, SME platform

Promoter selling and holding are shown on the stock page but not scored: the filings need manual downloads.

Recent behaviour counts more: events in the last 12 months count fully, 1-2 years ago half,
older a quarter. Risk levels are relative: the top ~2% of stocks are CRITICAL, the next ~8% HIGH,
the next ~20% MEDIUM, each with a minimum score (config.json "levels").
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

SERIES_PRIORITY = {"EQ": 0, "BE": 1, "BZ": 2, "SM": 3, "ST": 4}
BSE_SURVEILLANCE_GROUPS = {"T", "XT", "TS", "Z", "ZP", "ZY", "MT"}   # BSE groups (BSE-only stocks)
BSE_SME_GROUPS = {"M", "MT", "MS"}
FACTORS = ["pump_dump", "mcap", "circuits", "crash_now", "volume", "surveillance", "fundamentals", "size"]
FACTOR_LABELS = {"pump_dump": "Pump & dump shape", "circuits": "Circuits", "volume": "Volume & delivery",
                 "mcap": "Market-cap swing", "size": "Size", "crash_now": "Pump or crash under way",
                 "surveillance": "Exchange surveillance", "fundamentals": "Price vs fundamentals"}
LEVELS = ["CRITICAL", "HIGH", "MEDIUM", "LOW"]


# ═══════════════════════════════════════════════════════════════════════
#  HELPERS
# ═══════════════════════════════════════════════════════════════════════
def _d(ts) -> str:
    return str(pd.Timestamp(ts).date())


def _month(ts) -> str:
    return pd.Timestamp(ts).strftime("%b %Y")


def _cr(v: float) -> str:
    return f"₹{v:,.0f} Cr" if v >= 10 else f"₹{v:,.1f} Cr"


def _clip01(x: float) -> float:
    return float(min(1.0, max(0.0, x))) if x == x else 0.0


def recency_weight(age_days) -> np.ndarray | float:
    """1 for the last 12 months, 0.5 for 1-2 years ago, 0.25 before that."""
    a = np.asarray(age_days, dtype=float)
    w = np.where(a <= 365, 1.0, np.where(a <= 730, 0.5, 0.25))
    return w if w.ndim else float(w)


def one_row_per_day(panel: pd.DataFrame) -> pd.DataFrame:
    """If a symbol traded in two series on one day (rare), keep the main one."""
    p = panel.assign(_prio=panel["series"].map(SERIES_PRIORITY).fillna(9))
    p = p.sort_values(["symbol", "date", "_prio"]).drop_duplicates(["symbol", "date"])
    return p.drop(columns="_prio").reset_index(drop=True)


def adjust_prices(g: pd.DataFrame, actions: list | None = None) -> pd.DataFrame:
    """Split/bonus-adjusted close/high/low/volume (adj_*), so a 1:1 bonus isn't read as a 50% crash.

    actions: [(ex_date, factor, purpose)] from NSE's corporate-action lists (bc files). Each is applied
    only if the price really gapped by roughly that factor on the ex-date (so a postponed action does
    nothing). As a safety net for actions missing from NSE's lists, an overnight move of more than
    -35% / +60% while market cap stayed within ±20% is treated as a corporate action too."""
    g = g.copy()
    n = len(g)
    close = g["close"].to_numpy(dtype=float)
    dates = g["date"].to_numpy()
    factor = np.ones(n)
    applied, used = [], set()
    for ex, f, purpose in sorted(actions or []):
        k = int(np.searchsorted(dates, np.datetime64(pd.Timestamp(ex))))
        if k <= 0 or k >= n or k in used:
            continue
        if (pd.Timestamp(dates[k]) - pd.Timestamp(ex)).days > 10:
            continue
        r = close[k] / close[k - 1] if close[k - 1] > 0 else np.nan
        if not (r == r) or abs(np.log(r / f)) > np.log(1.35):
            continue  # price didn't gap as expected: action postponed / not effective
        factor[:k] *= f
        used.add(k)
        applied.append({"date": _d(dates[k]), "factor": round(float(f), 4), "purpose": purpose})
    if "mcap_cr" in g:
        m = g["mcap_cr"].to_numpy(dtype=float)
        with np.errstate(divide="ignore", invalid="ignore"):
            r = close[1:] / close[:-1]
            mr = m[1:] / m[:-1]
        for i in np.where(((r < 0.65) | (r > 1.6)) & (mr > 0.8) & (mr < 1.25))[0]:
            k = int(i) + 1
            if k in used:
                continue
            factor[:k] *= r[i]
            used.add(k)
            applied.append({"date": _d(dates[k]), "factor": round(float(r[i]), 4),
                            "purpose": "Detected (price gap with unchanged market cap)"})
    if str(g["symbol"].iloc[0]).startswith("BSE:") and n > 1:
        # BSE-only stocks have no market-cap series, but they trade within price bands (max 20%), so an
        # overnight move beyond -25% / +45% within a week is a split/bonus/consolidation, not trading.
        with np.errstate(divide="ignore", invalid="ignore"):
            r = close[1:] / close[:-1]
        gap = (pd.to_datetime(dates[1:]) - pd.to_datetime(dates[:-1])).days
        for i in np.where(((r < 0.75) | (r > 1.45)) & (np.asarray(gap) <= 7))[0]:
            k = int(i) + 1
            if k in used:
                continue
            factor[:k] *= r[i]
            used.add(k)
            applied.append({"date": _d(dates[k]), "factor": round(float(r[i]), 4),
                            "purpose": "Detected (move beyond the price band)"})
    for c in ("close", "high", "low"):
        g[f"adj_{c}"] = g[c] * factor
    g["adj_volume"] = g["volume"] / factor if "volume" in g else np.nan
    g["adj_factor"] = factor
    g.attrs["corporate_actions"] = sorted(applied, key=lambda x: x["date"])
    return g


# ═══════════════════════════════════════════════════════════════════════
#  FACTORS  (each returns points 0..max, details, and reasons [(points, text)])
# ═══════════════════════════════════════════════════════════════════════
def factor_pump_dump(g: pd.DataFrame, asof: pd.Timestamp, w: float, cfg: dict) -> tuple[float, dict, list]:
    c = g["adj_close"].to_numpy(dtype=float)
    if len(c) < 40:
        return 0.0, {}, []
    lo = pd.Series(c).rolling(126, min_periods=20).min().to_numpy()
    runup = c / lo
    fwd_min = np.minimum.accumulate(c[::-1])[::-1]
    dd = 1 - fwd_min / c
    full = cfg["pump_full_multiple"]
    pump = np.clip((runup - 1) / (full - 1), 0, 1)
    dump = np.clip(dd / cfg["dump_full_drop"], 0, 1)
    age = (asof - g["date"]).dt.days.to_numpy()
    s = np.nan_to_num(pump * (0.5 + 0.5 * dump) * recency_weight(age))
    i = int(np.argmax(s))
    if s[i] <= 0:
        return 0.0, {}, []
    start = max(0, i - 125)
    j = start + int(np.nanargmin(c[start:i + 1]))
    det = {"multiple": round(float(runup[i]), 2), "from_date": _d(g["date"].iloc[j]),
           "peak_date": _d(g["date"].iloc[i]), "drop_pct": round(float(dd[i]) * 100, 1),
           "months": max(1, round((g["date"].iloc[i] - g["date"].iloc[j]).days / 30.4))}
    pts = w * float(s[i])
    if runup[i] < 1.5:
        return pts, det, []
    text = f"Price rose {runup[i]:.1f}x in ~{det['months']} month{'s' if det['months'] > 1 else ''} to a peak in {_month(g['date'].iloc[i])}"
    text += f", then fell {dd[i]:.0%}" if dd[i] >= 0.2 else ", and is still near that peak"
    return pts, det, [(pts, text)]


CIRCUIT_BANDS = np.array([2, 5, 10, 20])


FLEXIBLE = 0        # band code for a stock without a fixed band (F&O stocks)
FLEX_FIRST = 10     # F&O stocks: trading first halts at 10% from the previous close, then the band is widened


def real_circuits(g: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """(flag, band): NSE's band hits with the right direction, and '' where the hit wasn't a circuit.

    NSE's band-hit file also lists stocks without a fixed band (F&O stocks, ETFs) when their flexible band is
    touched or moved, even as an upper hit on a day the stock crashed. So:
    * a fixed-band circuit has the day's high (low) exactly 2, 5, 10 or 20% from the previous close, and nothing
      traded beyond that band on the other side;
    * any other hit counts only if the price really went 10%+ from the previous close, in the direction it moved
      (band FLEXIBLE); otherwise it is dropped."""
    flag, band = g["band"].copy(), pd.Series(np.nan, index=g.index)
    if "prev_close" not in g or str(g["symbol"].iloc[0]).startswith("BSE:"):
        return flag, band                               # BSE-only circuits are already detected from exact bands
    pc = g["prev_close"].astype(float).to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        up = (g["high"].to_numpy(dtype=float) / pc - 1) * 100
        dn = (1 - g["low"].to_numpy(dtype=float) / pc) * 100
        tick = np.maximum(0.1, 5 / pc)                  # price-tick rounding (Rs 0.05), in % of the price
    is_up = (flag == "H").to_numpy()
    hit, other = np.where(is_up, up, dn), np.where(is_up, dn, up)
    fixed = ~(pc > 0)                                   # can't check without a previous close: keep
    for b in CIRCUIT_BANDS:
        tol = np.minimum(tick, b * 0.5)
        fixed |= (np.abs(hit - b) <= tol) & (other <= b + tol)
    # listing days, split/bonus ex-dates and demerger-sized gaps (beyond +/-40%) aren't trading moves
    f = g["adj_factor"].to_numpy(dtype=float) if "adj_factor" in g else np.ones(len(g))
    ex_date = np.r_[True, ~np.isclose(f[1:], f[:-1])] | (np.abs(g["close"].to_numpy(dtype=float) / pc - 1) > 0.4)
    flex = flag.isin(["H", "L"]).to_numpy() & ~fixed & ~ex_date & (np.fmax(up, dn) >= FLEX_FIRST)
    out = np.where(fixed, flag, np.where(flex, np.where(up > dn, "H", "L"), ""))
    band[flex] = FLEXIBLE
    return pd.Series(out, index=g.index), band


def circuit_streaks(g: pd.DataFrame, day_index: dict) -> pd.DataFrame:
    """One row per circuit: date, flag, band (2/5/10/20 %), real (0-1: how much of the band the close actually
    moved), run (length of the same-direction streak so far), move (net compounded closing move of the streak so far,
    as |log|) and bands (the streak's bands so far).

    NSE lists a stock as hitting its band even when the price barely moves (e.g. a ₹0.18 share, where one paisa is
    more than the band), so what counts is the closing move, not the band.

    The band isn't in NSE's file, so it is read from the day's high (low) against the previous close."""
    h = g[g["band"].isin(["H", "L"])]
    prev = h["prev_close"].astype(float) if "prev_close" in h else pd.Series(np.nan, index=h.index)
    known = h["circuit_band"] if "circuit_band" in h else pd.Series(np.nan, index=h.index)
    rows, last_i, last_f, run, move, bands = [], None, None, 0, 0.0, []
    for ts, flag, hi, lo, close, pc, kb in zip(h["date"], h["band"], h["high"], h["low"], h["close"], prev, known):
        pct = abs((hi if flag == "H" else lo) / pc - 1) * 100 if pc and pc > 0 else np.nan
        flex = kb == FLEXIBLE
        b = int(CIRCUIT_BANDS[np.abs(CIRCUIT_BANDS - pct).argmin()]) if pct == pct else 5
        size = min(pct, 95.0) if flex else b                              # flexible band: how far it really went
        i = day_index[ts]
        if not (last_i is not None and i - last_i == 1 and flag == last_f):
            run, move, bands = 0, 0.0, []
        run, bands = run + 1, bands + [FLEXIBLE if flex else b]
        full = float(np.log1p(size / 100) if flag == "H" else -np.log1p(-size / 100))
        part = float(np.log(close / pc)) * (1 if flag == "H" else -1) / full if pct == pct and close > 0 else 1.0
        real = _clip01(part)
        move += full * max(-1.0, min(1.0, part))                          # net: days that closed back down subtract
        rows.append((ts, flag, b, real, run, move, bands))
        last_i, last_f = i, flag
    return pd.DataFrame(rows, columns=["date", "flag", "band", "real", "run", "move", "bands"])


def band_text(bands: list) -> str:
    """'20% band', or '20%, 20%, 10% and 10% bands' for a short streak whose band changed."""
    if FLEXIBLE in bands:
        return "flexible F&O band" if len(set(bands)) == 1 else "fixed, then flexible F&O band"
    if len(set(bands)) == 1:
        return f"{bands[0]}% band"
    if len(bands) <= 5:
        return ", ".join(f"{b}%" for b in bands[:-1]) + f" and {bands[-1]}% bands"
    return f"{min(bands)}–{max(bands)}% bands"


def factor_circuits(g: pd.DataFrame, asof: pd.Timestamp, day_index: dict, w: float, cfg: dict) -> tuple[float, dict, list]:
    hits = g[g["band"].isin(["H", "L"])]
    det = {"total": int(len(hits)), "upper": int((hits["band"] == "H").sum()),
           "lower": int((hits["band"] == "L").sum()), "max_streak": 0, "max_streak_type": "N/A",
           "first_circuit_date": None, "last_circuit_date": None, "hits": [],
           "last_12m": 0, "upper_12m": 0, "lower_12m": 0, "recent_streak": 0}
    if hits.empty:
        return 0.0, det, []
    ages = (asof - hits["date"]).dt.days.to_numpy()
    st = circuit_streaks(g, day_index)
    weighted = float((recency_weight(ages) * st["real"].to_numpy() * st["band"].map(lambda b: cfg["band_weights"][str(b)]).to_numpy(dtype=float)).sum())
    last = ages <= 365
    det.update(last_12m=int(last.sum()), upper_12m=int((last & (hits["band"] == "H").to_numpy()).sum()),
               lower_12m=int((last & (hits["band"] == "L").to_numpy()).sum()),
               first_circuit_date=_d(hits["date"].iloc[0]), last_circuit_date=_d(hits["date"].iloc[-1]),
               hits=[[_d(t), f] for t, f in zip(hits["date"], hits["band"])])
    # streaks: same-direction circuits on consecutive market trading days
    k = int(st["run"].to_numpy().argmax())
    det["max_streak"], det["max_streak_type"] = int(st["run"][k]), "Upper" if st["flag"][k] == "H" else "Lower"
    det["bands_12m"] = {str(b): int(n) for b, n in st["band"][ages <= 365].value_counts().items()}
    strength = st["move"].to_numpy() * recency_weight(ages)          # recent, wide-band streaks count most
    j = len(st) - 1 - int(np.argmax(strength[::-1]))                 # ties: the most recent streak
    total_pts = (w / 2) * min(1.0, weighted / cfg["circuits_full_weighted"])
    streak_pts = (w / 2) * min(1.0, float(strength[j]) / cfg["streak_full_move"])
    reasons = []
    if det["last_12m"]:
        reasons.append((total_pts, f"{det['last_12m']} circuit{'s' if det['last_12m'] > 1 else ''} in the last 12 months "
                                   f"({det['upper_12m']} upper, {det['lower_12m']} lower)"))
    elif det["total"] >= 10:
        reasons.append((total_pts, f"{det['total']} circuits in the last 5 years, none in the last 12 months"))
    n, f, bands = int(st["run"][j]), st["flag"][j], st["bands"][j]
    if (n >= 3 or (n == 2 and (max(bands) == 20 or FLEXIBLE in bands))) and st["move"][j] >= 0.05:   # not a flat price touching its band
        det["recent_streak"] = n
        reasons.append((streak_pts, f"{n} {'upper' if f == 'H' else 'lower'} circuits in a row ({band_text(bands)}, {_month(st['date'][j])})"))
    return total_pts + streak_pts, det, reasons


def factor_volume(g: pd.DataFrame, asof: pd.Timestamp, w: float, cfg: dict) -> tuple[float, dict, list]:
    det, reasons, vol_pts, del_pts = {}, [], 0.0, 0.0
    v = g["adj_volume"].astype(float)
    if v.notna().sum() >= 60:
        base = v.rolling(120, min_periods=20).median().shift(1)
        ratio = v / base
        age = (asof - g["date"]).dt.days
        spike = (ratio >= cfg["volume_spike_multiple"]) & (age <= 730)
        val = float(recency_weight(age[spike]).sum()) if spike.any() else 0.0
        vol_pts = 0.8 * w * min(1.0, float(np.log1p(val) / np.log1p(cfg["volume_spikes_full"])))
        n12 = int((spike & (age <= 365)).sum())
        det["volume_spike_days_12m"] = n12
        if n12:
            k = ratio[spike & (age <= 365)].idxmax()
            det["max_volume_multiple"] = round(float(ratio[k]), 1)
            reasons.append((vol_pts, f"Volume {cfg['volume_spike_multiple']:.0f}x+ its normal on {n12} day{'s' if n12 > 1 else ''} "
                                     f"in the last year (up to {ratio[k]:.0f}x in {_month(g['date'][k])})"))
    d = g["deliv_pct"].astype(float)
    ret = g["adj_close"].pct_change()
    recent = (asof - g["date"]).dt.days <= 365
    up = recent & (ret >= 0.05) & d.notna()
    if up.sum() >= 5 and d.notna().sum() >= 60:
        usual, on_up = float(d.median()), float(d[up].median())
        gap = usual - on_up
        del_pts = 0.2 * w * _clip01(gap / cfg["delivery_gap_full"])
        det.update(delivery_usual=round(usual, 1), delivery_on_up_days=round(on_up, 1))
        if gap >= 8:
            reasons.append((del_pts, f"Rallies on low delivery: {on_up:.0f}% on big up-days vs {usual:.0f}% usually"))
    return vol_pts + del_pts, det, reasons


def factor_mcap(g: pd.DataFrame, asof: pd.Timestamp, w: float, cfg: dict) -> tuple[float, dict, list]:
    """2-year high / low of market cap on a log scale, so 2x -> 4x counts as much as 1x -> 2x.
    Without a market-cap history (BSE-only stocks) the split-adjusted price stands in for it."""
    y = g[(asof - g["date"]).dt.days <= 730]
    m, is_mcap = y["mcap_cr"].dropna(), True
    if len(m) < 20:
        m, is_mcap = y["adj_close"].dropna(), False
    if len(m) < 20 or m.min() <= 0:
        return 0.0, {}, []
    hi, lo = float(m.max()), float(m.min())
    x = hi / lo
    pts = w * _clip01(np.log(x) / np.log(cfg["mcap_swing_full_multiple"]))
    det = {"swing_pct_2y": round((x - 1) * 100, 1), "swing_multiple_2y": round(x, 2), "basis": "mcap" if is_mcap else "price"}
    reasons = []
    if x >= 2:
        show = _cr if is_mcap else (lambda v: f"₹{v:,.2f}")
        reasons.append((pts, f"{'Market cap' if is_mcap else 'Share price'} moved {x:,.1f}x between its 2-year low and high ({show(lo)} ↔ {show(hi)})"))
    return pts, det, reasons


def factor_crash_now(g: pd.DataFrame, asof: pd.Timestamp, day_index: dict, w: float, cfg: dict) -> tuple[float, dict, list]:
    """A pump or a crash happening now; the stronger side counts.

    Crash: fall from the 60-day high (half) + the loss in this month's lower-circuit streak (half).
    Pump:  rise from the 60-day low (half) + the gain in this month's upper-circuit streak (half)."""
    c = g["adj_close"].to_numpy(dtype=float)
    lo = np.nanmin(c[-60:])
    drop, rise = 1 - c[-1] / np.nanmax(c[-60:]), (c[-1] / lo - 1 if lo > 0 else 0.0)
    st = circuit_streaks(g, day_index)
    st = st[(asof - pd.to_datetime(st["date"])).dt.days <= 30] if len(st) else st

    def strongest(flag):
        x = st[st["flag"] == flag]
        if x.empty:
            return 0, 0.0, []
        k = x["move"].idxmax()
        return int(x["run"][k]), float(x["move"][k]), x["bands"][k]
    (ln, lm, lb), (un, um, ub) = strongest("L"), strongest("H")
    loss, gain = 1 - float(np.exp(-lm)), float(np.exp(um)) - 1
    crash = ((w / 2) * _clip01(drop / cfg["crash_full_drop"]), (w / 2) * _clip01(loss / cfg["crash_full_streak_loss"]))
    pump = ((w / 2) * _clip01(rise / cfg["pump_now_full_rise"]), (w / 2) * _clip01(gain / cfg["pump_now_full_streak_gain"]))
    side = "pump" if sum(pump) > sum(crash) else "crash"
    reasons = []
    if side == "crash":
        if drop >= 0.2:
            reasons.append((crash[0], f"Down {drop:.0%} from its high of the last 60 trading days"))
        if ln >= 2 and loss >= 0.03:
            reasons.append((crash[1], f"{ln} lower circuits in a row within the last month ({band_text(lb)}): about −{loss:.0%}"))
    else:
        if rise >= 0.3:
            reasons.append((pump[0], f"Up {rise:.0%} from its low of the last 60 trading days"))
        if un >= 2 and gain >= 0.03:
            reasons.append((pump[1], f"{un} upper circuits in a row within the last month ({band_text(ub)}): about +{gain:.0%}"))
    det = {"side": side, "drop_60d_pct": round(drop * 100, 1), "lower_streak_30d": ln, "lower_streak_loss_pct": round(loss * 100, 1),
           "rise_60d_pct": round(rise * 100, 1), "upper_streak_30d": un, "upper_streak_gain_pct": round(gain * 100, 1)}
    return sum(pump if side == "pump" else crash), det, reasons


def factor_size(series: str, mcap: float | None, price: float, w: float) -> tuple[float, dict, list]:
    """Micro-cap, penny price and SME platform: easier to move. Raw points out of 10, scaled to w."""
    pts, reasons = 0.0, []
    if mcap is not None and mcap == mcap:
        p = 6 if mcap < 100 else 4 if mcap < 500 else 1 if mcap < 1000 else 0
        if p:
            pts += p
            reasons.append((p, f"{'Micro' if mcap < 500 else 'Small'}-cap: {_cr(mcap)} market cap"))
    p = 2 if price < 10 else 1 if price < 20 else 0
    if p:
        pts += p
        reasons.append((p, f"Penny-priced: ₹{price:,.2f}"))
    if series in ("SM", "ST") or series in BSE_SME_GROUPS:
        pts += 2
        reasons.append((2, f"Listed on the SME platform ({series})"))
    scale = w / 10
    return min(w, pts * scale), {}, [(r * scale, t) for r, t in reasons]


def factor_promoter(info: dict | None, legacy_pct: float | None, w: float, cfg: dict,
                    trades: dict | None = None, peak_date: str | None = None) -> tuple[float, dict, list]:
    """Promoters selling over the last year (two thirds of w) + very high holding (one third).

    Selling = the larger of the fall in quarterly promoter holding (shareholding filings) and the net % of
    the company promoters sold on the market (SAST Reg 29 disclosures), plus shares lost to pledge
    invocation. Selling within ~3 months of the price peak earns a 25% bonus (the 'dump')."""
    pct = info["latest_pct"] if info else legacy_pct
    reasons, level_pts, sell_pts = [], 0.0, 0.0
    if pct is not None:
        if pct >= 74:
            level_pts = w / 3
        elif pct >= 70:
            level_pts = w / 5
        if level_pts:
            reasons.append((level_pts, f"Promoters hold {pct:.1f}%, leaving a small free float"))
    drop_sh = -info["change_pp"] if info else 0.0
    net_sold = (trades or {}).get("net_sold_pct", 0.0) or 0.0
    invoked = (trades or {}).get("pledge_invoked_pct", 0.0) or 0.0
    drop = max(drop_sh, net_sold) + invoked
    full = cfg["promoter_drop_full_pp"]
    if drop >= 1:
        sell = _clip01((drop - 1) / (full - 1))
        near_peak = False
        if trades and trades.get("first_sale") and peak_date:
            pk = pd.Timestamp(peak_date)
            near_peak = (pd.Timestamp(trades["last_sale"]) >= pk - pd.Timedelta(days=90)
                         and pd.Timestamp(trades["first_sale"]) <= pk + pd.Timedelta(days=90))
        sell_pts = (2 * w / 3) * min(1.0, sell * (1.25 if near_peak else 1.0))
        if net_sold >= 1 and net_sold >= drop_sh:
            when = f"{_month(trades['first_sale'])}" + (f" – {_month(trades['last_sale'])}" if _month(trades['last_sale']) != _month(trades['first_sale']) else "")
            text = f"Promoters sold {net_sold:.1f}% of the company on the market ({when})"
        elif drop_sh >= 1:
            text = (f"Promoters cut their stake from {info['earliest_pct']:.1f}% to {info['latest_pct']:.1f}% "
                    f"({_month(info['earliest_date'])} → {_month(info['latest_date'])})")
        else:
            text = None
        if text:
            reasons.append((sell_pts * (1 - (invoked / drop if drop else 0)), text + (", around the price peak" if near_peak else "")))
        if invoked >= 0.5:
            reasons.append((sell_pts * invoked / drop, f"Lenders sold {invoked:.1f}% of the company from pledged promoter shares"))
    det = {"selling_pp": round(drop, 2)} if drop >= 1 else {}
    return level_pts + sell_pts, det, reasons


SURV_POINTS = {  # raw points (out of 15) and wording for each NSE surveillance flag
    "gsm": (10, "In NSE's Graded Surveillance Measure (GSM){stage}"),
    "esm": (8, "In NSE's Enhanced Surveillance Measure (ESM){stage}"),
    "asm_long": (7, "In NSE's long-term Additional Surveillance Measure (ASM){stage}"),
    "asm_short": (5, "In NSE's short-term Additional Surveillance Measure (ASM){stage}"),
    "sms": (10, "NSE flagged unsolicited SMS tips about this stock"),
    "social_media": (10, "NSE flagged promotion of this stock on social media"),
    "bz_series": (4, "In the BZ/SZ series (non-compliant company)"),
    "encumbered": (4, "Over 50% of promoter shares are encumbered (pledged)"),
    "pledge": (2, "Promoters have pledged shares"),
    "insolvency": (3, "Company is under an insolvency resolution process"),
    "default": (3, "NSE flags a default by the company"),
    "few_traders": (2, "Fewer than 100 unique traders in the last 30 days"),
}


def factor_surveillance(flags: dict | None, series: str, w: float) -> tuple[float, dict, list]:
    """NSE's own surveillance measures for the stock today, plus trade-for-trade (BE/BZ) series."""
    flags = dict(flags or {})
    reasons = []
    for key, (p, text) in SURV_POINTS.items():
        if key in flags:
            stage = flags[key]
            extra = min(3, max(0, stage - 1)) if key in ("gsm", "esm", "asm_long", "asm_short") else 0
            reasons.append((p + extra, text.format(stage=f", stage {stage}" if 0 < stage < 50 else "")))
    if series in ("BE", "BZ") and "bz_series" not in flags:
        reasons.append((3, f"In the trade-for-trade segment ({series})"))
    elif series in BSE_SURVEILLANCE_GROUPS:
        reasons.append((4, f"In BSE's {series} group (trade-for-trade / surveillance)"))
    raw = sum(p for p, _ in reasons)
    scale = w / 15
    return min(w, raw * scale), {"flags": flags}, [(p * scale, t) for p, t in sorted(reasons, key=lambda x: -x[0])]


# ═══════════════════════════════════════════════════════════════════════
#  DESCRIPTIVE ANALYSIS (for the stock page and the Excel report)
# ═══════════════════════════════════════════════════════════════════════
def analyze_mcap(g: pd.DataFrame) -> dict:
    m = g.dropna(subset=["mcap_cr"])
    if len(m) < 20:
        return {"error": "Not enough Mcap data"}
    peak, trough, cur = m.loc[m["mcap_cr"].idxmax()], m.loc[m["mcap_cr"].idxmin()], m.iloc[-1]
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


def analyze_price(g: pd.DataFrame) -> dict:
    """High/low on split- and bonus-adjusted prices."""
    hi, lo = g.loc[g["adj_high"].idxmax()], g.loc[g["adj_low"].idxmin()]
    yearly = []
    for y, yg in g.groupby(g["date"].dt.year):
        h, l = yg.loc[yg["adj_high"].idxmax()], yg.loc[yg["adj_low"].idxmin()]
        yearly.append({"year": int(y), "high": round(h["adj_high"], 2), "high_date": _d(h["date"]),
                       "low": round(l["adj_low"], 2), "low_date": _d(l["date"]),
                       "var_pct": round((h["adj_high"] - l["adj_low"]) / l["adj_low"] * 100, 1) if l["adj_low"] > 0 else 0})
    return {"overall_high": round(hi["adj_high"], 2), "overall_high_date": _d(hi["date"]),
            "overall_low": round(lo["adj_low"], 2), "overall_low_date": _d(lo["date"]),
            "overall_var_pct": round((hi["adj_high"] - lo["adj_low"]) / lo["adj_low"] * 100, 1) if lo["adj_low"] > 0 else 0,
            "adjusted": bool((g["adj_factor"] != 1).any()),
            "yearly_prices": sorted(yearly, key=lambda x: x["year"], reverse=True)}


def analyze_delivery(g: pd.DataFrame) -> dict:
    d = g.dropna(subset=["deliv_pct"])
    if d.empty:
        return {"error": "No delivery data", "latest_year_avg": None, "yearly_avg": []}
    yearly = d.groupby(d["date"].dt.year)["deliv_pct"].mean().round(2)
    return {"yearly_avg": [{"year": int(y), "avg_deliv_pct": float(a)} for y, a in sorted(yearly.items(), reverse=True)],
            "latest_year_avg": float(yearly.iloc[-1])}


def weekly_chart(g: pd.DataFrame) -> dict:
    """Weekly points (Friday-ending weeks) for the website charts."""
    w = g.set_index("date").resample("W-FRI").agg({"adj_close": "last", "mcap_cr": "last", "adj_volume": "sum"})
    w = w[w["adj_close"].notna()]
    nz = lambda v, d: None if pd.isna(v) else round(float(v), d)
    return {"t": [d.strftime("%Y-%m-%d") for d in w.index],
            "close": [nz(v, 2) for v in w["adj_close"]],
            "mcap": [nz(v, 1) for v in w["mcap_cr"]],
            "volume": [None if pd.isna(v) or v == 0 else int(v) for v in w["adj_volume"]]}


# ═══════════════════════════════════════════════════════════════════════
#  FUNDAMENTALS (optional promoter-holding CSV)
# ═══════════════════════════════════════════════════════════════════════
def normalize_symbol(sym: str) -> str:
    s = str(sym).strip().upper()
    for suffix in ("-EQ", "-BE", "-SM", "-ST", "-BZ", "-BL"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
    return s.strip()


def load_fundamentals_table(path: Path) -> dict:
    """Screener-style export (NSE Code, Sales, Price to Earning, Industry PE, EPS, ...) -> {SYMBOL: {metric: value}}."""
    df = pd.read_csv(path, dtype=str, encoding="utf-8-sig")
    df.columns = [c.strip() for c in df.columns]
    cols = {c.lower(): c for c in df.columns}
    sym = next((cols[c] for c in ("nse code", "nse symbol", "symbol") if c in cols), None)
    isin_col = next((cols[c] for c in ("isin code", "isin") if c in cols), None)
    bse_col = cols.get("bse code")
    want = {"sales": "sales", "pe": "price to earning", "industry_pe": "industry pe", "eps": "eps",
            "pb": "price to book value", "profit_growth_3y": "profit growth 3years",
            "qtr_profit_growth": "yoy quarterly profit growth", "cfo_to_profit": "cash from operations to net profit",
            "mcap": "market capitalization", "industry": "industry"}
    out = {}
    for _, r in df.iterrows():
        s = normalize_symbol(r[sym]) if sym and isinstance(r[sym], str) and r[sym].strip() else None
        rec = {}
        for k, c in want.items():
            if c in cols:
                v = r[cols[c]]
                rec[k] = v.strip() if k == "industry" and isinstance(v, str) else pd.to_numeric(v, errors="coerce")
        rec = {k: (None if isinstance(v, float) and v != v else v) for k, v in rec.items()}
        if s:
            out[s] = rec
        if bse_col and isinstance(r[bse_col], str) and r[bse_col].strip():
            out["BSECODE:" + r[bse_col].strip().split(".")[0].lstrip("0")] = rec
        if isin_col and isinstance(r[isin_col], str) and r[isin_col].strip():
            out["ISIN:" + r[isin_col].strip().upper()] = rec   # also findable by ISIN
    return out


def factor_fundamentals(f: dict | None, mcap: float | None, ret_6m: float | None, w: float) -> tuple[float, dict, list]:
    """Price running far ahead of the business. Raw points out of 10, scaled to w."""
    if not f:
        return 0.0, {}, []
    reasons = []
    sales = f.get("sales")
    m = mcap if mcap is not None else f.get("mcap")
    if m and sales is not None:
        if sales < 1 and m >= 50:
            reasons.append((4, f"Almost no sales (₹{sales:.1f} Cr a year) behind a {_cr(m)} market cap"))
        elif sales > 0 and m / sales >= 20:
            reasons.append((3, f"Market cap is {m / sales:,.0f}x annual sales ({_cr(m)} vs ₹{sales:,.1f} Cr)"))
    pe, ipe, eps = f.get("pe"), f.get("industry_pe"), f.get("eps")
    if pe and ipe and pe > 50 and pe > 3 * ipe:
        reasons.append((3, f"PE of {pe:,.0f} vs {ipe:,.0f} for its industry"))
    if ret_6m is not None and ret_6m >= 0.5:
        losing = eps is not None and eps <= 0
        falling = (f.get("qtr_profit_growth") is not None and f["qtr_profit_growth"] < 0) or \
                  (f.get("profit_growth_3y") is not None and f["profit_growth_3y"] < 0)
        if losing:
            reasons.append((3, f"Price up {ret_6m:.0%} in 6 months while the company is loss-making"))
        elif falling:
            reasons.append((2, f"Price up {ret_6m:.0%} in 6 months while profits are falling"))
    cfo = f.get("cfo_to_profit")
    if cfo is not None and eps is not None and eps > 0 and cfo < 0.3:
        reasons.append((1, "Reported profit isn't backed by operating cash flow"))
    if f.get("pb") and f["pb"] > 15:
        reasons.append((1, f"Price is {f['pb']:,.0f}x book value"))
    raw = min(10, sum(p for p, _ in reasons))
    scale = w / 10
    return raw * scale, {}, [(p * scale, t) for p, t in sorted(reasons, key=lambda x: -x[0])]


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
#  SCORING ONE STOCK / ALL STOCKS
# ═══════════════════════════════════════════════════════════════════════
def score_stock(g: pd.DataFrame, asof: pd.Timestamp, day_index: dict, promoter: float | None, cfg: dict,
                actions: list | None = None, holding: dict | None = None, surveillance: dict | None = None,
                trades: dict | None = None, fund: dict | None = None) -> dict:
    W = cfg["weights"]
    g = adjust_prices(g, actions)
    g["band"], g["circuit_band"] = real_circuits(g)
    series = g["series"].iloc[-1]
    m_rows = g.dropna(subset=["mcap_cr"])
    cur_mcap = float(m_rows["mcap_cr"].iloc[-1]) if len(m_rows) and (asof - m_rows["date"].iloc[-1]).days <= 30 else None
    if cur_mcap is None and fund and fund.get("mcap"):
        cur_mcap = float(fund["mcap"])                  # e.g. BSE-only stocks: from the fundamentals file
    price = float(g["close"].iloc[-1])

    out = {}
    out["pump_dump"] = factor_pump_dump(g, asof, W["pump_dump"], cfg)
    out["circuits"] = factor_circuits(g, asof, day_index, W["circuits"], cfg)
    out["volume"] = factor_volume(g, asof, W["volume"], cfg)
    out["mcap"] = factor_mcap(g, asof, W["mcap"], cfg)
    out["size"] = factor_size(series, cur_mcap, price, W["size"])
    out["crash_now"] = factor_crash_now(g, asof, day_index, W["crash_now"], cfg)
    # shown on the stock page, not scored
    _, promoter_det, promoter_notes = factor_promoter(holding, promoter, 1.0, cfg, trades, out["pump_dump"][1].get("peak_date"))
    out["surveillance"] = factor_surveillance(surveillance, series, W["surveillance"])
    c = g["adj_close"].to_numpy(dtype=float)
    past = g[g["date"] <= asof - pd.Timedelta(days=182)]
    ret_6m = float(c[-1] / past["adj_close"].iloc[-1] - 1) if len(past) and past["adj_close"].iloc[-1] > 0 else None
    out["fundamentals"] = factor_fundamentals(fund, cur_mcap, ret_6m, W["fundamentals"])

    factors = {k: round(v[0], 1) for k, v in out.items()}
    reasons = sorted(((p, k, t) for k, v in out.items() for p, t in v[2]), key=lambda x: -x[0])
    score = round(sum(v[0] for v in out.values()), 1)
    circ = out["circuits"][1]
    return {
        "series": series, "last_close": round(price, 2), "current_mcap_cr": None if cur_mcap is None else round(cur_mcap, 2),
        "risk_score": score, "factors": factors,
        "reasons": [{"factor": k, "points": round(p, 1), "text": t} for p, k, t in reasons],
        "pump_dump": out["pump_dump"][1], "volume_detail": out["volume"][1], "promoter_detail": promoter_det,
        "promoter_notes": [t for _, t in promoter_notes], "crash_detail": out["crash_now"][1], "mcap_detail": out["mcap"][1],
        "circuit_analysis": circ, "corporate_actions": g.attrs.get("corporate_actions", []),
        "g": g,  # kept for the descriptive analysis; removed before output
    }


def assign_levels(results: list[dict], cfg: dict) -> None:
    """Relative levels: rank all scored stocks; top shares become CRITICAL/HIGH/MEDIUM if above minimum scores."""
    scored = sorted((r for r in results if "risk_score" in r), key=lambda r: (-r["risk_score"], r["symbol"]))
    n = len(scored)
    lv = cfg["levels"]
    cuts = [("CRITICAL", lv["critical_top_pct"]), ("HIGH", lv["critical_top_pct"] + lv["high_next_pct"]),
            ("MEDIUM", lv["critical_top_pct"] + lv["high_next_pct"] + lv["medium_next_pct"])]
    mins = {"CRITICAL": lv["critical_min_score"], "HIGH": lv["high_min_score"], "MEDIUM": lv["medium_min_score"]}
    def group(r):
        return r["symbol"].startswith("BSE:") if cfg.get("levels_per_exchange") else False
    sizes: dict = {}
    for r in scored:
        sizes[group(r)] = sizes.get(group(r), 0) + 1
    seen: dict = {}
    for i, r in enumerate(scored, 1):
        r["rank"] = i
        seen[group(r)] = seen.get(group(r), 0) + 1
        pct = seen[group(r)] / sizes[group(r)] * 100
        r["risk_label"] = "LOW"
        for name, top in cuts:  # e.g. top-2% but below the CRITICAL minimum -> falls through to HIGH
            if pct <= top and r["risk_score"] >= mins[name]:
                r["risk_label"] = name
                break
        f = r["factors"]
        r["summary_text"] = (f"Score {r['risk_score']}/100 ({r['risk_label']}, #{i} of {n}). "
                             + ", ".join(f"{FACTOR_LABELS[k]} {f[k]:g}/{cfg['weights'][k]}" for k in FACTORS))


def analyze_all(panel: pd.DataFrame, names: dict, fundamentals: dict, cfg: dict,
                recent_days: int = 5, detail: bool = True,
                corp_actions: pd.DataFrame | None = None, shareholding: dict | None = None,
                surveillance: dict | None = None, promoter_trades: dict | None = None,
                fundamentals_table: dict | None = None, isins: dict | None = None,
                former_symbols: dict | None = None, bse_codes: dict | None = None) -> tuple[list[dict], dict]:
    """Score every stock that traded in the last `recent_days` market days.

    detail=False skips the descriptive extras (used to compute the previous day's ranking quickly)."""
    panel = one_row_per_day(panel)
    calendar = sorted(panel["date"].unique())
    asof = pd.Timestamp(calendar[-1])
    day_index = {pd.Timestamp(t): i for i, t in enumerate(calendar)}
    recent = set(pd.Timestamp(t) for t in calendar[-recent_days:])
    bse_codes = bse_codes or {}
    by_sym: dict = {}
    if corp_actions is not None and not corp_actions.empty:
        for sym, ex, f, purpose in zip(corp_actions["symbol"], corp_actions["ex_date"], corp_actions["factor"], corp_actions["purpose"]):
            by_sym.setdefault(sym, []).append((ex, float(f), purpose))
    results = []
    for sym, g in panel.groupby("symbol", sort=True):
        g = g.sort_values("date").reset_index(drop=True)
        if pd.Timestamp(g["date"].iloc[-1]) not in recent:
            continue  # delisted / suspended / not trading any more
        isin = (isins or {}).get(sym)
        base = {"symbol": sym, "company": names.get(sym, ""), "series": g["series"].iloc[-1], "isin": isin,
                "former_symbols": (former_symbols or {}).get(sym, [])}
        if len(g) < cfg["min_trading_days"]:
            results.append({**base, "error": f"Only {len(g)} trading days (needs {cfg['min_trading_days']})"})
            continue
        holding = (shareholding or {}).get(sym)
        promoter = holding["latest_pct"] if holding else fundamentals.get(normalize_symbol(sym))
        flags = (surveillance or {}).get(sym)
        trades = (promoter_trades or {}).get(sym)
        ft = fundamentals_table or {}
        fund = (ft.get("ISIN:" + isin) if isin else None) \
            or (ft.get("BSECODE:" + bse_codes.get(sym, "")) if sym.startswith("BSE:") else ft.get(normalize_symbol(sym))) \
            or next((ft[o] for o in (former_symbols or {}).get(sym, []) if o in ft), None)
        s = score_stock(g, asof, day_index, promoter, cfg, by_sym.get(sym), holding, flags, trades, fund)
        gg = s.pop("g")
        res = {**base, **s, "promoter_holding": promoter, "shareholding": holding, "surveillance": flags or {},
               "promoter_trades": trades, "fundamentals": fund,
               "date_from": _d(gg["date"].iloc[0]), "date_to": _d(gg["date"].iloc[-1]), "trading_days": int(len(gg))}
        if detail:
            m_rows = gg.dropna(subset=["mcap_cr"])
            res.update(
                mcap_analysis=analyze_mcap(gg), price_analysis=analyze_price(gg), delivery_analysis=analyze_delivery(gg),
                mcap_data_range=({"first_date": _d(m_rows["date"].iloc[0]), "last_date": _d(m_rows["date"].iloc[-1])}
                                 if not m_rows.empty else {}),
                circuit_data_range=({"first_date": s["circuit_analysis"]["first_circuit_date"],
                                     "last_date": s["circuit_analysis"]["last_circuit_date"]}
                                    if s["circuit_analysis"]["total"] else {}),
                chart=weekly_chart(gg))
        results.append(res)
    assign_levels(results, cfg)
    m_all = panel.dropna(subset=["mcap_cr"])
    v_all = panel.dropna(subset=["volume"]) if "volume" in panel else panel.iloc[0:0]
    meta = {
        "as_of": _d(asof), "window_from": _d(calendar[0]), "trading_days": len(calendar),
        "mcap_data_from": _d(m_all["date"].min()) if not m_all.empty else None,
        "volume_data_from": _d(v_all["date"].min()) if not v_all.empty else None,
        "circuit_data_from": _d(calendar[0]),
    }
    return results, meta
