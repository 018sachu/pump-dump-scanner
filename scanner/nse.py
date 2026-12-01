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
import re
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "store"
DAILY = STORE / "daily"
NAMES = STORE / "names.json"
CORP_ACTIONS = STORE / "corporate_actions.csv"
CORP_SCANNED = STORE / "corporate_actions_scanned.json"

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

    prev_close is the previous day's close as NSE reports it (not adjusted for splits/bonuses; those
    come from the corporate-action lists, see parse_corp_actions)."""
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


# ── corporate actions (bcDDMMYYYY.csv in the PR zip) ─────────────────────
# Each day's file lists upcoming book closures / record dates with their ex-date and PURPOSE, e.g.
# "BONUS 1:1", "FVSPLT FRM RS 10 TO RS 2", "FV SPLT FRM RS10 TO RE1", "INTDIV - RS 15 PER SH".
# Only actions that change the number of shares (splits, bonuses, consolidations) matter for prices.
_SPLIT = re.compile(r"(?:SPL?I?T|SUB[- ]?DIV|CONSOL)\w*.*?FRO?M\s*R[SE]\.?\s*([\d.]+).*?TO\s*R[SE]\.?\s*([\d.]+)")
_BONUS = re.compile(r"BONUS\s*(?:ISSUE)?\s*-?\s*(\d+)\s*:\s*(\d+)")


def price_factor(purpose: str) -> float | None:
    """Multiplier for prices *before* the ex-date, or None if the action doesn't change the share count.

    Split from face value 10 to 2 -> 0.2. Bonus a:b (a new shares for every b held) -> b / (a + b).
    Consolidation from 1 to 10 -> 10. Several actions in one PURPOSE multiply."""
    p = str(purpose).upper()
    f = 1.0
    for old, new in _SPLIT.findall(p):
        try:
            if float(old) > 0 and float(new) > 0:
                f *= float(new) / float(old)
        except ValueError:
            pass
    for a, b in _BONUS.findall(p):
        if int(a) > 0 and int(b) > 0:
            f *= int(b) / (int(a) + int(b))
    return None if abs(f - 1) < 1e-9 else f


def _parse_dates(s: pd.Series) -> pd.Series:
    """ISO dates (newer files) first, then day-first formats like 04-JAN-2021 / 04/01/2021 (older files)."""
    iso = pd.to_datetime(s, errors="coerce", format="%Y-%m-%d")
    rest = iso.isna() & s.notna()
    if rest.any():
        iso[rest] = pd.to_datetime(s[rest], errors="coerce", format="mixed", dayfirst=True)
    return iso


def parse_corp_actions(data: bytes) -> pd.DataFrame:
    """bc CSV -> symbol, ex_date, purpose, factor (share-count-changing equity actions only)."""
    df = _clean(pd.read_csv(io.BytesIO(data), dtype=str, skipinitialspace=True, encoding=CSV_ENCODING, on_bad_lines="skip"))
    if df.empty:
        return pd.DataFrame(columns=["symbol", "ex_date", "purpose", "factor"])
    out = pd.DataFrame({
        "symbol": df[_col(df, "SYMBOL")].str.upper(),
        "series": df[_col(df, "SERIES")].str.upper(),
        "ex_date": _parse_dates(df[_col(df, "EX_DT", "EX DATE", "EXDATE")]),
        "purpose": df[_col(df, "PURPOSE")].fillna("").str.upper(),
    })
    out = out[out["series"].isin(EQUITY_SERIES) & out["ex_date"].notna()]
    out["factor"] = out["purpose"].map(price_factor)
    out = out[out["factor"].notna()]
    out["ex_date"] = out["ex_date"].dt.strftime("%Y-%m-%d")
    return out[["symbol", "ex_date", "purpose", "factor"]].drop_duplicates(["symbol", "ex_date"]).reset_index(drop=True)


def read_corp_actions_from_zip(data: bytes) -> pd.DataFrame | None:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = {n.lower(): n for n in z.namelist()}
        bc = next((names[n] for n in names if n.startswith("bc") and n.endswith(".csv")), None)
        return parse_corp_actions(z.read(bc)) if bc else None


def save_corp_actions(new: pd.DataFrame | None, path: Path = None) -> int:
    """Merge newly seen actions into store/corporate_actions.csv. Returns how many were new."""
    path = path or CORP_ACTIONS
    if new is None or new.empty:
        return 0
    old = load_corp_actions(path)
    both = pd.concat([old, new], ignore_index=True).drop_duplicates(["symbol", "ex_date"], keep="last")
    both = both.sort_values(["ex_date", "symbol"]).reset_index(drop=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    both.to_csv(path, index=False, lineterminator="\n")
    return len(both) - len(old)


def load_corp_actions(path: Path = None) -> pd.DataFrame:
    path = path or CORP_ACTIONS
    if not path.exists():
        return pd.DataFrame(columns=["symbol", "ex_date", "purpose", "factor"])
    return pd.read_csv(path, dtype={"symbol": str, "ex_date": str, "purpose": str})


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
