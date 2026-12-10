/* MediFlow dashboard — dependency-free, CSP-safe (no inline scripts, no innerHTML with data). */
(() => {
  "use strict";

  // ------------------------------------------------------------------ state
  const state = {
    facilities: new Map(),
    medicines: new Map(),
    facilityId: "",
    cache: new Map(),
    horizon: 120,
    approvalsProtected: false,
    approver: "",
    token: "", // kept in memory only, never persisted
  };
  const RISK_ORDER = ["CRITICAL", "HIGH", "MEDIUM", "LOW"];
  const RISK_TEXT = { CRITICAL: "Critical", HIGH: "High", MEDIUM: "Medium", LOW: "Low" };
  const STATUS_TEXT = { PENDING_APPROVAL: "Pending approval", APPROVED: "Approved", REJECTED: "Rejected", EXECUTED: "Executed" };
  const ACTION_TEXT = { REDISTRIBUTE: "Redistribute", USE_FIRST: "Use first (FEFO)", MONITOR: "Monitor" };
  const ROUTES = {
    overview: { title: "Overview", subtitle: "What needs attention today", render: renderOverview },
    forecast: { title: "Stockout forecast", subtitle: "Which medicines will run out, where and when", render: renderForecast },
    expiry: { title: "Expiry risk", subtitle: "Stock that will expire before it can be used", render: renderExpiry },
    redistribution: { title: "Redistribution", subtitle: "Move surplus to facilities facing shortages", render: renderRedistribution },
    procurement: { title: "Procurement plan", subtitle: "What to order, how much and by when", render: renderProcurement },
    assistant: { title: "AI assistant", subtitle: "Ask questions about your supply situation", render: renderAssistant },
    scenario: { title: "What-if scenarios", subtitle: "Stress-test the network before it happens", render: renderScenario },
    verify: { title: "System check", subtitle: "Live verification of the platform's safety rules", render: renderVerify },
  };
  const ROUTE_KEYS = Object.keys(ROUTES);
  const SEARCH_DEBOUNCE_MS = 150;
  const SCENARIO_DEBOUNCE_MS = 250;
  const TOAST_MS = 3200;

  const $ = (sel, root = document) => root.querySelector(sel);
  const view = () => $("#view");

  // ---------------------------------------------------------------- helpers
  /** Create an element safely. Children may be nodes, strings or arrays. */
  function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === false || value === null || value === undefined) continue;
      if (key === "class") el.className = value;
      else if (key.startsWith("on") && typeof value === "function") el.addEventListener(key.slice(2), value);
      else el.setAttribute(key, value === true ? "" : String(value));
    }
    appendAll(el, children);
    return el;
  }
  function appendAll(el, children) {
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      el.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
  }
  function svg(tag, attrs = {}) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
    return el;
  }
  function debounce(fn, ms) {
    let timer;
    return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); };
  }

  const fmtNum = (n, d = 0) => Number(n).toLocaleString("en-IN", { maximumFractionDigits: d, minimumFractionDigits: d });
  const fmtMoney = (n) => "₹" + fmtNum(n);
  const fmtDate = (iso) => new Date(iso.length === 10 ? iso + "T00:00:00" : iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
  const fmtTime = (iso) => new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const facName = (id) => state.facilities.get(id)?.name ?? id;
  const medName = (id) => state.medicines.get(id)?.name ?? id;
  const medShort = (id) => medName(id).split(" ")[0];
  const unitOf = (id) => state.medicines.get(id)?.unit ?? "unit";
  const daysText = (d) => (d === null || d === undefined ? `${state.horizon}+ days` : d === 0 ? "today" : `${d} day${d === 1 ? "" : "s"}`);
  const pill = (value, label) => h("span", { class: `pill ${value}` }, label ?? RISK_TEXT[value] ?? value);

  function toast(message) {
    const el = $("#toast");
    el.textContent = message;
    el.classList.add("show");
    announce(message); // the visual toast is aria-hidden; screen readers hear this instead
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => el.classList.remove("show"), TOAST_MS);
  }
  /** Polite screen-reader announcement without making large regions live. */
  function announce(message) {
    const el = $("#announcer");
    el.textContent = "";
    setTimeout(() => { el.textContent = message; }, 50);
  }

  async function api(path, options = {}) {
    const headers = { "Content-Type": "application/json", Accept: "application/json", ...(options.headers || {}) };
    const response = await fetch(path, { ...options, headers });
    if (!response.ok) {
      let detail = `Request failed (${response.status})`;
      try { const body = await response.json(); if (typeof body.detail === "string") detail = body.detail; } catch { /* ignore */ }
      const error = new Error(detail);
      error.status = response.status;
      throw error;
    }
    return response.json();
  }

  /** GET with an in-memory cache (cleared when data changes). */
  async function cached(path) {
    if (!state.cache.has(path)) state.cache.set(path, api(path).catch((e) => { state.cache.delete(path); throw e; }));
    return state.cache.get(path);
  }
  const scoped = (path) => {
    if (!state.facilityId) return path;
    return path + (path.includes("?") ? "&" : "?") + "facility_id=" + encodeURIComponent(state.facilityId);
  };

  function card(title, subtitle, ...body) {
    return h("section", { class: "card", "aria-label": title },
      h("div", { class: "card-head" },
        h("h2", {}, title),
        subtitle ? h("p", { class: "muted small" }, subtitle) : null),
      ...body);
  }
  const empty = (text) => h("p", { class: "empty" }, text);
  const kpi = (cls, value, labelText, hint) => h("div", { class: `card kpi ${cls}` },
    h("span", { class: "kpi-value" }, value), h("span", { class: "kpi-label" }, labelText), hint ? h("span", { class: "muted small" }, hint) : null);

  function segmented(label, options, current, onChange) {
    const group = h("div", { class: "segmented", role: "group", "aria-label": label });
    for (const [value, text] of options) {
      group.append(h("button", {
        type: "button", "aria-pressed": String(value === current),
        onclick: () => onChange(value),
      }, text));
    }
    return group;
  }

  function table(caption, headers, rows) {
    return h("div", { class: "table-wrap" },
      h("table", { class: "data" },
        h("caption", { class: "visually-hidden" }, caption),
        h("thead", {}, h("tr", {}, headers.map(([text, cls]) => h("th", { scope: "col", class: cls || null }, text)))),
        h("tbody", {}, rows)));
  }

  // ------------------------------------------------------------------ chart
  /**
   * Minimal accessible SVG chart: optional bars + lines on a shared x axis.
   * series: [{ type: "bars"|"line"|"area", values, cls, offset }]
   */
  function chart({ label, series, length, markers = [], yLabel }) {
    const W = 640, H = 220, P = { l: 44, r: 12, t: 14, b: 28 };
    const max = Math.max(1, ...series.flatMap((s) => s.values.map((v) => v ?? 0))) * 1.1;
    const x = (i) => P.l + (i / Math.max(1, length - 1)) * (W - P.l - P.r);
    const y = (v) => H - P.b - (v / max) * (H - P.t - P.b);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart", role: "img", "aria-label": label });

    for (const tick of [0, 0.5, 1]) {
      const v = max * tick / 1.1;
      root.append(svg("line", { x1: P.l, x2: W - P.r, y1: y(v), y2: y(v), class: "axis" }));
      const t = svg("text", { x: P.l - 6, y: y(v) + 4, "text-anchor": "end", class: "axis-label" });
      t.textContent = fmtNum(v, v < 10 && v > 0 ? 1 : 0);
      root.append(t);
    }
    if (yLabel) {
      const t = svg("text", { x: P.l, y: 10, class: "axis-label" });
      t.textContent = yLabel;
      root.append(t);
    }
    for (const s of series) {
      const off = s.offset ?? 0;
      if (s.type === "bars") {
        const bw = Math.max(1, (W - P.l - P.r) / length - 1.5);
        s.values.forEach((v, i) => root.append(svg("rect", {
          x: x(i + off) - bw / 2, y: y(v), width: bw, height: Math.max(0, H - P.b - y(v)), class: s.cls,
        })));
      } else {
        const pts = s.values.map((v, i) => `${x(i + off).toFixed(1)},${y(v).toFixed(1)}`);
        if (s.type === "area") {
          root.append(svg("path", { d: `M${x(off)},${H - P.b} L${pts.join(" L")} L${x(off + s.values.length - 1)},${H - P.b} Z`, class: s.cls + "-area" }));
        }
        root.append(svg("polyline", { points: pts.join(" "), class: s.cls }));
      }
    }
    for (const m of markers) {
      root.append(svg("line", { x1: x(m.at), x2: x(m.at), y1: P.t, y2: H - P.b, class: "marker" }));
      const t = svg("text", { x: Math.min(x(m.at) + 4, W - 90), y: P.t + 10, class: "marker-label" });
      t.textContent = m.text;
      root.append(t);
    }
    for (const [i, text] of [[0, "Day 0"], [length - 1, `Day ${length - 1}`]]) {
      const t = svg("text", { x: x(i), y: H - 8, "text-anchor": i ? "end" : "start", class: "axis-label" });
      t.textContent = text;
      root.append(t);
    }
    return root;
  }

  /** Text alternative for a chart: weekly samples in a collapsible table. */
  function chartTable(caption, columns, rows) {
    return h("details", { class: "chart-data" },
      h("summary", {}, "Show chart data as a table"),
      table(caption, columns.map((c, i) => [c, i ? "num" : ""]), rows.map((r) => h("tr", {}, r.map((v, i) => h("td", { class: i ? "num" : null }, v))))));
  }

  // --------------------------------------------------------------- insights
  function insightItem(insight, open = false) {
    return h("li", { class: "insight" },
      h("div", { class: "insight-head" },
        h("h3", {}, insight.title),
        pill(insight.severity)),
      h("details", { open },
        h("summary", {}, "Why, and what to do"),
        h("p", { class: "label" }, "Why this is happening"),
        h("ul", {}, insight.reasons.map((r) => h("li", {}, r))),
        h("p", { class: "label" }, "Recommended actions"),
        h("ul", {}, insight.recommended_actions.map((a) => h("li", {}, a))),
        h("p", { class: "label" }, "Facilities affected"),
        h("p", { class: "small" }, [...new Set(insight.affected_facilities)].map(facName).join(" · ")),
        h("p", { class: "impact" }, insight.expected_impact)));
  }

  // --------------------------------------------------------------- overview
  async function renderOverview() {
    const [dash, insights, forecasts, accuracy] = await Promise.all([
      cached(scoped("/api/dashboard")), cached(scoped("/api/insights?limit=6")), cached(scoped("/api/forecasts")), cached("/api/forecast-accuracy"),
    ]);
    const urgent = dash.critical_risks;
    const scopeText = state.facilityId ? facName(state.facilityId) : "all facilities";

    const hero = h("section", { class: "hero", "aria-label": "Summary" },
      h("div", {},
        h("h2", {}, urgent ? `${urgent} critical stockout risk${urgent > 1 ? "s" : ""} across ${scopeText}` : `No critical stockout risks across ${scopeText}`),
        h("p", {}, `${dash.transfers_proposed} transfers (${dash.transfers_approved} approved) and ${fmtMoney(dash.procurement_cost)} of purchase orders recommended.`)),
      h("a", { class: "btn", href: "#redistribution" }, "Review transfers →"));

    const kpis = h("section", { class: "kpis", "aria-label": "Key indicators" },
      kpi("critical", fmtNum(dash.critical_risks), "Critical stockout risks", "Stock runs out before a new order can arrive"),
      kpi("high", fmtNum(dash.stockouts_within_7_days), "Stockouts within 7 days", "Facility × medicine combinations"),
      kpi("medium", fmtMoney(dash.projected_wastage_value), "Projected expiry wastage", `${fmtMoney(dash.expiring_value_30_days)} expires within 30 days`),
      kpi("info", `${fmtNum(accuracy.wape_pct, 1)}%`, "Forecast error (back-test)",
        `${accuracy.holdout_days}-day hold-out; 4-week average scores ${fmtNum(accuracy.naive_wape_pct, 1)}%`));

    const priority = card("Priority actions", "Ranked by urgency, with the AI's reasoning",
      insights.length ? h("ol", { class: "insight-list cols" }, insights.map((ins, i) => insightItem(ins, i === 0)))
        : empty("Nothing urgent. All medicines are adequately stocked."),
      h("p", { class: "small" }, h("a", { href: "#forecast" }, "See all forecasts →")));

    return [hero, kpis, heatmap(forecasts), priority];
  }

  function heatmap(forecasts) {
    const byKey = new Map(forecasts.map((f) => [`${f.facility_id}|${f.medicine_id}`, f]));
    const facilities = [...state.facilities.values()].filter((f) => !state.facilityId || f.id === state.facilityId);
    const medicines = [...state.medicines.values()];
    const rows = facilities.map((fac) => h("tr", {},
      h("th", { scope: "row" }, fac.name),
      medicines.map((med) => {
        const f = byKey.get(`${fac.id}|${med.id}`);
        if (!f) return h("td", {}, h("span", { class: "heat-cell none" }, "–", h("span", { class: "visually-hidden" }, "Not stocked")));
        const label = `${med.name} at ${fac.name}: ${RISK_TEXT[f.risk_level]} risk, ${f.days_to_stockout === null ? `no stockout expected in ${state.horizon} days` : "runs out in " + daysText(f.days_to_stockout)}`;
        return h("td", {}, h("button", {
          type: "button", class: `heat-cell ${f.risk_level}`, "aria-label": label,
          onclick: () => { location.hash = `#forecast/${fac.id}/${med.id}`; },
        }, f.days_to_stockout === null ? `${state.horizon}+` : `${f.days_to_stockout}d`));
      })));
    return card("Stockout risk map", "Days until stock runs out. Select a cell for details.",
      h("div", { class: "heatmap-wrap" },
        h("table", { class: "heatmap" },
          h("caption", { class: "visually-hidden" }, "Days until stockout for each facility and medicine"),
          h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Facility"),
            medicines.map((m) => h("th", { scope: "col" }, h("abbr", { title: m.name }, medShort(m.id)))))),
          h("tbody", {}, rows))),
      h("ul", { class: "legend", "aria-label": "Legend" }, RISK_ORDER.map((r) => h("li", {}, pill(r)))));
  }

  // --------------------------------------------------------------- forecast
  async function renderForecast(params) {
    const forecasts = await cached(scoped("/api/forecasts"));
    let filter = "ALL";
    let query = "";
    let selected = params.length === 2 ? `${params[0]}|${params[1]}` : null;
    if (!selected && forecasts.length) selected = `${forecasts[0].facility_id}|${forecasts[0].medicine_id}`;

    const listCard = h("section", { class: "card", "aria-label": "Forecast list" });
    const detailCard = h("section", { class: "card", "aria-label": "Forecast detail" });
    const countText = h("p", { class: "muted small", role: "status" });
    const filterSlot = h("div");
    const tableSlot = h("div");
    const search = h("input", {
      id: "fc-search", type: "search", placeholder: "Search medicine or facility", autocomplete: "off",
      oninput: debounce((e) => { query = e.target.value.trim().toLowerCase(); drawRows(); }, SEARCH_DEBOUNCE_MS),
    });
    listCard.append(
      h("div", { class: "card-head" }, h("h2", {}, "All forecasts"), countText),
      h("div", { class: "toolbar" }, filterSlot,
        h("label", { class: "visually-hidden", for: "fc-search" }, "Search medicine or facility"), search),
      tableSlot);

    const drawFilter = () => filterSlot.replaceChildren(
      segmented("Filter by risk", [["ALL", "All"], ...RISK_ORDER.map((r) => [r, RISK_TEXT[r]])], filter, (v) => { filter = v; drawFilter(); drawRows(); }));

    // Only the table body is rebuilt, so the search box keeps focus and caret.
    const drawRows = () => {
      const rows = forecasts.filter((f) => (filter === "ALL" || f.risk_level === filter)
        && (!query || medName(f.medicine_id).toLowerCase().includes(query) || facName(f.facility_id).toLowerCase().includes(query)));
      countText.textContent = `${rows.length} shown`;
      const body = rows.map((f) => {
        const key = `${f.facility_id}|${f.medicine_id}`;
        return h("tr", { class: `selectable${key === selected ? " selected" : ""}`, onclick: () => select(key) },
          h("td", {}, h("button", { type: "button", class: "row-btn", "aria-pressed": String(key === selected), onclick: (e) => { e.stopPropagation(); select(key); } }, medName(f.medicine_id)),
            h("div", { class: "muted small" }, facName(f.facility_id))),
          h("td", { class: "num" }, daysText(f.days_to_stockout)),
          h("td", {}, pill(f.risk_level)));
      });
      tableSlot.replaceChildren(rows.length ? table("Stockout forecasts", [["Medicine / facility"], ["Runs out in", "num"], ["Risk"]], body)
        : empty("No forecasts match this filter."));
    };

    const select = (key) => {
      selected = key;
      history.replaceState(null, "", `#forecast/${key.replace("|", "/")}`);
      drawRows();
      drawDetail();
    };

    const drawDetail = async () => {
      if (!selected) { detailCard.replaceChildren(empty("Select a medicine to see its forecast.")); return; }
      const [facilityId, medicineId] = selected.split("|");
      detailCard.replaceChildren(h("p", { class: "loading" }, "Loading forecast…"));
      try {
        const [f, insights] = await Promise.all([
          cached(`/api/forecasts/${facilityId}/${medicineId}`),
          cached(`/api/insights?facility_id=${facilityId}&limit=100`),
        ]);
        if (selected !== `${facilityId}|${medicineId}`) return; // a newer selection won
        const insight = insights.find((i) => i.facility_id === facilityId && i.medicine_id === medicineId && i.id.startsWith("INS-S"));
        const hist = f.history_daily.slice(-60);
        const unit = unitOf(medicineId);
        const stockoutMarker = f.days_to_stockout !== null ? [{ at: f.days_to_stockout, text: `Stockout · day ${f.days_to_stockout}` }] : [];
        const weekly = f.projected_stock.map((v, i) => [i, v]).filter(([i]) => i % 7 === 0);
        detailCard.replaceChildren(
          h("div", { class: "card-head" },
            h("div", {}, h("h2", {}, medName(medicineId)), h("p", { class: "muted small" }, facName(facilityId))),
            pill(f.risk_level, `${RISK_TEXT[f.risk_level]} · score ${f.risk_score}`)),
          h("div", { class: "stats" },
            stat("Usable stock", `${fmtNum(f.usable_stock)} ${unit}s`),
            stat("Forecast demand", `${fmtNum(f.avg_daily_demand, 1)} / day`),
            stat("Runs out in", daysText(f.days_to_stockout)),
            stat("4-week trend", `${f.trend_pct > 0 ? "+" : ""}${fmtNum(f.trend_pct, 1)}%`),
            stat("Back-test error", f.backtest_wape === null ? "n/a" : `${fmtNum(f.backtest_wape, 1)}%`)),
          h("h3", {}, "Projected stock on hand"),
          chart({ label: `Projected stock of ${medName(medicineId)} over the next ${f.projected_stock.length} days` + (f.days_to_stockout !== null ? `, reaching zero on day ${f.days_to_stockout}` : ""),
            series: [{ type: "area", values: f.projected_stock, cls: "stock" }], length: f.projected_stock.length, markers: stockoutMarker, yLabel: unit + "s" }),
          chartTable(`Projected stock of ${medName(medicineId)} by week`, ["Day", `Stock (${unit}s)`], weekly.map(([d, v]) => [`Day ${d}`, fmtNum(v, 1)])),
          h("h3", {}, "Daily demand: last 60 days and forecast"),
          chart({ label: `Daily demand history averaging ${fmtNum(hist.reduce((a, b) => a + b, 0) / Math.max(1, hist.length), 1)} and forecast averaging ${fmtNum(f.avg_daily_demand, 1)} per day`,
            series: [{ type: "bars", values: hist, cls: "hist" }, { type: "line", values: f.forecast_daily, cls: "fc", offset: hist.length }],
            length: hist.length + f.forecast_daily.length, yLabel: `${unit}s / day` }),
          h("div", { class: "chart-legend", "aria-hidden": "true" },
            h("span", {}, h("span", { class: "swatch hist" }), "Actual daily use"),
            h("span", {}, h("span", { class: "swatch fc" }), "Forecast")),
          insight ? h("ul", { class: "insight-list" }, insightItem(insight, true))
            : h("p", { class: "impact" }, "Stock is sufficient: no action needed for this medicine."));
        announce(`Showing forecast for ${medName(medicineId)} at ${facName(facilityId)}: ${RISK_TEXT[f.risk_level]} risk, runs out in ${daysText(f.days_to_stockout)}.`);
      } catch (err) {
        detailCard.replaceChildren(empty(err.message));
      }
    };

    drawFilter();
    drawRows();
    drawDetail();
    return [h("div", { class: "grid-detail" }, listCard, detailCard)];
  }

  const stat = (label, value) => h("div", { class: "stat" }, h("span", { class: "muted small" }, label), h("b", {}, value));

  // ----------------------------------------------------------------- expiry
  async function renderExpiry() {
    const risks = await cached(scoped("/api/expiry"));
    let mode = "WASTE";
    const wasted = risks.filter((r) => r.projected_wastage > 0);
    const totalValue = wasted.reduce((a, r) => a + r.value_at_risk, 0);
    const container = h("section", { class: "card", "aria-label": "Expiring batches" });

    const draw = () => {
      const rows = mode === "WASTE" ? wasted : risks;
      container.replaceChildren(
        h("div", { class: "toolbar" },
          segmented("Show", [["WASTE", `Will expire unused (${wasted.length})`], ["ALL", `All expiring ≤ 90 days (${risks.length})`]], mode, (v) => { mode = v; draw(); })),
        rows.length ? table("Expiring batches", [["Batch"], ["Medicine / facility"], ["Qty", "num"], ["Expires"], ["Will waste", "num"], ["Value at risk", "num"], ["Action"]],
          rows.map((r) => h("tr", {},
            h("td", {}, r.batch_id),
            h("td", {}, h("strong", {}, medName(r.medicine_id)), h("div", { class: "muted small" }, facName(r.facility_id))),
            h("td", { class: "num" }, fmtNum(r.quantity)),
            h("td", {}, fmtDate(r.expiry_date), h("div", { class: "muted small" }, `in ${daysText(r.days_to_expiry)}`)),
            h("td", { class: "num" }, fmtNum(r.projected_wastage)),
            h("td", { class: "num" }, fmtMoney(r.value_at_risk)),
            h("td", {}, pill(r.action, ACTION_TEXT[r.action])))))
          : empty("No batches at risk of expiry."));
    };
    draw();
    return [
      h("section", { class: "kpis", "aria-label": "Expiry summary" },
        kpi("medium", fmtMoney(totalValue), "Value that will expire unused", `FEFO simulation over ${state.horizon} days at forecast demand`),
        h("div", { class: "card kpi info" }, h("span", { class: "kpi-value" }, fmtNum(wasted.filter((r) => r.action === "REDISTRIBUTE").length)), h("span", { class: "kpi-label" }, "Batches to redistribute"), h("a", { class: "small", href: "#redistribution" }, "See proposed transfers →"))),
      container,
    ];
  }

  // --------------------------------------------------------- redistribution
  function approverForm(onChange) {
    const name = h("input", { id: "approver-name", type: "text", autocomplete: "name", maxlength: "60", value: state.approver, placeholder: "e.g. Asha Rao",
      oninput: (e) => { state.approver = e.target.value; onChange(); } });
    const fields = [
      h("div", { class: "field-stack" }, h("label", { for: "approver-name" }, "Your name (recorded in the audit log)"), name),
    ];
    if (state.approvalsProtected) {
      const token = h("input", { id: "approver-token", type: "password", autocomplete: "off", value: state.token,
        oninput: (e) => { state.token = e.target.value.trim(); onChange(); } });
      fields.push(h("div", { class: "field-stack" }, h("label", { for: "approver-token" }, "Approver token"), token));
    }
    return h("section", { class: "card approver", "aria-label": "Authorised approver" },
      h("div", { class: "card-head" }, h("h2", {}, "Authorised approver"),
        h("p", { class: "muted small" }, state.approvalsProtected ? "Approvals require the approver token issued to authorised staff." : "Demo mode: no token is configured, but every decision is still audited.")),
      h("div", { class: "approver-fields" }, fields));
  }

  async function renderRedistribution() {
    const [transfers, audit] = await Promise.all([api(scoped("/api/redistribution")), api("/api/audit?limit=50")]);
    let mode = "PENDING_APPROVAL";
    const grid = h("div", { class: "transfer-grid" });
    const toolbar = h("div", { class: "toolbar" });
    const auditCard = h("section", { class: "card", "aria-label": "Audit log" });

    const drawAudit = () => {
      const rows = audit.filter((a) => !state.facilityId || [a.from_facility_id, a.to_facility_id].includes(state.facilityId));
      auditCard.replaceChildren(h("div", { class: "card-head" }, h("h2", {}, "Audit log"), h("p", { class: "muted small" }, "Every approval, rejection and dispatch, newest first")),
        rows.length ? table("Audit log", [["When"], ["Action"], ["Transfer"], ["By"], ["Note"]], rows.map((a) => h("tr", {},
          h("td", {}, fmtTime(a.timestamp)), h("td", {}, pill(a.action, STATUS_TEXT[a.action])),
          h("td", {}, `${a.transfer_id} · ${fmtNum(a.quantity)} ${unitOf(a.medicine_id)}s`, h("div", { class: "muted small" }, `${facName(a.from_facility_id)} → ${facName(a.to_facility_id)}`)),
          h("td", {}, a.actor), h("td", { class: "small" }, a.note || "—"))))
          : empty("No decisions recorded yet."));
    };

    const draw = () => {
      const count = (s) => transfers.filter((t) => t.status === s).length;
      toolbar.replaceChildren(segmented("Show", [["PENDING_APPROVAL", `Pending (${count("PENDING_APPROVAL")})`], ["APPROVED", `Approved (${count("APPROVED")})`], ["EXECUTED", `Dispatched (${count("EXECUTED")})`], ["ALL", `All (${transfers.length})`]], mode, (v) => { mode = v; draw(); }));
      const rows = transfers.filter((t) => mode === "ALL" || t.status === mode);
      grid.replaceChildren(...(rows.length ? rows.map(transferCard) : [empty(mode === "ALL" ? "No transfers needed: no facility in range has both a shortage and a matching surplus." : "Nothing in this list.")]));
      setBadge("redistribution", count("PENDING_APPROVAL"));
    };

    const act = async (t, path, body, btn, success) => {
      if (!state.approver.trim()) { toast("Enter your name first: decisions are recorded in the audit log."); $("#approver-name")?.focus(); return; }
      btn.disabled = true;
      try {
        const headers = state.token ? { Authorization: `Bearer ${state.token}` } : {};
        const updated = await api(`/api/transfers/${encodeURIComponent(t.id)}/${path}`, { method: "POST", headers, body: JSON.stringify({ ...body, approver: state.approver.trim() }) });
        Object.assign(t, updated);
        state.cache.clear();
        audit.splice(0, audit.length, ...(await api("/api/audit?limit=50")));
        toast(success);
        draw();
        drawAudit();
        refreshBadges();
      } catch (err) {
        btn.disabled = false;
        toast(err.status === 401 ? "Approver token missing or wrong." : err.message);
      }
    };

    const transferCard = (t) => {
      const unit = unitOf(t.medicine_id);
      const actions = [];
      if (t.status === "PENDING_APPROVAL" || t.status === "REJECTED") {
        actions.push(h("button", { type: "button", class: "btn primary", onclick: (e) => act(t, "decision", { approve: true }, e.currentTarget, `${t.id} approved`) }, "Approve transfer"));
      }
      if (t.status === "PENDING_APPROVAL" || t.status === "APPROVED") {
        actions.push(h("button", { type: "button", class: "btn", onclick: (e) => act(t, "decision", { approve: false }, e.currentTarget, `${t.id} rejected`) }, "Reject"));
      }
      if (t.status === "APPROVED") {
        actions.unshift(h("button", { type: "button", class: "btn primary", onclick: (e) => act(t, "execute", {}, e.currentTarget, `${t.id} dispatched: stock moved to ${facName(t.to_facility_id)}`) }, "Dispatch now"));
      }
      if (t.status === "APPROVED" || t.status === "EXECUTED") {
        actions.push(h("a", { class: "btn", href: `/api/transfers/${encodeURIComponent(t.id)}/dispatch-note`, target: "_blank", rel: "noopener" }, "Dispatch note", h("span", { class: "visually-hidden" }, ` for ${t.id} (opens in a new tab)`)));
      }
      return h("article", { class: "card transfer", "aria-label": `Transfer ${t.id}` },
        h("div", { class: "card-head" },
          h("div", {}, h("h3", {}, `${fmtNum(t.quantity)} ${unit}s · ${medName(t.medicine_id)}`), h("p", { class: "muted small" }, t.id)),
          pill(t.status, STATUS_TEXT[t.status])),
        h("div", { class: "route" },
          h("div", { class: "node" }, h("span", {}, "From (surplus)"), facName(t.from_facility_id)),
          h("span", { class: "arrow", "aria-hidden": "true" }, "→"),
          h("div", { class: "node" }, h("span", {}, "To (shortage)"), facName(t.to_facility_id))),
        h("div", { class: "tags" },
          h("span", { class: "tag" }, `${fmtNum(t.distance_km)} km`),
          h("span", { class: "tag" }, `~${t.travel_days} day transit`),
          h("span", { class: t.arrives_before_stockout ? "tag good" : "tag warn" }, t.arrives_before_stockout ? "✓ Arrives before stockout" : "⚠ May arrive after stockout"),
          t.wastage_avoided ? h("span", { class: "tag good" }, `♻ Saves ${fmtNum(t.wastage_avoided)} from expiry`) : null,
          h("span", { class: "tag" }, `+${t.stockout_days_averted} days of cover`)),
        h("p", { class: "small" }, t.rationale),
        h("p", { class: "muted small" }, "Batches: " + t.allocations.map((a) => `${a.batch_id} × ${a.quantity} (exp. ${fmtDate(a.expiry_date)})`).join(", ")),
        actions.length ? h("div", { class: "actions" }, actions) : null);
    };

    draw();
    drawAudit();
    return [
      h("p", { class: "muted" }, "Each proposal keeps the donor's own safety stock, moves earliest-expiring batches first and respects distance and cold-chain limits. Nothing moves until authorised staff approve and dispatch it; purchase orders count only approved transfers."),
      approverForm(() => {}), toolbar, grid, auditCard,
    ];
  }

  // ------------------------------------------------------------ procurement
  async function renderProcurement() {
    const plans = await cached(scoped("/api/procurement"));
    const total = plans.reduce((a, p) => a + p.estimated_cost, 0);
    const byUrgency = (u) => plans.filter((p) => p.urgency === u);

    const exportCsv = () => {
      const esc = (v) => `"${String(v).replace(/"/g, '""')}"`;
      const lines = [["Facility", "Medicine", "Quantity", "Order by", "Estimated cost", "Urgency", "Reason"].map(esc).join(",")]
        .concat(plans.map((p) => [facName(p.facility_id), medName(p.medicine_id), p.quantity, p.order_by, p.estimated_cost, p.urgency, p.reason].map(esc).join(",")));
      const url = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/csv" }));
      const a = h("a", { href: url, download: "mediflow-purchase-plan.csv" });
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    };

    return [
      h("section", { class: "kpis", "aria-label": "Procurement summary" },
        kpi("info", fmtMoney(total), "Total recommended spend", `${plans.length} purchase lines`),
        kpi("critical", fmtNum(byUrgency("CRITICAL").length), "Order today", "Stock won't last the supplier lead time"),
        kpi("high", fmtNum(byUrgency("HIGH").length + byUrgency("MEDIUM").length), "Order this week", "At or near reorder point")),
      card("Purchase recommendations", "Quantities are net of approved transfers only",
        h("div", { class: "toolbar" }, h("button", { type: "button", class: "btn", onclick: exportCsv, disabled: !plans.length }, "Download CSV")),
        plans.length ? table("Purchase recommendations", [["Medicine / facility"], ["Order qty", "num"], ["Order by"], ["Est. cost", "num"], ["Urgency"], ["Why"]],
          plans.map((p) => h("tr", {},
            h("td", {}, h("strong", {}, medName(p.medicine_id)), h("div", { class: "muted small" }, facName(p.facility_id))),
            h("td", { class: "num" }, `${fmtNum(p.quantity)} ${unitOf(p.medicine_id)}s`),
            h("td", {}, fmtDate(p.order_by)),
            h("td", { class: "num" }, fmtMoney(p.estimated_cost)),
            h("td", {}, pill(p.urgency)),
            h("td", { class: "small" }, p.reason))))
          : empty("No purchases needed right now.")),
    ];
  }

  // --------------------------------------------------------------- what-if
  async function renderScenario() {
    const presets = await cached("/api/scenarios");
    const current = { ...presets[0].scenario };
    let presetId = presets[0].id;
    const presetSlot = h("div");
    const resultSlot = h("div", { class: "scenario-results" }, h("p", { class: "loading" }, "Running scenario…"));
    const outputs = {};

    const slider = (key, label, min, max, step, fmt) => {
      const out = h("output", { for: `sc-${key}`, id: `sc-${key}-out` }, fmt(current[key]));
      outputs[key] = { out, fmt };
      const input = h("input", { id: `sc-${key}`, type: "range", min, max, step, value: current[key], "aria-describedby": `sc-${key}-out`,
        oninput: (e) => { current[key] = Number(e.target.value); out.textContent = fmt(current[key]); presetId = ""; drawPresets(); run(); } });
      return h("div", { class: "slider" }, h("label", { for: `sc-${key}` }, label), input, out);
    };
    const sliders = [
      slider("demand_multiplier", "Demand", 0.5, 3, 0.1, (v) => `${Math.round(v * 100)}% of today`),
      slider("lead_time_offset_days", "Extra supplier delay", 0, 30, 1, (v) => `+${v} days`),
      slider("expiry_compression_days", "Shelf-life loss", 0, 60, 1, (v) => `−${v} days`),
    ];

    const drawPresets = () => presetSlot.replaceChildren(segmented("Scenario presets", presets.map((p) => [p.id, p.label]), presetId, (id) => {
      const preset = presets.find((p) => p.id === id);
      presetId = id;
      Object.assign(current, preset.scenario);
      for (const [key, { out, fmt }] of Object.entries(outputs)) { $(`#sc-${key}`).value = current[key]; out.textContent = fmt(current[key]); }
      drawPresets();
      run();
    }));

    const compareKpi = (cls, label, before, after, fmt) => kpi(cls, fmt(after), label, `Today: ${fmt(before)}${after > before ? " ▲" : after < before ? " ▼" : ""}`);
    const riskRows = (rows) => rows.map((r) => h("tr", {},
      h("td", {}, h("strong", {}, medName(r.medicine_id)), h("div", { class: "muted small" }, facName(r.facility_id))),
      h("td", { class: "num" }, daysText(r.baseline_days_to_stockout)),
      h("td", { class: "num" }, daysText(r.days_to_stockout)),
      h("td", {}, pill(r.risk_level))));
    const riskHead = [["Medicine / facility"], ["Runs out today", "num"], ["Under scenario", "num"], ["Risk"]];

    let seq = 0;
    const run = debounce(async () => {
      const mine = ++seq;
      try {
        const res = await api("/api/scenario", { method: "POST", body: JSON.stringify(current) });
        if (mine !== seq) return;
        const b = res.baseline, p = res.projected;
        resultSlot.replaceChildren(
          h("section", { class: "kpis", "aria-label": "Scenario impact" },
            compareKpi("critical", "Critical stockout risks", b.critical_risks, p.critical_risks, fmtNum),
            compareKpi("high", "Stockouts within 7 days", b.stockouts_within_7_days, p.stockouts_within_7_days, fmtNum),
            compareKpi("medium", "Projected expiry wastage", b.projected_wastage_value, p.projected_wastage_value, fmtMoney),
            compareKpi("info", "Purchase orders needed", b.procurement_cost, p.procurement_cost, fmtMoney)),
          card("Newly at risk under this scenario", "High or critical only here, not today",
            res.newly_at_risk.length ? table("Newly at risk", riskHead, riskRows(res.newly_at_risk)) : empty("No additional facility × medicine falls into high or critical risk.")),
          card("Most urgent under this scenario", "Top 10 by risk", table("Most urgent", riskHead, riskRows(res.top_risks))));
        announce(`Scenario result: ${p.critical_risks} critical risks versus ${b.critical_risks} today; ${res.newly_at_risk.length} newly at risk.`);
      } catch (err) {
        if (mine === seq) resultSlot.replaceChildren(empty(err.message));
      }
    }, SCENARIO_DEBOUNCE_MS);

    drawPresets();
    run();
    return [
      card("Stress test", "Changes here never touch live data. Results use the same forecasting, FEFO simulation, redistribution and procurement logic.",
        presetSlot, h("p", { class: "muted small preset-desc" }, presets.map((p) => `${p.label}: ${p.description}`).join(" ")), h("div", { class: "sliders" }, sliders)),
      resultSlot,
    ];
  }

  // ------------------------------------------------------------ verification
  async function renderVerify() {
    const slot = h("div", { role: "region", "aria-label": "Verification results" });
    const runBtn = h("button", { type: "button", class: "btn primary", onclick: () => run() }, "Run verification");
    const run = async () => {
      runBtn.disabled = true;
      slot.replaceChildren(h("p", { class: "loading" }, "Running checks…"));
      try {
        const report = await api("/api/verify");
        const passed = report.checks.filter((c) => c.passed).length;
        slot.replaceChildren(
          h("p", { class: report.passed ? "impact" : "impact fail" }, `${passed} of ${report.checks.length} checks passed in ${fmtNum(report.elapsed_ms)} ms.`),
          h("ul", { class: "checks" }, report.checks.map((c) => h("li", { class: c.passed ? "check pass" : "check fail" },
            h("span", { class: "check-mark", "aria-hidden": "true" }, c.passed ? "✓" : "✗"),
            h("div", {}, h("strong", {}, c.name, h("span", { class: "visually-hidden" }, c.passed ? ": passed" : ": failed")), h("p", { class: "muted small" }, c.detail))))));
        announce(`${passed} of ${report.checks.length} checks passed.`);
      } catch (err) {
        slot.replaceChildren(empty(err.message));
      } finally {
        runBtn.disabled = false;
      }
    };
    run();
    return [card("Platform self-check", "Runs against the live data, including any approved or dispatched transfers. The automated test suite asserts the same rules.",
      h("div", { class: "toolbar" }, runBtn), slot)];
  }

  // -------------------------------------------------------------- assistant
  const chatHistory = [];
  function renderAssistant() {
    const log = h("ol", { class: "chat-log", "aria-live": "polite", "aria-label": "Conversation" });
    const input = h("input", { id: "ask", type: "text", maxlength: "500", autocomplete: "off", placeholder: "e.g. Which medicines will run out this week?", required: true });
    const send = h("button", { type: "submit", class: "btn primary" }, "Ask");

    const message = (m) => h("li", { class: `msg ${m.role}` },
      h("span", { class: "visually-hidden" }, m.role === "user" ? "You said: " : "MediFlow replied: "),
      m.text,
      m.source ? h("span", { class: "src" }, m.source === "groq" ? "Answered by Groq LLM from live analytics" : "Answered by the offline analytics engine") : null);
    const addMessage = (role, text, source) => {
      const m = { role, text, source };
      chatHistory.push(m);
      log.append(message(m));
      log.scrollTop = log.scrollHeight;
    };

    const ask = async (question) => {
      if (!question.trim()) return;
      addMessage("user", question);
      input.value = "";
      send.disabled = true;
      try {
        const res = await api("/api/assistant", { method: "POST", body: JSON.stringify({ question, facility_id: state.facilityId || null }) });
        addMessage("bot", res.answer, res.source);
      } catch (err) {
        addMessage("bot", `Sorry — ${err.message}`);
      } finally {
        send.disabled = false;
        input.focus();
      }
    };

    const suggestions = ["Which medicines will run out soon?", "What stock will expire unused?", "Which transfers should I approve?", "What should we order this week?"];
    for (const m of chatHistory) log.append(message(m));
    if (!chatHistory.length) {
      log.append(h("li", { class: "msg bot" }, `Hi! I can explain shortages, expiry risks, transfers and orders${state.facilityId ? " for " + facName(state.facilityId) : " across all facilities"}. Try a suggestion below.`));
    }
    return [card("Ask MediFlow", "Answers are grounded only in the platform's computed analytics",
      h("div", { class: "chat" },
        h("div", { class: "suggestions", role: "group", "aria-label": "Suggested questions" },
          suggestions.map((s) => h("button", { type: "button", class: "suggestion", onclick: () => ask(s) }, s))),
        log,
        h("form", { class: "chat-form", onsubmit: (e) => { e.preventDefault(); ask(input.value); } },
          h("label", { class: "visually-hidden", for: "ask" }, "Your question"), input, send)))];
  }

  // ----------------------------------------------------------------- shell
  function setBadge(name, value) {
    const el = document.querySelector(`[data-badge="${name}"]`);
    if (!el) return;
    el.replaceChildren(...(value ? [String(value), h("span", { class: "visually-hidden" }, " need attention")] : []));
  }

  async function refreshBadges() {
    try {
      const [forecasts, expiry, transfers, plans] = await Promise.all([
        cached(scoped("/api/forecasts")), cached(scoped("/api/expiry")), cached(scoped("/api/redistribution")), cached(scoped("/api/procurement")),
      ]);
      setBadge("overview", forecasts.filter((f) => f.risk_level === "CRITICAL").length);
      setBadge("forecast", forecasts.filter((f) => f.risk_level === "CRITICAL" || f.risk_level === "HIGH").length);
      setBadge("expiry", expiry.filter((r) => r.projected_wastage > 0).length);
      setBadge("redistribution", transfers.filter((t) => t.status === "PENDING_APPROVAL").length);
      setBadge("procurement", plans.filter((p) => p.urgency === "CRITICAL").length);
    } catch { /* badges are non-essential */ }
  }

  let renderToken = 0;
  async function route() {
    const [name, ...params] = (location.hash.slice(1) || "overview").split("/");
    const key = ROUTES[name] ? name : "overview";
    const def = ROUTES[key];
    const token = ++renderToken;
    const isCurrent = () => token === renderToken;

    document.querySelectorAll("#nav-list a").forEach((a) => {
      if (a.dataset.route === key) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    });
    $("#page-title").textContent = def.title;
    $("#page-subtitle").textContent = def.subtitle;
    document.title = `${def.title} · MediFlow`;
    view().setAttribute("aria-busy", "true");
    view().replaceChildren(h("div", { class: "loading", role: "status" }, "Loading…"));
    try {
      const nodes = await def.render(params);
      if (isCurrent()) view().replaceChildren(...nodes); // a slower, older view never overwrites a newer one
    } catch (err) {
      if (isCurrent()) view().replaceChildren(h("div", { class: "card empty", role: "alert" }, `Could not load data: ${err.message}`));
    } finally {
      if (isCurrent()) view().setAttribute("aria-busy", "false");
    }
  }

  /** Alt+1 … Alt+8 jump between sections (listed in the sidebar footer). */
  function onShortcut(e) {
    if (!e.altKey || e.ctrlKey || e.metaKey) return;
    const index = Number(e.key) - 1;
    if (Number.isInteger(index) && index >= 0 && index < ROUTE_KEYS.length) {
      e.preventDefault();
      location.hash = `#${ROUTE_KEYS[index]}`;
    }
  }

  async function init() {
    const [facilities, medicines, health, dash] = await Promise.all([
      api("/api/facilities"), api("/api/medicines"), api("/api/health"), api("/api/dashboard"),
    ]);
    facilities.forEach((f) => state.facilities.set(f.id, f));
    medicines.forEach((m) => state.medicines.set(m.id, m));
    state.horizon = health.horizon_days;
    state.approvalsProtected = health.approvals_protected;

    const select = $("#facility-select");
    for (const f of facilities) select.append(h("option", { value: f.id }, f.name));
    select.addEventListener("change", () => {
      state.facilityId = select.value;
      route();
      refreshBadges();
      announce(state.facilityId ? `Showing ${facName(state.facilityId)}` : "Showing all facilities");
    });

    $("#asof-chip").textContent = `Data as of ${fmtDate(dash.as_of)}`;
    const ai = $("#ai-chip");
    ai.textContent = health.llm_enabled ? `AI: ${health.llm_model} + analytics` : "AI: offline analytics engine";
    ai.classList.add("ok");

    // Move focus to the page heading after navigation (screen-reader & keyboard friendly).
    window.addEventListener("hashchange", () => { route().then(() => $("#page-title").focus()); });
    document.addEventListener("keydown", onShortcut);
    await route();
    refreshBadges();
  }

  document.addEventListener("DOMContentLoaded", () => {
    init().catch((err) => {
      view().replaceChildren(h("div", { class: "card empty", role: "alert" }, `MediFlow could not start: ${err.message}`));
    });
  });
})();
