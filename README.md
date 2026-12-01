# Pump & Dump Scanner (NSE/BSE)

A desktop tool that scans Indian stocks for **pump-and-dump warning signs**: huge
market-cap swings, repeated price-band (circuit) hits, and very high promoter
holding. It produces a scored, colour-coded Excel report.

> ⚠️ This is a screening aid, not investment advice. A high score means "look
> closer", not "this is a fraud".

---

## Quick start

1. **Install Python 3.9+** (tick *"Add Python to PATH"* on Windows).
2. **Install the libraries** from this folder:
   ```bash
   pip install -r requirements.txt
   ```
   On Linux you may also need `sudo apt install python3-tk`.
3. **Get Kite credentials** from Zerodha: an API key, and an access token
   generated for today. Tokens expire every day.
4. **Run it:**
   ```bash
   python pump_dump_scanner_v30.py
   ```
5. In the **Setup** tab, enter the API key and token, pick a scan mode and
   input files, then click **▶ Run Scanner**. The **Run & Log** tab shows
   progress. When the scan finishes, the report is saved to the output path
   (default: `Desktop/pump_dump_report_5Y.xlsx`).

---

## Scan modes

| Mode | What it scans | Needs |
|---|---|---|
| **Single scrip** | One symbol, e.g. `ABC` | Symbol box |
| **Symbols CSV** | Symbols in the first column of a CSV (a header row like `Symbol` is fine) | Symbols CSV |
| **Mcap + Bhavcopy** | Every stock in an Mcap CSV, mapped to symbols through a bhavcopy, optionally capped by *Max Mcap* | Mcap CSV + Bhavcopy CSV |
| **PR Database** | Every `EQ` stock in the latest day of `mcap_daily`, optionally capped by *Max Mcap* | PR History DB |

## Inputs

| Input | Required? | Expected format |
|---|---|---|
| Kite API key + access token | Yes | Zerodha Kite Connect. Supplies 5 years of daily prices. |
| **PR History DB** (`pr_history.db`) | Strongly recommended. Without it, the Mcap and circuit scores are 0. | SQLite with tables `mcap_daily(date, symbol, security_name, series, mcap_rs)` and `circuit_hits(date, symbol, hi_lo_flag)`. Dates are `YYYY-MM-DD`, `mcap_rs` is in rupees, and `hi_lo_flag` is `H` or `L`. |
| **Delivery DB** (`nse_bhav.db`) | Optional | SQLite table `bhav(SYMBOL, DATE1, DELIV_PER)`. `DATE1` can be ISO or NSE style (`01-Jan-2024`). |
| **Fundamentals CSV** | Optional. Without it, the promoter score is 0. | Columns `NSE Code` (or `Symbol`) and `Promoter holding` (or `Promoter holding %`). |
| Mcap CSV | Mcap mode only | Columns `isin`, `mcap` (in ₹ crore), and optionally `company` |
| Bhavcopy CSV | Mcap mode only | Columns `SYMBOL`/`TckrSymb` and `ISIN`/`ISIN_CODE` |

**Thresholds**

* **Max Mcap to scan (Cr):** skips companies bigger than this. Only used in
  Mcap and PR Database modes.
* **Mcap Var Threshold (%):** the Mcap swing that earns the full 40 points.
  The default is 500%.

---

## How it works

```
 symbols ──► Kite: resolve to instrument tokens ──► 5Y daily OHLCV (1-year chunks, rate-limited)
                                                          │
            PR History DB ──► Mcap peak/trough/current ───┤
            PR History DB ──► circuit hits & streaks ─────┼──► risk score (0-100) ──► Excel report
            Delivery DB  ──► yearly avg delivery % ───────┤
            Fundamentals ──► promoter holding % ──────────┘
```

1. **Universe.** The scanner builds the symbol list for the chosen mode and
   looks up each symbol's Kite instrument token. Symbols that aren't found are
   logged and listed on the report's *Skipped* sheet.
2. **Price history.** It downloads about 5 years of daily candles per symbol,
   in 1-year chunks with a 0.4 s pause between requests to stay under Kite's
   rate limit. Stocks with fewer than 60 trading days are skipped. An invalid
   or expired token stops the run immediately.
3. **Analysis.** The analysis window is the first to last date of the price
   history. Within it, the scanner computes:
   * **Mcap:** the 5-year peak, trough and current value, the variation %,
     and the peak and trough for each year.
   * **Circuits:** total, upper and lower hits, and the longest run of
     same-direction hits on *consecutive trading days*. Trading days come from
     the price history, so a holiday doesn't break a run but a gap of one
     trading day does.
   * **Price:** the overall and yearly high/low, with dates and range %.
     Shown in the report but not scored.
   * **Delivery:** the yearly average delivery %. Shown in the report but not
     scored.
4. **Scoring (40 / 40 / 20).**

   | Component | Max | Rule |
   |---|---|---|
   | Mcap variation | 40 | `(peak − trough) / trough`, scaled proportionally: reaching the threshold earns the full 40. |
   | Circuits | 40 | 20 × min(total hits / 100, 1) **+** 20 × min(longest streak / 4, 1) |
   | Promoter holding | 20 | above 80% → 20 · 70–80% → 10 · below 70% or unknown → 0 |

   Bands: **CRITICAL** ≥ 70 · **HIGH** ≥ 45 · **MEDIUM** ≥ 25 · **LOW** < 25.

5. **Report.** The Excel workbook has these sheets:
   * *Summary:* sorted by score and colour-coded.
   * *Mcap:* includes a yearly peak-Mcap line chart per stock.
   * *Mcap Peak-Trough Dates*, *Circuits*, *Data Availability*.
   * *High Low* and *Delivery:* one column per year.
   * *Skipped:* stocks that couldn't be scored, with the reason.

   If the output file is open in Excel, a timestamped copy is saved instead
   so the scan isn't lost.

---

## Limitations and tips

* **BSE mode:** the PR and Delivery databases are looked up by NSE symbol, so
  on BSE the Mcap, circuit and delivery data only match where the symbols are
  identical.
* **Missing databases:** if you leave out the PR History DB or the
  Fundamentals CSV, those score components are 0. A LOW score can then just
  mean "no data".
* **Circuit-hit ceiling:** 100 circuit hits for the full total-hits credit is
  a high bar. Tune it in `compute_risk_score` if needed.
* **Credentials:** the API key and access token are never written to disk.
  Don't commit them. `.gitignore` already excludes CSV, DB and XLSX files.

## Running the tests

The tests use synthetic data and stub out Tkinter and Kite, so they need no
display, account or network.

```bash
python -m pytest -q
```
