/* Smart Job Ingestion - dashboard behaviour.
 *
 * The page already works without this file: the filter form is a normal GET
 * form and the job cards are server-rendered. This script upgrades it so that
 * filtering, sorting, paginating and ingesting happen without a page reload.
 *
 * Four states are handled everywhere: loading, success, empty, error.
 */

(function () {
  "use strict";

  var els = {
    form: document.getElementById("filter-form"),
    q: document.getElementById("filter-q"),
    location: document.getElementById("filter-location"),
    source: document.getElementById("filter-source"),
    jobType: document.getElementById("filter-job-type"),
    sort: document.getElementById("sort"),
    reset: document.getElementById("reset-filters"),
    grid: document.getElementById("job-grid"),
    count: document.getElementById("result-count"),
    pagination: document.getElementById("pagination"),
    ingestBtn: document.getElementById("run-ingestion"),
    ingestResult: document.getElementById("ingest-result"),
    statTotal: document.getElementById("stat-total"),
    statSources: document.getElementById("stat-sources"),
    statSourcesHint: document.getElementById("stat-sources-hint"),
    statLast: document.getElementById("stat-last"),
    statLastHint: document.getElementById("stat-last-hint"),
    statStatus: document.getElementById("stat-status"),
    statStatusHint: document.getElementById("stat-status-hint")
  };

  if (!els.grid || !els.form) { return; }

  var state = { page: 1 };

  // ---------------------------------------------------------------- helpers

  /* Everything from the API is treated as untrusted text. Building cards with
     createElement + textContent instead of innerHTML means a job title
     containing markup is displayed, never executed. */
  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) { node.className = className; }
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }

  function getCsrfToken() {
    var input = document.querySelector("#csrf-holder input[name=csrfmiddlewaretoken]");
    return input ? input.value : "";
  }

  function formatDate(isoString) {
    if (!isoString) { return "Date unknown"; }
    var date = new Date(isoString);
    if (isNaN(date.getTime())) { return "Date unknown"; }
    return date.toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" });
  }

  function currentQuery() {
    var params = new URLSearchParams();
    if (els.q && els.q.value.trim()) { params.set("q", els.q.value.trim()); }
    if (els.location && els.location.value.trim()) { params.set("location", els.location.value.trim()); }
    if (els.source && els.source.value) { params.set("source", els.source.value); }
    if (els.jobType && els.jobType.value) { params.set("job_type", els.jobType.value); }
    if (els.sort && els.sort.value === "oldest") { params.set("sort", "oldest"); }
    if (state.page > 1) { params.set("page", String(state.page)); }
    return params;
  }

  // ------------------------------------------------------------- rendering

  function showLoading() {
    els.grid.classList.add("is-loading");
    els.grid.setAttribute("aria-busy", "true");
  }

  function hideLoading() {
    els.grid.classList.remove("is-loading");
    els.grid.removeAttribute("aria-busy");
  }

  function showError(message) {
    els.grid.innerHTML = "";
    els.grid.appendChild(el("p", "error-state", message));
    els.pagination.innerHTML = "";
  }

  function renderJobs(data) {
    els.grid.innerHTML = "";

    if (!data.results.length) {
      els.grid.appendChild(el("p", "empty-state",
        "No jobs match these filters. Try clearing the search, or run ingestion to load more."));
    }

    data.results.forEach(function (job) {
      var card = el("article", "job-card");

      var top = el("div", "job-card-top");
      var title = el("h3", "job-title");
      var link = el("a", null, job.title);
      link.href = job.detail_url;
      title.appendChild(link);
      top.appendChild(title);
      top.appendChild(el("span", "source-chip source-" + job.source, job.source_label));
      card.appendChild(top);

      card.appendChild(el("p", "job-company", job.company));

      var meta = el("ul", "job-meta");
      if (job.location) { meta.appendChild(el("li", null, job.location)); }
      if (job.job_type) { meta.appendChild(el("li", null, job.job_type)); }
      meta.appendChild(el("li", null, formatDate(job.posted_at)));
      card.appendChild(meta);

      if (job.tags && job.tags.length) {
        var tags = el("ul", "tag-row");
        job.tags.slice(0, 4).forEach(function (tag) { tags.appendChild(el("li", null, tag)); });
        card.appendChild(tags);
      }

      var view = el("a", "btn btn-small", "View Job");
      view.href = job.detail_url;
      card.appendChild(view);

      els.grid.appendChild(card);
    });

    els.count.textContent = data.pagination.total + " found";
    renderPagination(data.pagination);
  }

  function renderPagination(pagination) {
    els.pagination.innerHTML = "";
    if (pagination.pages <= 1) { return; }

    var prev = el("button", "btn btn-ghost", "Previous");
    prev.type = "button";
    prev.disabled = !pagination.has_previous;
    prev.addEventListener("click", function () { goToPage(pagination.page - 1); });

    var next = el("button", "btn btn-ghost", "Next");
    next.type = "button";
    next.disabled = !pagination.has_next;
    next.addEventListener("click", function () { goToPage(pagination.page + 1); });

    els.pagination.appendChild(prev);
    els.pagination.appendChild(el("span", "page-info",
      "Page " + pagination.page + " of " + pagination.pages));
    els.pagination.appendChild(next);
  }

  function renderStats(stats) {
    if (!stats) { return; }
    countUp(els.statTotal, stats.total_jobs);
    countUp(els.statSources, stats.source_count);

    if (els.statSourcesHint) {
      els.statSourcesHint.textContent = stats.sources.length
        ? stats.sources.map(function (s) { return s.label + " " + s.count; }).join(" · ")
        : "none yet";
    }

    var run = stats.last_run;
    if (!run) { return; }

    if (els.statLast) {
      els.statLast.textContent = run.started_at ? run.started_at.slice(0, 16).replace("T", " ") : "Never";
    }
    if (els.statLastHint) {
      els.statLastHint.textContent = "via " + (run.source_used || "none") + " in " + run.ingestion_duration + "s";
    }
    if (els.statStatus) {
      var pill = el("span", "pill", "");
      if (!run.success) { pill.className = "pill pill-bad"; pill.textContent = "Failed"; }
      else if (run.fallback_used) { pill.className = "pill pill-warn"; pill.textContent = "Fallback"; }
      else { pill.className = "pill pill-ok"; pill.textContent = "Healthy"; }
      els.statStatus.innerHTML = "";
      els.statStatus.appendChild(pill);
    }
    if (els.statStatusHint) {
      els.statStatusHint.textContent = !run.success
        ? "last run failed - see details above"
        : (run.fallback_used ? "primary unavailable, served by fallback" : "primary source responded");
    }
  }

  /* Small counter animation on the stat tiles. Skipped for large jumps and for
     users who asked for reduced motion. */
  function countUp(node, target) {
    if (!node) { return; }
    var from = parseInt(node.dataset.count || "0", 10);
    node.dataset.count = String(target);
    var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduced || from === target || Math.abs(target - from) > 2000) {
      node.textContent = String(target);
      return;
    }
    var steps = 20, step = 0;
    var timer = setInterval(function () {
      step += 1;
      node.textContent = String(Math.round(from + (target - from) * (step / steps)));
      if (step >= steps) { clearInterval(timer); node.textContent = String(target); }
    }, 25);
  }

  // ------------------------------------------------------------------ data

  function fetchJobs() {
    var params = currentQuery();
    showLoading();

    fetch("/api/jobs/?" + params.toString(), { headers: { "Accept": "application/json" } })
      .then(function (response) {
        if (!response.ok) { throw new Error("Server returned " + response.status); }
        return response.json();
      })
      .then(function (data) {
        renderJobs(data);
        // Keep the URL in sync so filtered views can be shared and reloaded.
        var query = params.toString();
        window.history.replaceState({}, "", query ? "?" + query : window.location.pathname);
      })
      .catch(function (error) {
        showError("Could not load jobs: " + error.message + ". Check your connection and try again.");
      })
      .then(hideLoading);
  }

  function goToPage(page) {
    state.page = Math.max(1, page);
    fetchJobs();
    els.grid.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function runIngestion() {
    var btn = els.ingestBtn;
    var label = btn.querySelector(".btn-label");

    btn.disabled = true;
    btn.classList.add("is-loading");
    label.textContent = "Fetching latest jobs...";
    els.ingestResult.hidden = false;
    els.ingestResult.className = "panel result-panel";
    els.ingestResult.innerHTML = "";
    els.ingestResult.appendChild(el("p", "result-title", "Running ingestion. Retries and fallback may take a few seconds..."));

    fetch("/api/ingest/", {
      method: "POST",
      headers: { "X-CSRFToken": getCsrfToken(), "Accept": "application/json" }
    })
      .then(function (response) {
        // 502 means every source failed; the body still has the details, so
        // parse it either way rather than throwing on status alone.
        return response.json().catch(function () {
          throw new Error("Server returned " + response.status + " with an unreadable body");
        });
      })
      .then(function (result) {
        renderIngestResult(result);
        renderStats(result.stats);
        state.page = 1;
        fetchJobs();
      })
      .catch(function (error) {
        els.ingestResult.className = "panel result-panel is-bad";
        els.ingestResult.innerHTML = "";
        els.ingestResult.appendChild(el("p", "result-title", "✕ Ingestion request failed"));
        els.ingestResult.appendChild(el("p", "muted", error.message + " - the server may be restarting. Try again in a moment."));
      })
      .then(function () {
        btn.disabled = false;
        btn.classList.remove("is-loading");
        label.textContent = "Run Ingestion";
      });
  }

  function renderIngestResult(result) {
    var panel = els.ingestResult;
    panel.innerHTML = "";
    panel.hidden = false;

    var headline;
    if (!result.success) {
      panel.className = "panel result-panel is-bad";
      headline = "✕ Ingestion failed - no jobs were stored";
    } else if (result.fallback_used) {
      panel.className = "panel result-panel is-warn";
      headline = "⚠ Primary source unavailable - fallback source used";
    } else {
      panel.className = "panel result-panel is-ok";
      headline = "✓ Ingestion completed";
    }
    panel.appendChild(el("h3", "result-title", headline));

    var grid = el("dl", "result-grid");
    [
      ["Source used", result.source_used || "none"],
      ["Fallback", result.fallback_used ? "Yes (Remotive)" : "No"],
      ["Jobs fetched", result.jobs_fetched],
      ["Inserted", result.jobs_inserted],
      ["Updated", result.jobs_updated],
      ["Skipped", result.jobs_skipped],
      ["Duration", result.ingestion_duration + "s"]
    ].forEach(function (pair) {
      var box = el("div");
      box.appendChild(el("dt", null, pair[0]));
      box.appendChild(el("dd", null, pair[1]));
      grid.appendChild(box);
    });
    panel.appendChild(grid);

    if (result.errors && result.errors.length) {
      var errors = el("div", "result-errors");
      errors.appendChild(el("strong", null,
        result.success ? "Recovered from these errors:" : "Errors:"));
      var list = el("ul");
      result.errors.slice(0, 5).forEach(function (message) { list.appendChild(el("li", null, message)); });
      errors.appendChild(list);
      panel.appendChild(errors);
    }
  }

  // -------------------------------------------------------------- wiring

  var debounceTimer;
  function debouncedSearch() {
    clearTimeout(debounceTimer);
    // Waits for a pause in typing so one search does not fire ten queries.
    debounceTimer = setTimeout(function () { state.page = 1; fetchJobs(); }, 300);
  }

  els.form.addEventListener("submit", function (event) {
    event.preventDefault();
    state.page = 1;
    fetchJobs();
  });

  if (els.q) { els.q.addEventListener("input", debouncedSearch); }
  if (els.location) { els.location.addEventListener("input", debouncedSearch); }
  [els.source, els.jobType, els.sort].forEach(function (node) {
    if (node) { node.addEventListener("change", function () { state.page = 1; fetchJobs(); }); }
  });

  if (els.reset) {
    els.reset.addEventListener("click", function () {
      els.form.reset();
      if (els.sort) { els.sort.value = "newest"; }
      state.page = 1;
      fetchJobs();
    });
  }

  if (els.ingestBtn) { els.ingestBtn.addEventListener("click", runIngestion); }

  // Server-rendered pagination buttons work before this script binds; rebind
  // them to the fetch-based handler.
  Array.prototype.forEach.call(els.pagination.querySelectorAll("button[data-page]"), function (btn) {
    btn.addEventListener("click", function () { goToPage(parseInt(btn.dataset.page, 10)); });
  });

  // Restore filter state when the page is loaded with a query string.
  var initial = new URLSearchParams(window.location.search);
  if (initial.get("page")) { state.page = parseInt(initial.get("page"), 10) || 1; }
})();
