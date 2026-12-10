"""
Download NSE's daily files and save each trading day to store/daily/.

    python fetch_nse.py                       # recent days not saved yet (last 7 calendar days)
    python fetch_nse.py --backfill            # also earlier days in the lookback window (config.json),
                                              # newest first, at most --max-days per run
    python fetch_nse.py --date 2026-11-27     # one day
    python fetch_nse.py --from 2026-11-01 --to 2026-11-27
    python fetch_nse.py --corp-actions 400    # read splits/bonuses (PR zip bc file) for up to 400 stored days
                                              # not scanned yet - a one-time sweep of the history
    python fetch_nse.py --bse 1300            # BSE-only stocks (BSE's free bhavcopy + delivery files) for up to
                                              # 1300 trading days not fetched yet - the first run backfills 5 years
    python fetch_nse.py --isin 400            # read symbol/ISIN pairs from the bhavcopy for ~weekly samples
                                              # of the stored history (one-time sweep)
    python fetch_nse.py --upgrade 400         # add volume / prev close / trades to up to 400 days saved
                                              # before those columns existed (newest first)

Days already saved, weekends, and days known to have had no trading (store/no_trading_days.json)
are skipped, so it is safe to run as often as you like.

NOTE: NSE rejects requests that don't look like a browser and moves its archives from time to time.
If downloads start failing, open the NSE "All Reports" page, copy the link of a PR zip or
sec_bhavdata_full file, and update the paths below.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request

import pandas as pd
from datetime import date, datetime, timedelta, timezone

from scanner import bse
from scanner import fundamentals as fx
from scanner import nse
from scanner.config import load_config

HOSTS = ["https://nsearchives.nseindia.in", "https://nsearchives.nseindia.com"]
BHAV_PATH = "/products/content/sec_bhavdata_full_{dmy}.csv"
PR_PATH = "/archives/equities/bhavcopy/pr/PR{dmy6}.zip"
EQUITY_LIST_PATHS = ["/content/equities/EQUITY_L.csv", "/emerge/corporates/content/SME_EQUITY_L.csv"]
SURVEILLANCE_PATH = "/content/cm/REG1_IND{dmy6}.csv"   # NSE's daily surveillance indicators (GSM/ASM/ESM...)
KEEP_SURVEILLANCE_DAYS = 120
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/all-reports",
}
NO_TRADING = nse.STORE / "no_trading_days.json"
# Old days whose NSE files exist but can't be read (damaged/empty on NSE's side), so they aren't retried every run.
UNREADABLE = nse.STORE / "unreadable_days.json"
UNREADABLE_AFTER_DAYS = 30   # only give up on files at least this old; recent ones may just be late
IST = timezone(timedelta(hours=5, minutes=30))
PAUSE = 0.4  # seconds between requests, to be polite to NSE


def today_ist() -> date:
    return datetime.now(IST).date()


def get(path: str, kind: str) -> tuple[bytes | None, str]:
    """Try each NSE host; return (data, status). Rejects HTML error pages served with 200."""
    status = ""
    for host in HOSTS:
        req = urllib.request.Request(host + path, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            status = f"HTTP {e.code}"
            continue
        except Exception as e:  # network error, timeout
            status = f"error: {e}"
            continue
        finally:
            time.sleep(PAUSE)
        if kind == "zip" and data[:2] != b"PK":
            status = "not a zip"
        elif kind == "csv" and (len(data) < 500 or data.lstrip()[:1] == b"<"):
            status = "not a csv"
        else:
            return data, "ok"
    return None, status


def load_no_trading() -> set[str]:
    try:
        return set(json.loads(NO_TRADING.read_text()))
    except Exception:
        return set()


def load_unreadable() -> dict:
    try:
        return json.loads(UNREADABLE.read_text())
    except Exception:
        return {}


def mark_unreadable(kind: str, d: date, error: str, today: date) -> bool:
    """Record an old day whose file NSE serves but can't be parsed. Returns True if recorded (won't retry)."""
    if (today - d).days < UNREADABLE_AFTER_DAYS:
        return False
    data = load_unreadable()
    data.setdefault(kind, {})[d.isoformat()] = str(error)[:200]
    UNREADABLE.parent.mkdir(parents=True, exist_ok=True)
    UNREADABLE.write_text(json.dumps({k: dict(sorted(v.items())) for k, v in sorted(data.items())}, indent=1))
    return True


def save_no_trading(days: set[str]) -> None:
    NO_TRADING.parent.mkdir(parents=True, exist_ok=True)
    NO_TRADING.write_text(json.dumps(sorted(days), indent=0))


def fetch_day(d: date, no_trading: set[str], today: date) -> str:
    """Download and store one day. Returns a short status for the log."""
    bhav_raw, st = get(BHAV_PATH.format(dmy=d.strftime("%d%m%Y")), "csv")
    if bhav_raw is None:
        if st == "HTTP 404" and (today - d).days > 3:
            no_trading.add(d.isoformat())  # a holiday: don't ask again
            return "no trading (holiday)"
        return f"bhavdata not available ({st})"
    real = nse.bhavdata_date(bhav_raw)
    if real != d:
        # NSE re-serves the previous day's file on holidays: not a trading day.
        if (today - d).days > 0:
            no_trading.add(d.isoformat())
        return f"no trading (file is for {real})"
    pr_raw, pr_st = get(PR_PATH.format(dmy6=d.strftime("%d%m%y")), "zip")
    if pr_raw is None and (today - d).days <= 3:
        return f"PR zip not out yet ({pr_st}); will retry"
    bandhits = mcap = None
    if pr_raw is not None:
        try:
            bandhits, mcap = nse.read_pr_zip(pr_raw)
            nse.save_corp_actions(nse.read_corp_actions_from_zip(pr_raw))
            mark_scanned([d])
        except Exception as e:
            pr_st = f"bad PR zip: {e}"
    bhav = nse.parse_bhavdata(bhav_raw)
    fetch_isin_day(d)
    day = nse.combine_day(bhav, bandhits, mcap)
    nse.write_day(d, day)
    nse.update_names(nse.names_from(mcap, bandhits))
    return (f"ok: {len(day)} stocks, {int(day['mcap_cr'].notna().sum())} with Mcap, "
            f"{int((day['band'] != '').sum())} circuit hits" + ("" if pr_raw is not None else f" (no PR zip: {pr_st})"))


def fetch_equity_list() -> None:
    """NSE's official company lists (full names, for matching shareholding data to symbols)."""
    frames = []
    for path in EQUITY_LIST_PATHS:
        raw, st = get(path, "csv")
        if raw is None:
            print(f"company list {path}: {st}")
            continue
        try:
            frames.append(fx.parse_equity_list(raw))
        except Exception as e:
            print(f"company list {path}: FAILED {e}")
    if frames:
        new = pd.concat(frames).drop_duplicates("symbol", keep="first")
        old = fx.load_equity_list()
        both = pd.concat([new, old]).drop_duplicates("symbol", keep="first").sort_values("symbol")  # keep delisted names
        fx.EQUITY_LIST.parent.mkdir(parents=True, exist_ok=True)
        both.to_csv(fx.EQUITY_LIST, index=False, lineterminator="\n")
        print(f"company list: {len(new)} companies")


def fetch_surveillance(today: date) -> None:
    """Today's surveillance indicators (or the most recent of the last few days)."""
    d = today
    for _ in range(6):
        out = fx.SURVEILLANCE_DIR / f"{d.isoformat()}.csv"
        if out.exists():
            return
        raw, st = get(SURVEILLANCE_PATH.format(dmy6=d.strftime("%d%m%y")), "csv")
        if raw is not None:
            try:
                df = fx.parse_surveillance(raw)
                fx.SURVEILLANCE_DIR.mkdir(parents=True, exist_ok=True)
                df.to_csv(out, index=False, lineterminator="\n")
                print(f"surveillance {d}: {len(df)} flagged symbols")
                for old in sorted(fx.SURVEILLANCE_DIR.glob("*.csv"))[:-KEEP_SURVEILLANCE_DAYS]:
                    old.unlink()
            except Exception as e:
                print(f"surveillance {d}: FAILED {e}")
            return
        d -= timedelta(days=1)
    print("surveillance: no file in the last few days")


BSE_HEADERS = {**HEADERS, "Referer": "https://www.bseindia.com/"}


def get_bse(path: str) -> tuple[bytes | None, str]:
    req = urllib.request.Request(bse.HOST + path, headers=BSE_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except Exception as e:
        return None, f"error: {e}"
    finally:
        time.sleep(PAUSE)
    if len(data) < 500 or data.lstrip()[:1] == b"<":
        return None, "not available (HTML page)"
    return data, "ok"


def fetch_bse_day(d: date, nse_isins: set, today: date) -> str:
    raw, st = get_bse(bse.bhav_path(d))
    if raw is None:
        return f"bhavcopy {st}"
    bhav, real = bse.parse_bhav(raw)
    if real != d:
        return f"file is for {real}, skipped"
    deliv_raw, dst = get_bse(bse.delivery_path(d))
    if deliv_raw is None and (today - d).days <= 3:
        return f"delivery file not out yet ({dst}); will retry"
    deliv = bse.parse_delivery(deliv_raw) if deliv_raw is not None else None
    day = bse.combine_day(bhav, deliv, nse_isins)
    nse.write_day(d, day, bse.BSE_DAILY)
    bse.update_scrips(bhav[~bhav["isin"].isin(nse_isins)])
    return f"ok: {len(day)} BSE-only stocks, {int((day['band'] != '').sum())} circuits detected"


def bse_days(limit: int, today: date) -> None:
    """BSE-only stocks for every NSE trading day (newest first) not stored yet, up to `limit` per run."""
    have = set(bse.stored_days())
    todo = [d for d in reversed(nse.stored_days()) if d not in have]
    if not todo:
        return
    isins = bse.nse_isins()
    print(f"BSE: {len(todo)} day(s) to fetch; doing {min(limit, len(todo))} now ({len(isins)} NSE ISINs excluded)")
    for d in todo[:limit]:
        try:
            print(f"BSE {d}: {fetch_bse_day(d, isins, today)}", flush=True)
        except Exception as e:
            print(f"BSE {d}: FAILED {e}", flush=True)


def fetch_isin_day(d: date) -> bool:
    """Record the day's symbol <-> ISIN pairs from the bhavcopy."""
    raw, st = get(nse.isin_bhavcopy_path(d), "zip")
    if raw is None:
        print(f"{d}: ISIN bhavcopy not available ({st})", flush=True)
        return False
    try:
        nse.update_isin_map(d, nse.parse_isin_bhavcopy(raw))
        done = set(json.loads(nse.ISIN_SCANNED.read_text())) if nse.ISIN_SCANNED.exists() else set()
        nse.ISIN_SCANNED.write_text(json.dumps(sorted(done | {d.isoformat()}), indent=0))
        return True
    except Exception as e:
        print(f"{d}: ISIN bhavcopy FAILED {e}", flush=True)
        return False


def isin_days(limit: int, every: int = 5) -> None:
    """One-time sweep: ISINs for every `every`-th stored trading day (about weekly) not done yet.
    Symbol changes are rare and are linked through a shared ISIN, so weekly samples are enough."""
    done = set(json.loads(nse.ISIN_SCANNED.read_text())) if nse.ISIN_SCANNED.exists() else set()
    days = nse.stored_days()
    sample = [d for i, d in enumerate(days) if i % every == 0 or i == len(days) - 1]
    todo = [d for d in reversed(sample) if d.isoformat() not in done]
    if not todo:
        return
    print(f"ISIN: {len(todo)} sampled day(s) to read; doing {min(limit, len(todo))} now")
    ok = sum(fetch_isin_day(d) for d in todo[:limit])
    print(f"ISIN: read {ok} day(s); map has {len(nse.load_isin_map())} symbol/ISIN pairs")


def load_scanned() -> set[str]:
    try:
        return set(json.loads(nse.CORP_SCANNED.read_text()))
    except Exception:
        return set()


def mark_scanned(days) -> None:
    done = load_scanned() | {d.isoformat() for d in days}
    nse.CORP_SCANNED.parent.mkdir(parents=True, exist_ok=True)
    nse.CORP_SCANNED.write_text(json.dumps(sorted(done), indent=0))


def corp_action_days(limit: int) -> None:
    """Read the corporate-actions list (bc file) from the PR zip of stored days not scanned yet.

    Each day's list shows actions coming up in the next few weeks, so scanning every trading day
    of the history finds every split/bonus/consolidation in it."""
    done = load_scanned()
    todo = [d for d in reversed(nse.stored_days()) if d.isoformat() not in done]
    if not todo:
        return
    print(f"corporate actions: {len(todo)} day(s) not scanned yet; doing {min(limit, len(todo))} now")
    found, scanned = 0, []
    for d in todo[:limit]:
        raw, st = get(PR_PATH.format(dmy6=d.strftime("%d%m%y")), "zip")
        if raw is None:
            print(f"{d}: PR zip not available ({st})", flush=True)
            continue
        try:
            found += nse.save_corp_actions(nse.read_corp_actions_from_zip(raw))
            scanned.append(d)
        except Exception as e:
            if mark_unreadable("corp_actions", d, e, date.today()):
                scanned.append(d)   # nothing readable in NSE's file for this day: don't retry
                print(f"{d}: corporate actions unreadable ({e}); won't retry", flush=True)
            else:
                print(f"{d}: corporate actions FAILED {e}", flush=True)
        if len(scanned) % 50 == 0:
            mark_scanned(scanned)
    mark_scanned(scanned)
    print(f"corporate actions: scanned {len(scanned)} day(s), {found} new split/bonus/consolidation record(s)")


def upgrade_days(limit: int) -> None:
    """Re-download just the bhavdata for stored days that predate the v2 columns (volume etc.)."""
    todo = [d for d in reversed(nse.stored_days()) if nse.needs_upgrade(d)]
    if not todo:
        return
    print(f"upgrade: {len(todo)} stored day(s) lack volume/adjusted prices; doing {min(limit, len(todo))} now")
    for d in todo[:limit]:
        raw, st = get(BHAV_PATH.format(dmy=d.strftime("%d%m%Y")), "csv")
        if raw is None or nse.bhavdata_date(raw) != d:
            print(f"{d}: upgrade skipped ({st if raw is None else 'file is for another day'})", flush=True)
            continue
        try:
            n = nse.upgrade_day(d, nse.parse_bhavdata(raw))
            print(f"{d}: upgraded ({n} stocks with volume)", flush=True)
        except Exception as e:
            print(f"{d}: upgrade FAILED {e}", flush=True)


def candidate_days(start: date, end: date, no_trading: set[str]) -> list[date]:
    have = set(nse.stored_days()) | {date.fromisoformat(x) for x in load_unreadable().get("daily", {})}
    out, d = [], end
    while d >= start:
        if d.weekday() < 5 and d not in have and d.isoformat() not in no_trading:
            out.append(d)
        d -= timedelta(days=1)
    return out  # newest first


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", type=date.fromisoformat)
    ap.add_argument("--from", dest="start", type=date.fromisoformat)
    ap.add_argument("--to", dest="end", type=date.fromisoformat)
    ap.add_argument("--backfill", action="store_true", help="also fill the whole lookback window")
    ap.add_argument("--max-days", type=int, default=400, help="most days to download in one run (default 400)")
    ap.add_argument("--bse", type=int, default=0, metavar="N",
                    help="also fetch BSE-only stocks for up to N NSE trading days not done yet (newest first)")
    ap.add_argument("--isin", type=int, default=0, metavar="N",
                    help="also read symbol/ISIN pairs for up to N sampled (weekly) stored days not done yet")
    ap.add_argument("--corp-actions", type=int, default=0, metavar="N",
                    help="also read splits/bonuses from the PR zip of up to N stored days not scanned yet")
    ap.add_argument("--upgrade", type=int, default=0, metavar="N",
                    help="also add volume/adjusted prices to up to N days stored before v2")
    args = ap.parse_args()

    cfg = load_config()
    today = today_ist()
    no_trading = load_no_trading()
    if args.date:
        start = end = args.date
    elif args.start or args.end:
        start, end = args.start or args.end, args.end or today
    elif args.backfill:
        start, end = today - timedelta(days=int(cfg["lookback_years"] * 365.25) + 7), today
    else:
        start, end = today - timedelta(days=7), today

    days = candidate_days(start, end, no_trading)
    print(f"{len(days)} day(s) to fetch between {start} and {end}"
          + (f"; doing the newest {args.max_days} this run" if len(days) > args.max_days else ""))
    for d in days[: args.max_days]:
        try:
            print(f"{d}: {fetch_day(d, no_trading, today)}", flush=True)
        except Exception as e:  # one bad file shouldn't stop the rest
            skip = mark_unreadable("daily", d, e, today)
            print(f"{d}: FAILED {e}" + ("; NSE's file is unreadable, won't retry" if skip else ""), flush=True)
    save_no_trading(no_trading)
    fetch_equity_list()
    fetch_surveillance(today)
    if args.upgrade:
        upgrade_days(args.upgrade)
    if args.corp_actions:
        corp_action_days(args.corp_actions)
    if args.isin:
        isin_days(args.isin)
    if args.bse:
        bse_days(args.bse, today)
    print(f"store now has {len(nse.stored_days())} trading days")


if __name__ == "__main__":
    main()
