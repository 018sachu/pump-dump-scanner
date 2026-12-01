# Pump & Dump Scanner

**A daily, automated screen of every NSE-listed stock for pump-and-dump warning signs: big market-cap swings, repeated
circuits (price-band hits) and very high promoter holding. Built only from NSE's free public end-of-day files.**

**Live: https://pump-dump-scanner.pages.dev** (after the one-time Cloudflare setup below)

[![tests](https://github.com/018sachu/pump-dump-scanner/actions/workflows/tests.yml/badge.svg)](https://github.com/018sachu/pump-dump-scanner/actions/workflows/tests.yml)
[![update](https://github.com/018sachu/pump-dump-scanner/actions/workflows/update.yml/badge.svg)](https://github.com/018sachu/pump-dump-scanner/actions/workflows/update.yml)

> ⚠️ A statistical screen, not a finding of manipulation and not investment advice. Stocks can score high for
> legitimate reasons. The site carries this notice and asks search engines not to index it.

## What you get

| | |
|---|---|
| **Scanner** | Every NSE equity (EQ, BE, BZ, SM, ST), scored 0–100 and labelled CRITICAL / HIGH / MEDIUM / LOW. Filter by level, Mcap, series; search; sort by any column. |
| **Stock page** | Score breakdown, 5-year weekly price chart with circuit weeks marked, market-cap chart, yearly high/low, yearly Mcap peak/trough, yearly delivery %, latest circuits. |
| **Excel report** | The same workbook the old desktop scanner produced (Summary, Mcap with charts, Circuits, High Low, Delivery…), rebuilt every evening. |
| **Data** | CSV and JSON of everything, for your own analysis. |

## How it works

```
NSE (public, daily)                        fetch_nse.py                  build.py                        site/ (static)
────────────────────                       ────────────                  ────────                        ──────────────
sec_bhavdata_full_DDMMYYYY.csv  ──►  one small file per trading  ──►  5-year analysis per stock  ──►  api/v1/scores.json
PRDDMMYY.zip                         day in store/daily/              40/40/20 risk score               api/v1/stocks/*.json
  ├─ bhDDMMYYYY.csv (circuits)       (symbol, close, high, low,                                         api/v1/exports/*.xlsx|csv
  └─ mcapDDMMYYYY.csv (Mcap)          delivery %, Mcap, circuit)
inputs/fundamentals.csv (optional promoter holding) ─────────────────►
```

`.github/workflows/update.yml` runs at 19:37 and 22:07 IST every weekday (plus an 08:07 IST catch-up). Each run:

1. **Fetch:** downloads any trading day not yet in `store/daily/`. It also backfills missing older days
   in the 5-year window, newest first, up to 300 per scheduled run.
2. **Save:** commits the new days to `store/daily/` in this repo, so the history is never lost.
3. **Build:** re-analyses every stock and writes `site/api/v1/`.
4. **Publish:** deploys `site/` to Cloudflare Pages. It also attaches the Excel report to the run on GitHub's
   **Actions** tab, so you get the report even before Cloudflare is set up.

### The score

| Part | Max | Rule (thresholds in `config.json`) |
|---|---|---|
| Mcap swing | 40 | `(peak − trough) ÷ trough`. A 500% swing earns the full 40; less earns proportionally less. |
| Circuits | 40 | 20 × min(circuits ÷ 100, 1) **+** 20 × min(longest streak ÷ 4, 1). A streak is same-direction circuits on *consecutive trading days*. |
| Promoter holding | 20 | over 80% → 20 · 70–80% → 10 · under 70% or unknown → 0 |

Levels: **CRITICAL** ≥ 70 · **HIGH** ≥ 45 · **MEDIUM** ≥ 25 · **LOW** < 25.

### Data coverage

* **Prices, delivery %, circuits:** the full 5 years. NSE's files go back well before that.
* **Market cap:** NSE added the daily Mcap file to its PR zip in early 2024, so Mcap swings are measured from then
  on. The window grows by one day every trading day.
* **Promoter holding:** not published in a daily NSE file. Add `inputs/fundamentals.csv`
  (see [inputs/README.md](inputs/README.md)). Until then, every stock gets 0 of those 20 points.

## One-time setup

1. **Merge this into `main`.** The schedule only runs from the default branch.
2. **Load the history:** go to **Actions → update → Run workflow → Run workflow**. The first run downloads about
   5 years (~1,250 trading days, ~2,500 files) and takes about 1–2 hours. If it stops early, run it again; it continues
   where it left off. The scheduled runs also fill the gaps on their own.
3. **Publish the site (optional but recommended):** in **Settings → Secrets and variables → Actions**, add the same two
   secrets `span-margins` uses:
   * `CLOUDFLARE_API_TOKEN`: a Cloudflare token with *Account → Cloudflare Pages → Edit*. The `span-margins` token works.
   * `CLOUDFLARE_ACCOUNT_ID`: the ID in your Cloudflare dashboard URL.

   The next run creates the Cloudflare Pages project `pump-dump-scanner` and publishes to
   **https://pump-dump-scanner.pages.dev**.

GitHub emails you if a run fails, for example if NSE starts blocking downloads from GitHub's servers.

## Running it on your own computer

Needs Python 3.10+.

```bash
git clone https://github.com/018sachu/pump-dump-scanner.git
cd pump-dump-scanner
pip install -r requirements.txt

python fetch_nse.py --backfill     # or skip this and `git pull` to get the data GitHub already collected
python build.py
python -m http.server 8000 --directory site
```

Open http://localhost:8000. The Excel report is at `site/api/v1/exports/pump_dump_report.xlsx`.

## Project layout

```
pump-dump-scanner/
├── fetch_nse.py            downloads NSE files -> store/daily/
├── build.py                store/daily/ -> site/api/v1/ (JSON, CSV, Excel)
├── config.json             lookback, score thresholds
├── scanner/
│   ├── nse.py              NSE file parsers + the daily store
│   ├── analysis.py         per-stock analysis and the 40/40/20 score
│   ├── report.py           Excel report
│   └── config.py           settings loader (config.json + optional config.local.json)
├── site/                   the website: plain HTML/CSS/JS + TradingView Lightweight Charts
├── store/daily/YYYY/       one gzipped CSV per trading day (committed by the update job)
├── inputs/                 optional files you add (fundamentals.csv)
├── tests/                  unit tests on slices of real NSE files
└── .github/workflows/      update.yml (daily), tests.yml
```

## Limitations

* A high score is not evidence of manipulation. Real news, results, re-ratings and low free float create the same patterns.
* Prices aren't adjusted for splits and bonuses. That only affects the displayed price range, which isn't scored.
* NSE only. BSE-only stocks aren't covered.
* NSE occasionally changes its archive addresses. If downloads start failing, update the paths at the top of
  `fetch_nse.py`.

## Tests

```bash
python -m pytest -q
```
