# inputs/

Optional files you add by hand. GitHub picks them up on the next run.

## `fundamentals.csv` (promoter holding)

Without this file every stock scores 0 of the 20 promoter-holding points.

Needs two columns (header names are matched case-insensitively):

| Column | Accepted header names | Example |
|---|---|---|
| NSE symbol | `Symbol`, `NSE Code`, `NSE Symbol` | `RELIANCE` |
| Promoter holding % | `Promoter holding`, `Promoter holding %`, `Promoter holding (%)` | `50.3` |

Exports from Screener.in (a screen with the "Promoter holding" column) work as they are.
Update it after each quarter's shareholding results.
