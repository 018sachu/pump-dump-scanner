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
COLUMNS = ["symbol", "series", "close", "high", "low", "deliv_pct", "mcap_cr", "band",
           "prev_close", "volume", "turnover_lacs", "trades"]
# Columns added in v2 (from sec_bhavdata_full). Day files saved before v2 don't have them yet;
# `fetch_nse.py --upgrade` re-downloads just the bhavdata for those days and fills them in.
BHAV_EXTRA = ["prev_close", "volume", "turnover_lacs", "trades"]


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
    """sec_bhavdata_full CSV -> symbol, series, close, high, low, deliv_pct, prev_close, volume,
    turnover_lacs, trades (equity series only).

    prev_close is NSE's previous close *adjusted for corporate actions*: on a split/bonus ex-date it
    differs from the stock's actual last close, which is how build.py adjusts old prices."""
    df = _clean(pd.read_csv(io.BytesIO(data), dtype=str, skipinitialspace=True, encoding=CSV_ENCODING, on_bad_lines="skip"))
    out = pd.DataFrame({
        "symbol": df[_col(df, "SYMBOL")].str.upper(),
        "series": df[_col(df, "SERIES")].str.upper(),
        "close": _num(df[_col(df, "CLOSE_PRICE")]),
        "high": _num(df[_col(df, "HIGH_PRICE")]),
        "low": _num(df[_col(df, "LOW_PRICE")]),
        "deliv_pct": _num(df[_col(df, "DELIV_PER")]),   # "-" for trade-for-trade rows -> NaN
        "prev_close": _num(df[_col(df, "PREV_CLOSE")]),
        "volume": _num(df[_col(df, "TTL_TRD_QNTY")]),
        "turnover_lacs": _num(df[_col(df, "TURNOVER_LACS")]),
        "trades": _num(df[_col(df, "NO_OF_TRADES")]),
    })
    out = out[out["series"].isin(EQUITY_SERIES) & out["close"].notna()]
    return out.reset_index(drop=True)


def parse_mcap(data: bytes) -> pd.DataFrame:
    """mcapDDMMYYYY.csv -> symbol, series, name, mcap_cr."""
    df = _clean(pd.read_csv(io.BytesIO(data), dtype=str, skipinitialspace=True, encoding=CSV_ENCODING, on_bad_lines="skip"))
    out = pd.DataFrame({
        "symbol": df[_col(df, "Symbol")].str.upper(),
        "series": df[_col(df, "Series")].str.upper(),
        "name": df[_col(df, "Security Name")].fillna(""),
        "mcap_cr": _num(df[_col(df, "Market Cap(Rs.)", "Market Cap (Rs.)", "Market Cap")]) / 1e7,
    })
    return out[out["series"].isin(EQUITY_SERIES) & out["mcap_cr"].notna()].reset_index(drop=True)


def parse_bandhits(data: bytes) -> pd.DataFrame:
    """bhDDMMYYYY.csv -> symbol, series, name, band ('H' upper circuit / 'L' lower circuit)."""
    df = _clean(pd.read_csv(io.BytesIO(data), dtype=str, skipinitialspace=True, encoding=CSV_ENCODING, index_col=False, on_bad_lines="skip"))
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


def needs_upgrade(d: date, root: Path = None) -> bool:
    """True if a stored day predates the v2 columns (volume, adjusted previous close...)."""
    with gzip.open(day_path(d, root or DAILY), "rt") as fh:
        return "volume" not in fh.readline()


def upgrade_day(d: date, bhav: pd.DataFrame, root: Path = None) -> int:
    """Add the v2 bhavdata columns to an already stored day. Returns rows matched."""
    root = root or DAILY
    old = read_day(d, root).drop(columns=[c for c in BHAV_EXTRA if c in COLUMNS], errors="ignore")
    keys = ["symbol", "series"]
    new = old.merge(bhav[keys + BHAV_EXTRA].drop_duplicates(keys), on=keys, how="left")
    write_day(d, new[COLUMNS], root)
    return int(new["volume"].notna().sum())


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
    df = df.copy()
    for c in ("volume", "trades"):  # whole numbers: no ".00" in the file
        if c in df:
            df[c] = pd.to_numeric(df[c], errors="coerce").round().astype("Int64")
    text = df.to_csv(index=False, float_format="%.2f", lineterminator="\n")
    # mtime=0 so the same data always gives the same bytes (no noise in git)
    with open(p, "wb") as fh, gzip.GzipFile(fileobj=fh, mode="wb", mtime=0, filename="") as gz:
        gz.write(text.encode())
    return p


def stored_days(root: Path = DAILY) -> list[date]:
    return sorted(date.fromisoformat(p.name[:10]) for p in root.glob("*/*.csv.gz"))


def read_day(d: date, root: Path = DAILY) -> pd.DataFrame:
    f = pd.read_csv(day_path(d, root), dtype={"symbol": str, "series": str, "band": str},
                    keep_default_na=False, na_values=[""])
    for c in COLUMNS:  # day files saved before v2 lack the newer columns
        if c not in f:
            f[c] = float("nan")
    f["band"] = f["band"].fillna("")
    return f[COLUMNS]


def load_days(start: date, end: date, root: Path = DAILY) -> pd.DataFrame:
    """All stored days in [start, end] as one DataFrame with a `date` column."""
    frames = []
    for d in stored_days(root):
        if start <= d <= end:
            f = read_day(d, root)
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
