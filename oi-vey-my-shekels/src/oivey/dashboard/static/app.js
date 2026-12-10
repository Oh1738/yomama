// Oi Vey My Shekels dashboard - plain JS, no build step.
// Every element is created with textContent (never innerHTML with data), so nothing from the
// data sources can inject markup. The only write is POST /api/picks/<id>/decision (a journal
// entry with the user's reason). There is no buy button: orders happen in the user's broker.
"use strict";

const C = { green: "#3DDC97", amber: "#F5B841", red: "#FF6B6B", blue: "#5B9BFF", muted: "#8B98A5",
            text: "#E6EDF3", border: "#222B36", line: "#3A4654" };
const TZ = "Asia/Jerusalem";
const SVGNS = "http://www.w3.org/2000/svg";
const REFRESH_MS = 5 * 60 * 1000;
const state = { view: "dash", dash: null, pickIndex: 0, chart: null, chartYears: 1, sample: false, timer: null };

// ------------------------------------------------------------------ helpers
function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) {
    if (k === null || k === undefined || k === false) continue;
    n.append(k instanceof Node ? k : document.createTextNode(String(k)));
  }
  return n;
}
function svg(tag, attrs, ...kids) {
  const n = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined) n.setAttribute(k, v);
  for (const k of kids.flat()) if (k) n.append(k instanceof Node ? k : document.createTextNode(String(k)));
  return n;
}
const isNum = (v) => typeof v === "number" && isFinite(v);
const pct = (v, d = 1) => (isNum(v) ? `${v >= 0 ? "+" : "−"}${Math.abs(v * 100).toFixed(d)}%` : "n/a");
const pts = (v, d = 1) => (isNum(v) ? `${v >= 0 ? "+" : "−"}${Math.abs(v * 100).toFixed(d)}` : "—");
const tone = (v) => (!isNum(v) ? "muted" : v > 0 ? "green" : v < 0 ? "red" : "muted");
const ils = (v) => (isNum(v) ? "₪" + Math.round(v).toLocaleString("en-US") : "n/a");
const num = (v, d = 2) => (isNum(v) ? v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }) : "n/a");
function hm(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleTimeString("en-GB", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });
}
function dayTime(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("en-GB", { timeZone: TZ, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}
function day(iso) {
  if (!iso) return "—";
  const d = iso.length === 10 ? new Date(iso + "T12:00:00Z") : new Date(iso);
  return d.toLocaleDateString("en-GB", { timeZone: TZ, day: "2-digit", month: "short", year: "numeric" });
}
const monthYear = (iso) => new Date(iso + "T12:00:00Z").toLocaleDateString("en-GB", { month: "short", year: "2-digit", timeZone: "UTC" });

async function api(path, opts) {
  const r = await fetch(path, opts);
  let body = null;
  try { body = await r.json(); } catch (_) { /* not JSON */ }
  if (!r.ok) throw new Error((body && body.error) || `${r.status} ${r.statusText}`);
  return body;
}

function panel(title, opts, ...kids) {
  const o = opts || {};
  return el("section", { class: "panel " + (o.cls || ""), "aria-label": o.label || title },
    el("div", { class: "ph" }, el("h2", {}, title), o.right || null), ...kids);
}

function sources(lines) {
  // first line always visible, the rest folded under "SOURCES & NOTES" (every number keeps its source)
  const xs = (lines || []).filter(Boolean);
  if (!xs.length) return null;
  const box = el("div", { class: "src" }, el("p", {}, xs[0]));
  if (xs.length > 1) box.append(el("details", {}, el("summary", {}, `SOURCES & NOTES (${xs.length - 1})`), xs.slice(1).map((l) => el("p", {}, l))));
  return box;
}

// ------------------------------------------------------------------ header
function renderStatus(h, sample, problems) {
  const box = document.getElementById("status");
  box.replaceChildren();
  state.sample = sample;
  box.append(sample
    ? el("span", { class: "badge", title: "Made-up companies and prices (oivey-dash --sample). Nothing here is real." }, "SAMPLE DATA")
    : el("span", { class: "badge quiet", title: "Free data: ~15-20 min delayed or end-of-day. Each number lists its source and fetch time." }, "DELAYED DATA"));
  if (h) {
    const mk = h.markets.map((m) => {
      const dot = m.state === "open" ? "●" : "○";
      return el("span", { class: m.state === "open" ? "green" : "", title: m.text }, `${m.label} ${dot} ${m.state.toUpperCase()}`);
    });
    box.append(el("span", {}, ...mk.flatMap((x, i) => (i ? [" · ", x] : [x]))));
    const next = h.watcher_next ? (h.watcher_next_text ? `NEXT ${dayTime(h.watcher_next)}` : `NEXT ${hm(h.watcher_next)}`)
                                : (h.watcher_next_text || "NEXT —");
    box.append(el("span", { title: `Watcher (oivey-watch). Times are Israel time. ${h.watcher_next_text || ""}`,
                            class: h.watcher_next_text && h.watcher_next_text.includes("not running") ? "amber" : "" },
      `LAST CHECK ${h.watcher_last ? hm(h.watcher_last) : "never"} · ${next}`));
  }
  const pb = document.getElementById("problems");
  if (problems && problems.length) {
    pb.replaceChildren(el("strong", {}, "Some data could not be loaded - those panels are missing or partial:"),
                       el("ul", {}, problems.map((p) => el("li", {}, p))));
    pb.hidden = false;
  } else pb.hidden = true;
}

// -------------------------------------------------------------- line chart
// series: [{name, color, width, dash, values: [y|null per x]}]; xs: ISO dates
function lineChart(xs, series, opts) {
  const o = Object.assign({ height: 240, fmt: (v) => v.toFixed(2), markers: [], bands: [], dots: [] }, opts);
  const wrap = el("div", { class: "chart" });
  const tip = el("div", { class: "tip", hidden: true });
  const H = o.height, padL = 8, padR = 58, padT = 10, padB = 22;
  const all = series.flatMap((s) => s.values.filter(isNum));
  if (!xs.length || !all.length) {
    wrap.append(el("p", { class: "empty" }, o.empty || "No data for this chart yet."));
    return wrap;
  }
  // Draw at the real on-screen width once the box is in the page, so text never gets stretched.
  requestAnimationFrame(() => { if (wrap.isConnected) draw(Math.max(280, Math.round(wrap.clientWidth || 1000))); });
  wrap.append(el("div", { style: `height:${H}px` }));
  return wrap;

  function draw(W) {
  let lo = Math.min(...all), hi = Math.max(...all);
  if (hi - lo < 1e-9) { hi += 1; lo -= 1; }
  const pad = (hi - lo) * 0.08; lo -= pad; hi += pad;
  const x = (i) => padL + (xs.length === 1 ? 0 : (i / (xs.length - 1)) * (W - padL - padR));
  const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * (H - padT - padB);
  const idxOf = (d) => { // first x on/after d
    let i = xs.findIndex((xd) => xd >= d);
    return i < 0 ? -1 : i;
  };
  const g = svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img", "aria-label": o.label || "chart" });
  // grid + y labels
  for (let k = 0; k <= 3; k++) {
    const v = lo + ((hi - lo) * k) / 3;
    g.append(svg("line", { x1: padL, x2: W - padR, y1: y(v), y2: y(v), stroke: C.border, "stroke-width": 1, "vector-effect": "non-scaling-stroke" }));
    g.append(svg("text", { x: W - padR + 6, y: y(v) + 4, fill: C.muted, "font-size": 11, "font-family": "IBM Plex Mono, monospace" }, o.fmt(v)));
  }
  // x labels: ~6 evenly spaced
  const step = Math.max(1, Math.floor(xs.length / Math.max(2, Math.floor(W / 150))));
  for (let i = 0; i < xs.length; i += step) {
    g.append(svg("text", { x: x(i), y: H - 6, fill: C.muted, "font-size": 11, "font-family": "IBM Plex Mono, monospace" }, monthYear(xs[i])));
  }
  for (const b of o.bands) {
    const i0 = Math.max(0, idxOf(b.start)), i1 = idxOf(b.end) < 0 ? xs.length - 1 : idxOf(b.end);
    if (b.end < xs[0] || b.start > xs[xs.length - 1]) continue;
    g.append(svg("rect", { x: x(i0), y: padT, width: Math.max(2, x(i1) - x(i0)), height: H - padT - padB, fill: C.red, opacity: 0.08 },
      svg("title", {}, `${b.name} (crisis window ${b.start} → ${b.end})`)));
  }
  for (const m of o.markers) {
    const i = idxOf(m.date);
    if (i < 0) continue;
    g.append(svg("line", { x1: x(i), x2: x(i), y1: padT, y2: H - padB, stroke: C.amber, "stroke-dasharray": "4 4", "stroke-width": 1, "vector-effect": "non-scaling-stroke" },
      svg("title", {}, m.title)));
    if (m.n) g.append(svg("text", { x: x(i) + 3, y: padT + 11, fill: C.amber, "font-size": 11, "font-family": "IBM Plex Mono, monospace" }, `E${m.n}`));
  }
  for (const s of series) {
    let d = "", pen = false;
    s.values.forEach((v, i) => {
      if (!isNum(v)) { pen = false; return; }
      d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
      pen = true;
    });
    g.append(svg("path", { d, fill: "none", stroke: s.color, "stroke-width": s.width || 2, "stroke-dasharray": s.dash || null,
                           "vector-effect": "non-scaling-stroke", "stroke-linejoin": "round" }));
  }
  for (const dt of o.dots) {
    const i = xs.indexOf(dt.date);
    const s = series[0];
    if (i < 0 || !isNum(s.values[i])) continue;
    g.append(svg("circle", { cx: x(i), cy: y(s.values[i]), r: 4, fill: dt.color, stroke: "#0B0F14", "stroke-width": 1 },
      svg("title", {}, dt.title)));
  }
  const cross = svg("line", { y1: padT, y2: H - padB, stroke: C.line, "stroke-width": 1, visibility: "hidden", "vector-effect": "non-scaling-stroke" });
  g.append(cross);
  const hit = svg("rect", { x: 0, y: 0, width: W, height: H, fill: "transparent" });
  g.append(hit);
  const move = (ev) => {
    const r = g.getBoundingClientRect();
    const px = ((ev.clientX - r.left) / r.width) * W;
    const i = Math.max(0, Math.min(xs.length - 1, Math.round(((px - padL) / (W - padL - padR)) * (xs.length - 1))));
    cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
    tip.replaceChildren(el("div", { class: "muted" }, day(xs[i])),
      ...series.map((s) => el("div", { style: `color:${s.color}` }, `${s.name} ${isNum(s.values[i]) ? o.fmt(s.values[i]) : "n/a"}`)),
      ...o.markers.filter((m) => m.date === xs[i]).map((m) => el("div", { class: "amber" }, m.title)));
    tip.hidden = false;
    const left = ev.clientX - r.left;
    tip.style.left = `${Math.min(left + 12, r.width - 180)}px`;
    tip.style.top = "8px";
  };
  hit.addEventListener("mousemove", move);
  hit.addEventListener("mouseleave", () => { tip.hidden = true; cross.setAttribute("visibility", "hidden"); });
  g.style.height = `${H}px`;
  wrap.replaceChildren(g, tip);
  }
}

let resizeTimer = null;
window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => { if (!document.querySelector("form.reason")) render(); }, 250); });

// -------------------------------------------------------------- dashboard
function chipsRow(mh) {
  const row = el("section", { class: "chips", "aria-label": "Money health" });
  for (const c of mh.chips) {
    row.append(el("span", { class: "chip", title: c.detail || "" }, c.label, el("b", { class: c.tone }, c.value)));
  }
  return row;
}

function portfolioPanel(d) {
  const s = d.series;
  if (state.chart) return stockPanel(state.chart);
  const right = s && s.points.length ? el("div", { class: "legend" },
    el("span", { class: "green" }, `━ YOU ${pct(s.summary.you)}`),
    el("span", { class: "muted", title: "Same money in each holding's own index (TA-125 for .TA, S&P 500 for US), in ILS" }, `┅ YOUR INDEX MIX ${pct(s.summary.blend)}`),
    el("span", { style: "color:#B9C4CF" }, `━ TA-125 ${pct(s.summary.ta125)}`),
    el("span", { class: "blue" }, `━ S&P 500 in ₪ ${pct(s.summary.sp500)}`)) : null;
  const p = panel(`PORTFOLIO VS BENCHMARK · ${s && s.start ? "SINCE " + day(s.start).toUpperCase() : "1Y"}`,
    { cls: "wide", right });
  if (!s || !s.points.length) {
    p.append(el("p", { class: "empty" }, (s && s.notes[0]) || "No portfolio chart yet.",
      " After you buy in your broker, tell Claude \"I bought X shares of Y at Z\" (oivey_log_trade) and it shows up here."));
    return p;
  }
  const total = d.holdings ? d.holdings.total_ils : s.points[s.points.length - 1].value_ils;
  const ex = s.summary.excess;
  p.append(el("div", { class: "big", title: "Value of what is logged here, at the latest delayed close, in ILS" }, ils(total), " ",
    el("small", { class: tone(ex), title: "Your time-weighted return minus 'your index mix' over the chart period" },
      `${ex >= 0 ? "▲" : "▼"} ${pct(ex)} vs your index mix`)));
  const xs = s.points.map((q) => q.date);
  const series = [
    { name: "YOU", color: C.green, width: 2.5, values: s.points.map((q) => q.you - 1) },
    { name: "INDEX MIX", color: C.muted, dash: "5 4", width: 1.5, values: s.points.map((q) => q.blend - 1) },
    { name: "TA-125", color: "#B9C4CF", width: 1.5, values: s.points.map((q) => q.ta125 - 1) },
    { name: "S&P 500 ₪", color: C.blue, width: 1.5, values: s.points.map((q) => (isNum(q.sp500) ? q.sp500 - 1 : null)) },
  ];
  p.append(lineChart(xs, series, { fmt: (v) => pct(v, 0), markers: s.markers, label: "Your return vs the TA-125, the S&P 500 and your index mix, with event markers" }));
  if (s.markers.length) {
    p.append(el("div", { class: "events" }, s.markers.map((m) => el("span", { title: m.source },
      el("b", {}, `E${m.n}`), ` ${day(m.date)} — ${m.title}${m.detail ? " · " + m.detail : ""} (${m.label})`))));
  }
  p.append(sources([...s.notes, ...s.sources, d.overlap_note]));
  return p;
}

function stockPanel(c) {
  const years = el("div", { class: "tabs" },
    [1, 3, 5, 10].map((y) => el("button", { type: "button", "aria-pressed": state.chartYears === y ? "true" : "false",
      onclick: () => openChart(c.ticker, y) }, `${y}Y`)),
    el("button", { type: "button", onclick: () => { state.chart = null; render(); } }, "← PORTFOLIO"));
  const p = panel(`${c.ticker} VS ${c.benchmark === "^TA125.TA" ? "TA-125" : "S&P 500"} · ${state.chartYears}Y`, { cls: "wide", right: years });
  if (!c.points.length) { p.append(el("p", { class: "empty" }, c.notes.join(" ") || "No prices.")); return p; }
  const first = c.points[0].close, last = c.points[c.points.length - 1];
  const sr = last.close / first - 1, ir = last.index / first - 1;
  p.append(el("div", { class: "big" }, `${num(last.close)} ${c.currency || ""}`, " ",
    el("small", { class: tone(sr - ir) }, `${pct(sr)} vs index ${pct(ir)}`)));
  const xs = c.points.map((q) => q.date);
  const dots = c.moves.filter((m) => m.period === "day").map((m) => ({ date: m.date, color: m.abnormal >= 0 ? C.green : C.red,
    title: `${day(m.date)} ${pct(m.stock_return)} vs index ${pct(m.index_return)} (${m.sigmas.toFixed(1)}x normal)` }));
  const markers = c.markers.map((m) => ({ date: m.date, title: `${m.title} (${m.label})` }));
  p.append(lineChart(xs, [
    { name: c.ticker, color: C.green, width: 2.5, values: c.points.map((q) => q.close) },
    { name: "index (rebased)", color: C.muted, width: 1.5, values: c.points.map((q) => q.index) },
  ], { fmt: (v) => num(v), markers, bands: c.crisis_bands, dots, label: `${c.ticker} price vs its index, with unusual moves and events` }));
  const moves = c.moves.slice(-8).reverse();
  if (moves.length) {
    p.append(el("div", { class: "events" }, el("span", {}, "UNUSUAL MOVES (≥3x its normal swing vs the index):"),
      moves.map((m) => el("span", {}, el("b", { class: m.abnormal >= 0 ? "green" : "red" }, `${day(m.date)}${m.period === "week" ? " (week)" : ""}`),
        ` ${pct(m.stock_return)} vs index ${pct(m.index_return)}`,
        m.overlaps.length ? ` · happened at the same time: ${m.overlaps.map((o) => o.title).join("; ")}` : " · nothing found at the same time"))));
  }
  p.append(sources([c.source, ...c.notes, c.disclaimer]));
  return p;
}

async function openChart(ticker, years) {
  state.chartYears = years || state.chartYears || 1;
  location.hash = "#/dash";
  const box = document.getElementById("chartslot");
  if (box) box.replaceChildren(panel(`${ticker} · LOADING…`, { cls: "wide" }, el("p", { class: "muted mono" }, "Fetching prices and events (first time can take ~10-30 s)…")));
  try {
    state.chart = await api(`/api/chart/${encodeURIComponent(ticker)}?years=${state.chartYears}`);
  } catch (e) {
    state.chart = null;
    if (box) box.replaceChildren(panel(ticker, { cls: "wide warn" }, el("p", { class: "msg amber" }, `Couldn't load the chart: ${e.message}`)));
    return;
  }
  render();
}

function ring(score) {
  const v = isNum(score) ? Math.max(0, Math.min(100, score)) : 0;
  const circ = 2 * Math.PI * 50;
  const col = v >= 70 ? C.green : v >= 50 ? C.amber : C.red;
  return svg("svg", { viewBox: "0 0 120 120", class: "ring", role: "img", "aria-label": `Overall score ${isNum(score) ? Math.round(score) : "n/a"} out of 100` },
    svg("circle", { cx: 60, cy: 60, r: 50, fill: "none", stroke: C.border, "stroke-width": 10 }),
    svg("circle", { cx: 60, cy: 60, r: 50, fill: "none", stroke: col, "stroke-width": 10, "stroke-dasharray": `${(v / 100) * circ} ${circ}`, transform: "rotate(-90 60 60)" }),
    svg("text", { x: 60, y: 68, "text-anchor": "middle", fill: C.text, "font-family": "IBM Plex Mono, monospace", "font-size": 28, "font-weight": 600 }, isNum(score) ? Math.round(score) : "—"));
}

function cardMark(status) {
  if (status === "pass") return el("span", { class: "green" }, "✓");
  if (status === "fail") return el("span", { class: "red" }, "✗");
  return el("span", { class: "muted" }, "?");
}

function pickCard(p, opts) {
  const o = opts || {};
  const head = el("div", { class: "pickhead" }, ring(p.score),
    el("div", { style: "display:flex;flex-direction:column;gap:4px" },
      el("button", { type: "button", class: "linkish tk", title: "Show the chart with events", onclick: () => openChart(p.ticker, 1) }, p.ticker),
      el("div", { class: "muted", title: p.price_source || "" }, isNum(p.price) ? `${num(p.price)} ${p.currency} · ${p.price_source || ""}` : "price n/a"),
      el("div", { class: "muted" }, isNum(p.suggested_ils)
        ? `Suggested size at most ${ils(p.suggested_ils)} (per-stock cap ${p.max_position_pct}%, inside your satellite limit)`
        : `Suggested size: at most ${p.max_position_pct}% of your investments`)));
  const l = el("div", { class: "lst" }, el("div", { class: "lbl" }, "LAYER 1 · STRATEGY MATCH"));
  for (const c of p.cards) l.append(el("div", {}, cardMark(c.status), ` ${c.name} — ${c.status}${isNum(c.score) ? ` (${Math.round(c.score)})` : ""}`));
  l.append(el("div", { class: "lbl" }, "LAYER 2 · RED-FLAG SCAN"));
  if (p.flags.length) {
    for (const f of p.flags) l.append(el("div", { title: f.source || "" }, el("span", { class: f.severity === "high" ? "red" : "amber" }, f.severity === "high" ? "✗" : "!"), ` ${f.title} — ${f.detail}`));
  } else {
    l.append(el("div", {}, el("span", { class: "green" }, "✓"), ` No red flags${p.flags_checked.length ? ` (checked: ${p.flags_checked.join(", ")})` : ""}`));
  }
  if (p.flags_not_checked.length) l.append(el("div", { class: "muted" }, `Not checked: ${p.flags_not_checked.join("; ")}`));
  l.append(el("div", { class: "lbl" }, `CRISIS REPORT CARD${p.crisis && isNum(p.crisis.score) ? ` · ${Math.round(p.crisis.score)}/100 vs ${p.crisis.benchmark === "^TA125.TA" ? "TA-125" : "S&P 500"}` : ""}`));
  if (p.crisis && p.crisis.lines && p.crisis.lines.length) {
    const lines = p.crisis.lines;
    const shown = lines.slice(0, o.allCrisis ? lines.length : 4);
    for (const ln of shown) l.append(el("div", {}, ln));
    if (lines.length > shown.length) l.append(el("button", { type: "button", class: "linkish muted", onclick: (ev) => {
      ev.target.replaceWith(...lines.slice(shown.length).map((x) => el("div", {}, x))); } }, `+ ${lines.length - shown.length} more`));
  } else l.append(el("div", { class: "muted" }, p.crisis_note || "n/a"));
  const parts = [head, l];
  if (p.status === "waiting") parts.push(el("div", { class: "msg amber" }, p.can_approve
    ? "The 24h cooling-off is over. Decide now (with a reason)."
    : `Cooling off until ${dayTime(p.wait_until)} (Israel time). You can still reject now.`,
    p.user_reason ? el("div", { class: "muted" }, `Your reason: "${p.user_reason}"`) : null));
  if (p.can_decide) parts.push(decisionBox(p));
  parts.push(el("div", { class: "src" }, "Approve logs your reason in the journal. Nothing is bought: you place the order in your broker, then log the trade."));
  return parts;
}

function decisionBox(p) {
  const box = el("div", { style: "display:flex;flex-direction:column;gap:8px" });
  const choose = (decision) => {
    const id = `reason-${p.id}`;
    const ta = el("textarea", { id, required: true, minlength: 3, maxlength: 1000, placeholder: "e.g. cheap vs earnings, boring business, fits my satellite" });
    const err = el("div", { class: "red", role: "alert" });
    const label = { approve: "APPROVE", reject: "REJECT", wait: "WAIT 24H" }[decision];
    const form = el("form", { class: "reason", onsubmit: async (ev) => {
      ev.preventDefault();
      const reason = ta.value.trim();
      if (reason.length < 3) { err.textContent = "Write down WHY - a short reason. The journal is the point."; return; }
      submit.disabled = true;
      try {
        const out = await api(`/api/picks/${p.id}/decision`, { method: "POST",
          headers: { "Content-Type": "application/json", "X-Oivey": "1" }, body: JSON.stringify({ decision, reason }) });
        box.replaceChildren(el("div", { class: "msg " + (out.auto_waited ? "amber" : "") }, out.message,
          out.guard_error ? el("div", { class: "muted" }, out.guard_error) : null,
          out.crisis_lines && out.crisis_lines.length ? el("div", { class: "lst", style: "margin-top:8px" },
            el("div", { class: "lbl" }, "CRISIS REPORT CARD - look before you leap"), out.crisis_lines.map((x) => el("div", {}, x))) : null));
        setTimeout(load, out.auto_waited ? 6000 : 2500);
      } catch (e) { err.textContent = e.message; submit.disabled = false; }
    } },
      el("label", { for: id }, `${label} #${p.id} ${p.ticker} — your reason (required, goes in the decision journal)`), ta, err,
      el("div", { class: "btns" }, null));
    const submit = el("button", { type: "submit", class: "btn " + (decision === "approve" ? "approve" : decision === "wait" ? "wait" : "") }, `LOG ${label}`);
    form.lastChild.append(submit, el("button", { type: "button", class: "btn", onclick: () => box.replaceChildren(buttons()) }, "CANCEL"));
    box.replaceChildren(form);
    ta.focus();
  };
  const buttons = () => el("div", { class: "btns" },
    el("button", { type: "button", class: "btn approve", disabled: !p.can_approve, title: p.can_approve ? "" : "cooling off", onclick: () => choose("approve") }, "APPROVE"),
    el("button", { type: "button", class: "btn", onclick: () => choose("reject") }, "REJECT"),
    el("button", { type: "button", class: "btn wait", disabled: p.status === "waiting" && !p.can_approve, onclick: () => choose("wait") }, "WAIT 24H"));
  box.append(buttons());
  return box;
}

function approvalPanel(a) {
  if (a.hidden) {
    return panel("▶ PICKS HIDDEN", { cls: "side warn", label: "Picks hidden by the Money Health gate" },
      el("p", { class: "empty" }, `Money Health is ${a.status}. Fix these first - single stocks only get money that can take a hit:`),
      el("ol", { class: "fixes" }, a.fixes.map((f) => el("li", {}, f))),
      el("p", { class: "src" }, "Answer in Claude: \"check my money health\" (oivey_money_health)."));
  }
  if (!a.picks.length) {
    return panel("▶ AWAITING YOUR APPROVAL", { cls: "side" },
      el("p", { class: "empty" }, "No picks waiting. Ask Claude to analyze a stock; if it passes both layers it can become a pick (oivey_create_pick)."));
  }
  const n = a.picks.length;
  state.pickIndex = Math.min(state.pickIndex, n - 1);
  const p = a.picks[state.pickIndex];
  const pager = el("div", { class: "pager" },
    n > 1 ? el("button", { type: "button", "aria-label": "Previous pick", onclick: () => { state.pickIndex = (state.pickIndex + n - 1) % n; render(); } }, "‹") : null,
    `${state.pickIndex + 1} OF ${n}`,
    n > 1 ? el("button", { type: "button", "aria-label": "Next pick", onclick: () => { state.pickIndex = (state.pickIndex + 1) % n; render(); } }, "›") : null);
  return panel(p.status === "waiting" ? "▶ COOLING OFF" : "▶ AWAITING YOUR APPROVAL", { cls: "side hl", label: "Pick awaiting approval", right: pager }, ...pickCard(p));
}

function holdingsPanel(h) {
  const p = panel("HOLDINGS", { cls: "wide" });
  if (!h || !h.rows.length) {
    p.append(el("p", { class: "empty" }, "Nothing logged yet. After you buy in your broker, tell Claude \"I bought 10 TEVA.TA at 62.40\" (oivey_log_trade)."));
    return p;
  }
  const head = el("tr", {}, ["TICKER", "WEIGHT", "P/L", "VS INDEX", "SCORE", "STRATEGY"].map((t, i) =>
    el("th", { scope: "col", class: i && i < 5 ? "r" : "" }, t)));
  const body = h.rows.map((r) => el("tr", {},
    el("th", { scope: "row" }, el("button", { type: "button", class: "linkish", title: `Chart with events · ${r.shares} sh @ ${num(r.avg_cost)} ${r.currency} avg · last ${num(r.last_price)} (${r.price_date}) · ${r.price_source || ""}`,
      onclick: () => openChart(r.ticker, 1) }, r.ticker)),
    el("td", { class: "r " + (r.over_cap ? "red" : r.near_cap ? "amber" : ""), title: r.core ? "core holding (index fund): no per-stock cap" : `cap ${h.cap_pct}%` },
      isNum(r.weight_pct) ? `${r.weight_pct.toFixed(1)}%${r.over_cap ? " OVER CAP" : ""}` : "n/a"),
    el("td", { class: "r " + tone(r.pl_pct), title: "vs your average cost (price only, fees not included)" }, pct(r.pl_pct)),
    el("td", { class: "r " + (r.core ? "muted" : tone(r.vs_index)), title: `since first buy: ${pct(r.since_buy)} vs ${r.benchmark} ${pct(r.benchmark_since_buy)} (points)` },
      r.core ? "—" : pts(r.vs_index)),
    el("td", { class: "r " + (!isNum(r.score) ? "muted" : r.score < 60 ? "amber" : ""), title: r.score_at ? `computed ${dayTime(r.score_at)}` : "" },
      r.core ? "core" : isNum(r.score) ? Math.round(r.score) : "—"),
    el("td", { class: r.core || !r.strategy ? "muted" : "" }, r.strategy || "passes no card")));
  p.append(el("div", { class: "scroll" }, el("table", { class: "t" }, el("thead", {}, head), el("tbody", {}, body))));
  p.append(sources([`Total ${ils(h.total_ils)} · USD/ILS ${isNum(h.usd_ils) ? h.usd_ils.toFixed(4) : "n/a"} (${h.fx_source || "no rate"}) · hover a ticker for its price source and time`, ...h.notes]));
  return p;
}

function alertRow(a) {
  const col = { red: "red", amber: "amber", blue: "blue", muted: "muted" }[a.tone] || "muted";
  return el("div", { class: "alert " + (a.tone === "red" ? "red" : "") },
    el("span", { class: "dot " + col, "aria-hidden": "true" }, "●"),
    el("div", {}, el("div", { class: "m" }, a.message),
      el("div", { class: "muted" }, `${dayTime(a.created_at)} · ${a.trigger}${a.sent_via ? " · sent via " + a.sent_via : a.error ? " · not sent: " + a.error : " · queued"}`)));
}

function alertsPanel(d) {
  const p = panel("WATCHER · TRIGGERS ONLY", { cls: "side", label: "Watcher alerts" });
  const feed = el("div", { class: "feed" });
  if (!d.alerts.length) feed.append(el("p", { class: "empty" }, "No alerts yet. The watcher is silent unless a trigger fires (oivey-watch)."));
  else d.alerts.slice(0, 5).forEach((a) => feed.append(alertRow(a)));
  p.append(feed, el("div", { class: "sb" }, d.scoreboard ? `SCOREBOARD · ${d.scoreboard.line.replace(/^Scoreboard: /, "")}` : "SCOREBOARD · n/a"));
  return p;
}

function renderDash(d) {
  const chartslot = el("div", { id: "chartslot", class: "wide", style: "display:flex" }, portfolioPanel(d));
  chartslot.firstChild.classList.remove("wide");
  chartslot.firstChild.style.flex = "1";
  return [chipsRow(d.money_health),
    d.money_health.passed ? null : el("div", { class: "msg red" }, `Money Health: ${d.money_health.status}. Picks stay hidden until it passes.`),
    el("div", { class: "row" }, chartslot, approvalPanel(d.approval)),
    el("div", { class: "row" }, holdingsPanel(d.holdings), alertsPanel(d))];
}

// ------------------------------------------------------------------ other views
function renderPicks(d) {
  const out = [];
  const a = d.open;
  if (a.hidden) out.push(approvalPanel(a));
  else if (!a.picks.length) out.push(panel("OPEN PICKS", {}, el("p", { class: "empty" }, "No open picks. Ask Claude to analyze a stock and create a pick.")));
  else out.push(el("div", { class: "grid" }, a.picks.map((p) => panel(`#${p.id} · ${p.status.toUpperCase()}`, { cls: "hl card" }, ...pickCard(p, { allCrisis: true })))));
  const t = panel("DECIDED PICKS · YOUR DECISION JOURNAL", {});
  if (!d.decided.length) t.append(el("p", { class: "empty" }, "No decided picks yet."));
  else t.append(el("div", { class: "scroll" }, el("table", { class: "t" },
    el("thead", {}, el("tr", {}, ["#", "TICKER", "DECISION", "DATE", "SCORE", "PASSED", "YOUR REASON"].map((x) => el("th", { scope: "col" }, x)))),
    el("tbody", {}, d.decided.map((p) => el("tr", {},
      el("td", {}, p.id), el("th", { scope: "row" }, el("button", { type: "button", class: "linkish", onclick: () => openChart(p.ticker, 1) }, p.ticker)),
      el("td", { class: p.status === "approved" ? "green" : "red" }, p.status.toUpperCase()),
      el("td", {}, day(p.decided_at)), el("td", {}, isNum(p.score) ? Math.round(p.score) : "—"),
      el("td", { class: "muted" }, p.passes.join(", ") || "—"),
      el("td", { style: "font-family:var(--sans)" }, p.user_reason || "—")))))));
  out.push(t);
  return out;
}

function renderWatcher(d) {
  const h = d.header;
  const status = panel("STATUS", { cls: "side" }, el("div", { class: "lst" },
    h.markets.map((m) => el("div", {}, `${m.label}: ${m.state.toUpperCase()} · ${m.text}`)),
    el("div", {}, `Last check: ${h.watcher_last ? dayTime(h.watcher_last) : "never"}`),
    el("div", {}, `Next: ${h.watcher_next ? dayTime(h.watcher_next) : "—"}${h.watcher_next_text ? " · " + h.watcher_next_text : ""}`),
    el("div", { class: "lbl" }, "WATCHING"),
    el("div", {}, d.watchlist.length ? d.watchlist.map((w) => w.ticker).join(", ") : "watchlist empty (holdings are watched too)"),
    el("div", { class: "lbl" }, "CORE (INDEX) TICKERS"), el("div", {}, d.core_tickers.join(", ") || "none set"),
    el("div", { class: "lbl" }, "STOP-LOSS PRICES"), el("div", {}, d.stops.map((s) => `${s.ticker} ${s.price}`).join(", ") || "none set (default % applies)")),
    el("p", { class: "src" }, "Runs separately: oivey-watch (Task Scheduler every 5 min, market hours only)."));
  const feed = panel("ALL ALERTS (LAST 50)", { cls: "wide" }, el("div", { class: "feed" },
    d.alerts.length ? d.alerts.map(alertRow) : el("p", { class: "empty" }, "No alerts yet.")));
  const settings = panel("THRESHOLDS", {}, el("div", { class: "scroll" }, el("table", { class: "t" },
    el("thead", {}, el("tr", {}, ["SETTING", "VALUE", "DEFAULT", "WHAT IT DOES"].map((x) => el("th", { scope: "col" }, x)))),
    el("tbody", {}, d.settings.map((s) => el("tr", {}, el("th", { scope: "row" }, s.key),
      el("td", { class: s.value !== s.default ? "amber" : "" }, s.value), el("td", { class: "muted" }, s.default),
      el("td", { style: "font-family:var(--sans)" }, s.help)))))),
    el("p", { class: "src" }, "Change them in Claude (oivey_settings) or with: oivey-watch --set key=value"));
  return [el("div", { class: "row" }, feed, status), settings];
}

function renderStrategies(d) {
  return [el("p", { class: "muted" }, d.benchmark_note),
    el("div", { class: "grid" }, d.cards.map((c) => panel(c.name.toUpperCase(), { cls: "card", right: el("span", { class: "mono " + (c.evidence_strength === "strong" ? "green" : "amber"), style: "font-size:11px" }, `EVIDENCE: ${c.evidence_strength.toUpperCase()}`) },
      el("p", { class: "muted" }, c.source_book),
      el("p", {}, c.core_idea),
      el("div", { class: "lst" }, el("div", { class: "lbl" }, `RULES (PASS ≥ ${c.pass_score})`)),
      el("ul", {}, c.rules.map((r) => el("li", {}, r))),
      el("div", { class: "lst" }, el("div", { class: "lbl" }, "EVIDENCE")),
      el("ul", {}, c.evidence.map((e) => el("li", {}, `${e.claim} — `, el("a", { href: e.url, target: "_blank", rel: "noopener noreferrer" }, e.source)))),
      el("div", { class: "lst" }, el("div", { class: "lbl" }, "WHEN IT FAILS")), el("p", {}, c.when_it_fails),
      el("div", { class: "lst" }, el("div", { class: "lbl" }, "LIVE RECORD (YOUR DECIDED PICKS THAT PASSED IT, VS INDEX)"),
        el("div", {}, c.live ? `${c.live.n} pick(s), average ${pts(c.live.avg_excess)} pts vs index` : "no decided picks yet - tracked from the day each card was added")))))];
}

function renderScoreboard(d) {
  const p = panel("SCOREBOARD · EVERY PICK YOU APPROVED AND REJECTED, VS THE INDEX", {});
  if (!d.rows.length) { p.append(el("p", { class: "empty" }, "No decided picks yet. Approve or reject a pick (with a reason) and it is tracked from that day.")); return [p]; }
  p.append(el("div", { class: "big", style: "font-size:20px" }, d.line.replace(/^Scoreboard: /, "")));
  p.append(el("div", { class: "scroll" }, el("table", { class: "t" },
    el("thead", {}, el("tr", {}, ["#", "TICKER", "DECISION", "SINCE", "STOCK", "INDEX", "VS INDEX"].map((x, i) => el("th", { scope: "col", class: i > 3 ? "r" : "" }, x)))),
    el("tbody", {}, d.rows.map((r) => el("tr", {}, el("td", {}, r.pick_id), el("th", { scope: "row", title: r.source || "" }, r.ticker),
      el("td", { class: r.status === "approved" ? "green" : "red" }, r.status.toUpperCase()), el("td", {}, day(r.decided_on)),
      el("td", { class: "r " + tone(r.stock_return) }, pct(r.stock_return)),
      el("td", { class: "r muted" }, `${r.benchmark === "^TA125.TA" ? "TA-125" : "S&P 500"} ${pct(r.benchmark_return)}`),
      el("td", { class: "r " + tone(r.excess) }, pts(r.excess))))))));
  p.append(sources([`All picks vs index (does the app add value?): ${pts(d.all_avg_excess)} pts · your gut (approved minus rejected): ${pts(d.gut_edge)} pts`,
    ...Object.entries(d.per_card).map(([k, v]) => `${k}: ${v.n} pick(s), ${pts(v.avg_excess)} pts`), ...d.notes,
    "Hover a ticker for its price source and dates."]));
  return [p];
}

// ------------------------------------------------------------------ routing
const VIEWS = {
  dash: { url: "/api/dash", render: renderDash },
  picks: { url: "/api/picks", render: renderPicks },
  watcher: { url: "/api/watcher", render: renderWatcher },
  strategies: { url: "/api/strategies", render: renderStrategies },
  scoreboard: { url: "/api/scoreboard", render: renderScoreboard },
};

function render() {
  const v = VIEWS[state.view];
  const d = state.data;
  const main = document.getElementById("view");
  if (!d) return;
  main.replaceChildren(...v.render(d).filter(Boolean));
  renderStatus(d.header || (state.dash && state.dash.header), d.sample, d.problems);
}

async function load() {
  const name = (location.hash.replace(/^#\//, "") || "dash").split("?")[0];
  state.view = VIEWS[name] ? name : "dash";
  document.querySelectorAll(".nav a").forEach((a) => a.setAttribute("aria-current", a.dataset.view === state.view ? "page" : "false"));
  const main = document.getElementById("view");
  if (!state.data || state.loadedView !== state.view) main.replaceChildren(el("p", { class: "muted mono" }, "LOADING… (first load fetches prices, can take ~10-30 s)"));
  try {
    const d = await api(VIEWS[state.view].url);
    state.data = d; state.loadedView = state.view;
    if (state.view === "dash") state.dash = d;
    if (state.view === "dash" && state.chart) {
      try { state.chart = await api(`/api/chart/${encodeURIComponent(state.chart.ticker)}?years=${state.chartYears}`); } catch (_) { /* keep old */ }
    }
    render();
  } catch (e) {
    main.replaceChildren(panel("COULDN'T LOAD", { cls: "warn" }, el("p", { class: "msg amber" }, e.message),
      el("p", { class: "src" }, "Is oivey-dash still running? Data sources can be down - try again in a minute.")));
  }
}

window.addEventListener("hashchange", load);
document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
setInterval(() => { if (!document.hidden && !document.querySelector("form.reason")) load(); }, REFRESH_MS);
load();
