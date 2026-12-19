const state = {
  tab: "overview",
  key: "",
  meta: null,
  filters: { year: "", state: "", naics: "", quality: "basic", q: "", incident_outcome: "" },
  page: 0,
  casePage: 0,
  sort: "year",
  caseSort: "date",
  busy: false,
  queued: false,
  poll: null,
  employer: null,
  employerCursor: null,
  employerPrev: [],
  employerNext: null,
  listenHost: "",
  lanBaseUrls: [],
};

const titles = {
  overview: ["Overview", "Workplace injury filings"],
  summaries: ["Establishments", "Form 300A summaries"],
  cases: ["Cases", "Individual incidents"],
  files: ["Data files", "What this laptop has imported"],
  api: ["API", "Endpoints for the other application"],
};

const num = new Intl.NumberFormat("en-US");
const rateFmt = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function fmt(value) {
  if (value === null || value === undefined || value === "") return "—";
  return num.format(value);
}
function fmtRate(value) {
  if (value === null || value === undefined || value === "") return "—";
  return rateFmt.format(value);
}
function fmtDate(value) {
  if (!value) return "—";
  const [year, month, day] = String(value).slice(0, 10).split("-");
  if (!year || !month || !day) return esc(value);
  return new Date(Number(year), Number(month) - 1, Number(day)).toLocaleDateString("en-US", {
    month: "short", day: "numeric", year: "numeric",
  });
}
function labeled(label, code) {
  if (label && code) return `${label} (${code})`;
  return label || code || "—";
}

async function api(path, options = {}, attempt = 0) {
  const headers = { ...(options.headers || {}) };
  if (state.key) headers["X-API-Key"] = state.key;
  const raw = Boolean(options.raw);
  const request = { ...options, headers };
  delete request.raw;
  const response = await fetch(path, request);
  const elapsed = response.headers.get("X-Elapsed-Ms");
  if (elapsed) document.getElementById("elapsed").textContent = `${elapsed} ms`;
  if ((response.status === 429 || response.status === 503) && attempt < 2) {
    const wait = Number(response.headers.get("Retry-After")) || 2;
    await response.text();
    await new Promise((resolve) => setTimeout(resolve, Math.min(Math.max(wait, 1), 30) * 1000));
    return api(path, options, attempt + 1);
  }
  if (raw) {
    const text = await response.text();
    if (!response.ok) {
      let message = `Request failed (${response.status})`;
      try {
        message = JSON.parse(text).message || message;
      } catch (_error) {
        /* the body is not JSON */
      }
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return text;
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(body.message || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return body;
}

function banner(text) {
  const node = document.getElementById("banner");
  if (!text) {
    node.hidden = true;
    node.textContent = "";
    return;
  }
  node.hidden = false;
  node.textContent = text;
}

function setReady(ready, text) {
  const pill = document.getElementById("ready-pill");
  pill.textContent = text;
  pill.className = "pill" + (ready ? " ready" : " wait");
}

async function boot() {
  try {
    const session = await fetch("/session");
    if (session.ok) {
      const body = await session.json();
      state.key = body.api_key;
      state.listenHost = body.host || "";
      state.lanBaseUrls = body.lan_base_urls || [];
    }
  } catch (_error) {
    state.key = "";
  }
  if (!state.key) state.key = sessionStorage.getItem("riskIntelKey") || "";
  document.querySelectorAll(".nav button").forEach((button) => {
    button.addEventListener("click", () => showTab(button.dataset.tab));
  });
  document.getElementById("drawer-close").addEventListener("click", closeDrawer);
  document.getElementById("backdrop").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeDrawer();
  });
  document.getElementById("view").addEventListener("click", onViewClick);
  document.getElementById("filters").addEventListener("click", onViewClick);
  document.getElementById("filters").addEventListener("input", onFilterInput);
  document.getElementById("filters").addEventListener("change", onFilterInput);
  await showTab("overview");
}

async function showTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".nav button").forEach((button) => {
    button.classList.toggle("active", button.dataset.tab === tab);
  });
  const [kicker, title] = titles[tab];
  document.getElementById("kicker").textContent = kicker;
  document.getElementById("title").textContent = title;
  document.getElementById("view").innerHTML = `<p class="note">Loading…</p>`;
  renderFilters();
  await refresh();
}

function yearOptions(years) {
  return `<option value="">All years</option>` + years.map((year) =>
    `<option value="${year}" ${String(state.filters.year) === String(year) ? "selected" : ""}>${year}</option>`
  ).join("");
}

function stateOptions(states) {
  return `<option value="">All states</option>` + states.map((item) =>
    `<option value="${esc(item.code)}" ${state.filters.state === item.code ? "selected" : ""}>${esc(item.name)}</option>`
  ).join("");
}

function renderFilters() {
  const host = document.getElementById("filters");
  if (state.tab === "files" || state.tab === "api") {
    host.innerHTML = "";
    return;
  }
  const states = state.meta?.states || [];
  const allYears = state.meta?.years || [];
  if (state.tab === "cases") {
    const years = allYears.filter((year) => year >= 2023);
    const outcomes = Object.entries(state.meta?.codes?.incident_outcome || {});
    host.innerHTML = `
      <label>Year
        <select data-filter="year">${yearOptions(years)}</select>
      </label>
      <label>State
        <select data-filter="state">${stateOptions(states)}</select>
      </label>
      <label>Outcome
        <select data-filter="incident_outcome">
          <option value="">Any outcome</option>
          ${outcomes.map(([code, label]) => `<option value="${esc(code)}" ${state.filters.incident_outcome === code ? "selected" : ""}>${esc(label)}</option>`).join("")}
        </select>
      </label>
      <label>Search
        <input data-filter="q" type="search" placeholder="Job or what happened" value="${esc(state.filters.q)}">
      </label>
      <button type="button" class="ghost-btn" id="clear-filters">Clear</button>
    `;
    return;
  }
  const search = state.tab === "summaries";
  host.innerHTML = `
    <label>Year
      <select data-filter="year">${yearOptions(allYears)}</select>
    </label>
    <label>State
      <select data-filter="state">${stateOptions(states)}</select>
    </label>
    <label>NAICS
      <input data-filter="naics" inputmode="numeric" maxlength="6" placeholder="23 or 238" value="${esc(state.filters.naics)}">
    </label>
    ${search ? `<label>Search
      <input data-filter="q" type="search" placeholder="Establishment, city, or industry" value="${esc(state.filters.q)}">
    </label>` : ""}
    <label>Data check
      <select data-filter="quality">
        <option value="basic" ${state.filters.quality === "basic" ? "selected" : ""}>Hide impossible values</option>
        <option value="all" ${state.filters.quality === "all" ? "selected" : ""}>Show every filing</option>
      </select>
    </label>
    <button type="button" class="ghost-btn" id="clear-filters">Clear</button>
  `;
}

function onFilterInput(event) {
  const target = event.target;
  if (target.id === "clear-filters") return;
  if (!target.dataset.filter) return;
  state.filters[target.dataset.filter] = target.value.trim();
  state.page = 0;
  state.casePage = 0;
  if (target.dataset.filter === "q") clearEmployer();
  if (target.dataset.filter === "quality" && state.employer) {
    state.employerCursor = null;
    state.employerPrev = [];
    state.employerNext = null;
  }
  schedule();
}

function onViewClick(event) {
  const button = event.target.closest("button");
  if (!button) {
    const row = event.target.closest("[data-kind]");
    if (row) openRecord(row.dataset.kind, row.dataset.id, row.dataset.year);
    return;
  }
  if (button.id === "clear-filters") {
    state.filters = { year: "", state: "", naics: "", quality: "basic", q: "", incident_outcome: "" };
    clearEmployer();
    renderFilters();
    schedule();
    return;
  }
  if (button.dataset.employerAll) {
    state.employer = { all: true, q: state.filters.q };
    state.employerCursor = null;
    state.employerPrev = [];
    state.employerNext = null;
    refresh();
    return;
  }
  if (button.dataset.employer) {
    state.employer = { key: button.dataset.employer, name: button.dataset.employerName || "" };
    state.employerCursor = null;
    state.employerPrev = [];
    state.employerNext = null;
    refresh();
    return;
  }
  if (button.dataset.employerPage === "next" && state.employerNext) {
    state.employerPrev.push(state.employerCursor);
    state.employerCursor = state.employerNext;
    refresh();
    return;
  }
  if (button.dataset.employerPage === "prev") {
    state.employerCursor = state.employerPrev.length ? state.employerPrev.pop() : null;
    refresh();
    return;
  }
  if (button.dataset.state) {
    state.filters.state = button.dataset.state;
    renderFilters();
    schedule();
    return;
  }
  if (button.dataset.naics) {
    state.filters.naics = button.dataset.naics;
    renderFilters();
    schedule();
    return;
  }
  if (button.dataset.page) {
    const delta = Number(button.dataset.page);
    if (state.tab === "cases") state.casePage = Math.max(0, state.casePage + delta);
    else state.page = Math.max(0, state.page + delta);
    refresh();
    return;
  }
  if (button.dataset.sort) {
    state.sort = button.dataset.sort;
    state.page = 0;
    refresh();
    return;
  }
  if (button.id === "scan") startScan(false);
  if (button.id === "rebuild") startScan(true);
  if (button.id === "copy-key") copyKey();
  if (button.id === "download-guide") downloadDocument("/api/v1/guide.md", "risk-intel-api-guide.md");
  if (button.id === "download-tools") downloadDocument("/api/v1/mcp/tools", "risk-intel-mcp-tools.json");
  if (button.id === "save-key") {
    state.key = document.getElementById("key-input").value.trim();
    sessionStorage.setItem("riskIntelKey", state.key);
    refresh();
  }
}

function schedule() {
  clearTimeout(schedule.timer);
  schedule.timer = setTimeout(() => refresh(), 400);
}

async function refresh() {
  if (state.busy) {
    state.queued = true;
    return;
  }
  state.busy = true;
  banner("");
  try {
    do {
      state.queued = false;
      if (state.tab === "overview") await loadOverview();
      else if (state.tab === "summaries") await loadSummaries();
      else if (state.tab === "cases") await loadCases();
      else if (state.tab === "files") await loadFiles();
      else await loadApi();
    } while (state.queued);
  } catch (error) {
    banner(error.message);
  } finally {
    state.busy = false;
    if (state.queued) refresh();
  }
}

function query(extra = {}) {
  const params = new URLSearchParams();
  if (state.filters.year) params.set("year", state.filters.year);
  if (state.filters.state) params.set("state", state.filters.state);
  if (/^[0-9]{2,6}$/.test(state.filters.naics)) params.set("naics", state.filters.naics);
  if (state.tab !== "cases" && state.filters.quality) params.set("quality", state.filters.quality);
  if (state.tab === "cases" && state.filters.incident_outcome) params.set("incident_outcome", state.filters.incident_outcome);
  if (state.filters.q && state.filters.q.length >= 2) params.set("q", state.filters.q);
  Object.entries(extra).forEach(([key, value]) => params.set(key, value));
  return params.toString();
}

async function loadMeta() {
  state.meta = await api("/api/v1/meta?" + query({ quality: state.filters.quality || "basic" }));
  renderFilters();
}

async function loadOverview() {
  const tab = state.tab;
  const [health, dashboard] = await Promise.all([
    api("/health"),
    api("/api/v1/stats/dashboard?" + query()),
  ]);
  if (state.tab !== tab) return;
  if (!state.meta) await loadMeta();
  if (state.tab !== tab) return;
  setReady(health.ready, health.ready ? `${fmt(health.summary_rows)} filings indexed` : "Not scanned yet");
  if (!health.ready) {
    document.getElementById("view").innerHTML = emptyScan();
    return;
  }
  const overview = dashboard.overview;
  const maxCases = Math.max(...dashboard.by_year.map((row) => row.recordable_cases || 0), 1);
  document.getElementById("view").innerHTML = `
    <section class="cards">
      ${card("Recordable cases", fmt(overview.recordable_cases), "From Form 300A")}
      ${card("Deaths", fmt(overview.deaths), "Counted on the 300A")}
      ${card("TRIR", fmtRate(overview.trir), "Cases × 200,000 / hours")}
      ${card("Case records", fmt(dashboard.cases.rows), "Incidents, not added into TRIR")}
    </section>
    <section class="panel">
      <h2>By year</h2>
      <p class="note">Rates pool hours and cases across the filings that match. They are not an average of each establishment's rate. Filings under 20,000 hours still count in this pool; their own TRIR is left blank in the establishment list.</p>
      ${dashboard.by_year.length ? dashboard.by_year.map((row) => `
        <div class="bar-cell">
          <strong>${esc(row.year)}</strong> ${fmt(row.recordable_cases)} recordable · TRIR ${fmtRate(row.trir)}
          <div class="bar"><span style="width:${Math.max(2, Math.round((row.recordable_cases / maxCases) * 100))}%"></span></div>
        </div>
      `).join("") : "<p class=\"note\">No filings match these filters.</p>"}
    </section>
    <section class="panel">
      <h2>States</h2>
      ${metricTable(dashboard.by_state, "state")}
    </section>
    <section class="panel">
      <h2>Industries</h2>
      ${metricTable(dashboard.by_industry, "naics")}
    </section>
  `;
}

function card(label, value, detail) {
  return `<article class="card"><span>${esc(label)}</span><strong>${esc(value)}</strong><em>${esc(detail)}</em></article>`;
}

function metricTable(rows, kind) {
  if (!rows.length) return `<p class="note">Nothing to show.</p>`;
  return `<div class="table-wrap"><table>
    <thead><tr><th></th><th class="num">Filings</th><th class="num">Hours</th><th class="num">Recordable</th><th class="num">Deaths</th><th class="num">TRIR</th></tr></thead>
    <tbody>
      ${rows.slice(0, 15).map((row) => `<tr>
        <td><button type="button" class="linkish" data-${kind}="${esc(kind === "state" ? row.state : row.naics)}">${esc(row.label || row.state || row.naics)}</button></td>
        <td class="num">${fmt(row.filings)}</td>
        <td class="num">${fmt(row.hours)}</td>
        <td class="num">${fmt(row.recordable_cases)}</td>
        <td class="num">${fmt(row.deaths)}</td>
        <td class="num">${fmtRate(row.trir)}</td>
      </tr>`).join("")}
    </tbody>
  </table></div>`;
}

async function loadSummaries() {
  const tab = state.tab;
  const health = await api("/health");
  if (state.tab !== tab) return;
  setReady(health.ready, health.ready ? `${fmt(health.summary_rows)} filings indexed` : "Not scanned yet");
  if (!state.meta) await loadMeta();
  if (state.tab !== tab) return;
  if (!health.ready) {
    document.getElementById("view").innerHTML = emptyScan();
    return;
  }
  if (state.employer) {
    await loadEmployer(tab, "filings");
    return;
  }
  const payload = await api("/api/v1/summaries?" + query({
    sort: state.sort,
    direction: state.sort === "name" || state.sort === "state" ? "asc" : "desc",
    limit: "25",
    offset: String(state.page * 25),
  }));
  const choices = await companyChoiceHtml();
  if (state.tab !== tab) return;
  const page = payload.page;
  document.getElementById("view").innerHTML = `
    ${choices}
    <p class="note">Each row is one establishment's Form 300A for a year: headcount, hours, and that filing's own rates.</p>
    <div class="pager">
      <p class="note">${fmt(page.total)} filings. A blank TRIR means the filing has under 20,000 hours.</p>
      <div>
        <label>Sort
          <select id="summary-sort">
            ${["year", "name", "state", "recordable", "deaths", "trir", "hours", "employees"].map((item) => `<option value="${item}" ${state.sort === item ? "selected" : ""}>${item}</option>`).join("")}
          </select>
        </label>
      </div>
    </div>
    <div class="table-wrap panel"><table>
      <thead><tr>
        <th>Year</th><th>Establishment</th><th>Place</th><th>NAICS</th>
        <th class="num">Employees</th><th class="num">Hours</th><th class="num">Recordable</th><th class="num">Deaths</th><th class="num">TRIR</th>
      </tr></thead>
      <tbody>
        ${payload.data.map((row) => `<tr class="clickable" data-kind="summary" data-id="${esc(row.id)}" data-year="${esc(row.year_filing_for)}">
          <td>${esc(row.year_filing_for)}</td>
          <td><div class="primary">${esc(row.establishment_name)}</div><div class="secondary">${esc(row.company_name || "")}</div></td>
          <td>${esc([row.city, row.state].filter(Boolean).join(", "))}</td>
          <td>${esc(row.naics_code || "—")}<div class="secondary">${esc(row.industry_description || "")}</div></td>
          <td class="num">${fmt(row.annual_average_employees)}</td>
          <td class="num">${fmt(row.total_hours_worked)}</td>
          <td class="num">${fmt(row.recordable_cases)}</td>
          <td class="num">${fmt(row.total_deaths)}</td>
          <td class="num">${fmtRate(row.trir)}</td>
        </tr>`).join("") || `<tr><td colspan="9">No filings match.</td></tr>`}
      </tbody>
    </table></div>
    ${pager(page)}
  `;
  const sort = document.getElementById("summary-sort");
  sort.addEventListener("change", () => {
    state.sort = sort.value;
    state.page = 0;
    refresh();
  });
}

function incidentStory(row) {
  return row.new_incident_description || row.event_title_pred || row.nature_title_pred || "No description was published for this incident.";
}

function incidentMeta(row) {
  const bits = [
    fmtDate(row.date_of_incident),
    row.incident_outcome_label || row.incident_outcome,
    row.job_description,
  ].filter(Boolean);
  if (row.dafw_num_away) bits.push(`${fmt(row.dafw_num_away)} days away`);
  return bits.join(" · ") || "—";
}

async function loadCases() {
  const tab = state.tab;
  const health = await api("/health");
  if (state.tab !== tab) return;
  setReady(health.ready, health.ready ? `${fmt(health.case_rows)} incidents indexed` : "Not scanned yet");
  if (!health.ready) {
    document.getElementById("view").innerHTML = emptyScan();
    return;
  }
  if (state.employer) {
    await loadEmployer(tab, "cases");
    return;
  }
  const payload = await api("/api/v1/cases?" + query({
    sort: state.caseSort,
    direction: "desc",
    limit: "25",
    offset: String(state.casePage * 25),
    deep: state.filters.q ? "true" : "false",
  }));
  const choices = await companyChoiceHtml();
  if (state.tab !== tab) return;
  const page = payload.page;
  const cards = payload.data.map((row) => {
    const where = [row.establishment_name, row.city, row.state].filter(Boolean).join(", ");
    return `<article class="incident" data-kind="case" data-id="${esc(row.id)}" data-year="${esc(row.year_filing_for)}">
      <p class="incident-story">${esc(incidentStory(row))}</p>
      <p class="incident-meta">${esc(incidentMeta(row))}</p>
      <p class="secondary">${esc(where || "Establishment not named")}${row.naics_code ? " · NAICS " + esc(row.naics_code) : ""}</p>
    </article>`;
  }).join("");
  document.getElementById("view").innerHTML = `
    ${choices}
    <p class="note">Each card is one injury or illness. The establishment is only where it happened. Hours and employees are left off so they are not summed.</p>
    ${cards ? `<div class="incident-list">${cards}</div>` : `<section class="panel"><p class="note">No incidents match.</p></section>`}
    ${pager(page)}
  `;
}

function clearEmployer() {
  state.employer = null;
  state.employerCursor = null;
  state.employerPrev = [];
  state.employerNext = null;
}

async function companyChoiceHtml() {
  if (!state.filters.q || state.filters.q.length < 2) return "";
  try {
    const payload = await api("/api/v1/companies?q=" + encodeURIComponent(state.filters.q));
    const rows = payload.data || [];
    if (!rows.length) return "";
    const allSelected = state.employer && state.employer.all ? " selected" : "";
    const allButton = rows.length > 1
      ? `<button type="button" class="ghost-btn${allSelected}" data-employer-all="1">All matches</button>`
      : "";
    return `<div class="choices">${allButton}${rows.map((row) => {
      const label = row.company_name || row.key;
      const ein = row.ein ? ` · EIN ${row.ein}` : " · No EIN";
      const selected = state.employer && state.employer.key === row.key ? " selected" : "";
      const aliases = row.name_count > 1 ? ` · +${fmt(row.name_count - 1)} other names` : "";
      return `<button type="button" class="ghost-btn${selected}" data-employer="${esc(row.key)}" data-employer-name="${esc(label)}">${esc(label)}${esc(ein)}${esc(aliases)} · ${fmt(row.filings)} filings · ${fmt(row.cases)} incidents</button>`;
    }).join("")}</div>`;
  } catch (_error) {
    return "";
  }
}

function coverageNote(group) {
  const missing = (group.case_years || []).filter((year) => !(group.summary_years || []).map(String).includes(String(year)));
  if (!missing.length) return "";
  return ` Incidents in ${missing.join(", ")} have no Form 300A filing on this laptop.`;
}

function relatedNote(group) {
  const related = group.related || [];
  if (!related.length) return "";
  const labels = related.map((item) => item.ein ? `EIN ${item.ein}` : "rows with no EIN").join(", ");
  return ` Other records for this name: ${labels}.`;
}

function employerBanner(profile) {
  if (profile.groups) {
    const lines = profile.groups.map((group) => {
      const ein = group.ein ? `EIN ${group.ein}` : "No EIN";
      return `${group.company_name || group.key}: ${ein}, ${fmt(group.filings)} filings, ${fmt(group.cases)} incidents, TRIR ${fmtRate(group.rates && group.rates.trir)}.${coverageNote(group)}`;
    }).join(" ");
    return `<section class="panel">
      <h2>All matches</h2>
      <p class="note">${esc(lines)} Rates stay inside each employer record and are not added together.</p>
    </section>`;
  }
  const name = profile.company_name || profile.key;
  const ein = profile.ein ? `EIN ${profile.ein}` : "No EIN on the filings";
  const schedule = profile.names || [];
  let also = "";
  if (schedule.length > 1) {
    const shown = schedule.slice(0, 5).map((item) => item.company_name).filter(Boolean);
    const extra = (profile.name_count || schedule.length) - shown.length;
    also = ` Also filed as: ${shown.join("; ")}${extra > 0 ? `; and ${fmt(extra)} more` : ""}.`;
  }
  return `<section class="panel">
    <h2>${esc(name)}</h2>
    <p class="note">${esc(ein)} · ${fmt(profile.establishments)} workplaces · ${fmt(profile.filings)} filings · ${fmt(profile.cases)} incidents · TRIR ${fmtRate(profile.rates && profile.rates.trir)}. Rates use Form 300A only. This list is every matching year for this employer.${esc(also)}${esc(coverageNote(profile))}${esc(relatedNote(profile))}</p>
  </section>`;
}

function employerPager() {
  const hasPrev = state.employerPrev.length > 0;
  const hasNext = Boolean(state.employerNext);
  const label = state.employer && state.employer.all ? "All matches" : "Exact employer";
  return `<div class="pager">
    <span class="muted">${label}</span>
    <div>
      <button type="button" data-employer-page="prev" ${hasPrev ? "" : "disabled"}>Previous</button>
      <button type="button" data-employer-page="next" ${hasNext ? "" : "disabled"}>Next</button>
    </div>
  </div>`;
}

function employerFilings(page) {
  return `<div class="table-wrap panel"><table>
    <thead><tr>
      <th>Year</th><th>Establishment</th><th>Place</th><th>NAICS</th>
      <th class="num">Employees</th><th class="num">Hours</th><th class="num">Recordable</th><th class="num">Deaths</th><th class="num">TRIR</th>
    </tr></thead>
    <tbody>
      ${(page.data || []).map((row) => `<tr class="clickable" data-kind="summary" data-id="${esc(row.id)}" data-year="${esc(row.year_filing_for)}">
        <td>${esc(row.year_filing_for)}</td>
        <td><div class="primary">${esc(row.establishment_name)}</div><div class="secondary">${esc(row.company_name || "")}</div></td>
        <td>${esc([row.city, row.state].filter(Boolean).join(", "))}</td>
        <td>${esc(row.naics_code || "—")}<div class="secondary">${esc(row.industry_description || "")}</div></td>
        <td class="num">${fmt(row.annual_average_employees)}</td>
        <td class="num">${fmt(row.total_hours_worked)}</td>
        <td class="num">${fmt(row.recordable_cases)}</td>
        <td class="num">${fmt(row.total_deaths)}</td>
        <td class="num">${fmtRate(row.trir)}</td>
      </tr>`).join("") || `<tr><td colspan="9">No filings for this employer.</td></tr>`}
    </tbody>
  </table></div>`;
}

function employerCases(page) {
  const cards = (page.data || []).map((row) => {
    const where = [row.establishment_name, row.city, row.state].filter(Boolean).join(", ");
    return `<article class="incident" data-kind="case" data-id="${esc(row.id)}" data-year="${esc(row.year_filing_for)}">
      <p class="incident-story">${esc(incidentStory(row))}</p>
      <p class="incident-meta">${esc(incidentMeta(row))}</p>
      <p class="secondary">${esc(where || "Establishment not named")}${row.naics_code ? " · NAICS " + esc(row.naics_code) : ""}</p>
    </article>`;
  }).join("");
  return cards ? `<div class="incident-list">${cards}</div>` : `<section class="panel"><p class="note">No incidents for this employer.</p></section>`;
}

async function loadEmployer(tab, kind) {
  const employer = state.employer;
  const quality = state.filters.quality || "basic";
  const params = new URLSearchParams({ limit: "25" });
  const profileParams = new URLSearchParams({ quality });
  if (employer.all) profileParams.set("q", employer.q);
  else profileParams.set("key", employer.key);
  if (employer.all && state.employerCursor) params.set("cursor", state.employerCursor);
  else if (employer.all) params.set("q", employer.q);
  else {
    params.set("key", employer.key);
    if (state.employerCursor) params.set("cursor", state.employerCursor);
  }
  if (kind === "filings") params.set("quality", quality);
  const path = kind === "filings" ? "/api/v1/companies/filings" : "/api/v1/companies/cases";
  const choices = await companyChoiceHtml();
  const profile = await api("/api/v1/companies/profile?" + profileParams.toString());
  const page = await api(path + "?" + params.toString());
  if (state.tab !== tab || !state.employer) return;
  if (employer.all) {
    if (!state.employer.all || state.employer.q !== employer.q) return;
  } else if (!state.employer.key || state.employer.key !== employer.key) {
    return;
  }
  state.employerNext = page.next || null;
  const body = kind === "filings" ? employerFilings(page) : employerCases(page);
  document.getElementById("view").innerHTML = `${choices}${employerBanner(profile)}${body}${employerPager()}`;
}

function pager(page) {
  const from = page.total ? page.offset + 1 : 0;
  const to = Math.min(page.offset + page.limit, page.total);
  return `<div class="pager">
    <span class="muted">${fmt(from)}–${fmt(to)} of ${fmt(page.total)}</span>
    <div>
      <button type="button" data-page="-1" ${page.offset === 0 ? "disabled" : ""}>Previous</button>
      <button type="button" data-page="1" ${page.offset + page.limit >= page.total ? "disabled" : ""}>Next</button>
    </div>
  </div>`;
}

async function loadFiles() {
  const payload = await api("/api/v1/catalog");
  const scan = payload.scan || {};
  const running = scan.state === "running";
  setReady(Boolean(payload.serving.summary_300a.ready || payload.serving.case_detail.ready), running ? "Scanning" : "Files");
  if (running) ensurePoll();
  document.getElementById("view").innerHTML = `
    <section class="panel">
      <h2>Folder ${esc(payload.data_dir)}</h2>
      <p class="note">Add another CSV or ZIP here, including in a subfolder. If the columns match Form 300A or the case-detail layout, the next scan picks it up and leaves files that have not changed alone. A changed file replaces the previous copy of the same submission.</p>
      <div class="actions">
        <button type="button" class="primary-btn" id="scan" ${running ? "disabled" : ""}>Scan data folder</button>
        <button type="button" class="ghost-btn" id="rebuild" ${running ? "disabled" : ""}>Rebuild all</button>
      </div>
      <p class="note">${esc(scan.message || (running ? "Reading files. Large years take several minutes, and the rest of the computer stays usable." : "No scan running."))}</p>
      ${running ? `<p class="note">File ${fmt(scan.files_done || 0)} of ${fmt(scan.files_total || 0)}${scan.current_file ? " · " + esc(scan.current_file) : ""}</p>` : ""}
    </section>
    <div class="file-list">
      ${(payload.files || []).map((file) => `<article class="file">
        <div class="status ${esc(file.status)}">${esc(statusLabel(file.status))}</div>
        <div>
          <div class="primary">${esc(file.file)}</div>
          <div class="secondary">${esc(file.dataset_label || "Unrecognized layout")} · ${file.column_count || 0} columns${file.rows != null ? " · " + fmt(file.rows) + " rows" : ""}</div>
          ${file.message ? `<div class="secondary">${esc(file.message)}</div>` : ""}
        </div>
        <div class="secondary">${file.size_bytes ? fmt(Math.round(file.size_bytes / 1024 / 1024)) + " MB" : ""}</div>
      </article>`).join("") || `<p class="note">The data folder has no CSV or ZIP files yet.</p>`}
    </div>
  `;
}

function statusLabel(status) {
  return { ingested: "Ready", error: "Failed", missing: "Removed", unsupported: "Skipped" }[status] || status;
}

function emptyScan() {
  return `<section class="panel"><h2>Nothing is indexed yet</h2><p class="note">Put the OSHA files in the data folder, then open Data files and scan. The first scan reads one file at a time so this laptop does not have to hold the whole set in memory.</p></section>`;
}

async function startScan(force) {
  if (force && !window.confirm("This rereads every file and can take a while. Continue?")) return;
  banner("");
  try {
    await api("/api/v1/ingest" + (force ? "?force=true" : ""), { method: "POST" });
    ensurePoll();
    if (state.tab === "files") await loadFiles();
  } catch (error) {
    banner(error.message);
  }
}

function ensurePoll() {
  if (state.poll) return;
  state.poll = setInterval(async () => {
    try {
      const status = await api("/api/v1/ingest/status");
      if (state.tab === "files") await loadFiles();
      if (status.state && status.state !== "running") {
        clearInterval(state.poll);
        state.poll = null;
        state.meta = null;
        if (state.tab !== "files") await refresh();
      }
    } catch (_error) {
      clearInterval(state.poll);
      state.poll = null;
    }
  }, 1500);
}

async function loadApi() {
  const health = await api("/health");
  if (!state.meta) {
    try { await loadMeta(); } catch (_error) { state.meta = { endpoints: [] }; }
  }
  const origin = location.origin;
  const endpointHtml = (state.meta.endpoints || []).map((item) => {
    const names = (item.parameters || []).map((parameter) => parameter.name).join(", ");
    const detail = item.purpose + (names ? " · " + names : "");
    return `<div class="endpoint"><div class="method">${esc(item.method)}</div><div><div class="primary">${esc(item.path)}</div><div class="secondary">${esc(detail)}</div></div></div>`;
  }).join("");
  document.getElementById("view").innerHTML = `
    <section class="panel key-panel">
      <h2>API key</h2>
      <p class="note">There is no HTTPS address. Give other agents ${esc((state.lanBaseUrls && state.lanBaseUrls[0]) || origin)} and the key. One click saves risk-intel-api-guide.md with that address inside it.</p>
      <div class="actions">
        <button type="button" class="primary-btn" id="download-guide">Download API guide</button>
      </div>
      <label class="field-label" for="key-input">Key</label>
      <div class="key-row">
        <input id="key-input" readonly value="${esc(state.key)}">
      </div>
      <div class="actions">
        <button type="button" class="ghost-btn" id="copy-key">Copy API key</button>
        <button type="button" class="ghost-btn" id="download-tools">Download tool catalog</button>
      </div>
      <button type="button" class="linkish" id="save-key">Use a different key</button>
      <dl class="cred-list">
        <div><dt>Header</dt><dd>X-API-Key</dd></div>
        <div><dt>Environment</dt><dd>RISK_INTEL_API_KEY</dd></div>
        <div><dt>Base URL</dt><dd>${esc(origin)}</dd></div>
        ${(state.lanBaseUrls || []).map((url) => `<div><dt>Other computer</dt><dd>${esc(url)}</dd></div>`).join("")}
      </dl>
      <p class="note">${state.listenHost === "0.0.0.0" || state.listenHost === "::" ? "This process is answering the private address above." : "This process is only answering this computer. Restart npm run dev:all so the private address answers, and allow inbound TCP 8080 on a private network."}</p>
      <p class="field-label">Example</p>
      <pre class="example">curl -H "X-API-Key: ${esc(state.key)}" "${esc(origin)}/api/v1/stats/by-year"</pre>
    </section>
    <section class="panel">
      ${endpointHtml}
      <p class="note">Interactive reference: <a href="/docs">${esc(origin)}/docs</a>. Indexed rows right now: ${fmt(health.summary_rows)} filings, ${fmt(health.case_rows)} cases.</p>
    </section>
  `;
}

async function copyKey() {
  const input = document.getElementById("key-input");
  const value = input.value;
  try {
    await navigator.clipboard.writeText(value);
    banner("API key copied.");
    return;
  } catch (_error) {
    /* The page may not have clipboard permission. Select the key and try the older copy command. */
  }
  input.focus();
  input.select();
  let copied = false;
  try {
    copied = document.execCommand("copy");
  } catch (_error) {
    copied = false;
  }
  banner(copied ? "API key copied." : "The key is selected. Press Ctrl+C.");
}

async function downloadDocument(path, filename) {
  try {
    const text = await api(path, { raw: true });
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(link.href);
    banner(`Saved ${filename}`);
  } catch (error) {
    banner(error.message);
  }
}

async function openRecord(kind, id, year) {
  const path = kind === "case" ? `/api/v1/cases/${id}` : `/api/v1/summaries/${id}`;
  const suffix = year ? `?year=${encodeURIComponent(year)}` : "";
  try {
    const payload = await api(path + suffix);
    const row = payload.data;
    document.getElementById("drawer-title").textContent = row.establishment_name || "Record";
    document.getElementById("drawer-body").innerHTML = kind === "case" ? caseDetail(row) : summaryDetail(row);
    document.getElementById("drawer").classList.add("open");
    document.getElementById("drawer").setAttribute("aria-hidden", "false");
    document.getElementById("backdrop").hidden = false;
  } catch (error) {
    banner(error.message);
  }
}

function field(label, value) {
  return `<p><span class="secondary">${esc(label)}</span><br>${esc(value || "—")}</p>`;
}

function summaryDetail(row) {
  return `
    <h3>Establishment</h3>
    ${field("Company", row.company_name)}
    ${field("Address", [row.street_address, row.city, row.state, row.zip_code].filter(Boolean).join(", "))}
    ${field("NAICS", [row.naics_code, row.industry_description].filter(Boolean).join(" · "))}
    ${field("Type", labeled(row.establishment_type_label, row.establishment_type))}
    ${field("Size", labeled(row.size_label, row.size))}
    <h3>Workforce and outcomes</h3>
    ${field("Average employees", fmt(row.annual_average_employees))}
    ${field("Hours worked", fmt(row.total_hours_worked))}
    ${field("Deaths", fmt(row.total_deaths))}
    ${field("Days-away cases", fmt(row.total_dafw_cases))}
    ${field("Job-transfer cases", fmt(row.total_djtr_cases))}
    ${field("Other recordable cases", fmt(row.total_other_cases))}
    ${field("Days away", fmt(row.total_dafw_days))}
    ${field("Days of transfer or restriction", fmt(row.total_djtr_days))}
    ${field("TRIR", fmtRate(row.trir))}
    ${field("DART", fmtRate(row.dart_rate))}
    <h3>Source</h3>
    ${field("Filing year", row.year_filing_for)}
    ${field("Submission id", row.id)}
    ${field("File", row.source_file)}
  `;
}

function caseDetail(row) {
  const narratives = [
    ["What happened", row.new_nar_what_happened],
    ["Before the incident", row.new_nar_before_incident],
    ["Injury or illness", row.new_nar_injury_illness],
    ["Object or substance", row.new_nar_object_substance],
    ["Description", row.new_incident_description],
    ["Location", row.new_incident_location],
  ].filter((item) => item[1]);
  return `
    <h3>Incident</h3>
    ${field("Date", fmtDate(row.date_of_incident))}
    ${field("Outcome", labeled(row.incident_outcome_label, row.incident_outcome))}
    ${field("Type", labeled(row.type_of_incident_label, row.type_of_incident))}
    ${field("Days away", fmt(row.dafw_num_away))}
    ${field("Days of transfer or restriction", fmt(row.djtr_num_tr))}
    ${field("Job", row.job_description)}
    ${field("Occupation", [row.soc_code, row.soc_description].filter(Boolean).join(" · "))}
    <h3>Narrative</h3>
    ${narratives.map((item) => `<p class="secondary">${esc(item[0])}</p><div class="narrative">${esc(item[1])}</div>`).join("") || "<p>—</p>"}
    <h3>Classification</h3>
    ${field("Nature", [row.nature_code_pred, row.nature_title_pred].filter(Boolean).join(" · "))}
    ${field("Part of body", [row.part_code_pred, row.part_title_pred].filter(Boolean).join(" · "))}
    ${field("Event", [row.event_code_pred, row.event_title_pred].filter(Boolean).join(" · "))}
    ${field("Source", [row.source_code_pred, row.source_title_pred].filter(Boolean).join(" · "))}
    <h3>Establishment</h3>
    ${field("Name", row.establishment_name)}
    ${field("Company", row.company_name)}
    ${field("Place", [row.city, row.state].filter(Boolean).join(", "))}
    ${field("NAICS", [row.naics_code, row.industry_description].filter(Boolean).join(" · "))}
    <p class="note">Hours and employees are establishment totals repeated on this incident. They are omitted here so they are not summed by mistake. Read them from the Form 300A filing.</p>
    <h3>Source</h3>
    ${field("Case number", row.case_number)}
    ${field("Filing year", row.year_filing_for)}
    ${field("File", row.source_file)}
  `;
}

function closeDrawer() {
  document.getElementById("drawer").classList.remove("open");
  document.getElementById("drawer").setAttribute("aria-hidden", "true");
  document.getElementById("backdrop").hidden = true;
}

boot();
