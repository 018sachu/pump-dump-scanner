# Pump & Dump Scanner

**A daily, automated screen of every NSE-listed stock for pump-and-dump warning signs: big market-cap swings, repeated
circuits (price-band hits) and very high promoter holding. Built only from NSE's free public end-of-day files.**

**Live: https://scanner.nextsession.in** (also https://pump-dump-scanner.pages.dev). Part of [nextsession.in](https://nextsession.in).

[![tests](https://github.com/018sachu/pump-dump-scanner/actions/workflows/tests.yml/badge.svg)](https://github.com/018sachu/pump-dump-scanner/actions/workflows/tests.yml)
[![update](https://github.com/018sachu/pump-dump-scanner/actions/workflows/update.yml/badge.svg)](https://github.com/018sachu/pump-dump-scanner/actions/workflows/update.yml)

> ⚠️ A statistical screen, not a finding of manipulation and not investment advice. Stocks can score high for
> legitimate reasons. The site carries this notice and asks search engines not to index it.

## What you get

| | |
|---|---|
| **Today** | The top suspects as cards with plain-English reasons and a 1-year sparkline, plus the stocks newly flagged since the previous update. |
| **All stocks** | Every NSE equity (EQ, BE, BZ, SM, ST), ranked. Filter by risk level, signal (pump & dump, circuits, volume, micro-cap, surveillance, SME, changed), market cap and series. Download the filtered list as CSV. |
| **Stock page** | Verdict and rank, why it's flagged, score breakdown, split-adjusted price chart with circuit weeks and volume, market-cap chart, detailed yearly numbers. |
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

Each stock gets up to 100 points from eight warning signs. Weights and thresholds are in `config.json`.

| Factor | Points | What it looks for |
|---|---|---|
| Pump & dump shape | 20 | Price multiplied within ~6 months (full credit at 3x) and then fell (full at −50%). A run-up that hasn't crashed yet earns half. |
| Market-cap swing | 20 | 2-year market-cap high / low on a log scale (full credit at 6x). BSE-only stocks have no market-cap history, so their split-adjusted price is used. |
| Circuits | 15 | Recency-weighted count of upper/lower circuits, plus the strongest run of same-direction circuits on consecutive trading days. Both are weighted by price band (2% / 5% / 10% / 20%), so 20% circuits count most, and by how far the close actually moved. Hits that don't match a fixed 2/5/10/20% band (F&O stocks, ETFs) count only if the price really moved 10%+, in the direction it moved. |
| Pump or crash under way | 10 | The stronger of: **crash** (fall from the 60-day high, full at −50%, and the loss from lower circuits in a row in the last month, full at −36%) or **pump** (rise from the 60-day low, full at +100%, and the gain from upper circuits in a row, full at +44%). |
| Volume & delivery | 10 | Days with volume 5x+ the stock's 120-day median (log scale), and rallies (+5% days) where delivery % is far below the stock's usual. |
| Exchange surveillance | 10 | NSE's own measures today: GSM, ASM (long/short term), ESM, BE/BZ, unsolicited-SMS and social-media alerts, pledged/encumbered promoter shares, insolvency, very few traders. |
| Price vs fundamentals | 10 | Price far ahead of the business: almost no sales or market cap ≥ 20x sales, PE > 3x the industry's, a 50%+ 6-month rally while loss-making or profits falling, profit not backed by cash flow, price-to-book > 15. From `inputs/fundamentals.csv`. |
| Size | 5 | Micro-cap (< ₹100 / 500 / 1,000 Cr), penny price (< ₹10 / 20), SME platform. |

Promoter selling and holding are shown on the stock page but **not scored**: the filings need manual downloads.

**Recent behaviour counts more:** the last 12 months count fully, 1–2 years ago half, and older events a quarter.
**Prices are adjusted for splits, bonuses and consolidations** from NSE's corporate-action lists (the `bc` file in each
day's PR zip, kept in `store/corporate_actions.csv`), so a 1:1 bonus isn't read as a 50% crash. Each action is applied only if the price
really gapped by about that factor on the ex-date. As a safety net, an overnight halving while market cap stays flat is also treated as a corporate action.
**Every stock gets plain-English reasons**, for example "Price rose 3.1x in ~4 months to a peak in Jun 2026, then fell 62%"
or "17 upper circuits in a row (Jan 2026)".

**Risk levels are relative** (NSE and BSE-only stocks ranked separately), so the list stays focused: the top 2% of stocks are **CRITICAL** (minimum score 40),
the next 8% **HIGH** (25+), the next 20% **MEDIUM** (12+), and the rest **LOW**. Each day's ranking is saved in
`store/scores/`, and the site shows which stocks are newly flagged since the previous update.

### Data coverage

* **Prices, volume, delivery %, circuits:** the full 5 years. NSE's files go back well before that.
* **Market cap:** NSE added the daily Mcap file to its PR zip in early 2024, so Mcap swings are measured from then
  on. The window grows by one day every trading day.
* **Promoter holding and trades:** not in a daily NSE file. Upload NSE's shareholding-pattern and SAST Reg 29 exports
  to `inputs/` about once a quarter (see [inputs/README.md](inputs/README.md)). Company names are matched to symbols using
  NSE's official company lists (`store/equity_list.csv`, refreshed daily).
* **BSE-only stocks:** companies listed on BSE but not NSE (matched by ISIN, so dual-listed stocks aren't counted
  twice) come from BSE's free bhavcopy (UDiFF from 8 Jul 2024, `EQ_ISINCODE` before) and delivery (`SCBSEALL`) files,
  stored in `store/bse_daily/` as `BSE:<ticker>`. BSE publishes no circuit list, so circuits are detected (close at the
  day's high/low exactly one price band from the previous close). Market cap comes from the fundamentals file; splits are
  detected from moves beyond the price band; BSE groups T/XT/Z count as surveillance and M/MT/MS as SME.
* **ISIN:** from the bhavcopy (UDiFF format from 8 Jul 2024, the old `cm…bhav` format before), read every day and, once,
  for weekly samples of the history. `store/isin_map.csv` keeps each symbol/ISIN pair with the first and last day seen.
  It links companies that changed their NSE symbol, so the old symbol's history continues under the new one (shown as
  "Formerly …"), and the fundamentals file is matched by ISIN first. ISIN is shown on stock pages, in the CSV and Excel.
* **Surveillance:** NSE's `REG1_IND<ddmmyy>.csv` is fetched daily into `store/surveillance/` (last 120 days kept).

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
├── store/scores/           each day's ranking (last 60), for "newly flagged"
├── scripts/save_store.sh   commits store/ from the update job
├── inputs/                 optional files you add (fundamentals.csv)
├── tests/                  unit tests on slices of real NSE files
└── .github/workflows/      update.yml (daily), tests.yml
```

## Limitations

* A high score is not evidence of manipulation. Real news, results, re-ratings and low free float create the same patterns.
* NSE only. BSE-only stocks aren't covered.
* NSE occasionally changes its archive addresses. If downloads start failing, update the paths at the top of
  `fetch_nse.py`.

## Tests

```bash
python -m pytest -q
```
