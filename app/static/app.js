/* MediFlow dashboard — dependency-free, CSP-safe (no inline scripts, no innerHTML with data). */
(() => {
  "use strict";

  // ------------------------------------------------------------------ state
  const state = {
    facilities: new Map(),
    medicines: new Map(),
    facilityId: "",
    cache: new Map(),
  };
  const RISK_ORDER = ["CRITICAL", "HIGH", "MEDIUM", "LOW"];
  const RISK_TEXT = { CRITICAL: "Critical", HIGH: "High", MEDIUM: "Medium", LOW: "Low" };
  const STATUS_TEXT = { PENDING_APPROVAL: "Pending approval", APPROVED: "Approved", REJECTED: "Rejected" };
  const ACTION_TEXT = { REDISTRIBUTE: "Redistribute", USE_FIRST: "Use first (FEFO)", MONITOR: "Monitor" };
  const ROUTES = {
    overview: { title: "Overview", subtitle: "What needs attention today", render: renderOverview },
    forecast: { title: "Stockout forecast", subtitle: "Which medicines will run out, where and when", render: renderForecast },
    expiry: { title: "Expiry risk", subtitle: "Stock that will expire before it can be used", render: renderExpiry },
    redistribution: { title: "Redistribution", subtitle: "Move surplus to facilities facing shortages", render: renderRedistribution },
    procurement: { title: "Procurement plan", subtitle: "What to order, how much and by when", render: renderProcurement },
    assistant: { title: "AI assistant", subtitle: "Ask questions about your supply situation", render: renderAssistant },
  };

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

  const fmtNum = (n, d = 0) => Number(n).toLocaleString("en-IN", { maximumFractionDigits: d, minimumFractionDigits: d });
  const fmtMoney = (n) => "₹" + fmtNum(n);
  const fmtDate = (iso) => new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
  const facName = (id) => state.facilities.get(id)?.name ?? id;
  const medName = (id) => state.medicines.get(id)?.name ?? id;
  const medShort = (id) => medName(id).split(" ")[0];
  const unitOf = (id) => state.medicines.get(id)?.unit ?? "unit";
  const daysText = (d) => (d === null || d === undefined ? "60+ days" : d === 0 ? "today" : `${d} day${d === 1 ? "" : "s"}`);
  const pill = (value, label) => h("span", { class: `pill ${value}` }, label ?? RISK_TEXT[value] ?? value);

  function toast(message) {
    const el = $("#toast");
    el.textContent = message;
    el.classList.add("show");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => el.classList.remove("show"), 3200);
  }

  async function api(path, options = {}) {
    const response = await fetch(path, {
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      ...options,
    });
    if (!response.ok) {
      let detail = `Request failed (${response.status})`;
      try { const body = await response.json(); if (typeof body.detail === "string") detail = body.detail; } catch { /* ignore */ }
      throw new Error(detail);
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
    const [dash, insights, forecasts] = await Promise.all([
      cached("/api/dashboard"), cached(scoped("/api/insights?limit=6")), cached(scoped("/api/forecasts")),
    ]);
    const urgent = forecasts.filter((f) => f.risk_level === "CRITICAL").length;
    const scopeText = state.facilityId ? facName(state.facilityId) : "all facilities";

    const hero = h("section", { class: "hero", "aria-label": "Summary" },
      h("div", {},
        h("h2", {}, urgent ? `${urgent} critical stockout risk${urgent > 1 ? "s" : ""} across ${scopeText}` : `No critical stockout risks across ${scopeText}`),
        h("p", {}, `${dash.transfers_proposed} transfers and ${fmtMoney(dash.procurement_cost)} of purchase orders recommended network-wide.`)),
      h("a", { class: "btn", href: "#redistribution" }, "Review transfers →"));

    const kpi = (cls, value, labelText, hint) => h("div", { class: `card kpi ${cls}` },
      h("span", { class: "kpi-value" }, value), h("span", { class: "kpi-label" }, labelText), h("span", { class: "muted small" }, hint));
    const kpis = h("section", { class: "kpis", "aria-label": "Key indicators" },
      kpi("critical", fmtNum(dash.critical_risks), "Critical stockout risks", "Stock runs out before a new order can arrive"),
      kpi("high", fmtNum(dash.stockouts_within_7_days), "Stockouts within 7 days", "Facility × medicine combinations"),
      kpi("medium", fmtMoney(dash.projected_wastage_value), "Projected expiry wastage", `${fmtMoney(dash.expiring_value_30_days)} expires within 30 days`),
      kpi("info", fmtNum(dash.transfers_proposed), "Transfers proposed", "Awaiting approval by authorised staff"));

    const priority = card("Priority actions", "Ranked by urgency, with the AI's reasoning",
      insights.length ? h("ol", { class: "insight-list cols" }, insights.map((ins, i) => insightItem(ins, i === 0)))
        : empty("Nothing urgent. All medicines are adequately stocked."),
      h("p", { class: "small" }, h("a", { href: "#forecast" }, "See all forecasts →")));

    view().replaceChildren(hero, kpis, heatmap(forecasts), priority);
  }

  function heatmap(forecasts) {
    const byKey = new Map(forecasts.map((f) => [`${f.facility_id}|${f.medicine_id}`, f]));
    const facilities = [...state.facilities.values()].filter((f) => !state.facilityId || f.id === state.facilityId);
    const medicines = [...state.medicines.values()];
    const rows = facilities.map((fac) => h("tr", {},
      h("th", { scope: "row" }, fac.name),
      medicines.map((med) => {
        const f = byKey.get(`${fac.id}|${med.id}`);
        if (!f) return h("td", {}, h("span", { class: "heat-cell none", title: "Not stocked" }, "–"));
        const label = `${med.name} at ${fac.name}: ${RISK_TEXT[f.risk_level]} risk, ${f.days_to_stockout === null ? "no stockout expected in 60 days" : "runs out in " + daysText(f.days_to_stockout)}`;
        return h("td", {}, h("button", {
          type: "button", class: `heat-cell ${f.risk_level}`, title: label, "aria-label": label,
          onclick: () => { location.hash = `#forecast/${fac.id}/${med.id}`; },
        }, f.days_to_stockout === null ? "60+" : `${f.days_to_stockout}d`));
      })));
    return card("Stockout risk map", "Days until stock runs out. Select a cell for details.",
      h("div", { class: "heatmap-wrap" },
        h("table", { class: "heatmap" },
          h("caption", { class: "visually-hidden" }, "Days until stockout for each facility and medicine"),
          h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Facility"),
            medicines.map((m) => h("th", { scope: "col", title: m.name }, medShort(m.id))))),
          h("tbody", {}, rows))),
      h("div", { class: "legend", "aria-label": "Legend" }, RISK_ORDER.map((r) => pill(r))));
  }

  // --------------------------------------------------------------- forecast
  async function renderForecast(params) {
    const forecasts = await cached(scoped("/api/forecasts"));
    let filter = "ALL";
    let query = "";
    let selected = params.length === 2 ? `${params[0]}|${params[1]}` : null;
    if (!selected && forecasts.length) selected = `${forecasts[0].facility_id}|${forecasts[0].medicine_id}`;

    const listCard = h("section", { class: "card", "aria-label": "Forecast list" });
    const detailCard = h("section", { class: "card", "aria-live": "polite", "aria-label": "Forecast detail" });

    const drawList = () => {
      const rows = forecasts.filter((f) => (filter === "ALL" || f.risk_level === filter)
        && (!query || medName(f.medicine_id).toLowerCase().includes(query) || facName(f.facility_id).toLowerCase().includes(query)));
      const body = rows.map((f) => {
        const key = `${f.facility_id}|${f.medicine_id}`;
        return h("tr", { class: `selectable${key === selected ? " selected" : ""}`, onclick: () => select(key) },
          h("td", {}, h("button", { type: "button", class: "row-btn", "aria-pressed": String(key === selected), onclick: (e) => { e.stopPropagation(); select(key); } }, medName(f.medicine_id)),
            h("div", { class: "muted small" }, facName(f.facility_id))),
          h("td", { class: "num" }, daysText(f.days_to_stockout)),
          h("td", {}, pill(f.risk_level)));
      });
      listCard.replaceChildren(
        h("div", { class: "card-head" }, h("h2", {}, "All forecasts"), h("p", { class: "muted small" }, `${rows.length} shown`)),
        h("div", { class: "toolbar" },
          segmented("Filter by risk", [["ALL", "All"], ...RISK_ORDER.map((r) => [r, RISK_TEXT[r]])], filter, (v) => { filter = v; drawList(); }),
          h("label", { class: "visually-hidden", for: "fc-search" }, "Search medicine or facility"),
          h("input", { id: "fc-search", type: "search", placeholder: "Search medicine or facility", value: query,
            oninput: (e) => { query = e.target.value.trim().toLowerCase(); drawList(); $("#fc-search").focus(); } })),
        rows.length ? table("Stockout forecasts", [["Medicine / facility"], ["Runs out in", "num"], ["Risk"]], body)
          : empty("No forecasts match this filter."));
      const input = $("#fc-search", listCard);
      if (input && query) { input.setSelectionRange(query.length, query.length); }
    };

    const select = (key) => {
      selected = key;
      history.replaceState(null, "", `#forecast/${key.replace("|", "/")}`);
      drawList();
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
        const insight = insights.find((i) => i.facility_id === facilityId && i.medicine_id === medicineId && i.id.startsWith("INS-S"));
        const hist = f.history_daily.slice(-60);
        const unit = unitOf(medicineId);
        const stockoutMarker = f.days_to_stockout !== null ? [{ at: f.days_to_stockout, text: `Stockout · day ${f.days_to_stockout}` }] : [];
        detailCard.replaceChildren(
          h("div", { class: "card-head" },
            h("div", {}, h("h2", {}, medName(medicineId)), h("p", { class: "muted small" }, facName(facilityId))),
            pill(f.risk_level, `${RISK_TEXT[f.risk_level]} · score ${f.risk_score}`)),
          h("div", { class: "stats" },
            stat("Usable stock", `${fmtNum(f.usable_stock)} ${unit}s`),
            stat("Forecast demand", `${fmtNum(f.avg_daily_demand, 1)} / day`),
            stat("Runs out in", daysText(f.days_to_stockout)),
            stat("4-week trend", `${f.trend_pct > 0 ? "+" : ""}${fmtNum(f.trend_pct, 1)}%`)),
          h("h3", {}, "Projected stock on hand"),
          chart({ label: `Projected stock of ${medName(medicineId)} over the next ${f.projected_stock.length} days` + (f.days_to_stockout !== null ? `, reaching zero on day ${f.days_to_stockout}` : ""),
            series: [{ type: "area", values: f.projected_stock, cls: "stock" }], length: f.projected_stock.length, markers: stockoutMarker, yLabel: unit + "s" }),
          h("h3", {}, "Daily demand: last 60 days and forecast"),
          chart({ label: `Daily demand history averaging ${fmtNum(hist.reduce((a, b) => a + b, 0) / Math.max(1, hist.length), 1)} and forecast averaging ${fmtNum(f.avg_daily_demand, 1)} per day`,
            series: [{ type: "bars", values: hist, cls: "hist" }, { type: "line", values: f.forecast_daily, cls: "fc", offset: hist.length }],
            length: hist.length + f.forecast_daily.length, yLabel: `${unit}s / day` }),
          h("div", { class: "chart-legend", "aria-hidden": "true" },
            h("span", {}, h("span", { class: "swatch hist" }), "Actual daily use"),
            h("span", {}, h("span", { class: "swatch fc" }), "Forecast")),
          insight ? h("ul", { class: "insight-list" }, insightItem(insight, true))
            : h("p", { class: "impact" }, "Stock is sufficient: no action needed for this medicine."));
      } catch (err) {
        detailCard.replaceChildren(empty(err.message));
      }
    };

    view().replaceChildren(h("div", { class: "grid-detail" }, listCard, detailCard));
    drawList();
    drawDetail();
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
          : empty("No batches at risk of expiry. 🎉"));
    };
    draw();
    view().replaceChildren(
      h("section", { class: "kpis", "aria-label": "Expiry summary" },
        h("div", { class: "card kpi medium" }, h("span", { class: "kpi-value" }, fmtMoney(totalValue)), h("span", { class: "kpi-label" }, "Value that will expire unused"), h("span", { class: "muted small" }, "Based on FEFO dispensing at forecast demand")),
        h("div", { class: "card kpi info" }, h("span", { class: "kpi-value" }, fmtNum(wasted.filter((r) => r.action === "REDISTRIBUTE").length)), h("span", { class: "kpi-label" }, "Batches to redistribute"), h("a", { class: "small", href: "#redistribution" }, "See proposed transfers →"))),
      container);
  }

  // --------------------------------------------------------- redistribution
  async function renderRedistribution() {
    const transfers = await api(scoped("/api/redistribution"));
    let mode = "PENDING_APPROVAL";
    const grid = h("div", { class: "transfer-grid" });
    const toolbar = h("div", { class: "toolbar" });

    const draw = () => {
      const pending = transfers.filter((t) => t.status === "PENDING_APPROVAL").length;
      toolbar.replaceChildren(segmented("Show", [["PENDING_APPROVAL", `Pending (${pending})`], ["ALL", `All (${transfers.length})`]], mode, (v) => { mode = v; draw(); }));
      const rows = transfers.filter((t) => mode === "ALL" || t.status === mode);
      grid.replaceChildren(...(rows.length ? rows.map(transferCard) : [empty(mode === "ALL" ? "No transfers needed: no facility in range has both a shortage and a matching surplus." : "All proposals have been reviewed.")]));
      setBadge("redistribution", pending || "");
    };

    const transferCard = (t) => {
      const unit = unitOf(t.medicine_id);
      const decide = async (approve, btn) => {
        btn.disabled = true;
        try {
          const updated = await api(`/api/transfers/${encodeURIComponent(t.id)}/decision`, { method: "POST", body: JSON.stringify({ approve }) });
          Object.assign(t, updated);
          state.cache.clear();
          toast(`${t.id} ${approve ? "approved — dispatch note generated" : "rejected"}`);
          draw();
        } catch (err) {
          btn.disabled = false;
          toast(err.message);
        }
      };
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
        h("p", { class: "muted small" }, `Batches: ${t.batch_ids.join(", ")}`),
        t.status === "PENDING_APPROVAL" ? h("div", { class: "actions" },
          h("button", { type: "button", class: "btn primary", onclick: (e) => decide(true, e.currentTarget) }, "Approve transfer"),
          h("button", { type: "button", class: "btn", onclick: (e) => decide(false, e.currentTarget) }, "Reject")) : null);
    };

    view().replaceChildren(
      h("p", { class: "muted" }, "Each proposal keeps the donor's own safety stock, moves earliest-expiring batches first and respects distance and cold-chain limits. Nothing moves until authorised staff approve."),
      toolbar, grid);
    draw();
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

    view().replaceChildren(
      h("section", { class: "kpis", "aria-label": "Procurement summary" },
        h("div", { class: "card kpi info" }, h("span", { class: "kpi-value" }, fmtMoney(total)), h("span", { class: "kpi-label" }, "Total recommended spend"), h("span", { class: "muted small" }, `${plans.length} purchase lines`)),
        h("div", { class: "card kpi critical" }, h("span", { class: "kpi-value" }, fmtNum(byUrgency("CRITICAL").length)), h("span", { class: "kpi-label" }, "Order today"), h("span", { class: "muted small" }, "Stock won't last the supplier lead time")),
        h("div", { class: "card kpi high" }, h("span", { class: "kpi-value" }, fmtNum(byUrgency("HIGH").length + byUrgency("MEDIUM").length)), h("span", { class: "kpi-label" }, "Order this week"), h("span", { class: "muted small" }, "At or near reorder point"))),
      card("Purchase recommendations", "Quantities already net of proposed transfers",
        h("div", { class: "toolbar" }, h("button", { type: "button", class: "btn", onclick: exportCsv, disabled: !plans.length }, "Download CSV")),
        plans.length ? table("Purchase recommendations", [["Medicine / facility"], ["Order qty", "num"], ["Order by"], ["Est. cost", "num"], ["Urgency"], ["Why"]],
          plans.map((p) => h("tr", {},
            h("td", {}, h("strong", {}, medName(p.medicine_id)), h("div", { class: "muted small" }, facName(p.facility_id))),
            h("td", { class: "num" }, `${fmtNum(p.quantity)} ${unitOf(p.medicine_id)}s`),
            h("td", {}, fmtDate(p.order_by)),
            h("td", { class: "num" }, fmtMoney(p.estimated_cost)),
            h("td", {}, pill(p.urgency)),
            h("td", { class: "small" }, p.reason))))
          : empty("No purchases needed right now.")));
  }

  // -------------------------------------------------------------- assistant
  const chatHistory = [];
  function renderAssistant() {
    const log = h("ol", { class: "chat-log", "aria-live": "polite", "aria-label": "Conversation" });
    const input = h("input", { id: "ask", type: "text", maxlength: "500", autocomplete: "off", placeholder: "e.g. Which medicines will run out this week?", required: true });
    const send = h("button", { type: "submit", class: "btn primary" }, "Ask");

    const addMessage = (role, text, source) => {
      chatHistory.push({ role, text, source });
      log.append(h("li", { class: `msg ${role}` },
        h("span", { class: "visually-hidden" }, role === "user" ? "You said: " : "MediFlow replied: "),
        text,
        source ? h("span", { class: "src" }, source === "groq" ? "Answered by Groq LLM from live analytics" : "Answered by the offline analytics engine") : null));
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
    for (const m of chatHistory) {
      log.append(h("li", { class: `msg ${m.role}` }, m.text, m.source ? h("span", { class: "src" }, m.source === "groq" ? "Answered by Groq LLM" : "Answered by the offline analytics engine") : null));
    }
    if (!chatHistory.length) {
      log.append(h("li", { class: "msg bot" }, `Hi! I can explain shortages, expiry risks, transfers and orders${state.facilityId ? " for " + facName(state.facilityId) : " across all facilities"}. Try a suggestion below.`));
    }
    view().replaceChildren(card("Ask MediFlow", "Answers are grounded only in the platform's computed analytics",
      h("div", { class: "chat" },
        h("div", { class: "suggestions", role: "group", "aria-label": "Suggested questions" },
          suggestions.map((s) => h("button", { type: "button", class: "suggestion", onclick: () => ask(s) }, s))),
        log,
        h("form", { class: "chat-form", onsubmit: (e) => { e.preventDefault(); ask(input.value); } },
          h("label", { class: "visually-hidden", for: "ask" }, "Your question"), input, send))));
  }

  // ----------------------------------------------------------------- shell
  function setBadge(name, value) {
    const el = document.querySelector(`[data-badge="${name}"]`);
    if (el) {
      el.textContent = value ? String(value) : "";
      el.setAttribute("aria-label", value ? `${value} need attention` : "");
    }
  }

  async function refreshBadges() {
    try {
      const [forecasts, expiry, transfers, plans] = await Promise.all([
        cached(scoped("/api/forecasts")), cached(scoped("/api/expiry")), cached(scoped("/api/redistribution")), cached(scoped("/api/procurement")),
      ]);
      const critical = forecasts.filter((f) => f.risk_level === "CRITICAL").length;
      setBadge("overview", critical);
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
      await def.render(params);
    } catch (err) {
      if (token === renderToken) view().replaceChildren(h("div", { class: "card empty", role: "alert" }, `Could not load data: ${err.message}`));
    } finally {
      if (token === renderToken) view().setAttribute("aria-busy", "false");
    }
  }

  async function init() {
    const [facilities, medicines, health, dash] = await Promise.all([
      api("/api/facilities"), api("/api/medicines"), api("/api/health"), api("/api/dashboard"),
    ]);
    facilities.forEach((f) => state.facilities.set(f.id, f));
    medicines.forEach((m) => state.medicines.set(m.id, m));

    const select = $("#facility-select");
    for (const f of facilities) select.append(h("option", { value: f.id }, f.name));
    select.addEventListener("change", () => {
      state.facilityId = select.value;
      route();
      refreshBadges();
      toast(state.facilityId ? `Showing ${facName(state.facilityId)}` : "Showing all facilities");
    });

    $("#asof-chip").textContent = `Data as of ${fmtDate(dash.as_of)}`;
    const ai = $("#ai-chip");
    ai.textContent = health.llm_enabled ? "AI: Groq LLM + analytics" : "AI: offline analytics engine";
    ai.classList.add("ok");

    // Move focus to the page heading after navigation (screen-reader & keyboard friendly).
    window.addEventListener("hashchange", () => { route().then(() => $("#page-title").focus()); });
    await route();
    refreshBadges();
  }

  document.addEventListener("DOMContentLoaded", () => {
    init().catch((err) => {
      view().replaceChildren(h("div", { class: "card empty", role: "alert" }, `MediFlow could not start: ${err.message}`));
    });
  });
})();
