# pump-dump-scanner: notes for Claude

Daily screen of every NSE-listed stock for pump-and-dump warning signs, live at https://scanner.nextsession.in
(also pump-dump-scanner.pages.dev). GitHub: 018sachu/pump-dump-scanner, branch `main`. README.md has the features,
the score table and data coverage. Part of https://nextsession.in with the Pre-open Brief (018sachu/nextsession)
and SPAN Margins (018sachu/span-margins).

## Rules
- Ask before every commit or push.
- It is a statistical screen, not a finding of manipulation and not investment advice. Keep the notice on the site
  and keep the site out of search engines.
- Built only from NSE's public files. Nothing private: no holdings, no accounts, no tokens.
- Don't change score weights or thresholds (`config.json`) unless asked; they change every stock's rank.

## Where things are
- `fetch_nse.py`: downloads NSE daily files into `store/daily/`. `build.py`: store -> `site/api/v1/` JSON, CSV and the Excel report.
- `scanner/`: `analysis.py` (score and reasons), `nse.py`, `fundamentals.py`, `report.py`, `config.py`.
- `store/`: daily files, scores, surveillance, corporate actions (a lot of files; never list or read it whole).
- `inputs/`: quarterly shareholding, SAST trades and `fundamentals.csv` (see `inputs/README.md`).
- `site/`: static site. `js/app.js` (pages), `css/style.css`, `js/theme.js`, `_headers` (CSP). `site/api` is generated.
- `.github/workflows/update.yml`: weekdays 19:37 and 22:07 IST plus an 08:07 catch-up; fetch, save, build, deploy.

## Working
- `git pull --rebase` first: the update bot commits `data` and `scores` to `main` every day.
- Tests: `python -m pytest -q`. Preview: run `python build.py`, then serve `site/` (`python -m http.server`).
  NSE downloads can be blocked from some networks, so use the stored data.
- A push to `main` runs the update workflow and deploys to Cloudflare; live in a few minutes.
- The CSP in `site/_headers` forbids inline scripts, so new JS goes in a file under `site/js/`.
- After a CSS change, bump the `style.css?v=N` in `site/index.html` (browsers and Cloudflare cache it).

## Shared look (all four sites)
- White `#ffffff`, warm grey `#faf8f5`, ink `#16140f`, hairlines `#ece8e1`, accent orange `#e8590c` / `#c2410c`.
  Dark: `#0c0b0a`, ink `#efece6`, accent `#fb8a3c`. Risk colours stay as they are.
- Serif headings, system sans body, mono labels, hairlines instead of boxes, no Google Fonts.
- Header: Next Session logo (lime tile, green line, coral dot) linking to https://nextsession.in/, then the "P." logo
  and name, and a round moon/sun theme button on the right.
- Theme: one choice for all sites in the `ns-theme` cookie on `.nextsession.in` (default light), set in
  `site/js/theme.js`. Keep the cookie name and logic identical across the four sites.

## Keeping queries cheap
Answer checks without code changes unless asked. Read only the files the question needs; `site/js/app.js` is
large, so grep for the page first.
