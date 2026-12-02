"""Promoter shareholding (NSE shareholding-pattern exports) and NSE's surveillance indicators.

Shareholding: put one or more CSV exports from NSE's "Shareholding Pattern" page in inputs/shareholding/
(columns COMPANY, PROMOTER & PROMOTER GROUP (A), AS ON DATE, ...). They have company names but no
symbol, so names are matched to NSE symbols using NSE's official company lists (EQUITY_L / SME_EQUITY_L).

Surveillance: NSE's daily REG1_IND<ddmmyy>.csv lists, per symbol, GSM / ASM / ESM stages and other
flags; "100" means not flagged.
"""
from __future__ import annotations

import difflib
import io
import re
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
SHAREHOLDING_DIR = ROOT / "inputs" / "shareholding"
EQUITY_LIST = ROOT / "store" / "equity_list.csv"
SURVEILLANCE_DIR = ROOT / "store" / "surveillance"

# ── company-name matching ────────────────────────────────────────────────
_ABBR = {
    "LTD": "", "LIMITED": "", "THE": "", "PVT": "", "PRIVATE": "", "CO": "COMPANY", "COMP": "COMPANY",
    "ENGG": "ENGINEERING", "ENGRS": "ENGINEERS", "INDS": "INDUSTRIES", "IND": "INDUSTRIES", "INDUS": "INDUSTRIES",
    "MFG": "MANUFACTURING", "PHARMA": "PHARMACEUTICALS", "PHARM": "PHARMACEUTICALS", "INTL": "INTERNATIONAL",
    "CORPN": "CORPORATION", "CORP": "CORPORATION", "TECH": "TECHNOLOGIES", "TECHNO": "TECHNOLOGIES",
    "TECHNOLOGY": "TECHNOLOGIES", "SYS": "SYSTEMS", "SERV": "SERVICES", "SVCS": "SERVICES", "FIN": "FINANCE",
    "FINL": "FINANCIAL", "INV": "INVESTMENTS", "INVST": "INVESTMENTS", "DEV": "DEVELOPMENT", "DEVP": "DEVELOPMENT",
    "HLDGS": "HOLDINGS", "HLDG": "HOLDINGS", "MGMT": "MANAGEMENT", "PROJ": "PROJECTS", "INFRA": "INFRASTRUCTURE",
    "ELEC": "ELECTRICALS", "ELECT": "ELECTRICALS", "CHEM": "CHEMICALS", "CHEMS": "CHEMICALS", "FERT": "FERTILIZERS",
    "INDIA": "", "INDIAN": "",
}


def norm_name(s: str) -> str:
    s = str(s).upper().replace("&", " AND ")
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    words = [_ABBR.get(w, w) for w in s.split()]
    return " ".join(w for w in words if w)


def parse_equity_list(data: bytes) -> pd.DataFrame:
    """EQUITY_L.csv / SME_EQUITY_L.csv -> symbol, name, series, isin."""
    df = pd.read_csv(io.BytesIO(data), dtype=str, encoding="latin-1", on_bad_lines="skip")
    df.columns = [c.strip().upper().replace("_", " ") for c in df.columns]
    out = pd.DataFrame({"symbol": df["SYMBOL"].str.strip().str.upper(), "name": df["NAME OF COMPANY"].str.strip(),
                        "series": df["SERIES"].str.strip().str.upper(),
                        "isin": df["ISIN NUMBER"].str.strip() if "ISIN NUMBER" in df else ""})
    return out.dropna(subset=["symbol", "name"])


def load_equity_list(path: Path = None) -> pd.DataFrame:
    path = path or EQUITY_LIST
    return pd.read_csv(path, dtype=str) if path.exists() else pd.DataFrame(columns=["symbol", "name", "series", "isin"])


class NameMatcher:
    """Company name -> NSE symbol: exact match on a normalised name, else a close fuzzy match."""

    def __init__(self, names: dict):
        self.by_norm: dict[str, str] = {}
        for sym, name in names.items():
            self.by_norm.setdefault(norm_name(name), sym)
        self.keys = list(self.by_norm)

    def match(self, company: str) -> str | None:
        k = norm_name(company)
        if k in self.by_norm:
            return self.by_norm[k]
        close = difflib.get_close_matches(k, self.keys, n=1, cutoff=0.92)
        return self.by_norm[close[0]] if close else None


# ── shareholding ─────────────────────────────────────────────────────────
def load_shareholding(names: dict, folder: Path = None) -> tuple[dict, dict]:
    """All CSV exports in inputs/shareholding/ -> ({SYMBOL: info}, stats).

    info = {"latest_pct", "latest_date", "earliest_pct", "earliest_date", "change_pp", "history": [[date, pct], ...]}
    with change_pp = latest - earliest over the last ~15 months (negative = promoters sold)."""
    folder = folder or SHAREHOLDING_DIR
    files = sorted(folder.glob("*.csv")) if folder.exists() else []
    if not files:
        return {}, {"files": 0}
    frames = []
    for f in files:
        df = pd.read_csv(f, dtype=str, encoding="utf-8-sig", on_bad_lines="skip")
        df.columns = [c.strip().upper() for c in df.columns]
        pcol = next((c for c in df.columns if c.startswith("PROMOTER")), None)
        if "COMPANY" not in df or pcol is None or "AS ON DATE" not in df:
            continue
        frames.append(pd.DataFrame({"company": df["COMPANY"].str.strip(), "pct": pd.to_numeric(df[pcol], errors="coerce"),
                                    "as_on": pd.to_datetime(df["AS ON DATE"], format="%d-%b-%Y", errors="coerce")}))
    if not frames:
        return {}, {"files": len(files), "companies": 0}
    sh = pd.concat(frames).dropna().drop_duplicates(["company", "as_on"], keep="last")
    matcher = NameMatcher(names)
    companies = sh["company"].unique()
    sym_of = {c: matcher.match(c) for c in companies}
    sh["symbol"] = sh["company"].map(sym_of)
    matched = sh.dropna(subset=["symbol"])
    out = {}
    for sym, g in matched.groupby("symbol"):
        g = g.sort_values("as_on")
        last = g.iloc[-1]
        window = g[g["as_on"] >= last["as_on"] - pd.Timedelta(days=460)]
        first = window.iloc[0]
        out[sym] = {"latest_pct": round(float(last["pct"]), 2), "latest_date": str(last["as_on"].date()),
                    "earliest_pct": round(float(first["pct"]), 2), "earliest_date": str(first["as_on"].date()),
                    "change_pp": round(float(last["pct"] - first["pct"]), 2), "quarters": int(len(window)),
                    "history": [[str(d.date()), round(float(p), 2)] for d, p in zip(g["as_on"], g["pct"])][-8:]}
    stats = {"files": len(files), "companies": int(len(companies)), "matched": int(sum(v is not None for v in sym_of.values())),
             "latest_as_on": str(sh["as_on"].max().date())}
    return out, stats


# ── surveillance indicators ──────────────────────────────────────────────
# column (as in NSE's file, matched by prefix) -> our key
SURV_COLUMNS = {
    "GSM": "gsm", "Long_Term_Additional_Surveillance_Measure": "asm_long",
    "Short_Term_Additional_Surveillance_Measure": "asm_short", "ESM": "esm", "Unsolicited_SMS": "sms",
    "Social Media Platforms": "social_media", "Insolvency_Resolution_Process": "insolvency", "Total Pledge": "pledge",
    "The Overall encumbered share": "encumbered", "Under BZ/SZ Series": "bz_series",
    "Less than 100 unique PAN": "few_traders", "Default": "default",
}


def parse_surveillance(data: bytes) -> pd.DataFrame:
    """REG1_IND<ddmmyy>.csv -> one row per flagged symbol, with the stage/flag of each measure (None = not flagged)."""
    df = pd.read_csv(io.BytesIO(data), dtype=str, encoding="latin-1", on_bad_lines="skip")
    df.columns = [c.strip() for c in df.columns]
    out = pd.DataFrame({"symbol": df["Symbol"].str.strip().str.upper()})
    for prefix, key in SURV_COLUMNS.items():
        col = next((c for c in df.columns if c.startswith(prefix)), None)
        if col is None:
            out[key] = pd.NA
            continue
        v = pd.to_numeric(df[col].str.strip(), errors="coerce")
        out[key] = v.where(v != 100).astype("Int64")     # 100 = not applicable
    flagged = out[list(SURV_COLUMNS.values())].notna().any(axis=1)
    return out[flagged].drop_duplicates("symbol").reset_index(drop=True)


def latest_surveillance(folder: Path = None) -> tuple[dict, str | None]:
    folder = folder or SURVEILLANCE_DIR
    files = sorted(folder.glob("*.csv")) if folder.exists() else []
    if not files:
        return {}, None
    df = pd.read_csv(files[-1], dtype=str)
    out = {}
    for _, r in df.iterrows():
        flags = {k: int(float(r[k])) for k in SURV_COLUMNS.values() if k in r and pd.notna(r[k]) and str(r[k]).strip() != ""}
        if flags:
            out[r["symbol"]] = flags
    return out, files[-1].stem


# ── promoter trades (SAST Regulation 29 disclosures) ─────────────────────
PROMOTER_TRADES_DIR = ROOT / "inputs" / "promoter_trades"


def _trade_kind(t: str) -> str | None:
    t = str(t).lower()
    if "pledge" in t and ("invocation" in t or "invoc" in t):
        return "pledge_invoked"
    if "offmarket" in t or "off market" in t or "off-market" in t:
        return None                                   # transfers within the group, gifts, etc.
    if t.startswith("sale") and "market" in t:
        return "market_sale"
    if t.startswith("acquisition") and "market" in t:
        return "market_buy"
    return None                                       # corporate actions, lock-in transfers, pledge creation...


def load_promoter_trades(folder: Path = None) -> pd.DataFrame:
    """All CSV exports of NSE's 'SAST Regulation 29' promoter disclosures in inputs/promoter_trades/
    -> one row per market sale / market purchase / pledge invocation: symbol, date, kind, pct, person."""
    folder = folder or PROMOTER_TRADES_DIR
    files = sorted(folder.glob("*.csv")) if folder.exists() else []
    frames = []
    for f in files:
        df = pd.read_csv(f, dtype=str, encoding="utf-8-sig", on_bad_lines="skip")
        df.columns = [" ".join(c.split()).upper() for c in df.columns]
        col = lambda *keys: next((c for c in df.columns if all(k in c for k in keys)), None)
        sym, typ = col("SYMBOL"), col("TRANSACTION TYPE")
        pct = col("ACQUIRED / DISPOSED", "%")
        dt = col("DATE OF CREDIT") or col("BROADCAST")
        who = col("NAME(S) OF PROMOTER")
        if not all([sym, typ, pct, dt]):
            continue
        frames.append(pd.DataFrame({
            "symbol": df[sym].str.strip().str.upper(),
            "date": pd.to_datetime(df[dt].str.strip().str[:11], format="%d-%b-%Y", errors="coerce"),
            "kind": df[typ].map(_trade_kind),
            "pct": pd.to_numeric(df[pct], errors="coerce"),
            "person": df[who].str.strip() if who else ""}))
    if not frames:
        return pd.DataFrame(columns=["symbol", "date", "kind", "pct", "person"])
    out = pd.concat(frames).dropna(subset=["symbol", "date", "kind", "pct"]).drop_duplicates()
    return out.sort_values(["symbol", "date"]).reset_index(drop=True)


def promoter_trade_summary(trades: pd.DataFrame, asof, days: int = 365) -> dict:
    """{SYMBOL: {...}} over the last `days`: % of the company sold / bought on the market and lost to pledge invocation."""
    if trades.empty:
        return {}
    asof = pd.Timestamp(asof)
    recent = trades[(trades["date"] > asof - pd.Timedelta(days=days)) & (trades["date"] <= asof)]
    out = {}
    for sym, g in recent.groupby("symbol"):
        s = g[g["kind"] == "market_sale"]
        info = {"sold_pct": round(float(s["pct"].sum()), 2),
                "bought_pct": round(float(g.loc[g["kind"] == "market_buy", "pct"].sum()), 2),
                "pledge_invoked_pct": round(float(g.loc[g["kind"] == "pledge_invoked", "pct"].sum()), 2),
                "first_sale": str(s["date"].min().date()) if len(s) else None,
                "last_sale": str(s["date"].max().date()) if len(s) else None,
                "trades": [[str(d.date()), k, round(float(p), 2), str(w)] for d, k, p, w in
                           zip(g["date"], g["kind"], g["pct"], g["person"])][-30:]}
        info["net_sold_pct"] = round(info["sold_pct"] - info["bought_pct"], 2)
        out[sym] = info
    return out
