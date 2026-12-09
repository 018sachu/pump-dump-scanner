"""BSE-exclusive stocks (listed on BSE but not on NSE), from BSE's free daily files.

Sources (www.bseindia.com, no login):
* Bhavcopy, UDiFF format  /download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_<yyyymmdd>_F_0000.CSV  (from 8 Jul 2024)
* Bhavcopy, old format    /download/BhavCopy/Equity/EQ_ISINCODE_<ddmmyy>.zip                    (before that)
* Delivery                /BSEDATA/gross/<yyyy>/SCBSEALL<ddmm>.zip

Stocks are keyed as "BSE:<scrip code>" in store/bse_daily/ (same columns as the NSE day files), and only
ISINs not traded on NSE are kept, so dual-listed stocks aren't counted twice. BSE's files have no circuit
(band-hit) list, so circuits are detected: a close at the day's high (low) exactly one price band (2, 5, 10
or 20%) above (below) the previous close. Market cap comes from the fundamentals file, if loaded.
"""
from __future__ import annotations

import io
import json
import zipfile
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from scanner import nse

ROOT = Path(__file__).resolve().parents[1]
BSE_DAILY = ROOT / "store" / "bse_daily"
BSE_SCRIPS = ROOT / "store" / "bse_scrips.csv"          # scrip code, ticker, name, ISIN, group
HOST = "https://www.bseindia.com"
UDIFF_FROM = date(2024, 7, 8)
BANDS = (0.02, 0.05, 0.10, 0.20)
# BSE groups: T/XT/MT/TS = trade-for-trade, Z/ZP/ZY = non-compliant, M/MT/MS = SME platform
SURVEILLANCE_GROUPS = {"T", "XT", "TS", "Z", "ZP", "ZY", "MT"}
SME_GROUPS = {"M", "MT", "MS"}


def bhav_path(d: date) -> str:
    if d >= UDIFF_FROM:
        return f"/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_{d.strftime('%Y%m%d')}_F_0000.CSV"
    return f"/download/BhavCopy/Equity/EQ_ISINCODE_{d.strftime('%d%m%y')}.zip"


def delivery_path(d: date) -> str:
    return f"/BSEDATA/gross/{d.year}/SCBSEALL{d.strftime('%d%m')}.zip"


def _read_csv(data: bytes, **kw) -> pd.DataFrame:
    if data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            data = z.read(z.namelist()[0])
    if data.lstrip()[:1] == b"<":
        raise ValueError("not a CSV (HTML page)")
    df = pd.read_csv(io.BytesIO(data), dtype=str, encoding="latin-1", on_bad_lines="skip", **kw)
    df.columns = [str(c).strip() for c in df.columns]
    for c in df.columns:
        df[c] = df[c].map(lambda v: v.strip() if isinstance(v, str) else v)
    return df


def _is_equity_isin(s: pd.Series) -> pd.Series:
    # ISIN characters 8-9 are the security type; "01" = equity shares
    return s.str.match(r"^INE[A-Z0-9]{9}$", na=False) & (s.str[7:9] == "01")


def parse_bhav(data: bytes) -> tuple[pd.DataFrame, date | None]:
    """Either bhavcopy format -> (code, ticker, name, group, isin, close, high, low, prev_close, volume,
    turnover_lacs, trades), and the trading date printed inside the file."""
    df = _read_csv(data)
    num = lambda c: pd.to_numeric(df[c], errors="coerce")
    if "TckrSymb" in df:                                   # UDiFF
        df = df[df["FinInstrmTp"].str.upper() == "STK"]
        out = pd.DataFrame({"code": df["FinInstrmId"], "ticker": df["TckrSymb"].str.upper(), "name": df["FinInstrmNm"],
                            "group": df["SctySrs"].str.upper(), "isin": df["ISIN"].str.upper(),
                            "close": num("ClsPric"), "high": num("HghPric"), "low": num("LwPric"),
                            "prev_close": num("PrvsClsgPric"), "volume": num("TtlTradgVol"),
                            "turnover_lacs": num("TtlTrfVal") / 1e5, "trades": num("TtlNbOfTxsExctd")})
        d = pd.to_datetime(df["TradDt"], errors="coerce").dropna()
    else:                                                  # old format
        df = df[df["SC_TYPE"].str.upper() == "Q"]
        out = pd.DataFrame({"code": df["SC_CODE"], "ticker": None, "name": df["SC_NAME"],
                            "group": df["SC_GROUP"].str.upper(), "isin": df["ISIN_CODE"].str.upper(),
                            "close": num("CLOSE"), "high": num("HIGH"), "low": num("LOW"),
                            "prev_close": num("PREVCLOSE"), "volume": num("NO_OF_SHRS"),
                            "turnover_lacs": num("NET_TURNOV") / 1e5, "trades": num("NO_TRADES")})
        d = pd.to_datetime(df["TRADING_DATE"], format="%d-%b-%y", errors="coerce").dropna()
    out = out[_is_equity_isin(out["isin"]) & out["close"].notna()]
    return out.reset_index(drop=True), (d.iloc[0].date() if len(d) else None)


def parse_delivery(data: bytes) -> pd.DataFrame:
    """SCBSEALL -> code, deliv_pct."""
    df = _read_csv(data, sep="|")
    return pd.DataFrame({"code": df["SCRIP CODE"].str.lstrip("0"),
                         "deliv_pct": pd.to_numeric(df["DELV. PER."], errors="coerce")})


def detect_circuits(day: pd.DataFrame) -> pd.Series:
    """'H' / 'L' where the close sits at the day's high / low exactly one price band from the previous close."""
    c, h, l, p = (day[k].astype(float) for k in ("close", "high", "low", "prev_close"))
    tol = np.maximum(0.06, p * 0.0015)                      # tick size + rounding
    up = pd.Series(False, index=day.index)
    down = pd.Series(False, index=day.index)
    for b in BANDS:
        up |= (c - p * (1 + b)).abs() <= tol
        down |= (c - p * (1 - b)).abs() <= tol
    up &= (c >= h - 1e-9) & (c > p)
    down &= (c <= l + 1e-9) & (c < p)
    return pd.Series(np.where(up, "H", np.where(down, "L", "")), index=day.index)


def combine_day(bhav: pd.DataFrame, deliv: pd.DataFrame | None, nse_isins: set) -> pd.DataFrame:
    """BSE-only equities -> rows in the same layout as the NSE day files (symbol = BSE:<code>)."""
    b = bhav[~bhav["isin"].isin(nse_isins)].copy()
    b["code"] = b["code"].astype(str).str.lstrip("0")
    if deliv is not None and not deliv.empty:
        b = b.merge(deliv.drop_duplicates("code"), on="code", how="left")
    else:
        b["deliv_pct"] = np.nan
    b["band"] = detect_circuits(b)
    b["symbol"] = "BSE:" + b["code"]
    b["series"] = b["group"]
    b["mcap_cr"] = np.nan
    return b[nse.COLUMNS].drop_duplicates("symbol").sort_values("symbol").reset_index(drop=True)


def update_scrips(bhav: pd.DataFrame, path: Path = None) -> None:
    """Remember each scrip's ticker, name, group and ISIN (UDiFF has tickers; the old format doesn't)."""
    path = path or BSE_SCRIPS
    new = bhav.assign(code=bhav["code"].astype(str).str.lstrip("0"))[["code", "ticker", "name", "group", "isin"]]
    old = load_scrips(path)
    both = pd.concat([new, old], ignore_index=True)
    # keep the newest non-empty value of each field per code
    both = both.groupby("code", as_index=False).agg(lambda s: next((v for v in s if isinstance(v, str) and v), None))
    path.parent.mkdir(parents=True, exist_ok=True)
    both.sort_values("code").to_csv(path, index=False, lineterminator="\n")


def load_scrips(path: Path = None) -> pd.DataFrame:
    path = path or BSE_SCRIPS
    if not path.exists():
        return pd.DataFrame(columns=["code", "ticker", "name", "group", "isin"])
    return pd.read_csv(path, dtype=str)


def nse_isins() -> set:
    """Every ISIN known to trade on NSE (bhavcopy ISIN map + NSE's company lists)."""
    from scanner import fundamentals as fx
    s = set(nse.load_isin_map()["isin"].dropna())
    eq = fx.load_equity_list()
    if "isin" in eq:
        s |= set(eq["isin"].dropna())
    return s


def stored_days() -> list[date]:
    return nse.stored_days(BSE_DAILY)


def display_names(scrips: pd.DataFrame) -> tuple[dict, dict, dict]:
    """({BSE:code: company name}, {BSE:code: ticker}, {BSE:code: ISIN})."""
    key = "BSE:" + scrips["code"].astype(str)
    names = dict(zip(key, scrips["name"].fillna("")))
    tickers = dict(zip(key, scrips["ticker"]))
    isins = dict(zip(key, scrips["isin"]))
    return names, {k: v for k, v in tickers.items() if isinstance(v, str) and v}, isins
