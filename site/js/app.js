// Pump & Dump Scanner: single-page app over the static JSON built by build.py.
const API = "api/v1";
const app = document.getElementById("app");
const LEVELS = ["CRITICAL", "HIGH", "MEDIUM", "LOW"];
const PAGE = 100;
let META = null, ROWS = null, BYFILE = {};

// Quick filters on the explorer: label, test.
const FLAGS = {
  pump: ["Pump & dump shape", (r) => r.factors.pump_dump >= 10],
  circuits: ["Many circuits", (r) => r.factors.circuits >= 9],
  crash: ["Pump / crash under way", (r) => (r.factors.crash_now || 0) >= 5],
  volume: ["Volume / delivery", (r) => r.factors.volume >= 7],
  micro: ["Micro-cap (< ₹500 Cr)", (r) => r.mcap_cr !== null && r.mcap_cr < 500],
  promoter: ["Promoter selling", (r) => r.promoter_change !== null && r.promoter_change !== undefined && r.promoter_change <= -1],
  surv: ["Exchange surveillance", (r) => r.factors.surveillance > 0],
  fund: ["Price vs fundamentals", (r) => (r.factors.fundamentals || 0) >= 5],
  sme: ["SME platform", (r) => ["SM", "ST", "M", "MT", "MS"].includes(r.series)],
  bse: ["BSE-only stocks", (r) => r.exchange === "BSE"],
  changed: ["Changed since last update", (r) => !!(r.change && (r.change.status === "newly_flagged" || r.change.status === "escalated"))],
};
const SURV_NAMES = { gsm: "GSM", esm: "ESM", asm_long: "Long-term ASM", asm_short: "Short-term ASM", sms: "Unsolicited SMS tips",
  social_media: "Social-media promotion", bz_series: "BZ/SZ series", encumbered: "Promoter shares >50% encumbered", pledge: "Promoter pledge",
  insolvency: "Insolvency process", default: "Default", few_traders: "< 100 unique traders (30 days)" };
const STATUS_TEXT = { newly_flagged: "Newly flagged", escalated: "Risk up", eased: "Risk down", new_listing: "New" };

// ── helpers ─────────────────────────────────────────────────────────────
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (v, d = 0) => (v === null || v === undefined || Number.isNaN(v)) ? "–" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
const cr = (v) => v === null || v === undefined ? "–" : `₹${num(v, v < 10 ? 1 : 0)} Cr`;
const lvl = (l) => `<span class="lvl ${esc(l)}">${esc(l)}</span>`;
const badge = (c) => c && c.status && STATUS_TEXT[c.status] ? `<span class="badge ${c.status}">${STATUS_TEXT[c.status]}</span>` : "";
const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const fdate = (s) => s ? new Date(s + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) : "–";
const getJSON = async (p) => { const r = await fetch(`${API}/${p}`); if (!r.ok) throw new Error(`${p}: HTTP ${r.status}`); return r.json(); };
const stockHref = (r) => `#/stock/${encodeURIComponent(r.file)}`;

function spark(values) {
  const v = (values || []).filter((x) => x !== null);
  if (v.length < 3) return "";
  const lo = Math.min(...v), hi = Math.max(...v), W = 100, H = 30;
  const pts = v.map((y, i) => [i / (v.length - 1) * W, H - 2 - (hi === lo ? 0.5 : (y - lo) / (hi - lo)) * (H - 4)]);
  const d = pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join("");
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">
    <path class="area" d="${d}L${W},${H}L0,${H}Z"/><path d="${d}"/></svg>`;
}

// ── theme ───────────────────────────────────────────────────────────────
const themeBtn = document.getElementById("themeBtn");
const themeLabel = (b) => { const t = document.documentElement.dataset.theme === "dark" ? "Switch to light mode" : "Switch to dark mode"; b.setAttribute("aria-label", t); b.title = t; };
themeBtn.onclick = () => { window.nsTheme.set(document.documentElement.dataset.theme === "dark" ? "light" : "dark"); themeLabel(themeBtn); route(); };
document.addEventListener("ns-theme", () => { themeLabel(themeBtn); route(); });
themeLabel(themeBtn);

// ── quick search in the header ──────────────────────────────────────────
document.getElementById("quick").onsubmit = (e) => {
  e.preventDefault();
  const q = document.getElementById("quickInput").value.trim().toUpperCase();
  if (!q || !ROWS) return;
  const hit = ROWS.find((r) => r.symbol === q) || ROWS.find((r) => r.isin === q) || ROWS.find((r) => (r.former_symbols || []).includes(q))
    || ROWS.find((r) => r.symbol.startsWith(q)) || ROWS.find((r) => (r.name || "").toUpperCase().includes(q));
  if (hit) { location.hash = stockHref(hit); document.getElementById("quickInput").value = ""; }
  else location.hash = `#/stocks?q=${encodeURIComponent(q)}`;
};
document.getElementById("quickInput").addEventListener("change", (e) => {
  const sym = e.target.value.split(" ")[0].toUpperCase();
  const hit = ROWS && ROWS.find((r) => r.symbol === sym);
  if (hit) { location.hash = stockHref(hit); e.target.value = ""; }
});

// ── routing ─────────────────────────────────────────────────────────────
window.addEventListener("hashchange", route);
function parseHash() {
  const h = location.hash.replace(/^#\/?/, "");
  const [path, query] = h.split("?");
  const [page, arg] = path.split("/");
  return { page: page || "today", arg, params: new URLSearchParams(query || "") };
}
async function route() {
  const { page, arg, params } = parseHash();
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("on", a.dataset.route === (page === "stock" ? "stocks" : page)));
  try {
    if (!META) await loadBase();
    if (page === "stock" && arg) await stockView(decodeURIComponent(arg));
    else if (page === "stocks") explorer(params);
    else if (page === "method") methodView();
    else if (page === "data") dataView();
    else todayView();
  } catch (e) {
    app.innerHTML = `<div class="card"><h2>Couldn't load the data</h2><p class="muted">${esc(e.message)}</p>
      <p class="muted">If the site was only just set up, the first data build may still be running.</p></div>`;
  }
}
async function loadBase() {
  [META, ROWS] = await Promise.all([getJSON("meta.json"), getJSON("scores.json")]);
  ROWS.forEach((r) => { BYFILE[r.file] = r; });
  document.getElementById("symbols").innerHTML = ROWS.map((r) => `<option value="${esc(r.symbol)}">${esc(r.name)}</option>`).join("");
}

// ── Today ───────────────────────────────────────────────────────────────
function stockCard(r) {
  return `<a class="scard" href="${stockHref(r)}">
    <span class="rank">${String(r.rank).padStart(2, "0")}</span>
    <div style="min-width:0"><div class="sym">${esc(r.symbol)}${r.series !== "EQ" ? `<span class="ser">${esc(r.series)}</span>` : ""}</div>
      <div class="nm">${esc(r.name)}</div><div>${lvl(r.level)} ${badge(r.change)}</div></div>
    <div class="spark-cell">${spark(r.spark)}</div>
    <div><ul>${r.reasons.slice(0, 2).map((t) => `<li>${esc(t)}</li>`).join("")}</ul>
      <div class="foot">${cr(r.mcap_cr)} · Close ₹${num(r.close, 2)}</div></div>
    <div class="scorebox"><div class="n">${num(r.score)}</div></div></a>`;
}

function todayView() {
  const L = META.levels, total = META.stocks;
  const top = ROWS.filter((r) => r.level === "CRITICAL").slice(0, 24);
  const topList = top.length ? top : ROWS.slice(0, 12);
  const changed = ROWS.filter((r) => r.change && (r.change.status === "newly_flagged" || r.change.status === "escalated"));
  const eased = ROWS.filter((r) => r.change && r.change.status === "eased");
  app.innerHTML = `
    <section class="hero">
      <div><h1>Today's pump &amp; dump <em>suspects.</em></h1>
        <p class="lede">Every NSE stock and BSE-only stock, re-scored each weekday evening on eight warning signs: sharp run-ups followed by crashes,
          big market-cap swings, repeated circuits, a pump or crash under way, abnormal volume, exchange surveillance, price far ahead of fundamentals and tiny size. Click any stock to see why.</p></div>
      <div class="card">
        <div class="muted" style="font-size:13px">${num(total)} NSE &amp; BSE stocks screened · data as of ${fdate(META.as_of)}</div>
        <div class="levelbar" role="img" aria-label="Share of stocks per risk level">${LEVELS.map((l) => `<span class="${l}" style="width:${L[l] / total * 100}%"></span>`).join("")}</div>
        <div class="levelkeys">${LEVELS.map((l) => `<a href="#/stocks?level=${l}">${lvl(l)} <b>${num(L[l])}</b></a>`).join("")}</div>
      </div>
    </section>
    <p class="note" style="margin-top:18px">A statistical screen of public exchange data, not a finding of manipulation. Stocks can score high
      for legitimate reasons (news, results, low free float). Do your own research.</p>

    <section class="section">
      <div class="section-head"><div><h2>New since ${fdate(META.compared_with)}</h2>
        <p>Stocks that moved up into HIGH or CRITICAL in the latest update.</p></div>
        ${changed.length ? `<a href="#/stocks?flag=changed">See all ${changed.length} →</a>` : ""}</div>
      ${changed.length ? `<div class="changes">${changed.slice(0, 12).map((r) => `
        <a class="chg" href="${stockHref(r)}">${lvl(r.level)}
          <div class="t"><b>${esc(r.symbol)}</b> <span class="muted" style="font-size:12.5px">was ${esc(r.change.prev_level || "–")}</span>
            <div>${esc(r.reasons[0] || "")}</div></div>
          <span class="mono">${num(r.score)}</span></a>`).join("")}</div>`
        : `<div class="empty">No stocks were newly flagged since ${fdate(META.compared_with)}.</div>`}
      ${eased.length ? `<p class="muted" style="font-size:13px;margin-top:8px">${eased.length} stock${eased.length > 1 ? "s" : ""} moved down a level.</p>` : ""}
    </section>

    <section class="section">
      <div class="section-head"><div><h2>Highest risk right now</h2><p>The top of today's ranking, with the main reasons for each.</p></div>
        <a href="#/stocks?level=CRITICAL&level=HIGH">See all ${num(L.CRITICAL + L.HIGH)} high-risk stocks →</a></div>
      <div class="grid">${topList.map(stockCard).join("")}</div>
    </section>`;
}

// ── All stocks (explorer) ──────────────────────────────────────────────
const ST = { q: "", levels: new Set(), flags: new Set(), series: "", maxMcap: "", sort: "rank", dir: 1, shown: PAGE };
const COLS = [["rank", "#", 1], ["symbol", "Stock", 0], ["level", "Risk", 0], ["score", "Score", 1], ["why", "Main reasons", 0],
  ["mcap_cr", "Mcap", 1], ["circuits_12m", "Circuits 12M", 1], ["change", "Change", 0]];

function applyParams(p) {
  ST.q = p.get("q") || ""; ST.levels = new Set(p.getAll("level")); ST.flags = new Set(p.getAll("flag"));
  ST.series = p.get("series") || ""; ST.maxMcap = p.get("maxmcap") || ""; ST.shown = PAGE;
}
function writeParams() {
  const p = new URLSearchParams();
  if (ST.q) p.set("q", ST.q);
  ST.levels.forEach((l) => p.append("level", l)); ST.flags.forEach((f) => p.append("flag", f));
  if (ST.series) p.set("series", ST.series); if (ST.maxMcap) p.set("maxmcap", ST.maxMcap);
  history.replaceState(null, "", `#/stocks${p.toString() ? "?" + p : ""}`);
}
function filtered() {
  const q = ST.q.trim().toUpperCase(), max = parseFloat(ST.maxMcap);
  let rows = ROWS.filter((r) => (!q || r.symbol.includes(q) || (r.name || "").toUpperCase().includes(q) || (r.isin || "") === q
      || (r.former_symbols || []).includes(q))
    && (!ST.levels.size || ST.levels.has(r.level)) && (!ST.series || r.series === ST.series)
    && (!(max > 0) || (r.mcap_cr !== null && r.mcap_cr <= max))
    && [...ST.flags].every((f) => FLAGS[f][1](r)));
  const k = ST.sort, d = ST.dir;
  const val = (r) => k === "change" ? (r.change?.score_change ?? -999) : k === "level" ? LEVELS.indexOf(r.level) : r[k];
  return rows.slice().sort((a, b) => {
    const x = val(a), y = val(b);
    if (x === y) return a.rank - b.rank;
    if (x === null || x === undefined) return 1; if (y === null || y === undefined) return -1;
    return (x < y ? -1 : 1) * d;
  });
}
function explorer(params) {
  applyParams(params);
  const series = [...new Set(ROWS.map((r) => r.series))].sort();
  app.innerHTML = `
    <h1>All stocks</h1>
    <p class="muted" style="margin:0 0 16px">${num(META.stocks)} NSE and BSE-only stocks ranked by risk score as of ${fdate(META.as_of)}. Combine filters to narrow the list, then download it.</p>
    <div class="card filters">
      <div class="frow"><span class="lbl">Risk</span>${LEVELS.map((l) => `<button class="pill ${ST.levels.has(l) ? "on" : ""}" data-level="${l}">${l[0] + l.slice(1).toLowerCase()}<span class="c">${num(META.levels[l])}</span></button>`).join("")}</div>
      <div class="frow"><span class="lbl">Signals</span>${Object.entries(FLAGS).map(([k, [label]]) => `<button class="pill ${ST.flags.has(k) ? "on" : ""}" data-flag="${k}">${esc(label)}</button>`).join("")}</div>
      <div class="fgrid">
        <div class="wide"><label for="fq">Search</label><input id="fq" placeholder="Symbol, company name or ISIN" value="${esc(ST.q)}"></div>
        <div><label for="fmx">Max market cap (₹ Cr)</label><input id="fmx" inputmode="decimal" placeholder="Any" value="${esc(ST.maxMcap)}"></div>
        <div><label for="fse">Series</label><select id="fse"><option value="">All</option>${series.map((s) => `<option ${s === ST.series ? "selected" : ""}>${esc(s)}</option>`).join("")}</select></div>
        <div><button id="freset">Clear</button></div>
      </div>
    </div>
    <div class="resultbar"><span id="count" class="muted"></span>
      <span><button id="dl">Download this list (CSV)</button> <a href="${API}/exports/pump_dump_report.xlsx">Full Excel report</a></span></div>
    <div class="tablewrap"><table><thead><tr>${COLS.map(([k, label, n]) => `<th class="sort ${n ? "num" : ""} ${ST.sort === k ? "sorted" : ""}" data-k="${k}">${label}${ST.sort === k ? (ST.dir < 0 ? " ↓" : " ↑") : ""}</th>`).join("")}</tr></thead>
      <tbody id="rows"></tbody></table></div>
    <div class="more" id="more"></div>`;
  const draw = () => {
    const rows = filtered();
    document.getElementById("count").textContent = `${num(rows.length)} stock${rows.length === 1 ? "" : "s"}`;
    document.getElementById("rows").innerHTML = rows.slice(0, ST.shown).map((r) => `
      <tr class="link" data-f="${esc(r.file)}">
        <td class="num">${r.rank}</td>
        <td><b>${esc(r.symbol)}</b>${r.series !== "EQ" ? `<span class="ser">${esc(r.series)}</span>` : ""}<div class="nm" title="${esc(r.isin || "")}">${esc(r.name)}</div></td>
        <td>${lvl(r.level)}</td>
        <td class="num"><span class="bar"><i style="width:${r.score}%"></i></span>${num(r.score)}</td>
        <td class="why">${esc(r.reasons[0] || "No strong signals")}${r.reasons.length > 1 ? ` <span class="muted">+${r.reasons.length - 1} more</span>` : ""}</td>
        <td class="num">${cr(r.mcap_cr)}</td><td class="num">${num(r.circuits_12m)}</td>
        <td>${badge(r.change)}</td></tr>`).join("") || `<tr><td colspan="${COLS.length}"><div class="empty">No stocks match these filters.</div></td></tr>`;
    const more = document.getElementById("more");
    more.innerHTML = rows.length > ST.shown ? `<button id="moreBtn">Show ${Math.min(PAGE, rows.length - ST.shown)} more</button>` : "";
    if (rows.length > ST.shown) document.getElementById("moreBtn").onclick = () => { ST.shown += PAGE; draw(); };
  };
  const refresh = () => { ST.shown = PAGE; writeParams(); draw(); };
  app.querySelectorAll("[data-level]").forEach((b) => b.onclick = () => { const l = b.dataset.level; ST.levels.has(l) ? ST.levels.delete(l) : ST.levels.add(l); b.classList.toggle("on"); refresh(); });
  app.querySelectorAll("[data-flag]").forEach((b) => b.onclick = () => { const f = b.dataset.flag; ST.flags.has(f) ? ST.flags.delete(f) : ST.flags.add(f); b.classList.toggle("on"); refresh(); });
  document.getElementById("fq").oninput = (e) => { ST.q = e.target.value; refresh(); };
  document.getElementById("fmx").oninput = (e) => { ST.maxMcap = e.target.value; refresh(); };
  document.getElementById("fse").onchange = (e) => { ST.series = e.target.value; refresh(); };
  document.getElementById("freset").onclick = () => { location.hash = "#/stocks"; };
  app.querySelectorAll("th.sort").forEach((th) => th.onclick = () => {
    const k = th.dataset.k; if (k === "why") return;
    if (ST.sort === k) ST.dir *= -1; else { ST.sort = k; ST.dir = ["rank", "symbol", "level"].includes(k) ? 1 : -1; }
    app.querySelectorAll("th.sort").forEach((t) => { const kk = t.dataset.k; const base = COLS.find((c) => c[0] === kk)[1]; t.classList.toggle("sorted", kk === ST.sort); t.textContent = base + (kk === ST.sort ? (ST.dir < 0 ? " ↓" : " ↑") : ""); });
    draw();
  });
  document.getElementById("rows").onclick = (e) => { const tr = e.target.closest("tr[data-f]"); if (tr) location.hash = `#/stock/${encodeURIComponent(tr.dataset.f)}`; };
  document.getElementById("dl").onclick = () => downloadCSV(filtered());
  draw();
}
function downloadCSV(rows) {
  const F = META.factor_order, labels = META.factor_labels;
  const head = ["Rank", "Symbol", "ISIN", "Company", "Series", "Risk level", "Score", ...F.map((k) => `${labels[k]} pts`), "Main reasons", "Market cap (Cr)", "Close", "Circuits 12M", "Change"];
  const q = (v) => { const s = v === null || v === undefined ? "" : String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  const lines = [head.map(q).join(",")].concat(rows.map((r) => [r.rank, r.symbol, r.isin, r.name, r.series, r.level, r.score, ...F.map((k) => r.factors[k]),
    r.reasons.join(" | "), r.mcap_cr, r.close, r.circuits_12m, STATUS_TEXT[r.change?.status] || ""].map(q).join(",")));
  const url = URL.createObjectURL(new Blob(["﻿" + lines.join("\n")], { type: "text/csv" }));
  const a = Object.assign(document.createElement("a"), { href: url, download: `pump-dump-${META.as_of}.csv` });
  document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ── One stock ───────────────────────────────────────────────────────────
function friday(s) { const d = new Date(s + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() + (5 - d.getUTCDay() + 7) % 7); return d.toISOString().slice(0, 10); }
function makeChart(el) {
  return LightweightCharts.createChart(el, {
    autoSize: true, layout: { background: { color: "transparent" }, textColor: css("--dim"), fontFamily: getComputedStyle(document.body).fontFamily },
    grid: { vertLines: { visible: false }, horzLines: { color: css("--line") } },
    rightPriceScale: { borderColor: css("--line") }, timeScale: { borderColor: css("--line") }, handleScroll: false, handleScale: false,
  });
}
async function stockView(file) {
  const r = await getJSON(`stocks/${file}.json`);
  const row = BYFILE[file] || {};
  const W = META.settings.weights, F = META.factor_order, labels = META.factor_labels;
  const c = r.circuit_analysis || {}, m = r.mcap_analysis || {}, p = r.price_analysis || {}, d = r.delivery_analysis || {};
  const tbl = (list, cols) => list && list.length ? `<div class="tablewrap"><table class="mini"><thead><tr>${cols.map(([, h, n]) => `<th class="${n ? "num" : ""}">${h}</th>`).join("")}</tr></thead>
    <tbody>${list.map((y) => `<tr>${cols.map(([k, , n, f]) => `<td class="${n ? "num" : ""}">${f ? f(y[k]) : esc(y[k])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : `<p class="muted">No data.</p>`;
  const ch = row.change || r.change || {};
  app.innerHTML = `
    <a class="back" href="#/stocks" id="backLink">← Back</a>
    <div class="card verdict">
      <div><div class="title"><h1>${esc(r.symbol)}</h1>${r.series !== "EQ" ? `<span class="ser">${esc(r.series)}</span>` : ""}<span class="muted">${esc(r.company)}</span></div>
        <div style="display:flex;gap:8px;align-items:center;margin-top:8px">${lvl(r.risk_label)} ${badge(ch)}
          ${ch.prev_level && ch.status ? `<span class="muted" style="font-size:13px">was ${esc(ch.prev_level)} on ${fdate(META.compared_with)}</span>` : ""}</div>
        <div class="meta"><span>Close ₹${num(r.last_close, 2)}</span><span>Market cap ${cr(r.current_mcap_cr)}</span><span>Data to ${fdate(r.date_to)}</span>
          ${r.isin ? `<span>ISIN <span class="mono">${esc(r.isin)}</span></span>` : ""}
          ${(r.former_symbols || []).length ? `<span>Formerly ${r.former_symbols.map(esc).join(", ")}</span>` : ""}</div></div>
      <div style="text-align:right"><div class="big">${num(r.risk_score)}</div><div class="muted" style="font-size:13px">risk score · #${r.rank} of ${num(META.stocks)}</div></div>
    </div>
    <div class="cols">
      <div class="card"><h2 style="margin-bottom:14px">Why it's flagged</h2>
        ${r.reasons.length ? `<ul class="reasons">${r.reasons.map((x) => `<li><span class="dot"></span><span>${esc(x.text)}<span class="tag">${esc(labels[x.factor])}</span></span><span class="pts">+${num(x.points, 1)}</span></li>`).join("")}</ul>`
          : `<p class="muted">No strong warning signs. This stock scores low on every factor.</p>`}
      </div>
      <div class="card"><h2 style="margin-bottom:14px">Score breakdown</h2><div class="fbars">
        ${F.map((k) => `<div class="fbar"><span>${esc(labels[k])}</span><div class="track"><div class="fill" style="width:${(r.factors[k] / W[k]) * 100}%"></div></div><span class="v">${num(r.factors[k], 1)}/${W[k]}</span></div>`).join("")}</div>
        ${(r.promoter_notes || []).length ? `<p class="legend"><b>Promoters (not scored):</b> ${r.promoter_notes.map(esc).join(". ")}.</p>` : ""}
        <p class="legend">          ${META.volume_data_from ? "" : "Volume data is still being collected, so the volume factor only uses delivery % for now."}</p></div>
    </div>
    <div class="card" style="margin-top:16px"><h2>Price, circuits and volume</h2><div class="chart" id="pc" style="margin-top:10px"></div>
      <p class="legend">Weekly closing price, adjusted for splits and bonuses. ▲ weeks with upper circuits, ▼ weeks with lower circuits. Bars at the bottom show weekly volume.</p>
      ${(r.corporate_actions || []).length ? `<p class="legend"><b>Adjusted for:</b> ${r.corporate_actions.map((a) => `${esc(a.purpose)} on ${fdate(a.date)}`).join(" · ")}</p>` : ""}</div>
    <div class="card" style="margin-top:16px"><h2>Market cap</h2><div class="chart small" id="mc" style="margin-top:10px"></div>
      <p class="legend">NSE has published daily market cap since ${fdate(META.mcap_data_from)}.</p></div>
    <details class="more-data"><summary>Detailed numbers</summary>
      <div class="cols">
        <div class="card"><h3>Circuits</h3><div class="kv">
          <span>Last 12 months</span><span class="v">${num(c.last_12m)} (${num(c.upper_12m)} up / ${num(c.lower_12m)} down)</span>
          <span>Last 5 years</span><span class="v">${num(c.total)} (${num(c.upper)} up / ${num(c.lower)} down)</span>
          <span>Longest streak</span><span class="v">${c.max_streak ? `${num(c.max_streak)} days (${esc(c.max_streak_type)})` : "–"}</span></div>
          ${r.shareholding ? `<h3 style="margin-top:16px">Promoter holding</h3>${tbl(r.shareholding.history.slice().reverse().map(([dt, pct]) => ({ date: fdate(dt), pct })), [["date", "As on"], ["pct", "Promoter %", 1, (v) => num(v, 2)]])}` : ""}
          ${r.fundamentals ? `<h3 style="margin-top:16px">Fundamentals</h3><div class="kv">
            <span>Annual sales</span><span class="v">${r.fundamentals.sales === null ? "–" : "₹" + num(r.fundamentals.sales, 1) + " Cr"}</span>
            <span>PE (industry PE)</span><span class="v">${num(r.fundamentals.pe, 1)} (${num(r.fundamentals.industry_pe, 1)})</span>
            <span>EPS</span><span class="v">${num(r.fundamentals.eps, 2)}</span>
            <span>Price to book</span><span class="v">${num(r.fundamentals.pb, 1)}</span>
            <span>Profit growth 3Y / latest quarter</span><span class="v">${num(r.fundamentals.profit_growth_3y, 1)}% / ${num(r.fundamentals.qtr_profit_growth, 1)}%</span>
            ${r.fundamentals.industry ? `<span>Industry</span><span class="v">${esc(r.fundamentals.industry)}</span>` : ""}</div>` : ""}
          ${r.promoter_trades && r.promoter_trades.trades.length ? `<h3 style="margin-top:16px">Promoter trades (last 12 months)</h3>
            <p class="muted" style="font-size:13px;margin:0 0 6px">Sold ${num(r.promoter_trades.sold_pct, 2)}% · bought ${num(r.promoter_trades.bought_pct, 2)}%${r.promoter_trades.pledge_invoked_pct ? ` · pledge invoked ${num(r.promoter_trades.pledge_invoked_pct, 2)}%` : ""} (of the company, on the market)</p>
            ${tbl(r.promoter_trades.trades.slice().reverse().slice(0, 15).map(([dt, k, pct, who]) => ({ date: fdate(dt), k: { market_sale: "Sold", market_buy: "Bought", pledge_invoked: "Pledge invoked" }[k] || k, pct, who })),
              [["date", "Date"], ["k", "Trade"], ["pct", "% of co.", 1, (v) => num(v, 2)], ["who", "Promoter"]])}` : ""}
          ${Object.keys(r.surveillance || {}).length ? `<h3 style="margin-top:16px">NSE surveillance today</h3><div class="kv">${Object.entries(r.surveillance).map(([k, v]) => `<span>${esc(SURV_NAMES[k] || k)}</span><span class="v">${v > 0 && v < 50 ? "stage " + v : "yes"}</span>`).join("")}</div>` : ""}
          <h3 style="margin-top:16px">Latest circuits</h3>${tbl((c.hits || []).slice(-15).reverse().map(([dt, f]) => ({ date: fdate(dt), f: f === "H" ? "Upper" : "Lower" })), [["date", "Date"], ["f", "Circuit"]])}</div>
        <div class="card"><h3>Yearly price (adjusted)</h3>${tbl(p.yearly_prices, [["year", "Year"], ["high", "High", 1, (v) => num(v, 2)], ["low", "Low", 1, (v) => num(v, 2)], ["var_pct", "Range %", 1, num]])}
          <h3 style="margin-top:16px">Yearly market cap (₹ Cr)</h3>${tbl(m.yearly_mcap, [["year", "Year"], ["peak_mcap", "Peak", 1, num], ["trough_mcap", "Trough", 1, num]])}
          <h3 style="margin-top:16px">Average delivery %</h3>${tbl(d.yearly_avg, [["year", "Year"], ["avg_deliv_pct", "Delivery %", 1, (v) => num(v, 1)]])}</div>
      </div></details>`;

  document.getElementById("backLink").onclick = (e) => { if (history.length > 1) { e.preventDefault(); history.back(); } };
  const chd = r.chart || { t: [], close: [], mcap: [], volume: [] };
  const weeks = {};
  for (const [dt, f] of c.hits || []) { const w = friday(dt); (weeks[w] = weeks[w] || { H: 0, L: 0 })[f]++; }
  const have = new Set(chd.t);
  const markers = [];
  Object.keys(weeks).sort().forEach((t) => { if (!have.has(t)) return; const n = weeks[t];
    if (n.H) markers.push({ time: t, position: "aboveBar", color: css("--up"), shape: "arrowUp", size: 0.6 });
    if (n.L) markers.push({ time: t, position: "belowBar", color: css("--down"), shape: "arrowDown", size: 0.6 }); });
  const pc = makeChart(document.getElementById("pc"));
  const price = pc.addLineSeries({ color: css("--ink"), lineWidth: 2, priceLineVisible: false });
  price.setData(chd.t.map((t, i) => ({ time: t, value: chd.close[i] })).filter((x) => x.value !== null));
  price.setMarkers(markers);
  if ((chd.volume || []).some((v) => v)) {
    const vol = pc.addHistogramSeries({ priceScaleId: "vol", color: css("--line"), priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
    pc.priceScale("vol").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    vol.setData(chd.t.map((t, i) => ({ time: t, value: chd.volume[i] || 0 })));
    pc.priceScale("right").applyOptions({ scaleMargins: { top: 0.08, bottom: 0.25 } });
  }
  pc.timeScale().fitContent();
  const mcd = chd.t.map((t, i) => ({ time: t, value: chd.mcap[i] })).filter((x) => x.value !== null);
  const mc = makeChart(document.getElementById("mc"));
  mc.addAreaSeries({ lineColor: css("--blue"), topColor: "rgba(133,131,123,.18)", bottomColor: "rgba(133,131,123,0)", lineWidth: 2, priceLineVisible: false }).setData(mcd);
  mc.timeScale().fitContent();
  window.scrollTo(0, 0);
}

// ── How it works ───────────────────────────────────────────────────────
function methodView() {
  const S = META.settings, W = S.weights, L = S.levels;
  app.innerHTML = `<div class="prose">
    <h1>How it works</h1>
    <p>Every weekday evening, after NSE publishes its end-of-day files, a GitHub job downloads them, adds the day to a
      ${S.lookback_years}-year history and re-scores every NSE-listed stock. No broker login or paid data is involved.</p>
    <div class="card"><h2 style="margin-bottom:10px">The eight warning signs</h2>
      <table class="ftable"><thead><tr><th>Signal</th><th class="num">Points</th><th>What it looks for</th></tr></thead><tbody>
      <tr><td>Pump &amp; dump shape</td><td class="num">${W.pump_dump}</td><td>The price multiplied within about 6 months (full credit at ${S.pump_full_multiple}x) and then
        fell (full credit at −${S.dump_full_drop * 100}%). A run-up that hasn't crashed yet earns half.</td></tr>
      <tr><td>Circuits</td><td class="num">${W.circuits}</td><td>How often the stock hit its upper or lower price band, and the strongest run of same-direction circuits on consecutive trading days. Wider bands count more: one 20% circuit counts as much as six 2% ones. Only the actual closing move counts, so a stock that touches its band without moving scores little. F&O stocks have no fixed band, so for them a hit counts only when the price really moved 10% or more, in the direction it moved.</td></tr>
      <tr><td>Volume &amp; delivery</td><td class="num">${W.volume}</td><td>Days with volume ${S.volume_spike_multiple}x+ the stock's usual level, and rallies where far fewer
        shares than usual were actually taken into delivery (a sign of speculative churn).</td></tr>
      <tr><td>Market-cap swing</td><td class="num">${W.mcap}</td><td>How far market cap swung between its 2-year high and low (full credit at ${S.mcap_swing_full_multiple}x). BSE-only stocks have no daily market-cap file, so their split-adjusted price is used.</td></tr>
      <tr><td>Pump or crash under way</td><td class="num">${W.crash_now}</td><td>A move happening now; the stronger side counts. <b>Crash:</b> how far the price is below its 60-day high (full credit at −${S.crash_full_drop * 100}%) and the loss from lower circuits in a row in the last month (full credit at −${Math.round(S.crash_full_streak_loss * 100)}%, i.e. two 20% circuits). <b>Pump:</b> how far it is above its 60-day low (full credit at +${S.pump_now_full_rise * 100}%) and the gain from upper circuits in a row in the last month (full credit at +${Math.round(S.pump_now_full_streak_gain * 100)}%).</td></tr>
      <tr><td>Size</td><td class="num">${W.size}</td><td>Micro-caps, penny prices and SME-platform stocks are easier to move.</td></tr>
      <tr><td>Price vs fundamentals</td><td class="num">${W.fundamentals}</td><td>The price running far ahead of the business: almost no sales or a market cap many times annual sales, a PE several times its industry's,
        a big 6-month rally while the company is loss-making or profits are falling, profit not backed by cash flow, or a very high price-to-book.
        ${META.fundamentals_table ? `From a fundamentals export covering ${num(META.fundamentals_table)} companies.` : "Not loaded yet."}</td></tr>
      <tr><td>Exchange surveillance</td><td class="num">${W.surveillance}</td><td>NSE's own measures on the stock today: GSM, ASM, ESM, trade-for-trade (BE/BZ), alerts about unsolicited SMS or social-media tips,
        heavy promoter pledging and very few active traders. ${META.surveillance_date ? `${num(META.surveillance_flagged)} stocks flagged as of ${fdate(META.surveillance_date)}.` : ""}</td></tr>
      </tbody></table>
      <p class="muted" style="font-size:13px">Recent behaviour counts more: events in the last 12 months count fully, 1–2 years ago half, older ones a quarter.
        Promoter selling and holding are shown on each stock page where available, but don't affect the score, because the filings aren't available as a free daily file.</p></div>
    <div class="card"><h2 style="margin-bottom:10px">Risk levels</h2>
      <p>Levels are relative, so the list stays focused whatever the market is doing${S.levels_per_exchange ? ". NSE stocks and BSE-only stocks are ranked separately" : ""}:</p>
      <p>${lvl("CRITICAL")} top ${L.critical_top_pct}% (score ${L.critical_min_score}+) &nbsp; ${lvl("HIGH")} next ${L.high_next_pct}% (${L.high_min_score}+)
        &nbsp; ${lvl("MEDIUM")} next ${L.medium_next_pct}% (${L.medium_min_score}+) &nbsp; ${lvl("LOW")} everything else.</p></div>
    <div class="card"><h2 style="margin-bottom:10px">Words used on this site</h2><dl class="gloss">
      <dt>Circuit</dt><dd>The exchange's daily price limit (e.g. 5%, 10%, 20%). A stock "hits a circuit" when it reaches the limit and can't trade beyond it that day.</dd>
      <dt>Delivery %</dt><dd>The share of traded shares that actually changed hands, rather than being bought and sold within the day.</dd>
      <dt>GSM / ASM / ESM</dt><dd>NSE's surveillance frameworks (Graded, Additional and Enhanced Surveillance Measures). Stocks are put in them for unusual price or volume behaviour, with stricter trading rules at higher stages.</dd>
      <dt>Trade-for-trade (BE/BZ)</dt><dd>Segments where every trade must be settled by delivery, used by NSE for surveillance and non-compliant companies.</dd>
      <dt>SME (SM/ST)</dt><dd>NSE Emerge, the platform for small and medium companies.</dd>
      <dt>Adjusted price</dt><dd>Old prices scaled for splits, bonuses and consolidations (from NSE's corporate-action lists), so a 1:1 bonus doesn't look like a 50% crash.</dd></dl></div>
    <div class="card"><h2 style="margin-bottom:10px">Data and limits</h2><ul>
      <li>From NSE's daily bhavcopy (prices, volume, delivery), the band-hit file (circuits) and the market-cap file.</li>
      <li>Market cap is available from ${fdate(META.mcap_data_from)}. ${META.volume_data_from ? `Volume from ${fdate(META.volume_data_from)}.` : "Volume is still being added to the history."}</li>
      <li>BSE-only stocks (${num(META.bse_only || 0)}) come from BSE's free bhavcopy and delivery files. BSE doesn't publish circuit hits, so they're detected
        (a close at the day's high/low exactly one price band from the previous close); their market cap comes from the fundamentals file, and NSE's surveillance list doesn't cover them.</li>
      <li>A high score is not evidence of manipulation.</li></ul></div></div>`;
}

function dataView() {
  const ex = (f, d) => `<tr><td><a href="${API}/${f}">${f.split("/").pop()}</a></td><td>${d}</td></tr>`;
  app.innerHTML = `<div class="prose"><h1>Downloads</h1>
    <p>Rebuilt every weekday evening. Data as of ${fdate(META.as_of)}.</p>
    <p><a class="primary" href="${API}/exports/pump_dump_report.xlsx">Download the Excel report</a></p>
    <div class="card"><table><thead><tr><th>File</th><th>Contents</th></tr></thead><tbody>
      ${ex("exports/pump_dump_report.xlsx", "Full report: ranked summary with reasons and factor points, market cap, circuits, yearly high/low and delivery.")}
      ${ex("exports/scores.csv", "The ranked list as CSV.")}
      ${ex("scores.json", "The ranked list as JSON, for your own tools.")}
      ${ex("meta.json", "Date, coverage, settings and counts per level.")}
    </tbody></table>
    <p class="muted" style="font-size:13px">On the <a href="#/stocks">All stocks</a> page you can also download just the stocks matching your filters.</p></div></div>`;
}

route();
