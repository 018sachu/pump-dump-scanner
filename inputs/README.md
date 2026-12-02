# inputs/

Files you download from NSE and upload here. GitHub picks them up on the next run (uploading starts one).
Refresh them every quarter or so; old files can stay, since duplicates are ignored.

## `shareholding/` — quarterly promoter holding

NSE → Companies → Corporate Filings → **Shareholding Pattern** → Equity → pick a date range → **Download (.csv)**.
Upload the CSV(s) as they are (e.g. `CF-Shareholding-Pattern-equities-<from>-to-<to>.csv`).
NSE caps a download at 10,000 rows, so for a whole year download two halves.
Used for: promoter holding level, and the fall in promoter holding over the year.

## `promoter_trades/` — promoter buying and selling (SAST Regulation 29)

NSE → Companies → Corporate Filings → **Insider Trading / SAST** → *SAST Regulation 29* → pick a date range →
**Download (.csv)** (`CF-SAST-SDD-Reg29-Promoter-equities-<date>.csv`). Download several ranges if needed.
Used for: % of the company promoters sold on the market in the last 12 months, pledge invocations,
and whether the selling happened around the price peak.

## `fundamentals.csv` (optional, older format)

A CSV with `Symbol` (or `NSE Code`) and `Promoter holding` columns, e.g. a Screener.in export.
Only used for stocks not covered by `shareholding/`.
