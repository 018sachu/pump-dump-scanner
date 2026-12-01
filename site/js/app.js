// Pump & Dump Scanner - single-page app over the static JSON built by build.py.
const API = "api/v1";
const app = document.getElementById("app");
const LEVELS = ["CRITICAL", "HIGH", "MEDIUM", "LOW"];
const PAGE = 100;

let META = null, SCORES = null;
const state = { q: "", levels: new Set(), maxMcap: "", series: "", sort: "score", dir: -1, shown: PAGE };

// ── helpers ──────────────────────────────────────────────────────────────
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (v, d = 1) => (v === null || v === undefined || Number.isNaN(v)) ? "–" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
const int = (v) => fmt(v, 0);
const lvl = (l) => `<span class="lvl ${esc(l)}">${esc(l)}</span>`;
const getJSON = async (p) => { const r = await fetch(`${API}/${p}`); if (!r.ok) throw new Error(`${p}: HTTP ${r.status}`); return r.json(); };
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

// ── theme ────────────────────────────────────────────────────────────────
const themeBtn = document.getElementById("themeBtn");
const setThemeLabel = () => { themeBtn.textContent = document.documentElement.dataset.theme === "dark" ? "Light mode" : "Dark mode"; };
themeBtn.onclick = () => {
  const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem("pd-theme", t); } catch (e) { /* private mode */ }
  setThemeLabel(); route();
};
setThemeLabel();

// ── routing ──────────────────────────────────────────────────────────────
window.addEventListener("hashchange", route);
async function route() {
  const h = location.hash.replace(/^#\/?/, "");
  const [page, arg] = h.split("/");
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("on", a.dataset.route === (page || "scanner") || (page === "stock" && a.dataset.route === "scanner")));
  try {
    if (!META) await loadBase();
    if (page === "stock" && arg) return await stockView(decodeURIComponent(arg));
    if (page === "method") return methodView();
    if (page === "data") return dataView();
    return scannerView();
  } catch (e) {
    app.innerHTML = `<div class="card"><h2>Couldn't load the data</h2><p class="muted">${esc(e.message)}</p>
      <p class="muted">If the site was just set up, the first data build may still be running.</p></div>`;
  }
}

async function loadBase() {
  [META, SCORES] = await Promise.all([getJSON("meta.json"), getJSON("scores.json")]);
  document.getElementById("asof").innerHTML =
    `Data as of <b>${esc(META.as_of)}</b> · ${int(META.stocks)} stocks scored · ` +
    `history from ${esc(META.window_from)} (${int(META.trading_days)} trading days) · ` +
    `Mcap data from ${esc(META.mcap_data_from || "–")}`;
}

// ── scanner (main table) ────────────────────────────────────────────────
const COLS = [
  ["symbol", "Symbol", false], ["name", "Company", false], ["score", "Score", true], ["level", "Risk", false],
  ["mcap_var_pct", "Mcap swing %", true], ["circuits", "Circuits", true], ["circuits_1y", "Circuits 1Y", true],
  ["streak", "Longest streak", true], ["promoter_pct", "Promoter %", true], ["mcap_cr", "Mcap (Cr)", true],
  ["close", "Close", true], ["deliv_pct", "Deliv % (yr)", true],
];

function filtered() {
  const q = state.q.trim().toUpperCase();
  const max = parseFloat(state.maxMcap);
  let rows = SCORES.filter((r) =>
    (!q || r.symbol.includes(q) || (r.name || "").toUpperCase().includes(q)) &&
    (!state.levels.size || state.levels.has(r.level)) &&
    (!state.series || r.series === state.series) &&
    (!(max > 0) || (r.mcap_cr !== null && r.mcap_cr <= max)));
  const k = state.sort, d = state.dir;
  rows = rows.slice().sort((a, b) => {
    const x = a[k], y = b[k];
    if (x === y) return a.symbol < b.symbol ? -1 : 1;
    if (x === null || x === undefined) return 1;
    if (y === null || y === undefined) return -1;
    return (x < y ? -1 : 1) * d;
  });
  return rows;
}

function scannerView() {
  const series = [...new Set(SCORES.map((r) => r.series))].sort();
  app.innerHTML = `
    <h1>Pump &amp; dump risk screen</h1>
    <p class="lede">Every NSE-listed stock, scored 0–100 each evening on three warning signs: how far its market cap has swung,
      how often it has hit its circuit (price band) and how much of it the promoters hold. <a href="#/method">How the score works</a>.</p>
    <div class="notice">A statistical screen of public exchange data, not a finding of manipulation. Stocks can score high for
      legitimate reasons (results, news, low float). Do your own research.</div>
    <div class="stats">${LEVELS.map((l) => `<button class="stat ${l} ${state.levels.has(l) ? "on" : ""}" data-l="${l}">
      <div class="n">${int(META.levels[l])}</div><div class="l">${l}</div></button>`).join("")}</div>
    <div class="card">
      <div class="filters">
        <div class="wide"><label for="q">Search symbol or company</label><input id="q" placeholder="e.g. RELIANCE" value="${esc(state.q)}"></div>
        <div><label for="mx">Max Mcap (₹ Cr)</label><input id="mx" inputmode="decimal" placeholder="any" value="${esc(state.maxMcap)}"></div>
        <div><label for="se">Series</label><select id="se"><option value="">All series</option>
          ${series.map((s) => `<option ${s === state.series ? "selected" : ""}>${esc(s)}</option>`).join("")}</select></div>
      </div>
      <div class="tablewrap"><table><thead><tr>${COLS.map(([k, label, num]) =>
        `<th class="sort ${num ? "num" : ""} ${state.sort === k ? "sorted" : ""}" data-k="${k}">${label}${state.sort === k ? (state.dir < 0 ? " ↓" : " ↑") : ""}</th>`).join("")}</tr></thead>
      <tbody id="rows"></tbody></table></div>
      <div class="more" id="more"></div>
    </div>`;
  const draw = () => {
    const rows = filtered();
    document.getElementById("rows").innerHTML = rows.slice(0, state.shown).map((r) => `
      <tr class="link" data-f="${esc(r.file)}">
        <td><b>${esc(r.symbol)}</b>${r.series !== "EQ" ? `<span class="ser">${esc(r.series)}</span>` : ""}</td>
        <td class="name" title="${esc(r.name)}">${esc(r.name)}</td>
        <td class="num"><b>${fmt(r.score)}</b></td><td>${lvl(r.level)}</td>
        <td class="num">${int(r.mcap_var_pct)}</td><td class="num">${int(r.circuits)}</td><td class="num">${int(r.circuits_1y)}</td>
        <td class="num">${int(r.streak)}</td><td class="num">${fmt(r.promoter_pct)}</td><td class="num">${int(r.mcap_cr)}</td>
        <td class="num">${fmt(r.close, 2)}</td><td class="num">${fmt(r.deliv_pct)}</td>
      </tr>`).join("") || `<tr><td colspan="${COLS.length}" class="muted">No stocks match these filters.</td></tr>`;
    document.getElementById("more").innerHTML = rows.length > state.shown
      ? `<button id="moreBtn">Show more (${int(rows.length - state.shown)} left)</button>` : `<span class="muted">${int(rows.length)} stocks</span>`;
    const mb = document.getElementById("moreBtn");
    if (mb) mb.onclick = () => { state.shown += PAGE; draw(); };
  };
  draw();
  const reset = () => { state.shown = PAGE; draw(); };
  document.getElementById("q").oninput = (e) => { state.q = e.target.value; reset(); };
  document.getElementById("mx").oninput = (e) => { state.maxMcap = e.target.value; reset(); };
  document.getElementById("se").onchange = (e) => { state.series = e.target.value; reset(); };
  app.querySelectorAll(".stat").forEach((b) => b.onclick = () => {
    const l = b.dataset.l; state.levels.has(l) ? state.levels.delete(l) : state.levels.add(l);
    b.classList.toggle("on"); reset();
  });
  app.querySelectorAll("th.sort").forEach((th) => th.onclick = () => {
    const k = th.dataset.k;
    if (state.sort === k) state.dir *= -1; else { state.sort = k; state.dir = ["symbol", "name", "level"].includes(k) ? 1 : -1; }
    scannerView();
  });
  document.getElementById("rows").onclick = (e) => {
    const tr = e.target.closest("tr[data-f]"); if (tr) location.hash = `#/stock/${encodeURIComponent(tr.dataset.f)}`;
  };
}

// ── one stock ────────────────────────────────────────────────────────────
function friday(dateStr) { // week label used by the weekly chart points (W-FRI)
  const d = new Date(dateStr + "T00:00:00Z"); const add = (5 - d.getUTCDay() + 7) % 7;
  d.setUTCDate(d.getUTCDate() + add); return d.toISOString().slice(0, 10);
}

function lineChart(el, times, values, color, markers) {
  const chart = LightweightCharts.createChart(el, {
    autoSize: true,
    layout: { background: { color: "transparent" }, textColor: css("--dim"), fontFamily: "IBM Plex Sans" },
    grid: { vertLines: { color: css("--line") }, horzLines: { color: css("--line") } },
    rightPriceScale: { borderColor: css("--line") }, timeScale: { borderColor: css("--line") },
  });
  const s = chart.addLineSeries({ color, lineWidth: 2 });
  const data = times.map((t, i) => ({ time: t, value: values[i] })).filter((p) => p.value !== null);
  s.setData(data);
  if (markers && markers.length) {
    const have = new Set(data.map((p) => p.time));
    s.setMarkers(markers.filter((m) => have.has(m.time)));
  }
  chart.timeScale().fitContent();
  return chart;
}

async function stockView(file) {
  const r = await getJSON(`stocks/${file}.json`);
  const m = r.mcap_analysis || {}, c = r.circuit_analysis || {}, p = r.price_analysis || {}, d = r.delivery_analysis || {};
  const bar = (label, v, max) => `<div class="bar"><span>${label}</span><div class="track"><div class="fill" style="width:${(v / max) * 100}%"></div></div><span class="v">${fmt(v)}/${max}</span></div>`;
  const kv = (k, v) => `<span>${k}</span><span class="v">${v}</span>`;
  const years = (list, cols) => list && list.length ? `<div class="tablewrap"><table><thead><tr>${cols.map(([, h, n]) => `<th class="${n ? "num" : ""}">${h}</th>`).join("")}</tr></thead>
    <tbody>${list.map((y) => `<tr>${cols.map(([k, , n, f]) => `<td class="${n ? "num" : ""}">${f ? f(y[k]) : esc(y[k])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : `<p class="muted">No data.</p>`;

  app.innerHTML = `
    <p><a href="#/">← All stocks</a></p>
    <div class="head"><h1>${esc(r.symbol)}</h1><span class="muted">${esc(r.company)}</span><span class="ser">${esc(r.series)}</span></div>
    <div class="head"><span class="score">${fmt(r.risk_score)}</span><span class="muted">/ 100</span>${lvl(r.risk_label)}</div>
    <div class="grid2" style="margin-top:16px">
      <div class="card"><h2>Score breakdown</h2><div class="bars">
        ${bar("Mcap swing", r.mcap_score, 40)}${bar("Circuits", r.circuit_score, 40)}${bar("Promoter holding", r.promoter_score, 20)}</div>
        <p class="legend">${m.error ? `Mcap: ${esc(m.error)}. ` : ""}${r.promoter_holding === null || r.promoter_holding === undefined ? "Promoter holding not available, so 0 of 20." : ""}</p></div>
      <div class="card"><h2>Key numbers</h2><div class="kv">
        ${kv("Last close (₹)", fmt(r.last_close, 2))}${kv("Current Mcap (₹ Cr)", fmt(m.current_mcap_cr))}
        ${kv("Mcap peak → trough", m.error ? "–" : `${fmt(m.overall_peak_mcap)} (${esc(m.peak_date)}) / ${fmt(m.overall_trough_mcap)} (${esc(m.trough_date)})`)}
        ${kv("Mcap swing", m.error ? "–" : `${int(m.mcap_var_pct)}%`)}
        ${kv("Circuits: upper / lower", `${int(c.upper)} / ${int(c.lower)}`)}
        ${kv("Circuits in the last year", int(r.circuits_1y))}
        ${kv("Longest streak", c.max_streak ? `${int(c.max_streak)} days (${esc(c.max_streak_type)})` : "–")}
        ${kv("Promoter holding", r.promoter_holding === null || r.promoter_holding === undefined ? "–" : `${fmt(r.promoter_holding)}%`)}
        ${kv("Avg delivery % (latest year)", fmt(d.latest_year_avg))}
        ${kv("Window", `${esc(r.date_from)} → ${esc(r.date_to)}`)}
      </div></div>
    </div>
    <div class="card"><h2>Price (weekly close) and circuits</h2><div class="chart" id="pc"></div>
      <p class="legend">▲ upper-circuit weeks · ▼ lower-circuit weeks (number = circuits that week). Prices are not adjusted for splits or bonuses.</p></div>
    <div class="card"><h2>Market cap (₹ Cr, weekly)</h2><div class="chart" id="mc"></div>
      <p class="legend">NSE publishes daily market cap from ${esc(META.mcap_data_from || "early 2024")}; earlier weeks have no Mcap.</p></div>
    <div class="grid2">
      <div class="card"><h2>Yearly price</h2>${years(p.yearly_prices, [["year", "Year"], ["high", "High", 1, (v) => fmt(v, 2)], ["high_date", "Date"], ["low", "Low", 1, (v) => fmt(v, 2)], ["low_date", "Date"], ["var_pct", "Range %", 1, int]])}</div>
      <div class="card"><h2>Yearly market cap (₹ Cr)</h2>${years(m.yearly_mcap, [["year", "Year"], ["peak_mcap", "Peak", 1, fmt], ["peak_date", "Date"], ["trough_mcap", "Trough", 1, fmt], ["trough_date", "Date"]])}</div>
    </div>
    <div class="grid2">
      <div class="card"><h2>Yearly average delivery %</h2>${years(d.yearly_avg, [["year", "Year"], ["avg_deliv_pct", "Avg delivery %", 1, fmt]])}</div>
      <div class="card"><h2>Latest circuits</h2>${years((c.hits || []).slice(-25).reverse().map(([dt, f]) => ({ date: dt, f: f === "H" ? "Upper" : "Lower" })), [["date", "Date"], ["f", "Circuit"]])}</div>
    </div>`;

  const weeks = {};
  for (const [dt, f] of c.hits || []) { const w = friday(dt); weeks[w] = weeks[w] || { H: 0, L: 0 }; weeks[w][f]++; }
  const markers = [];
  for (const [t, n] of Object.entries(weeks).sort()) {
    if (n.H) markers.push({ time: t, position: "aboveBar", color: css("--up"), shape: "arrowUp", text: String(n.H) });
    if (n.L) markers.push({ time: t, position: "belowBar", color: css("--down"), shape: "arrowDown", text: String(n.L) });
  }
  const ch = r.chart || { t: [], close: [], mcap: [] };
  lineChart(document.getElementById("pc"), ch.t, ch.close, css("--ink"), markers);
  lineChart(document.getElementById("mc"), ch.t, ch.mcap, css("--line2"));
  window.scrollTo(0, 0);
}

// ── static pages ─────────────────────────────────────────────────────────
function methodView() {
  const t = META.thresholds;
  app.innerHTML = `<div class="prose">
    <h1>How it works</h1>
    <p class="lede">Every weekday evening, after NSE publishes its end-of-day files, a GitHub job downloads them, adds the day to a
      ${int(t.lookback_years)}-year history and re-scores every stock. Nothing here needs a broker login.</p>
    <div class="card"><h2>Data (all public, from NSE)</h2><ul>
      <li><b>sec_bhavdata_full</b>: daily high, low, close and delivery % for every security.</li>
      <li><b>Band-hit file</b> (<code>bh*.csv</code> in the daily PR zip): stocks that hit their upper or lower price band, i.e. a circuit.</li>
      <li><b>Market-cap file</b> (<code>mcap*.csv</code> in the PR zip): market cap of every listed stock. NSE added it in early 2024, so Mcap history starts there (${esc(META.mcap_data_from || "–")}).</li>
      <li><b>Promoter holding</b>: optional, from a CSV kept in the repo (<code>inputs/fundamentals.csv</code>). ${META.fundamentals_loaded ? `${int(META.fundamentals_loaded)} stocks loaded.` : "Not loaded yet, so every stock currently gets 0 of 20 here."}</li>
    </ul><p class="muted">Equity series EQ, BE, BZ (trade-for-trade / surveillance) and SM, ST (SME) are scanned. Stocks need at least ${int(t.min_trading_days)} trading days and must have traded in the last week.</p></div>
    <div class="card"><h2>The score (0–100)</h2><table><thead><tr><th>Part</th><th class="num">Max</th><th>Rule</th></tr></thead><tbody>
      <tr><td>Mcap swing</td><td class="num">40</td><td>(peak − trough) ÷ trough. A ${int(t.mcap_var_threshold_pct)}% swing earns the full 40; smaller swings earn proportionally less.</td></tr>
      <tr><td>Circuits</td><td class="num">40</td><td>20 × min(circuits ÷ ${int(t.circuit_total_full)}, 1) + 20 × min(longest streak ÷ ${int(t.circuit_streak_full)}, 1). A streak is same-direction circuits on consecutive trading days.</td></tr>
      <tr><td>Promoter holding</td><td class="num">20</td><td>Over 80% → 20 · 70–80% → 10 · under 70% or unknown → 0.</td></tr>
    </tbody></table>
    <p>Levels: ${lvl("CRITICAL")} 70+ · ${lvl("HIGH")} 45+ · ${lvl("MEDIUM")} 25+ · ${lvl("LOW")} under 25.</p></div>
    <div class="card"><h2>Limitations</h2><ul>
      <li>A high score is not evidence of manipulation. Real news, results, re-ratings and low free float all create the same patterns.</li>
      <li>Mcap swings only cover the period NSE has published daily Mcap for (from ${esc(META.mcap_data_from || "early 2024")}).</li>
      <li>Prices are not adjusted for splits and bonuses, so the price range can look larger than it was. Price range isn't scored.</li>
      <li>NSE only. BSE-only stocks aren't covered.</li>
    </ul></div></div>`;
}

function dataView() {
  const ex = (f, d) => `<tr><td><a href="${API}/${f}">${f}</a></td><td>${d}</td></tr>`;
  app.innerHTML = `<div class="prose"><h1>Data &amp; downloads</h1>
    <p class="lede">Rebuilt every weekday evening. Last build: ${esc(META.built)} (data as of ${esc(META.as_of)}).</p>
    <p><a class="btn" href="${API}/exports/pump_dump_report.xlsx">Download Excel report</a></p>
    <div class="card"><table><thead><tr><th>File</th><th>What's in it</th></tr></thead><tbody>
      ${ex("exports/pump_dump_report.xlsx", "Full report: Summary, Mcap (with charts for the top scorers), Mcap peak/trough dates, Circuits, Data availability, High/Low and Delivery by year, Skipped.")}
      ${ex("exports/scores.csv", "The main table as CSV.")}
      ${ex("scores.json", "The main table as JSON.")}
      ${ex("meta.json", "As-of date, data coverage, thresholds and counts per level.")}
      <tr><td><code>stocks/&lt;SYMBOL&gt;.json</code></td><td>Full analysis of one stock, e.g. <a href="${API}/stocks/${esc(SCORES[0]?.file || "")}.json">${esc(SCORES[0]?.symbol || "")}</a>. Symbols with characters like &amp; use _ in the file name.</td></tr>
    </tbody></table></div></div>`;
}

route();
