/* Bicing availability planner: front end.
   Fetches JSON from the FastAPI back end (/api/...) and draws Leaflet maps and ECharts charts. */

const root = document.querySelector(".viz-root");
const css = (name) => getComputedStyle(root).getPropertyValue(name).trim();
const ramp = () => [1, 2, 3, 4, 5, 6, 7].map((i) => css(`--seq-${i}`));
const pct = (v, digits = 1) => (v == null ? "–" : `${(v * 100).toFixed(digits)} %`);
const num = (v, digits = 1) => (v == null ? "–" : Number(v).toFixed(digits));
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const METRIC_LABEL = {
  pct_time_empty: "Empty",
  pct_time_full: "Full",
  pct_time_no_ebike: "No e-bike",
  avg_activity_per_station_hour: "Activity (bike changes per station-hour)",
};
const isPct = (metric) => metric.startsWith("pct_");
const fmt = (metric, v) => (isPct(metric) ? pct(v) : num(v, 2));

async function api(path) {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`${path}: ${res.status} ${await res.text()}`);
  return res.json();
}

function showError(err) {
  console.error(err);
  document.getElementById("period").textContent =
    "Could not load data. Has the pipeline run? (" + err.message.slice(0, 160) + ")";
}

/* ---------- shared chart styling (recessive axes, text inks, one font) ---------- */
function baseChart(el) {
  const chart = echarts.init(el, null, { renderer: "svg" });
  window.addEventListener("resize", () => chart.resize());
  return chart;
}
function axisStyle() {
  return {
    axisLine: { lineStyle: { color: css("--border") } },
    axisTick: { show: false },
    axisLabel: { color: css("--text-secondary"), fontSize: 11 },
    splitLine: { lineStyle: { color: css("--grid") } },
    nameTextStyle: { color: css("--text-secondary"), fontSize: 11 },
  };
}
function tooltipStyle() {
  return {
    backgroundColor: css("--surface-1"),
    borderColor: css("--border"),
    textStyle: { color: css("--text-primary"), fontSize: 12 },
    extraCssText: "box-shadow: 0 2px 8px rgba(0,0,0,.15); border-radius: 8px;",
  };
}

/* Colour for a value on the sequential ramp, domain [0, max] */
function rampColor(value, max) {
  const r = ramp();
  if (value == null || !(max > 0)) return css("--grid");
  const i = Math.min(r.length - 1, Math.floor((value / max) * r.length));
  return r[i];
}
function quantile(values, q) {
  const v = values.filter((x) => x != null).sort((a, b) => a - b);
  return v.length ? v[Math.floor(q * (v.length - 1))] : 0;
}

function tileLayer() {
  // Standard OpenStreetMap tiles (no API key); greyed out in style.css so the data stands out
  return L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  });
}
function newMap(id) {
  const map = L.map(id, { scrollWheelZoom: false }).setView([41.395, 2.165], 12);
  tileLayer().addTo(map);
  return map;
}

/* Segmented controls: one pressed button per group; calls onChange(value) */
function segmented(name, onChange) {
  const group = document.querySelector(`.seg[data-filter="${name}"]`);
  group.addEventListener("click", (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    group.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
    onChange(btn.dataset.value);
  });
  return () => group.querySelector('[aria-pressed="true"]').dataset.value;
}

/* ---------- header ---------- */
async function loadSummary() {
  const s = await api("/api/summary");
  const d = (t) => new Date(t).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  const dt = (t) => new Date(t).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  document.getElementById("period").textContent =
    `${d(s.first_hour)} – ${d(s.last_hour)} · ${s.hours_with_data.toLocaleString()} hours with data`;
  document.getElementById("kpi-empty").textContent = pct(s.pct_time_empty);
  document.getElementById("kpi-full").textContent = pct(s.pct_time_full);
  document.getElementById("kpi-ebike").textContent = pct(s.pct_time_no_ebike);
  document.getElementById("kpi-stations").textContent = s.stations;
  if (s.gaps.length) {
    document.getElementById("gap-note").textContent = "No data from " +
      s.gaps.map((g) => `${dt(g.last_hour_before)} to ${dt(g.first_hour_after)}`).join("; ") +
      " (source outage). These hours are left out of every figure.";
  }
  if (s.last_run) {
    document.getElementById("last-run").textContent =
      `Last loaded by pipeline run ${s.last_run.run_id} on ${dt(s.last_run.loaded_at)}.`;
  }
}

/* ---------- 5. Priorities ---------- */
const prio = { hour: 8, day: "weekday", weather: "any", risk: "either", map: null, layer: null, markers: {} };

function setupPriorities() {
  const sel = document.getElementById("f-hour");
  for (let h = 0; h < 24; h++) {
    const o = document.createElement("option");
    o.value = h;
    o.textContent = `${String(h).padStart(2, "0")}:00 – ${String(h).padStart(2, "0")}:59`;
    if (h === prio.hour) o.selected = true;
    sel.appendChild(o);
  }
  sel.addEventListener("change", () => { prio.hour = Number(sel.value); loadPriorities(); });
  segmented("day", (v) => { prio.day = v; loadPriorities(); });
  segmented("weather", (v) => { prio.weather = v; loadPriorities(); });
  segmented("risk", (v) => { prio.risk = v; loadPriorities(); });
  prio.map = newMap("prio-map");
  prio.layer = L.layerGroup().addTo(prio.map);
}

function highlight(stationId) {
  document.querySelectorAll("#prio-table tbody tr").forEach((tr) =>
    tr.classList.toggle("active", tr.dataset.id === String(stationId)));
  Object.entries(prio.markers).forEach(([id, m]) =>
    m.getElement()?.querySelector(".rank-marker")?.classList.toggle("active", id === String(stationId)));
}

let prioRequest = 0;
async function loadPriorities() {
  const q = new URLSearchParams({ hour: prio.hour, day: prio.day, weather: prio.weather, risk: prio.risk, limit: 20 });
  const myRequest = ++prioRequest;
  const data = await api(`/api/priorities?${q}`);
  if (myRequest !== prioRequest) return;   // a newer filter change was made meanwhile: drop this answer
  const rows = data.stations;
  const note = document.getElementById("prio-note");
  note.textContent = data.hours_matching < 15
    ? `Only ${data.hours_matching} hours in the data match this slot, so the ranking is less reliable.`
    : `Based on ${data.hours_matching} hours matching this slot.`;

  const maxShare = Math.max(0.01, ...rows.map((r) => Math.max(r.pct_time_empty, r.pct_time_full)));
  const bar = (v) => `<span class="cell-bar" style="width:${Math.round((v / maxShare) * 40)}px"></span>`;
  const tbody = document.querySelector("#prio-table tbody");
  tbody.innerHTML = "";
  rows.forEach((r, i) => {
    const tr = document.createElement("tr");
    tr.dataset.id = r.station_id;
    tr.innerHTML = `<td><span class="rank">${i + 1}</span></td>
      <td><span class="station-name"></span><br><span class="card-sub"></span></td>
      <td></td>
      <td class="num">${pct(r.pct_time_empty, 0)}${bar(r.pct_time_empty)}</td>
      <td class="num">${pct(r.pct_time_full, 0)}${bar(r.pct_time_full)}</td>
      <td class="num">${num(r.avg_bikes)}</td>`;
    tr.querySelector(".station-name").textContent = r.name;               // text, not HTML
    tr.querySelector(".card-sub").textContent = `#${r.station_id} · ${r.neighbourhood_name ?? ""}`;
    tr.children[2].textContent = r.district_name ?? "";
    tr.addEventListener("click", () => {
      prio.map.flyTo([r.lat, r.lon], 15, { duration: 0.6 });
      prio.markers[r.station_id]?.openTooltip();
      highlight(r.station_id);
    });
    tbody.appendChild(tr);
  });

  prio.layer.clearLayers();
  prio.markers = {};
  rows.forEach((r, i) => {
    const icon = L.divIcon({ className: "", html: `<div class="rank-marker">${i + 1}</div>`, iconSize: [24, 24], iconAnchor: [12, 12] });
    const m = L.marker([r.lat, r.lon], { icon, title: r.name, riseOnHover: true })
      .bindTooltip(`<b>${i + 1}. ${escapeHtml(r.name)}</b><br>${escapeHtml(r.district_name ?? "")}<br>
        Empty ${pct(r.pct_time_empty, 0)} · Full ${pct(r.pct_time_full, 0)} · Avg bikes ${num(r.avg_bikes)}`)
      .on("click", () => highlight(r.station_id));
    m.addTo(prio.layer);
    prio.markers[r.station_id] = m;
  });
  if (rows.length) prio.map.fitBounds(L.latLngBounds(rows.map((r) => [r.lat, r.lon])).pad(0.15));
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* ---------- 1. Where? ---------- */
const where = { metric: "pct_time_empty", stations: [], districts: [], map: null, layer: null, chart: null };

async function setupWhere() {
  [where.stations, where.districts] = await Promise.all([api("/api/stations"), api("/api/districts")]);
  where.map = newMap("where-map");
  where.layer = L.layerGroup().addTo(where.map);
  where.chart = baseChart(document.getElementById("district-chart"));
  segmented("where", (v) => { where.metric = v; drawWhere(); });
  drawWhere();
}

function drawWhere() {
  const m = where.metric;
  const max = quantile(where.stations.map((s) => s[m]), 0.95) || 0.01;
  where.layer.clearLayers();
  // draw the highest values last so they sit on top
  [...where.stations].sort((a, b) => a[m] - b[m]).forEach((s) => {
    L.circleMarker([s.lat, s.lon], {
      radius: 6, weight: 1.5, color: css("--surface-1"), fillColor: rampColor(s[m], max), fillOpacity: 0.95,
    }).bindTooltip(`<b>${escapeHtml(s.name)}</b><br>${escapeHtml(s.district_name ?? "")}<br>
        Empty ${pct(s.pct_time_empty)} · Full ${pct(s.pct_time_full)}<br>No e-bike ${pct(s.pct_time_no_ebike)}`)
      .addTo(where.layer);
  });
  const r = ramp();
  document.getElementById("where-legend").innerHTML =
    `<span>0 %</span><span class="ramp" style="background:linear-gradient(90deg,${r.join(",")})"></span>
     <span>≥ ${pct(max, 0)} of time ${METRIC_LABEL[m].toLowerCase()}</span>`;

  const d = [...where.districts].sort((a, b) => a[m] - b[m]);
  where.chart.setOption({
    animationDuration: 300,
    title: { text: `${METRIC_LABEL[m]}: share of time, by district`, left: 0, top: 0,
             textStyle: { fontSize: 13, color: css("--text-secondary"), fontWeight: 600 } },
    grid: { left: 140, right: 56, top: 32, bottom: 8 },
    tooltip: { ...tooltipStyle(), trigger: "item",
               formatter: (p) => `<b>${p.name}</b><br>${METRIC_LABEL[m]} ${pct(p.value)}<br>${d[p.dataIndex].stations} stations` },
    xAxis: { type: "value", ...axisStyle(), axisLabel: { show: false }, splitLine: { show: false } },
    yAxis: { type: "category", data: d.map((x) => x.district_name), ...axisStyle(), axisLine: { show: false } },
    series: [{
      type: "bar", data: d.map((x) => x[m]), barWidth: "60%",
      itemStyle: { color: css("--seq-4"), borderRadius: [0, 4, 4, 0] },
      label: { show: true, position: "right", color: css("--text-secondary"), fontSize: 11, formatter: (p) => pct(p.value) },
    }],
  }, true);
}

/* ---------- 2. When? ---------- */
const when = { metric: "pct_time_empty", rows: [], chart: null };

async function setupWhen() {
  when.rows = await api("/api/heatmap");
  when.chart = baseChart(document.getElementById("heatmap-chart"));
  segmented("when", (v) => { when.metric = v; drawWhen(); });
  drawWhen();
}

function drawWhen() {
  const m = when.metric;
  const data = when.rows.map((r) => [r.hour_of_day, r.weekday - 1, r[m]]);
  const values = data.map((d) => d[2]);
  when.chart.setOption({
    animationDuration: 300,
    grid: { left: 44, right: 16, top: 8, bottom: 64 },
    tooltip: { ...tooltipStyle(), formatter: (p) =>
      `<b>${WEEKDAYS[p.value[1]]} ${String(p.value[0]).padStart(2, "0")}:00</b><br>${METRIC_LABEL[m]}: ${fmt(m, p.value[2])}` },
    xAxis: { type: "category", data: [...Array(24).keys()].map((h) => String(h).padStart(2, "0")), ...axisStyle(),
             splitArea: { show: false }, axisLine: { show: false } },
    yAxis: { type: "category", data: WEEKDAYS, inverse: true, ...axisStyle(), axisLine: { show: false } },
    visualMap: {
      min: Math.min(...values), max: Math.max(...values), calculable: false, orient: "horizontal",
      left: "center", bottom: 4, itemWidth: 12, itemHeight: 180,
      inRange: { color: ramp() }, textStyle: { color: css("--text-secondary"), fontSize: 11 },
      formatter: (v) => fmt(m, v),
    },
    series: [{
      type: "heatmap", data,
      itemStyle: { borderColor: css("--surface-1"), borderWidth: 2, borderRadius: 3 },
      emphasis: { itemStyle: { borderColor: css("--text-primary"), borderWidth: 1 } },
    }],
  }, true);
}

/* ---------- 3. Weather ---------- */
const weather = { metric: "avg_activity_per_station_hour", data: null, charts: {} };

async function setupWeather() {
  weather.data = await api("/api/weather");
  for (const f of ["rain", "temperature", "wind"]) weather.charts[f] = baseChart(document.getElementById(`w-${f}`));
  segmented("weather-metric", (v) => { weather.metric = v; drawWeather(); });
  drawWeather();
}

function drawWeather() {
  const m = weather.metric;
  // the same scale on the three charts, so bars can be compared across them
  const max = Math.max(...Object.values(weather.data).flat().map((r) => r[m]));
  for (const [factor, chart] of Object.entries(weather.charts)) {
    const rows = weather.data[factor] ?? [];
    chart.setOption({
      animationDuration: 300,
      grid: { left: 8, right: 8, top: 22, bottom: 44 },
      tooltip: { ...tooltipStyle(), trigger: "item", formatter: (p) =>
        `<b>${p.name}</b><br>${METRIC_LABEL[m]}: ${fmt(m, p.value)}<br>${rows[p.dataIndex].hours} hours of data` },
      xAxis: { type: "category", data: rows.map((r) => r.band), ...axisStyle(),
               axisLabel: { color: css("--text-secondary"), fontSize: 11, interval: 0,
                            formatter: (v, i) => `${v.replace(/ \(.*\)/, "")}\n${rows[i].hours} h` } },
      yAxis: { type: "value", max, show: false },
      series: [{
        type: "bar", data: rows.map((r) => r[m]), barWidth: "55%",
        itemStyle: { color: css("--seq-4"), borderRadius: [4, 4, 0, 0] },
        label: { show: true, position: "top", color: css("--text-secondary"), fontSize: 11, formatter: (p) => fmt(m, p.value) },
      }],
    }, true);
  }
}

/* ---------- 4. Bike type ---------- */
async function setupBikeType() {
  const rows = await api("/api/bike-type");
  const chart = baseChart(document.getElementById("bike-chart"));
  const series = [
    { key: "pct_time_no_ebike", name: "No e-bike", color: css("--series-1") },
    { key: "pct_time_no_mechanical", name: "No mechanical bike", color: css("--series-2") },
  ];
  chart.setOption({
    grid: { left: 48, right: 175, top: 36, bottom: 32 },
    legend: { top: 0, left: 0, textStyle: { color: css("--text-secondary") }, icon: "roundRect", itemWidth: 14, itemHeight: 4 },
    tooltip: { ...tooltipStyle(), trigger: "axis", axisPointer: { type: "line", lineStyle: { color: css("--text-secondary"), type: "dashed" } },
               valueFormatter: (v) => pct(v) },
    xAxis: { type: "category", data: rows.map((r) => `${String(r.hour_of_day).padStart(2, "0")}:00`), boundaryGap: false, ...axisStyle() },
    yAxis: { type: "value", min: 0, ...axisStyle(), axisLabel: { color: css("--text-secondary"), fontSize: 11, formatter: (v) => pct(v, 0) } },
    series: series.map((s) => ({
      type: "line", name: s.name, data: rows.map((r) => r[s.key]), smooth: false, showSymbol: false,
      symbolSize: 8, lineStyle: { width: 2, color: s.color }, itemStyle: { color: s.color },
      endLabel: { show: true, color: css("--text-primary"), fontSize: 12, formatter: (p) => `${s.name} ${pct(p.value, 0)}` },
      emphasis: { focus: "series" },
    })),
  });
}

/* ---------- start ---------- */
(async function main() {
  try {
    setupPriorities();
    await loadSummary();
    await Promise.all([loadPriorities(), setupWhere(), setupWhen(), setupWeather(), setupBikeType()]);
  } catch (err) {
    showError(err);
  }
})();
