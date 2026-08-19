/* Smart Job Ingestion — dashboard behaviour.
 *
 * The page works without this file: filters are a normal GET form and the first
 * page of jobs is server-rendered. This script upgrades it into an app shell —
 * no-reload filtering, inline SVG charts, a job preview drawer, a command
 * palette and toasts.
 *
 * Structure:
 *   utils · theme · toasts · charts · jobs · ingestion · drawer · palette · nav
 *
 * Everything from the API is inserted with textContent, never innerHTML, so a
 * job title containing markup is displayed rather than executed.
 */

(function () {
  "use strict";

  var SVG_NS = "http://www.w3.org/2000/svg";

  var state = {
    page: 1,
    view: "grid",
    jobs: [],          // jobs currently rendered, reused by drawer + palette
    stats: null,
    firstLoad: true
  };

  var el = {
    form: document.getElementById("filter-form"),
    q: document.getElementById("filter-q"),
    location: document.getElementById("filter-location"),
    source: document.getElementById("filter-source"),
    jobType: document.getElementById("filter-job-type"),
    sort: document.getElementById("sort"),
    reset: document.getElementById("reset-filters"),
    chips: document.getElementById("active-filters"),
    grid: document.getElementById("job-grid"),
    count: document.getElementById("result-count"),
    pagination: document.getElementById("pagination"),
    ingestBtn: document.getElementById("run-ingestion"),
    ingestResult: document.getElementById("ingest-result"),
    runsBody: document.getElementById("runs-table-body"),
    topCompanies: document.getElementById("top-companies"),
    toasts: document.getElementById("toast-stack"),
    drawer: document.getElementById("job-drawer"),
    drawerScrim: document.getElementById("drawer-scrim"),
    paletteScrim: document.getElementById("palette-scrim"),
    paletteInput: document.getElementById("palette-input"),
    paletteResults: document.getElementById("palette-results"),
    paletteTrigger: document.getElementById("palette-trigger"),
    themeToggle: document.getElementById("theme-toggle"),
    sidebar: document.getElementById("sidebar"),
    sidebarScrim: document.getElementById("sidebar-scrim"),
    menuBtn: document.getElementById("menu-btn"),
    sidebarClose: document.getElementById("sidebar-close"),
    statTotal: document.getElementById("stat-total"),
    statSources: document.getElementById("stat-sources"),
    statSourcesHint: document.getElementById("stat-sources-hint"),
    statLast: document.getElementById("stat-last"),
    statLastHint: document.getElementById("stat-last-hint"),
    statStatus: document.getElementById("stat-status"),
    statStatusHint: document.getElementById("stat-status-hint"),
    sourceStatus: document.getElementById("source-status")
  };

  /* ------------------------------------------------------------------ utils */

  function node(tag, className, text) {
    var n = document.createElement(tag);
    if (className) { n.className = className; }
    if (text !== undefined && text !== null) { n.textContent = String(text); }
    return n;
  }

  function svgNode(tag, attrs) {
    var n = document.createElementNS(SVG_NS, tag);
    for (var key in attrs) {
      if (Object.prototype.hasOwnProperty.call(attrs, key)) {
        n.setAttribute(key, attrs[key]);
      }
    }
    return n;
  }

  function token(name) {
    // Chart colours come from the same CSS variables as the rest of the UI, so
    // switching theme repaints charts and chips consistently.
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function debounce(fn, wait) {
    var timer;
    return function () {
      var args = arguments, self = this;
      clearTimeout(timer);
      timer = setTimeout(function () { fn.apply(self, args); }, wait);
    };
  }

  function formatDate(iso) {
    if (!iso) { return "Date unknown"; }
    var d = new Date(iso);
    if (isNaN(d.getTime())) { return "Date unknown"; }
    return d.toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" });
  }

  function formatDay(iso) {
    var d = new Date(iso);
    return isNaN(d.getTime()) ? iso : d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
  }

  function formatTime(iso) {
    var d = new Date(iso);
    return isNaN(d.getTime()) ? "—" : d.toLocaleString(undefined, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
  }

  // Eight accent hues, addressed by token name. A tag is hashed to one of them,
  // so "Python" is the same colour on every card, in the drawer, and after a
  // reload — the colour identifies the tag, not its position in a list.
  var TAG_HUES = ["violet", "cyan", "teal", "magenta", "amber", "lime", "blue", "rose"];

  function hueForTag(text) {
    var hash = 0;
    for (var i = 0; i < text.length; i++) {
      hash = ((hash << 5) - hash + text.charCodeAt(i)) | 0;
    }
    return TAG_HUES[Math.abs(hash) % TAG_HUES.length];
  }

  function paintTags(root) {
    (root || document).querySelectorAll(".tag-row li").forEach(function (tag) {
      var hue = hueForTag(tag.textContent.trim().toLowerCase());
      tag.style.setProperty("--tag", "var(--hue-" + hue + ")");
      tag.style.setProperty("--tag-soft", "var(--hue-" + hue + "-soft)");
    });
  }

  function csrfToken() {
    var input = document.querySelector("#csrf-holder input[name=csrfmiddlewaretoken]");
    return input ? input.value : "";
  }

  /* ------------------------------------------------------------------ theme */

  function applyTheme(value) {
    document.documentElement.setAttribute("data-theme", value);
    try { localStorage.setItem("sji-theme", value); } catch (e) { /* private mode */ }
    // Charts hold resolved colours, so they must be rebuilt for the new tokens.
    renderCharts();
  }

  function currentTheme() {
    var explicit = document.documentElement.getAttribute("data-theme");
    if (explicit === "dark" || explicit === "light") { return explicit; }
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  if (el.themeToggle) {
    el.themeToggle.addEventListener("click", function () {
      applyTheme(currentTheme() === "dark" ? "light" : "dark");
    });
  }

  /* ----------------------------------------------------------------- toasts */

  function toast(kind, title, message) {
    if (!el.toasts) { return; }
    var box = node("div", "toast is-" + kind);
    box.appendChild(node("div", null, "")).appendChild(node("strong", null, title));
    if (message) { box.lastChild.appendChild(node("p", null, message)); }
    el.toasts.appendChild(box);
    setTimeout(function () {
      box.style.opacity = "0";
      setTimeout(function () { box.remove(); }, 200);
    }, 5200);
  }

  /* ----------------------------------------------------------------- charts */

  var tip = node("div", "chart-tip");
  document.body.appendChild(tip);

  function showTip(evt, title, rows) {
    tip.innerHTML = "";
    tip.appendChild(node("strong", null, title));
    var list = node("ul");
    rows.forEach(function (row) {
      var li = node("li");
      if (row.color) {
        var sw = node("span", "legend-swatch");
        sw.style.background = row.color;
        li.appendChild(sw);
      }
      li.appendChild(node("span", null, row.label));
      li.appendChild(node("span", "tip-val", row.value));
      list.appendChild(li);
    });
    tip.appendChild(list);
    tip.classList.add("is-on");
    var pad = 14;
    var x = Math.min(evt.clientX + pad, window.innerWidth - tip.offsetWidth - 8);
    var y = Math.min(evt.clientY + pad, window.innerHeight - tip.offsetHeight - 8);
    tip.style.left = Math.max(8, x) + "px";
    tip.style.top = Math.max(8, y) + "px";
  }

  function hideTip() { tip.classList.remove("is-on"); }

  function niceMax(value) {
    if (value <= 5) { return 5; }
    var magnitude = Math.pow(10, Math.floor(Math.log10(value)));
    return Math.ceil(value / magnitude) * magnitude;
  }

  /** Vertical/horizontal gradient of one hue, faded away from the data end.
   *  The hue itself is unchanged — only its opacity varies — so the validated
   *  contrast and CVD separation still hold at the mark's solid end. */
  function gradientFor(svg, id, color, horizontal) {
    var defs = svg.querySelector("defs") || svg.insertBefore(svgNode("defs", {}), svg.firstChild);
    var grad = svgNode("linearGradient", {
      id: id, x1: "0", y1: horizontal ? "0" : "0",
      x2: horizontal ? "1" : "0", y2: horizontal ? "0" : "1"
    });
    grad.appendChild(svgNode("stop", { offset: "0%", "stop-color": color, "stop-opacity": "1" }));
    grad.appendChild(svgNode("stop", { offset: "100%", "stop-color": color, "stop-opacity": ".72" }));
    defs.appendChild(grad);
    return "url(#" + id + ")";
  }

  function chartHost(id) {
    var host = document.getElementById(id);
    if (!host) { return null; }
    host.innerHTML = "";
    return host;
  }

  function emptyChart(host, message) {
    host.appendChild(node("p", "chart-empty", message));
  }

  /** Rounded rect path; only the "data end" (the end away from the baseline)
   *  is rounded, per the mark spec. */
  function barPath(x, y, w, h, r, roundTop) {
    if (h <= 0) { return ""; }
    var radius = Math.min(r, h, w / 2);
    if (!roundTop || radius <= 0) {
      return "M" + x + "," + y + "h" + w + "v" + h + "h" + (-w) + "Z";
    }
    return "M" + x + "," + (y + h) +
           "V" + (y + radius) +
           "a" + radius + "," + radius + " 0 0 1 " + radius + "," + (-radius) +
           "h" + (w - 2 * radius) +
           "a" + radius + "," + radius + " 0 0 1 " + radius + "," + radius +
           "V" + (y + h) + "Z";
  }

  /* Chart 1 — jobs over time. One series, so no legend: the title names it. */
  function renderTimeline() {
    var host = chartHost("chart-timeline");
    if (!host || !state.stats || !state.stats.analytics) { return; }
    var data = state.stats.analytics.timeline || [];
    if (!data.length || data.every(function (d) { return !d.count; })) {
      emptyChart(host, "No dated listings in the last 14 days yet.");
      buildTable("chart-timeline-table", ["Date", "Jobs"], data.map(function (d) { return [formatDay(d.date), d.count]; }));
      return;
    }

    var w = host.clientWidth || 600, h = parseInt(host.dataset.height, 10) || 210;
    var m = { t: 14, r: 14, b: 22, l: 34 };
    var iw = Math.max(10, w - m.l - m.r), ih = Math.max(10, h - m.t - m.b);
    var max = niceMax(Math.max.apply(null, data.map(function (d) { return d.count; })));
    var stepX = data.length > 1 ? iw / (data.length - 1) : 0;
    var accent = token("--series-1");

    var svg = svgNode("svg", { width: w, height: h, viewBox: "0 0 " + w + " " + h, role: "img" });
    svg.appendChild(svgNode("title", {})).textContent = "Job postings per day over the last 14 days";

    var gradId = "spark-fill";
    var defs = svgNode("defs", {});
    var grad = svgNode("linearGradient", { id: gradId, x1: "0", y1: "0", x2: "0", y2: "1" });
    var s1 = svgNode("stop", { offset: "0%", "stop-color": accent, "stop-opacity": ".28" });
    var s2 = svgNode("stop", { offset: "100%", "stop-color": accent, "stop-opacity": "0" });
    grad.appendChild(s1); grad.appendChild(s2); defs.appendChild(grad); svg.appendChild(defs);

    // Recessive gridlines: solid, one hairline, never dashed.
    for (var t = 0; t <= 2; t++) {
      var value = (max / 2) * t;
      var y = m.t + ih - (value / max) * ih;
      svg.appendChild(svgNode("line", { x1: m.l, y1: y, x2: m.l + iw, y2: y, class: "grid-line" }));
      var lab = svgNode("text", { x: m.l - 7, y: y + 3, class: "axis-label", "text-anchor": "end" });
      lab.textContent = Math.round(value);
      svg.appendChild(lab);
    }

    var points = data.map(function (d, i) {
      return { x: m.l + i * stepX, y: m.t + ih - (d.count / max) * ih, d: d };
    });
    var line = points.map(function (p, i) { return (i ? "L" : "M") + p.x.toFixed(1) + "," + p.y.toFixed(1); }).join("");
    svg.appendChild(svgNode("path", {
      d: line + "L" + (m.l + iw) + "," + (m.t + ih) + "L" + m.l + "," + (m.t + ih) + "Z",
      fill: "url(#" + gradId + ")"
    }));
    svg.appendChild(svgNode("path", {
      d: line, fill: "none", stroke: accent, "stroke-width": "2",
      "stroke-linejoin": "round", "stroke-linecap": "round"
    }));

    // x labels: first, middle, last only — a label per day collides at 390px.
    [0, Math.floor(data.length / 2), data.length - 1].forEach(function (i, n) {
      var lab = svgNode("text", {
        x: points[i].x, y: h - 5, class: "axis-label",
        "text-anchor": n === 0 ? "start" : (n === 2 ? "end" : "middle")
      });
      lab.textContent = formatDay(data[i].date);
      svg.appendChild(lab);
    });

    var marker = svgNode("circle", { r: 4.5, fill: accent, stroke: token("--surface"), "stroke-width": "2", opacity: "0" });
    var crosshair = svgNode("line", { class: "grid-line", y1: m.t, y2: m.t + ih, opacity: "0" });
    svg.appendChild(crosshair); svg.appendChild(marker);

    // Hit targets are full-height columns, never the 4px dot itself.
    points.forEach(function (p) {
      var hit = svgNode("rect", {
        x: p.x - stepX / 2, y: m.t, width: Math.max(stepX, 12), height: ih, fill: "transparent"
      });
      hit.addEventListener("mousemove", function (evt) {
        marker.setAttribute("cx", p.x); marker.setAttribute("cy", p.y); marker.setAttribute("opacity", "1");
        crosshair.setAttribute("x1", p.x); crosshair.setAttribute("x2", p.x); crosshair.setAttribute("opacity", "1");
        showTip(evt, formatDay(p.d.date), [{ label: "Jobs posted", value: p.d.count, color: accent }]);
      });
      hit.addEventListener("mouseleave", function () {
        marker.setAttribute("opacity", "0"); crosshair.setAttribute("opacity", "0"); hideTip();
      });
      svg.appendChild(hit);
    });

    host.appendChild(svg);
    buildTable("chart-timeline-table", ["Date", "Jobs"], data.map(function (d) { return [formatDay(d.date), d.count]; }));
  }

  /* Chart 2 — ingestion runs, stacked. Three series, so a legend is required;
     totals are direct-labelled because two of the fills sit below 3:1 contrast
     on the light surface (the relief rule). */
  function renderRuns() {
    var host = chartHost("chart-runs");
    if (!host || !state.stats || !state.stats.analytics) { return; }
    var data = state.stats.analytics.history || [];
    var series = [
      { key: "inserted", label: "Inserted", color: token("--series-3") },
      { key: "updated", label: "Updated", color: token("--series-1") },
      { key: "skipped", label: "Skipped", color: token("--series-4") }
    ];

    if (!data.length) {
      emptyChart(host, "No ingestion runs recorded yet.");
      return;
    }

    var w = host.clientWidth || 320, h = parseInt(host.dataset.height, 10) || 200;
    var m = { t: 20, r: 8, b: 22, l: 30 };
    var iw = Math.max(10, w - m.l - m.r), ih = Math.max(10, h - m.t - m.b);
    var totals = data.map(function (d) { return d.inserted + d.updated + d.skipped; });
    var max = niceMax(Math.max.apply(null, totals) || 1);
    var band = iw / data.length;
    var barW = Math.min(34, Math.max(10, band * 0.55));
    var surface = token("--surface");

    var svg = svgNode("svg", { width: w, height: h, viewBox: "0 0 " + w + " " + h, role: "img" });
    svg.appendChild(svgNode("title", {})).textContent = "Rows written per ingestion run";

    for (var t = 0; t <= 2; t++) {
      var value = (max / 2) * t;
      var y = m.t + ih - (value / max) * ih;
      svg.appendChild(svgNode("line", { x1: m.l, y1: y, x2: m.l + iw, y2: y, class: "grid-line" }));
      var lab = svgNode("text", { x: m.l - 6, y: y + 3, class: "axis-label", "text-anchor": "end" });
      lab.textContent = Math.round(value);
      svg.appendChild(lab);
    }

    data.forEach(function (run, i) {
      var x = m.l + band * i + (band - barW) / 2;
      var cursor = m.t + ih;
      var total = totals[i];

      series.forEach(function (s, si) {
        var value = run[s.key] || 0;
        if (!value) { return; }
        var segH = (value / max) * ih;
        // 2px surface gap between stacked segments instead of a stroke.
        var gap = si === 0 ? 0 : 2;
        var top = cursor - segH;
        var isTop = series.slice(si + 1).every(function (rest) { return !run[rest.key]; });
        var path = svgNode("path", {
          d: barPath(x, top, barW, Math.max(1, segH - gap), 4, isTop),
          fill: gradientFor(svg, "runs-" + s.key, s.color, false)
        });
        svg.appendChild(path);
        cursor = top;
      });

      var label = svgNode("text", { x: x + barW / 2, y: m.t + ih - (total / max) * ih - 6, class: "value-label", "text-anchor": "middle" });
      label.textContent = total;
      svg.appendChild(label);

      if (run.fallback_used) {
        var flag = svgNode("circle", { cx: x + barW / 2, cy: h - 12, r: 3, fill: token("--warn") });
        svg.appendChild(flag);
      }

      var hit = svgNode("rect", { x: m.l + band * i, y: m.t, width: band, height: ih, fill: "transparent" });
      hit.addEventListener("mousemove", function (evt) {
        showTip(evt, formatTime(run.started_at), series.map(function (s) {
          return { label: s.label, value: run[s.key] || 0, color: s.color };
        }).concat([{ label: "Source", value: run.source_used + (run.fallback_used ? " (fallback)" : "") }]));
      });
      hit.addEventListener("mouseleave", hideTip);
      svg.appendChild(hit);
    });

    host.appendChild(svg);

    var legend = node("ul", "chart-legend");
    series.forEach(function (s) {
      var li = node("li");
      var sw = node("span", "legend-swatch");
      sw.style.background = s.color;
      li.appendChild(sw);
      li.appendChild(node("span", null, s.label));
      legend.appendChild(li);
    });
    host.appendChild(legend);

    buildTable("chart-runs-table",
      ["Run", "Inserted", "Updated", "Skipped"],
      data.map(function (d) { return [formatTime(d.started_at), d.inserted, d.updated, d.skipped]; }));
  }

  /* Chart 3 — jobs by source. Horizontal bars (not a two-slice pie), coloured
     by the source entity so the colour matches the chips on every job card. */
  function renderSources() {
    var host = chartHost("chart-sources");
    if (!host || !state.stats) { return; }
    var data = state.stats.sources || [];
    if (!data.length) {
      emptyChart(host, "No jobs stored yet.");
      return;
    }

    // Source colours are fixed per source, validated all-pairs in both themes,
    // and identical to the chips on the job cards.
    var colors = {
      arbeitnow: token("--series-1"),
      remotive: token("--series-2"),
      greenhouse: token("--series-3")
    };
    var fallbacks = [token("--series-3"), token("--series-4")];
    var w = host.clientWidth || 320;
    var rowH = 34, pad = 6;
    var h = Math.max(60, data.length * rowH + pad);
    var labelW = 82, valueW = 44;
    var iw = Math.max(20, w - labelW - valueW);
    var max = Math.max.apply(null, data.map(function (d) { return d.count; })) || 1;

    var svg = svgNode("svg", { width: w, height: h, viewBox: "0 0 " + w + " " + h, role: "img" });
    svg.appendChild(svgNode("title", {})).textContent = "Stored jobs per source";

    data.forEach(function (row, i) {
      var y = i * rowH + pad;
      var barH = 14;
      var color = colors[row.value] || fallbacks[i % fallbacks.length];
      var width = Math.max(2, (row.count / max) * iw);

      var name = svgNode("text", { x: 0, y: y + barH, class: "axis-label" });
      name.textContent = row.label;
      svg.appendChild(name);

      svg.appendChild(svgNode("rect", {
        x: labelW, y: y + barH - 11, width: iw, height: barH - 2, rx: 4, fill: token("--surface-2")
      }));
      svg.appendChild(svgNode("rect", {
        x: labelW, y: y + barH - 11, width: width, height: barH - 2, rx: 4,
        fill: gradientFor(svg, "src-" + row.value, color, true)
      }));

      var value = svgNode("text", { x: labelW + iw + 8, y: y + barH, class: "value-label" });
      value.textContent = row.count;
      svg.appendChild(value);

      var hit = svgNode("rect", { x: 0, y: y, width: w, height: rowH, fill: "transparent" });
      hit.addEventListener("mousemove", function (evt) {
        var share = Math.round(row.count * 100 / (state.stats.total_jobs || 1));
        showTip(evt, row.label, [
          { label: "Jobs", value: row.count, color: color },
          { label: "Share", value: share + "%" }
        ]);
      });
      hit.addEventListener("mouseleave", hideTip);
      svg.appendChild(hit);
    });

    host.appendChild(svg);
    buildTable("chart-sources-table", ["Source", "Jobs"], data.map(function (d) { return [d.label, d.count]; }));
  }

  /** Table view behind every chart — the accessible alternative to colour. */
  function buildTable(id, headers, rows) {
    var host = document.getElementById(id);
    if (!host) { return; }
    host.innerHTML = "";
    var table = node("table");
    var thead = node("thead");
    var hr = node("tr");
    headers.forEach(function (headText, i) {
      hr.appendChild(node("th", i ? "num" : null, headText));
    });
    thead.appendChild(hr);
    table.appendChild(thead);
    var tbody = node("tbody");
    rows.forEach(function (row) {
      var tr = node("tr");
      row.forEach(function (cell, i) { tr.appendChild(node("td", i ? "num" : null, cell)); });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    host.appendChild(table);
  }

  document.querySelectorAll("[data-table-toggle]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var chart = document.getElementById(btn.dataset.tableToggle);
      var table = document.getElementById(btn.dataset.tableToggle + "-table");
      if (!chart || !table) { return; }
      var showTable = table.hidden;
      table.hidden = !showTable;
      chart.hidden = showTable;
      btn.classList.toggle("is-on", showTable);
      btn.textContent = showTable ? "Chart" : "Table";
    });
  });

  function renderCharts() {
    renderTimeline();
    renderRuns();
    renderSources();
  }

  window.addEventListener("resize", debounce(renderCharts, 200));

  /* ------------------------------------------------------------------- jobs */

  function currentQuery() {
    var params = new URLSearchParams();
    if (el.q && el.q.value.trim()) { params.set("q", el.q.value.trim()); }
    if (el.location && el.location.value.trim()) { params.set("location", el.location.value.trim()); }
    if (el.source && el.source.value) { params.set("source", el.source.value); }
    if (el.jobType && el.jobType.value) { params.set("job_type", el.jobType.value); }
    if (el.sort && el.sort.value === "oldest") { params.set("sort", "oldest"); }
    if (state.page > 1) { params.set("page", String(state.page)); }
    return params;
  }

  function jobCard(job) {
    var card = node("article", "job-card");
    card.dataset.jobId = job.id;

    var top = node("div", "job-card-top");
    var title = node("h3", "job-title");
    var link = node("a", null, job.title);
    link.href = job.detail_url;
    title.appendChild(link);
    top.appendChild(title);
    top.appendChild(node("span", "source-chip source-" + job.source, job.source_label));
    card.appendChild(top);

    card.appendChild(node("p", "job-company", job.company));

    var meta = node("ul", "job-meta");
    if (job.location) { meta.appendChild(node("li", null, job.location)); }
    if (job.job_type) { meta.appendChild(node("li", null, job.job_type)); }
    meta.appendChild(node("li", null, formatDate(job.posted_at)));
    card.appendChild(meta);

    if (job.tags && job.tags.length) {
      var tags = node("ul", "tag-row");
      job.tags.slice(0, 4).forEach(function (tag) { tags.appendChild(node("li", null, tag)); });
      card.appendChild(tags);
    }

    var actions = node("div", "job-actions");
    var view = node("a", "btn btn-small", "View Job");
    view.href = job.detail_url;
    actions.appendChild(view);
    card.appendChild(actions);
    return card;
  }

  function renderJobs(data) {
    state.jobs = data.results;
    el.grid.innerHTML = "";

    if (!data.results.length) {
      var empty = node("div", "empty-state");
      empty.appendChild(node("p", null, "No jobs match these filters."));
      empty.appendChild(node("p", null, "Try clearing the search, or run ingestion to load more listings."));
      el.grid.appendChild(empty);
    }

    data.results.forEach(function (job) { el.grid.appendChild(jobCard(job)); });
    paintTags(el.grid);
    el.count.textContent = data.pagination.total;
    renderPagination(data.pagination);
    renderChips(data.filters);
  }

  function renderPagination(pagination) {
    el.pagination.innerHTML = "";
    if (pagination.pages <= 1) { return; }

    var prev = node("button", "btn btn-ghost", "Previous");
    prev.type = "button";
    prev.disabled = !pagination.has_previous;
    prev.addEventListener("click", function () { goToPage(pagination.page - 1); });

    var next = node("button", "btn btn-ghost", "Next");
    next.type = "button";
    next.disabled = !pagination.has_next;
    next.addEventListener("click", function () { goToPage(pagination.page + 1); });

    el.pagination.appendChild(prev);
    el.pagination.appendChild(node("span", "page-info", "Page " + pagination.page + " of " + pagination.pages));
    el.pagination.appendChild(next);
  }

  /** Active filters as removable chips — otherwise "0 results" with a stale
   *  filter three fields away looks like a broken page. */
  function renderChips(filters) {
    if (!el.chips) { return; }
    var labels = { q: "Search", location: "Location", source: "Source", job_type: "Type" };
    var fields = { q: el.q, location: el.location, source: el.source, job_type: el.jobType };
    el.chips.innerHTML = "";
    var any = false;

    Object.keys(labels).forEach(function (key) {
      var value = filters[key];
      if (!value) { return; }
      any = true;
      var chip = node("span", "chip", labels[key] + ": " + value);
      var close = node("button", null);
      close.type = "button";
      close.setAttribute("aria-label", "Remove " + labels[key] + " filter");
      var x = svgNode("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "2.5", "stroke-linecap": "round" });
      x.appendChild(svgNode("path", { d: "M18 6 6 18M6 6l12 12" }));
      close.appendChild(x);
      close.addEventListener("click", function () {
        if (fields[key]) { fields[key].value = ""; }
        state.page = 1;
        fetchJobs();
      });
      chip.appendChild(close);
      el.chips.appendChild(chip);
    });

    el.chips.hidden = !any;
  }

  function showSkeletons() {
    el.grid.innerHTML = "";
    for (var i = 0; i < 6; i++) { el.grid.appendChild(node("div", "skeleton-card")); }
  }

  function fetchJobs() {
    var params = currentQuery();
    // Skeletons on first paint only; a refetch dims the existing grid instead
    // of flashing placeholders over content the user is already reading.
    if (state.firstLoad) { showSkeletons(); } else { el.grid.classList.add("is-loading"); }
    el.grid.setAttribute("aria-busy", "true");

    return fetch("/api/jobs/?" + params.toString(), { headers: { "Accept": "application/json" } })
      .then(function (response) {
        if (!response.ok) { throw new Error("server returned " + response.status); }
        return response.json();
      })
      .then(function (data) {
        renderJobs(data);
        var query = params.toString();
        window.history.replaceState({}, "", query ? "?" + query : window.location.pathname);
      })
      .catch(function (error) {
        el.grid.innerHTML = "";
        var box = node("div", "error-state");
        box.appendChild(node("p", null, "Could not load jobs: " + error.message));
        box.appendChild(node("p", null, "Check your connection, then try again."));
        el.grid.appendChild(box);
        el.pagination.innerHTML = "";
      })
      .then(function () {
        state.firstLoad = false;
        el.grid.classList.remove("is-loading");
        el.grid.removeAttribute("aria-busy");
      });
  }

  function goToPage(page) {
    state.page = Math.max(1, page);
    fetchJobs();
    document.getElementById("jobs").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  /* ------------------------------------------------------------------ stats */

  function countUp(el2, target) {
    if (!el2) { return; }
    var from = parseInt(el2.dataset.count || "0", 10);
    el2.dataset.count = String(target);
    var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduced || from === target) { el2.textContent = String(target); return; }
    var steps = 22, step = 0;
    var timer = setInterval(function () {
      step += 1;
      el2.textContent = String(Math.round(from + (target - from) * (step / steps)));
      if (step >= steps) { clearInterval(timer); el2.textContent = String(target); }
    }, 22);
  }

  function renderStats(stats) {
    if (!stats) { return; }
    state.stats = stats;

    countUp(el.statTotal, stats.total_jobs);
    countUp(el.statSources, stats.source_count);

    if (el.statSourcesHint) {
      el.statSourcesHint.textContent = stats.sources.length
        ? stats.sources.map(function (s) { return s.label + " " + s.count; }).join(" · ")
        : "no data yet";
    }

    var run = stats.last_run;
    if (run) {
      if (el.statLast) {
        // Local time, matching the runs table. The server renders UTC in the
        // initial HTML; this replaces it as soon as stats load, so the two
        // never disagree about when the last run happened.
        el.statLast.innerHTML = "";
        var when = run.started_at ? new Date(run.started_at) : null;
        if (!when || isNaN(when.getTime())) {
          el.statLast.textContent = "Never";
        } else {
          el.statLast.appendChild(document.createTextNode(
            when.toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" }) + " "));
          el.statLast.appendChild(node("span", "kpi-time",
            when.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })));
        }
      }
      if (el.statLastHint) {
        el.statLastHint.textContent = (run.source_used || "none") + " · " + run.ingestion_duration + "s";
      }
      if (el.statStatus) {
        var pill = node("span", "pill", "");
        if (!run.success) { pill.className = "pill pill-bad"; pill.textContent = "Failed"; }
        else if (run.fallback_used) { pill.className = "pill pill-warn"; pill.textContent = "Fallback"; }
        else { pill.className = "pill pill-ok"; pill.textContent = "Healthy"; }
        el.statStatus.innerHTML = "";
        el.statStatus.appendChild(pill);
      }
      if (el.statStatusHint && stats.run_count) {
        el.statStatusHint.textContent = stats.success_rate + "% of " + stats.run_count +
          " run" + (stats.run_count === 1 ? "" : "s") + " succeeded";
      }
      // The sidebar dot goes amber for whichever source last failed us.
      if (el.sourceStatus) {
        var primaryDot = el.sourceStatus.querySelector(".dot-primary");
        if (primaryDot) { primaryDot.classList.toggle("dot-down", !!run.fallback_used); }
      }
    }

    renderRunsTable(stats);
    renderTopCompanies(stats);
    renderCharts();
  }

  function renderRunsTable(stats) {
    if (!el.runsBody) { return; }
    var runs = (stats.analytics && stats.analytics.history ? stats.analytics.history.slice() : []).reverse();
    el.runsBody.innerHTML = "";
    if (!runs.length) {
      var tr = node("tr", "table-empty");
      var td = node("td", null, "No ingestion runs recorded yet.");
      td.colSpan = 8;
      tr.appendChild(td);
      el.runsBody.appendChild(tr);
      return;
    }
    runs.forEach(function (run) {
      var tr = node("tr");
      tr.appendChild(node("td", null, formatTime(run.started_at)));

      var sourceCell = node("td");
      sourceCell.appendChild(node("span", "source-chip source-" + run.source_used, run.source_used || "none"));
      tr.appendChild(sourceCell);

      var resultCell = node("td");
      var pill = node("span", "pill", "");
      if (!run.success) { pill.className = "pill pill-bad"; pill.textContent = "Failed"; }
      else if (run.fallback_used) { pill.className = "pill pill-warn"; pill.textContent = "Fallback"; }
      else { pill.className = "pill pill-ok"; pill.textContent = "OK"; }
      resultCell.appendChild(pill);
      tr.appendChild(resultCell);

      [run.inserted + run.updated + run.skipped, run.inserted, run.updated, run.skipped].forEach(function (value) {
        tr.appendChild(node("td", "num", value));
      });
      tr.appendChild(node("td", "num", run.duration + "s"));
      el.runsBody.appendChild(tr);
    });
  }

  function renderTopCompanies(stats) {
    if (!el.topCompanies || !stats.analytics) { return; }
    var rows = stats.analytics.top_companies || [];
    el.topCompanies.innerHTML = "";
    if (!rows.length) {
      el.topCompanies.appendChild(node("li", "rank-empty", "No jobs stored yet."));
      return;
    }
    rows.forEach(function (row, i) {
      var li = node("li");
      li.appendChild(node("span", "rank-index", i + 1));
      li.appendChild(node("span", "rank-name", row.company));
      li.appendChild(node("span", "rank-count", row.count));
      el.topCompanies.appendChild(li);
    });
  }

  function fetchStats() {
    return fetch("/api/stats/", { headers: { "Accept": "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(renderStats)
      .catch(function () { /* charts simply stay as rendered; not worth a toast */ });
  }

  /* -------------------------------------------------------------- ingestion */

  function runIngestion() {
    var btn = el.ingestBtn;
    if (!btn || btn.disabled) { return; }
    var label = btn.querySelector(".btn-label");

    btn.disabled = true;
    btn.classList.add("is-loading");
    if (label) { label.textContent = "Fetching latest jobs..."; }

    el.ingestResult.hidden = false;
    el.ingestResult.className = "result-card";
    el.ingestResult.innerHTML = "";
    el.ingestResult.appendChild(node("h3", "result-title", "Fetching latest jobs…"));
    el.ingestResult.appendChild(node("p", "card-sub", "Trying Arbeitnow. If it fails, retries run with backoff before falling back to Remotive."));
    var progress = node("div", "run-progress");
    progress.appendChild(node("span"));
    el.ingestResult.appendChild(progress);

    fetch("/api/ingest/", {
      method: "POST",
      headers: { "X-CSRFToken": csrfToken(), "Accept": "application/json" }
    })
      .then(function (response) {
        // 502 means every source failed; the body still carries the detail, so
        // parse it either way instead of throwing on status alone.
        return response.json().catch(function () {
          throw new Error("server returned " + response.status + " with an unreadable body");
        });
      })
      .then(function (result) {
        renderIngestResult(result);
        renderStats(result.stats);
        if (!result.success) {
          toast("bad", "Ingestion failed", "No source returned usable data.");
        } else if (result.fallback_used) {
          toast("warn", "Fallback used", "Arbeitnow was unavailable; served by Remotive.");
        } else {
          toast("ok", "Ingestion complete",
            result.jobs_inserted + " new, " + result.jobs_updated + " updated.");
        }
        state.page = 1;
        return fetchJobs();
      })
      .catch(function (error) {
        el.ingestResult.className = "result-card is-bad";
        el.ingestResult.innerHTML = "";
        el.ingestResult.appendChild(node("h3", "result-title", "✕ Ingestion request failed"));
        el.ingestResult.appendChild(node("p", "card-sub", error.message + " — the server may be restarting. Try again in a moment."));
        toast("bad", "Request failed", error.message);
      })
      .then(function () {
        btn.disabled = false;
        btn.classList.remove("is-loading");
        if (label) { label.textContent = "Run Ingestion"; }
      });
  }

  function renderIngestResult(result) {
    var panel = el.ingestResult;
    panel.innerHTML = "";
    panel.hidden = false;

    var headline;
    if (!result.success) {
      panel.className = "result-card is-bad";
      headline = "✕ Ingestion failed — no jobs were stored";
    } else if (result.fallback_used) {
      panel.className = "result-card is-warn";
      headline = "⚠ Primary source unavailable — fallback source used";
    } else {
      panel.className = "result-card is-ok";
      headline = "✓ Ingestion completed";
    }
    panel.appendChild(node("h3", "result-title", headline));

    var grid = node("dl", "result-grid");
    [
      ["Source used", result.source_used || "none"],
      ["Fallback", result.fallback_used ? "Yes (Remotive)" : "No"],
      ["Jobs fetched", result.jobs_fetched],
      ["Inserted", result.jobs_inserted],
      ["Updated", result.jobs_updated],
      ["Skipped", result.jobs_skipped],
      ["Duration", result.ingestion_duration + "s"]
    ].forEach(function (pair) {
      var box = node("div");
      box.appendChild(node("dt", null, pair[0]));
      box.appendChild(node("dd", null, pair[1]));
      grid.appendChild(box);
    });
    panel.appendChild(grid);

    if (result.errors && result.errors.length) {
      var errors = node("div", "result-errors");
      errors.appendChild(node("strong", null, result.success ? "Recovered from these errors:" : "Errors:"));
      var list = node("ul");
      result.errors.slice(0, 5).forEach(function (message) { list.appendChild(node("li", null, message)); });
      errors.appendChild(list);
      panel.appendChild(errors);
    }
  }

  /* ----------------------------------------------------------------- drawer */

  function openDrawer(jobId) {
    var job = state.jobs.filter(function (j) { return String(j.id) === String(jobId); })[0];
    if (!job || !el.drawer) { return; }

    el.drawer.innerHTML = "";
    var head = node("div", "drawer-head");
    var left = node("div");
    left.appendChild(node("span", "source-chip source-" + job.source, job.source_label));
    left.appendChild(node("h2", null, job.title));
    left.appendChild(node("p", "drawer-company", job.company));
    head.appendChild(left);

    var close = node("button", "drawer-close");
    close.type = "button";
    close.setAttribute("aria-label", "Close preview");
    var x = svgNode("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "2", "stroke-linecap": "round" });
    x.appendChild(svgNode("path", { d: "M18 6 6 18M6 6l12 12" }));
    close.appendChild(x);
    close.addEventListener("click", closeDrawer);
    head.appendChild(close);
    el.drawer.appendChild(head);

    var dl = node("dl");
    [["Location", job.location || "Not specified"],
     ["Job type", job.job_type || "Not specified"],
     ["Posted", formatDate(job.posted_at)],
     ["Source", job.source_label]].forEach(function (pair) {
      var wrap = node("div");
      wrap.appendChild(node("dt", null, pair[0]));
      wrap.appendChild(node("dd", null, pair[1]));
      dl.appendChild(wrap);
    });
    el.drawer.appendChild(dl);

    if (job.tags && job.tags.length) {
      var tags = node("ul", "tag-row");
      job.tags.forEach(function (tag) { tags.appendChild(node("li", null, tag)); });
      el.drawer.appendChild(tags);
    }

    if (job.description) {
      el.drawer.appendChild(node("p", "drawer-excerpt", job.description + "…"));
    }

    var actions = node("div", "drawer-actions");
    var full = node("a", "btn btn-primary", "Full details");
    full.href = job.detail_url;
    var original = node("a", "btn btn-ghost", "Original listing");
    original.href = job.job_url;
    original.target = "_blank";
    original.rel = "noopener";
    actions.appendChild(full);
    actions.appendChild(original);
    el.drawer.appendChild(actions);

    paintTags(el.drawer);
    el.drawer.hidden = false;
    el.drawerScrim.hidden = false;
    close.focus();
  }

  function closeDrawer() {
    if (el.drawer) { el.drawer.hidden = true; }
    if (el.drawerScrim) { el.drawerScrim.hidden = true; }
  }

  if (el.drawerScrim) { el.drawerScrim.addEventListener("click", closeDrawer); }

  // One delegated listener rather than one per card, so re-rendering the grid
  // never leaks handlers.
  el.grid.addEventListener("click", function (evt) {
    if (evt.target.closest("a")) { return; }   // real links still navigate
    var card = evt.target.closest(".job-card");
    if (card) { openDrawer(card.dataset.jobId); }
  });

  /* ------------------------------------------------------------ command palette */

  var paletteIndex = 0;

  var commands = [
    { label: "Run ingestion", hint: "fetch latest jobs", icon: "M21 12a9 9 0 1 1-3-6.7M21 3v6h-6", run: function () { closePalette(); runIngestion(); } },
    { label: "Toggle theme", hint: "light / dark", icon: "M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z", run: function () { applyTheme(currentTheme() === "dark" ? "light" : "dark"); } },
    { label: "Clear all filters", hint: "reset search", icon: "M18 6 6 18M6 6l12 12", run: function () { closePalette(); resetFilters(); } },
    { label: "Go to analytics", hint: "charts", icon: "M3 3v18h18M7 14l3-4 3 3 5-7", run: function () { closePalette(); jump("analytics"); } },
    { label: "Go to ingestion runs", hint: "history", icon: "M3 6h18M3 12h18M3 18h18", run: function () { closePalette(); jump("runs"); } },
    { label: "Open admin", hint: "Django admin", icon: "M12 2 4 6v6c0 5 3.4 8.6 8 10 4.6-1.4 8-5 8-10V6l-8-4Z", run: function () { window.location.href = "/admin/"; } }
  ];

  function jump(id) {
    var target = document.getElementById(id);
    if (target) { target.scrollIntoView({ behavior: "smooth", block: "start" }); }
  }

  function openPalette() {
    if (!el.paletteScrim) { return; }
    el.paletteScrim.hidden = false;
    el.paletteInput.value = "";
    renderPalette("");
    el.paletteInput.focus();
  }

  function closePalette() {
    if (el.paletteScrim) { el.paletteScrim.hidden = true; }
  }

  function renderPalette(query) {
    var lower = query.toLowerCase().trim();
    var matchedCommands = commands.filter(function (c) { return !lower || c.label.toLowerCase().indexOf(lower) !== -1; });
    var matchedJobs = !lower ? [] : state.jobs.filter(function (j) {
      return (j.title + " " + j.company).toLowerCase().indexOf(lower) !== -1;
    }).slice(0, 6);

    el.paletteResults.innerHTML = "";
    paletteIndex = 0;
    var items = [];

    if (matchedCommands.length) {
      el.paletteResults.appendChild(node("p", "palette-group", "Commands"));
      matchedCommands.forEach(function (cmd) {
        var btn = node("button", "palette-item");
        btn.type = "button";
        var icon = svgNode("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "2", "stroke-linecap": "round", "stroke-linejoin": "round" });
        icon.appendChild(svgNode("path", { d: cmd.icon }));
        btn.appendChild(icon);
        btn.appendChild(node("span", null, cmd.label));
        btn.appendChild(node("span", "item-sub", cmd.hint));
        btn.addEventListener("click", cmd.run);
        el.paletteResults.appendChild(btn);
        items.push(btn);
      });
    }

    if (matchedJobs.length) {
      el.paletteResults.appendChild(node("p", "palette-group", "Jobs on this page"));
      matchedJobs.forEach(function (job) {
        var btn = node("button", "palette-item");
        btn.type = "button";
        var icon = svgNode("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "2", "stroke-linecap": "round" });
        icon.appendChild(svgNode("rect", { x: "2", y: "7", width: "20", height: "14", rx: "2" }));
        btn.appendChild(icon);
        btn.appendChild(node("span", null, job.title));
        btn.appendChild(node("span", "item-sub", job.company));
        btn.addEventListener("click", function () { closePalette(); openDrawer(job.id); });
        el.paletteResults.appendChild(btn);
        items.push(btn);
      });
    }

    if (lower && !matchedJobs.length) {
      var search = node("button", "palette-item");
      search.type = "button";
      var sicon = svgNode("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "2", "stroke-linecap": "round" });
      sicon.appendChild(svgNode("circle", { cx: "11", cy: "11", r: "7" }));
      sicon.appendChild(svgNode("path", { d: "m20 20-3.5-3.5" }));
      search.appendChild(sicon);
      search.appendChild(node("span", null, 'Search all jobs for "' + query + '"'));
      search.addEventListener("click", function () {
        closePalette();
        if (el.q) { el.q.value = query; }
        state.page = 1;
        fetchJobs();
        jump("jobs");
      });
      el.paletteResults.appendChild(search);
      items.push(search);
    }

    if (!items.length) {
      el.paletteResults.appendChild(node("p", "palette-empty", "Nothing matches that."));
    }
    el.paletteItems = items;
    highlightPalette();
  }

  function highlightPalette() {
    (el.paletteItems || []).forEach(function (item, i) {
      item.classList.toggle("is-active", i === paletteIndex);
    });
  }

  if (el.paletteTrigger) { el.paletteTrigger.addEventListener("click", openPalette); }
  if (el.paletteInput) {
    el.paletteInput.addEventListener("input", function () { renderPalette(el.paletteInput.value); });
  }
  if (el.paletteScrim) {
    el.paletteScrim.addEventListener("click", function (evt) {
      if (evt.target === el.paletteScrim) { closePalette(); }
    });
  }

  document.addEventListener("keydown", function (evt) {
    if ((evt.ctrlKey || evt.metaKey) && evt.key.toLowerCase() === "k") {
      evt.preventDefault();
      el.paletteScrim && el.paletteScrim.hidden ? openPalette() : closePalette();
      return;
    }
    if (evt.key === "Escape") { closePalette(); closeDrawer(); closeSidebar(); return; }

    if (el.paletteScrim && !el.paletteScrim.hidden) {
      var items = el.paletteItems || [];
      if (evt.key === "ArrowDown") { evt.preventDefault(); paletteIndex = Math.min(paletteIndex + 1, items.length - 1); highlightPalette(); }
      if (evt.key === "ArrowUp") { evt.preventDefault(); paletteIndex = Math.max(paletteIndex - 1, 0); highlightPalette(); }
      if (evt.key === "Enter" && items[paletteIndex]) { evt.preventDefault(); items[paletteIndex].click(); }
      return;
    }

    // "/" focuses search, the way most job boards behave.
    if (evt.key === "/" && document.activeElement === document.body && el.q) {
      evt.preventDefault();
      el.q.focus();
    }
  });

  /* -------------------------------------------------------------- shell bits */

  function openSidebar() {
    if (!el.sidebar) { return; }
    el.sidebar.classList.add("is-open");
    el.sidebarScrim.hidden = false;
    el.menuBtn.setAttribute("aria-expanded", "true");
  }

  function closeSidebar() {
    if (!el.sidebar) { return; }
    el.sidebar.classList.remove("is-open");
    if (el.sidebarScrim) { el.sidebarScrim.hidden = true; }
    if (el.menuBtn) { el.menuBtn.setAttribute("aria-expanded", "false"); }
  }

  if (el.menuBtn) { el.menuBtn.addEventListener("click", openSidebar); }
  if (el.sidebarClose) { el.sidebarClose.addEventListener("click", closeSidebar); }
  if (el.sidebarScrim) { el.sidebarScrim.addEventListener("click", closeSidebar); }
  document.querySelectorAll(".sidebar-nav a").forEach(function (link) {
    link.addEventListener("click", closeSidebar);
  });

  // Highlight the section currently on screen.
  var sections = ["overview", "analytics", "jobs", "runs"]
    .map(function (id) { return document.getElementById(id); })
    .filter(Boolean);
  if (window.IntersectionObserver && sections.length) {
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) { return; }
        document.querySelectorAll(".sidebar-nav a[data-section]").forEach(function (link) {
          link.classList.toggle("is-active", link.dataset.section === entry.target.id);
        });
      });
    }, { rootMargin: "-45% 0px -50% 0px" });
    sections.forEach(function (section) { observer.observe(section); });
  }

  /* ------------------------------------------------------------------ wiring */

  function resetFilters() {
    el.form.reset();
    if (el.sort) { el.sort.value = "newest"; }
    state.page = 1;
    fetchJobs();
  }

  var debouncedSearch = debounce(function () { state.page = 1; fetchJobs(); }, 300);

  el.form.addEventListener("submit", function (evt) {
    evt.preventDefault();
    state.page = 1;
    fetchJobs();
  });
  if (el.q) { el.q.addEventListener("input", debouncedSearch); }
  if (el.location) { el.location.addEventListener("input", debouncedSearch); }
  [el.source, el.jobType, el.sort].forEach(function (field) {
    if (field) { field.addEventListener("change", function () { state.page = 1; fetchJobs(); }); }
  });
  if (el.reset) { el.reset.addEventListener("click", resetFilters); }
  if (el.ingestBtn) { el.ingestBtn.addEventListener("click", runIngestion); }

  document.querySelectorAll(".seg-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      state.view = btn.dataset.view;
      el.grid.dataset.view = state.view;
      document.querySelectorAll(".seg-btn").forEach(function (other) {
        var on = other === btn;
        other.classList.toggle("is-active", on);
        other.setAttribute("aria-pressed", on ? "true" : "false");
      });
      try { localStorage.setItem("sji-view", state.view); } catch (e) { /* ignore */ }
    });
  });

  Array.prototype.forEach.call(el.pagination.querySelectorAll("button[data-page]"), function (btn) {
    btn.addEventListener("click", function () { goToPage(parseInt(btn.dataset.page, 10)); });
  });

  /* -------------------------------------------------------------------- init */

  var initial = new URLSearchParams(window.location.search);
  if (initial.get("page")) { state.page = parseInt(initial.get("page"), 10) || 1; }

  try {
    var savedView = localStorage.getItem("sji-view");
    if (savedView === "list") {
      document.querySelector('.seg-btn[data-view="list"]').click();
    }
  } catch (e) { /* ignore */ }

  // The grid is already server-rendered, so only the chart data is fetched on
  // load. state.jobs is filled by the first fetchJobs (triggered below) so the
  // drawer and palette have data to work with.
  paintTags(document);   // server-rendered cards, before the first fetch lands
  fetchStats();
  state.firstLoad = false;
  fetchJobs();
})();
