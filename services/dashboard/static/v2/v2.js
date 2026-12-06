"use strict";
/* Alternative dashboard (design: docs/Dishboard.docx).
   View 1 "Rebalancing operations": KPIs, map (Q1), top-20 priorities (Q5), hour x weekday heatmap (Q2).
   View 2 "Weather & fleet analytics": rain & wind (Q3), temperature (Q3), hourly bike type (Q4),
   altitude / district breakdown (Q4). One filter bar drives both; data comes from /api/v2/*. */

const $ = (id) => document.getElementById(id);
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const pct = (v, d = 1) => (v == null ? "–" : `${(v * 100).toFixed(d)}%`);
const num = (v, d = 1) => (v == null ? "–" : Number(v).toFixed(d));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const HOURS = Array.from({ length: 24 }, (_, h) => String(h).padStart(2, "0"));
const SLOT_RANGE = { night: [0, 6], morning: [7, 10], midday: [11, 15], evening: [16, 20], late: [21, 23] };
const NORMAL_BELOW = 0.25;   // a station is "normal" when its problem share is under 25 % of the time
const MODE = {
  failure: { key: "pct_time_failure", label: "Empty or full" },
  empty: { key: "pct_time_empty", label: "Empty" },
  full: { key: "pct_time_full", label: "Full" },
};

const state = {
  slot: "morning", day: "weekday", weather: "any", district: "all", month: "all",
  mode: "failure", sort: "score", breakdown: "altitude",
  cell: null,                       // {weekday 1-7, hour 0-23} picked on the heatmap
  view: location.hash === "#fleet" ? "fleet" : "ops",
};
const stale = { ops: true, fleet: true };
const charts = {};

// ---------------------------------------------------------------- data

function query(extra = {}) {
  const p = new URLSearchParams({ slot: state.slot, day: state.day, weather: state.weather,
                                  district: state.district, month: state.month, ...extra });
  if (state.cell) { p.set("weekday", state.cell.weekday); p.set("hour", state.cell.hour); }
  return p.toString();
}

const seq = {};
async function get(key, url) {          // returns null when a newer request for the same key started
  const n = (seq[key] = (seq[key] || 0) + 1);
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${r.status} ${(await r.text()).slice(0, 160)}`);
  const data = await r.json();
  return n === seq[key] ? data : null;
}

function setStatus(text) { $("status").textContent = text; }
let gapText = "";

// ---------------------------------------------------------------- chart helpers

function chart(id) {
  if (!charts[id]) charts[id] = echarts.init($(id), null, { renderer: "svg" });
  return charts[id];
}
const axis = () => ({
  axisLine: { lineStyle: { color: css("--border") } },
  axisTick: { show: false },
  axisLabel: { color: css("--text-2"), fontSize: 11 },
  splitLine: { lineStyle: { color: css("--grid") } },
  nameTextStyle: { color: css("--text-2"), fontSize: 11, align: "left" },
});
const pctAxis = (extra = {}) => ({ type: "value", ...axis(), axisLabel: { ...axis().axisLabel, formatter: (v) => `${Math.round(v * 100)}%` }, ...extra });
const tooltip = (extra = {}) => ({
  backgroundColor: css("--surface"), borderColor: css("--border"),
  textStyle: { color: css("--text"), fontSize: 12 }, ...extra,
});
const legend = (extra = {}) => ({ top: 0, right: 0, itemWidth: 12, itemHeight: 10, textStyle: { color: css("--text-2"), fontSize: 12 }, ...extra });
const bar = (color) => ({ color, borderRadius: [4, 4, 0, 0] });
const dot = (color) => `<span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:${color};margin-right:6px"></span>`;

// ---------------------------------------------------------------- view 1: operations

const ops = { map: null, layer: null, markers: new Map(), stations: [] };

function initMap() {
  ops.map = L.map("map", { scrollWheelZoom: false }).setView([41.392, 2.165], 12);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 18, attribution: "&copy; OpenStreetMap contributors",
  }).addTo(ops.map);
  ops.layer = L.layerGroup().addTo(ops.map);
}

function stationState(s) {
  if (state.mode === "failure") {
    if ((s.pct_time_failure ?? 0) < NORMAL_BELOW) return "normal";
    return s.pct_time_empty >= s.pct_time_full ? "empty" : "full";
  }
  return (s[MODE[state.mode].key] ?? 0) >= NORMAL_BELOW ? state.mode : "normal";
}

function popup(s) {
  return `<div class="pop"><h3>${esc(s.name)}</h3>
    <div class="sub">${esc(s.district_name)} · ${esc(s.neighbourhood_name)}</div>
    <table>
      <tr><td>${dot(css("--empty"))}Empty</td><td>${pct(s.pct_time_empty)}</td></tr>
      <tr><td>${dot(css("--full"))}Full</td><td>${pct(s.pct_time_full)}</td></tr>
      <tr><td>${dot(css("--ebike"))}No e-bike</td><td>${pct(s.pct_time_no_ebike)}</td></tr>
      <tr><td>Avg occupancy</td><td>${pct(s.avg_occupancy_rate, 0)}</td></tr>
      <tr><td>Activity / hour</td><td>${num(s.activity)}</td></tr>
      <tr><td>Docks · altitude</td><td>${s.capacity ?? "–"} · ${s.altitude == null ? "–" : Math.round(s.altitude) + " m"}</td></tr>
      <tr><td>Hours of data</td><td>${s.hours}</td></tr>
    </table></div>`;
}

function renderMap() {
  ops.layer.clearLayers();
  ops.markers.clear();
  const key = MODE[state.mode].key;
  const max = Math.max(0.05, ...ops.stations.map((s) => s[key] || 0));
  const colour = { empty: css("--empty"), full: css("--full"), normal: css("--normal") };
  // problem stations are drawn last so they sit on top of the normal ones
  const rows = ops.stations.filter((s) => s.lat != null)
    .map((s) => ({ s, st: stationState(s) }))
    .sort((a, b) => (a.st !== "normal") - (b.st !== "normal") || (a.s[key] || 0) - (b.s[key] || 0));
  for (const { s, st } of rows) {
    const m = L.circleMarker([s.lat, s.lon], {
      radius: 2.5 + 7 * Math.sqrt((s[key] || 0) / max),
      color: "#fff", weight: 1, fillColor: colour[st], fillOpacity: st === "normal" ? 0.8 : 0.92,
    }).bindPopup(() => popup(s)).addTo(ops.layer);
    ops.markers.set(s.station_id, m);
  }
  const counts = { empty: 0, full: 0, normal: 0 };
  rows.forEach((r) => counts[r.st]++);
  const item = (c, label, n) => `<span>${dot(c)}${label} <b>${n}</b></span>`;
  const parts = [];
  if (state.mode !== "full") parts.push(item(colour.empty, state.mode === "failure" ? "Mostly empty" : "Often empty", counts.empty));
  if (state.mode !== "empty") parts.push(item(colour.full, state.mode === "failure" ? "Mostly full" : "Often full", counts.full));
  parts.push(item(colour.normal, `Normal (${MODE[state.mode].label.toLowerCase()} &lt; 25% of the time)`, counts.normal));
  $("map-legend").innerHTML = parts.join("");
}

function renderPriorities(d) {
  const tb = $("prio").querySelector("tbody");
  const rows = d.stations;
  tb.innerHTML = rows.map((r, i) => `
    <tr data-id="${r.station_id}" title="Empty ${pct(r.pct_time_empty)} · Full ${pct(r.pct_time_full)} · score ${num(r.score, 3)} · ${r.hours} hours">
      <td class="num">${i + 1}.</td>
      <td class="st">${esc(r.name)}</td>
      <td class="dist">${esc(r.district_name)}</td>
      <td><span class="pill ${r.action}">${r.action === "refill" ? "Refill" : "Clear"}</span></td>
      <td class="num">${pct(r.pct_time_failure)}</td>
      <td class="num">${num(r.activity)}</td>
    </tr>`).join("") || `<tr><td colspan="6" class="hint">No station has at least 2 hours of data for these filters.</td></tr>`;
  $("prio-note").textContent = d.city_activity == null ? "" :
    `City average activity for this selection: ${num(d.city_activity)} per station-hour. Hover a row to find it on the map, click to zoom.`;
  tb.querySelectorAll("tr[data-id]").forEach((tr) => {
    const m = () => ops.markers.get(Number(tr.dataset.id));
    tr.addEventListener("mouseenter", () => m()?.setStyle({ color: css("--text"), weight: 3 }).bringToFront());
    tr.addEventListener("mouseleave", () => m()?.setStyle({ color: "#fff", weight: 1 }));
    tr.addEventListener("click", () => {
      const mk = m();
      if (!mk) return;
      tb.querySelectorAll("tr.active").forEach((x) => x.classList.remove("active"));
      tr.classList.add("active");
      ops.map.flyTo(mk.getLatLng(), 15, { duration: 0.6 });
      mk.openPopup();
    });
  });
}

function renderKpis(d) {
  const s = d.selection, b = d.baseline;
  const diff = (key) => {
    if (s[key] == null) return "no data for this selection";
    const pp = (s[key] - b[key]) * 100;
    const arrow = Math.abs(pp) < 0.5 ? "≈" : pp > 0 ? "▲" : "▼";
    return `${arrow} ${Math.abs(pp).toFixed(1)} pts vs ${pct(b[key])} overall`;
  };
  $("k-empty").textContent = pct(s.pct_time_empty);
  $("k-empty-d").textContent = diff("pct_time_empty");
  $("k-full").textContent = pct(s.pct_time_full);
  $("k-full-d").textContent = diff("pct_time_full");
  $("k-ebike").textContent = pct(s.pct_time_no_ebike);
  $("k-ebike-d").textContent = diff("pct_time_no_ebike");
  $("k-stations").textContent = s.stations;
  $("k-stations-d").textContent = `of ${b.stations} · ${s.hours} hours of data match`;
  setStatus(s.hours ? gapText : "No hours match these filters. Try another weather or time slot.");
}

function renderHeatmap(rows) {
  const key = MODE[state.mode].key;
  $("heat-title").textContent = `${MODE[state.mode].label} concentration (hour × weekday)`;
  const vals = rows.map((r) => r[key] || 0);
  const max = Math.max(0.01, ...vals);
  const min = Math.min(max, ...vals);   // start the ramp at the lowest cell so the pattern shows
  const sel = state.cell;
  const data = rows.map((r) => {
    const on = sel && sel.weekday === r.weekday && sel.hour === r.hour_of_day;
    return { value: [r.hour_of_day, r.weekday - 1, r[key]], row: r,
             itemStyle: on ? { borderColor: css("--text"), borderWidth: 2.5 } : undefined };
  });
  chart("heatmap").setOption({
    animation: false,
    grid: { left: 40, right: 92, top: 6, bottom: 26 },
    tooltip: tooltip({
      formatter: (p) => {
        const r = p.data.row;
        return `<b>${WEEKDAYS[r.weekday - 1]} ${HOURS[r.hour_of_day]}:00</b><br>
          ${dot(css("--empty"))}Empty ${pct(r.pct_time_empty)}<br>${dot(css("--full"))}Full ${pct(r.pct_time_full)}<br>
          Activity ${num(r.activity)} per station-hour<br><span style="color:${css("--text-2")}">${r.days} days of data · click to filter</span>`;
      },
    }),
    xAxis: { type: "category", data: HOURS, ...axis(), splitArea: { show: false }, splitLine: { show: false } },
    yAxis: { type: "category", data: WEEKDAYS, inverse: true, ...axis(), splitLine: { show: false } },
    visualMap: {
      min, max, calculable: false, orient: "vertical", right: 0, top: "middle", itemHeight: 150, itemWidth: 12,
      text: [pct(max, 0), pct(min, 0)], textStyle: { color: css("--text-2"), fontSize: 11 },
      inRange: { color: [0, 1, 2, 3, 4, 5, 6].map((i) => css(`--heat-${i}`)) },
    },
    series: [{
      type: "heatmap", data,
      itemStyle: { borderColor: css("--surface"), borderWidth: 2, borderRadius: 2 },
      emphasis: { itemStyle: { borderColor: css("--text"), borderWidth: 1.5 } },
    }],
  }, true);
}

async function loadOps() {
  stale.ops = false;
  const q = query();
  const qHeat = query();
  const [k, st, pr, hm] = await Promise.all([
    get("kpis", `/api/v2/kpis?${q}`),
    get("stations", `/api/v2/stations?${q}`),
    get("prio", `/api/v2/priorities?${q}&sort=${state.sort}`),
    get("heat", `/api/v2/heatmap?${qHeat}`),
  ]);
  if (k) renderKpis(k);
  if (st) { ops.stations = st; renderMap(); }
  if (pr) renderPriorities(pr);
  if (hm) renderHeatmap(hm);
}

// ---------------------------------------------------------------- view 2: weather & fleet

const RAIN_LABEL = { dry: "Dry", light: "Light rain", heavy: "Heavy rain", high_wind: "High wind" };
const TEMP_LABEL = { lt15: "<15°C", "15_20": "15–20°C", "20_25": "20–25°C", ge25: "≥25°C" };
const ALT_LABEL = { low: "Low (<25 m)", mid: "Mid (25–75 m)", high: "High (>75 m)" };

/* Two stacked panels sharing the x categories: failure shares on top, activity below.
   (The design overlays activity on a second y-axis; separate panels keep one scale per panel.) */
function failureActivityChart(id, rows, labels, baseBand, kind) {
  const cats = rows.map((r) => `${labels[r.band]}\n${r.hours} h`);
  const base = rows.find((r) => r.band === baseBand)?.activity;
  const delta = (v) => (base && v != null ? `${v >= base ? "+" : "−"}${Math.abs((v / base - 1) * 100).toFixed(0)}%` : "");
  const isBar = kind === "bar";
  const series = (name, key, color, xi) => ({
    name, type: kind, xAxisIndex: xi, yAxisIndex: xi, data: rows.map((r) => r[key]),
    ...(isBar ? { itemStyle: bar(color), barMaxWidth: 34, barGap: "8%" }
              : { color, lineStyle: { width: 2 }, symbolSize: 8, itemStyle: { borderColor: css("--surface"), borderWidth: 2 } }),
  });
  const act = series("Activity", "activity", css("--activity"), 1);
  act.label = { show: true, position: "top", color: css("--text-2"), fontSize: 11,
                formatter: (p) => (rows[p.dataIndex].band === baseBand ? "baseline" : delta(p.value)) };
  chart(id).setOption({
    animation: false,
    legend: legend({ data: ["% Empty", "% Full", "Activity"] }),
    axisPointer: { link: [{ xAxisIndex: "all" }] },
    tooltip: tooltip({
      trigger: "axis", axisPointer: { type: isBar ? "shadow" : "line" },
      formatter: (ps) => {
        const r = rows[ps[0].dataIndex];
        return `<b>${labels[r.band]}</b> · ${r.hours} hours<br>${dot(css("--empty"))}Empty ${pct(r.pct_time_empty)}<br>
          ${dot(css("--full"))}Full ${pct(r.pct_time_full)}<br>${dot(css("--activity"))}Activity ${num(r.activity)} per station-hour
          ${r.band === baseBand ? "" : `(${delta(r.activity)} vs ${labels[baseBand]})`}`;
      },
    }),
    grid: [{ left: 46, right: 12, top: 40, height: "42%" }, { left: 46, right: 12, top: "66%", bottom: 40 }],
    xAxis: [
      { type: "category", gridIndex: 0, data: cats, ...axis(), axisLabel: { show: false }, boundaryGap: true },
      { type: "category", gridIndex: 1, data: cats, ...axis(), boundaryGap: true },
    ],
    yAxis: [
      pctAxis({ gridIndex: 0, name: "% of time", splitNumber: 3 }),
      // headroom above the tallest bar so its label ("baseline", "−7%") stays clear of the axis name
      { type: "value", gridIndex: 1, ...axis(), name: "Activity / station-hour", splitNumber: 2,
        max: (v) => Math.ceil(v.max * 1.5) },
    ],
    series: [series("% Empty", "pct_time_empty", css("--empty"), 0), series("% Full", "pct_time_full", css("--full"), 0), act],
  }, true);
}

function renderHourly(rows) {
  let area = [];
  if (state.cell) area = [[{ xAxis: HOURS[state.cell.hour] }, { xAxis: HOURS[state.cell.hour] }]];
  else if (state.slot !== "all") area = [[{ xAxis: HOURS[SLOT_RANGE[state.slot][0]] }, { xAxis: HOURS[SLOT_RANGE[state.slot][1]] }]];
  const line = (name, key, color) => ({
    name, type: "line", data: rows.map((r) => r[key]), color, showSymbol: false, symbolSize: 8,
    lineStyle: { width: 2 }, smooth: 0.25,
    endLabel: { show: true, formatter: (p) => pct(p.value, 0), color: css("--text-2"), fontSize: 11 },
  });
  const s1 = line("% Time no e-bike", "pct_time_no_ebike", css("--ebike"));
  s1.markArea = { silent: true, itemStyle: { color: "rgba(51,71,91,.07)" }, data: area };
  chart("c-hourly").setOption({
    animation: false,
    legend: legend(),
    tooltip: tooltip({ trigger: "axis", valueFormatter: (v) => pct(v) }),
    grid: { left: 46, right: 44, top: 40, bottom: 28 },
    xAxis: { type: "category", data: rows.map((r) => HOURS[r.hour_of_day]), ...axis(), boundaryGap: false },
    yAxis: pctAxis({ min: 0 }),
    series: [s1, line("% Time no mechanical bike", "pct_time_no_mechanical", css("--mech"))],
  }, true);
}

function renderBreakdown(d) {
  const byAlt = state.breakdown === "altitude";
  const rows = byAlt ? d.altitude : d.districts;
  $("bk-title").textContent = `E-bike vs mechanical shortage by ${byAlt ? "station altitude" : "district"}`;
  const cats = rows.map((r) => byAlt ? `${ALT_LABEL[r.band]}\n${r.stations} stations` : r.band);
  const s = (name, key, color) => ({
    name, type: "bar", data: rows.map((r) => r[key]), barMaxWidth: byAlt ? 22 : 9, barGap: "15%",
    itemStyle: { color, borderRadius: [0, 4, 4, 0] },
    label: { show: byAlt, position: "right", color: css("--text-2"), fontSize: 11, formatter: (p) => pct(p.value, 0) },
  });
  chart("c-breakdown").setOption({
    animation: false,
    legend: legend(),
    tooltip: tooltip({
      trigger: "axis", axisPointer: { type: "shadow" },
      formatter: (ps) => {
        const r = rows[ps[0].dataIndex];
        return `<b>${byAlt ? ALT_LABEL[r.band] : esc(r.band)}</b> · ${r.stations} stations<br>
          ${dot(css("--ebike"))}No e-bike ${pct(r.pct_time_no_ebike)}<br>${dot(css("--mech"))}No mechanical ${pct(r.pct_time_no_mechanical)}<br>
          E-bike gap ${((r.pct_time_no_ebike - r.pct_time_no_mechanical) * 100).toFixed(1)} pts`;
      },
    }),
    grid: { left: byAlt ? 104 : 138, right: 46, top: 34, bottom: 22 },
    xAxis: pctAxis({ min: 0 }),
    yAxis: { type: "category", data: cats, inverse: true, ...axis(), splitLine: { show: false } },
    series: [s("E-bike", "pct_time_no_ebike", css("--ebike")), s("Mechanical", "pct_time_no_mechanical", css("--mech"))],
  }, true);
}

const fleet = { data: null };
async function loadFleet() {
  stale.fleet = false;
  const q = query();
  const [w, f] = await Promise.all([get("weather", `/api/v2/weather?${q}`), get("fleet", `/api/v2/fleet?${q}`)]);
  if (w) {
    failureActivityChart("c-rain", w.rain_wind, RAIN_LABEL, "dry", "bar");
    failureActivityChart("c-temp", w.temperature, TEMP_LABEL, "15_20", "line");
  }
  if (f) { fleet.data = f; renderHourly(f.hourly); renderBreakdown(f); }
}

// ---------------------------------------------------------------- wiring

function load() {
  stale.ops = stale.fleet = true;
  const job = state.view === "ops" ? loadOps() : loadFleet();
  job.catch((e) => setStatus(`Could not load data (${e.message}). Has the pipeline loaded the database?`));
}

function showView(v) {
  state.view = v;
  history.replaceState(null, "", v === "fleet" ? "#fleet" : "#");
  document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.view === v)));
  $("view-ops").hidden = v !== "ops";
  $("view-fleet").hidden = v !== "fleet";
  $("view-title").textContent = v === "ops" ? "Rebalancing Operations" : "Weather & Fleet Analytics";
  if (v === "ops") ops.map.invalidateSize();
  Object.values(charts).forEach((c) => c.resize());
  if (stale[v]) (v === "ops" ? loadOps() : loadFleet()).catch((e) => setStatus(`Could not load data (${e.message}).`));
}

function updateCellChip() {
  const chip = $("cell-chip");
  chip.hidden = !state.cell;
  if (state.cell) chip.textContent = `${WEEKDAYS[state.cell.weekday - 1]} ${HOURS[state.cell.hour]}:00 only ✕`;
  $("f-slot").parentElement.classList.toggle("overridden", !!state.cell);
  $("f-day").parentElement.classList.toggle("overridden", !!state.cell);
}

function seg(id, key, after) {
  $(id).addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    $(id).querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    state[key] = b.dataset.value;
    after();
  });
}

async function init() {
  initMap();
  for (const [id, key] of [["f-slot", "slot"], ["f-day", "day"], ["f-weather", "weather"], ["f-district", "district"], ["f-month", "month"]]) {
    $(id).addEventListener("change", (e) => {
      state[key] = e.target.value;
      if ((key === "slot" || key === "day") && state.cell) { state.cell = null; updateCellChip(); }
      load();
    });
  }
  seg("f-mode", "mode", () => {
    if (state.view === "ops" && ops.stations.length) renderMap();
    stale.fleet = true;
    loadOps().catch((e) => setStatus(e.message));
  });
  seg("f-sort", "sort", () => get("prio", `/api/v2/priorities?${query()}&sort=${state.sort}`).then((d) => d && renderPriorities(d)));
  seg("f-breakdown", "breakdown", () => fleet.data && renderBreakdown(fleet.data));
  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => showView(b.dataset.view)));
  $("cell-chip").addEventListener("click", () => { state.cell = null; updateCellChip(); load(); });
  chart("heatmap").on("click", (p) => {
    const r = p.data.row;
    const same = state.cell && state.cell.weekday === r.weekday && state.cell.hour === r.hour_of_day;
    state.cell = same ? null : { weekday: r.weekday, hour: r.hour_of_day };
    updateCellChip();
    load();
  });
  window.addEventListener("resize", () => Object.values(charts).forEach((c) => c.resize()));

  try {
    const [meta, summary] = await Promise.all([fetch("/api/v2/meta").then((r) => r.json()), fetch("/api/summary").then((r) => r.json())]);
    $("f-district").insertAdjacentHTML("beforeend", meta.districts.map((d) => `<option>${esc(d)}</option>`).join(""));
    const monthName = (m) => new Date(`${m}-01T12:00:00`).toLocaleDateString("en-GB", { month: "long", year: "numeric" });
    $("f-month").insertAdjacentHTML("beforeend", meta.months.map((m) => `<option value="${m}">${monthName(m)}</option>`).join(""));
    const fmt = (t) => new Date(t).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Europe/Madrid" });
    gapText = (summary.gaps || []).map((g) =>
      `No data from ${fmt(g.last_hour_before)} to ${fmt(g.first_hour_after)} (${Math.round(g.hours_missing)} h): left out of every figure.`).join(" ");
    if (summary.last_run) $("last-run").textContent = `Last load: ${summary.last_run.run_id}, ${fmt(summary.last_run.loaded_at)}.`;
  } catch (e) {
    setStatus(`Could not reach the API (${e.message}).`);
  }
  showView(state.view);
}

init();
