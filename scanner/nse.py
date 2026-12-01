"""Parse NSE's daily files and keep one small file per trading day in store/daily/.

Sources (all public, from nsearchives.nseindia.com / .in):

* ``sec_bhavdata_full_DDMMYYYY.csv``  price (open/high/low/close) and delivery % for every security.
* ``PRDDMMYY.zip`` (the daily "PR" report), of which two members are used:
    - ``bhDDMMYYYY.csv``   band hits: securities that hit their upper (H) or lower (L) price band, i.e. a circuit.
    - ``mcapDDMMYYYY.csv`` market cap of every listed security. NSE added this file to the zip in early 2024;
                           older zips don't have it, so Mcap history starts there.

Each trading day is reduced to ``store/daily/YYYY/YYYY-MM-DD.csv.gz`` with one row per equity security:

    symbol, series, close, high, low, deliv_pct, mcap_cr, band

That is all ``build.py`` needs, so the large raw files are never kept.
"""
from __future__ import annotations

import gzip
import io
import json
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "store"
DAILY = STORE / "daily"
NAMES = STORE / "names.json"

# Equity series worth scanning: EQ (normal), BE/BZ (trade-for-trade / surveillance), SM/ST (SME platform).
# Bonds (GS, GB, N*), ETFs, REITs (RR) and InvITs (IV) are left out.
EQUITY_SERIES = ("EQ", "BE", "BZ", "SM", "ST")
# NSE's files are ASCII, but a few old ones contain stray non-UTF-8 bytes in company names.
# latin-1 accepts every byte, so those files still parse instead of failing the whole day.
CSV_ENCODING = "latin-1"
COLUMNS = ["symbol", "series", "close", "high", "low", "deliv_pct", "mcap_cr", "band"]


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    """Strip padding from NSE's headers and text values."""
    df.columns = [str(c).strip() for c in df.columns]
    for c in df.columns:  # works for both object and pandas' newer string dtype
        df[c] = df[c].map(lambda v: v.strip() if isinstance(v, str) else v)
    return df


def _col(df: pd.DataFrame, *names: str) -> str:
    """Find a column by any of several names (case-insensitive)."""
    lookup = {c.upper(): c for c in df.columns}
    for n in names:
        if n.upper() in lookup:
            return lookup[n.upper()]
    raise KeyError(f"none of {names} in columns {list(df.columns)}")


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.astype(str).str.replace(",", "").str.strip(), errors="coerce")


def bhavdata_date(data: bytes) -> date | None:
    """The trading date printed inside a sec_bhavdata_full file (its DATE1 column).

    On market holidays NSE serves the previous trading day's file under the holiday's name,
    so this - not the file name - says which day the prices are really for."""
    df = _clean(pd.read_csv(io.BytesIO(data), dtype=str, skipinitialspace=True, encoding=CSV_ENCODING, nrows=5))
    d = pd.to_datetime(df[_col(df, "DATE1")], format="%d-%b-%Y", errors="coerce").dropna()
    return d.iloc[0].date() if len(d) else None


def parse_bhavdata(data: bytes) -> pd.DataFrame:
    """sec_bhavdata_full CSV -> symbol, series, close, high, low, deliv_pct (equity series only)."""
    df = _clean(pd.read_csv(io.BytesIO(data), dtype=str, skipinitialspace=True, encoding=CSV_ENCODING))
    out = pd.DataFrame({
        "symbol": df[_col(df, "SYMBOL")].str.upper(),
        "series": df[_col(df, "SERIES")].str.upper(),
        "close": _num(df[_col(df, "CLOSE_PRICE")]),
        "high": _num(df[_col(df, "HIGH_PRICE")]),
        "low": _num(df[_col(df, "LOW_PRICE")]),
        "deliv_pct": _num(df[_col(df, "DELIV_PER")]),   # "-" for trade-for-trade rows -> NaN
    })
    out = out[out["series"].isin(EQUITY_SERIES) & out["close"].notna()]
    return out.reset_index(drop=True)


def parse_mcap(data: bytes) -> pd.DataFrame:
    """mcapDDMMYYYY.csv -> symbol, series, name, mcap_cr."""
    df = _clean(pd.read_csv(io.BytesIO(data), dtype=str, skipinitialspace=True, encoding=CSV_ENCODING))
    out = pd.DataFrame({
        "symbol": df[_col(df, "Symbol")].str.upper(),
        "series": df[_col(df, "Series")].str.upper(),
        "name": df[_col(df, "Security Name")].fillna(""),
        "mcap_cr": _num(df[_col(df, "Market Cap(Rs.)", "Market Cap (Rs.)", "Market Cap")]) / 1e7,
    })
    return out[out["series"].isin(EQUITY_SERIES) & out["mcap_cr"].notna()].reset_index(drop=True)


def parse_bandhits(data: bytes) -> pd.DataFrame:
    """bhDDMMYYYY.csv -> symbol, series, name, band ('H' upper circuit / 'L' lower circuit)."""
    df = _clean(pd.read_csv(io.BytesIO(data), dtype=str, skipinitialspace=True, encoding=CSV_ENCODING, index_col=False))
    out = pd.DataFrame({
        "symbol": df[_col(df, "SYMBOL")].str.upper(),
        "series": df[_col(df, "SERIES")].str.upper(),
        "name": df[_col(df, "SECURITY")].fillna(""),
        "band": df[_col(df, "HIGH/LOW")].fillna("").str.upper().str[:1],
    })
    return out[out["series"].isin(EQUITY_SERIES) & out["band"].isin(["H", "L"])].reset_index(drop=True)


def read_pr_zip(data: bytes) -> tuple[pd.DataFrame | None, pd.DataFrame | None]:
    """PR zip -> (band hits, mcap). Either is None when the zip doesn't have that file."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = {n.lower(): n for n in z.namelist()}
        bh = next((names[n] for n in names if n.startswith("bh") and n.endswith(".csv")), None)
        mc = next((names[n] for n in names if n.startswith("mcap") and n.endswith(".csv")), None)
        return (parse_bandhits(z.read(bh)) if bh else None,
                parse_mcap(z.read(mc)) if mc else None)


def combine_day(bhav: pd.DataFrame, bandhits: pd.DataFrame | None, mcap: pd.DataFrame | None) -> pd.DataFrame:
    """One row per traded equity security with its price, delivery, Mcap and circuit flag."""
    day = bhav.copy()
    keys = ["symbol", "series"]
    if mcap is not None and not mcap.empty:
        day = day.merge(mcap[keys + ["mcap_cr"]].drop_duplicates(keys), on=keys, how="left")
    else:
        day["mcap_cr"] = float("nan")
    if bandhits is not None and not bandhits.empty:
        day = day.merge(bandhits[keys + ["band"]].drop_duplicates(keys), on=keys, how="left")
    else:
        day["band"] = None
    day["band"] = day["band"].fillna("")
    return day[COLUMNS].drop_duplicates(keys).sort_values(keys).reset_index(drop=True)


def names_from(*frames: pd.DataFrame | None) -> dict:
    out = {}
    for f in frames:
        if f is not None and "name" in f:
            for s, n in zip(f["symbol"], f["name"]):
                if isinstance(n, str) and n and n.lower() != "nan":
                    out[s] = " ".join(n.split())
    return out


# ── store ──────────────────────────────────────────────────────────────

def day_path(d: date, root: Path = DAILY) -> Path:
    return root / f"{d.year}" / f"{d.isoformat()}.csv.gz"


def write_day(d: date, df: pd.DataFrame, root: Path = DAILY) -> Path:
    p = day_path(d, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    text = df.to_csv(index=False, float_format="%.2f", lineterminator="\n")
    # mtime=0 so the same data always gives the same bytes (no noise in git)
    with open(p, "wb") as fh, gzip.GzipFile(fileobj=fh, mode="wb", mtime=0, filename="") as gz:
        gz.write(text.encode())
    return p


def stored_days(root: Path = DAILY) -> list[date]:
    return sorted(date.fromisoformat(p.name[:10]) for p in root.glob("*/*.csv.gz"))


def load_days(start: date, end: date, root: Path = DAILY) -> pd.DataFrame:
    """All stored days in [start, end] as one DataFrame with a `date` column."""
    frames = []
    for d in stored_days(root):
        if start <= d <= end:
            f = pd.read_csv(day_path(d, root), dtype={"symbol": str, "series": str, "band": str},
                            keep_default_na=False, na_values=[""])
            f["date"] = pd.Timestamp(d)
            frames.append(f)
    if not frames:
        return pd.DataFrame(columns=COLUMNS + ["date"])
    df = pd.concat(frames, ignore_index=True)
    df["band"] = df["band"].fillna("")
    return df


def update_names(new: dict, path: Path = NAMES) -> None:
    try:
        names = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        names = {}
    names.update(new)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(sorted(names.items())), indent=0, ensure_ascii=False), encoding="utf-8")


def load_names(path: Path = NAMES) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
