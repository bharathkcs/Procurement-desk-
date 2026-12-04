/* Procurement Desk web app: dependency-free SPA over the /api/v1 REST + SSE API. */
"use strict";
const $ = (s, r = document) => r.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const S = { me: null, project: null, projects: [], rc: {}, agents: [], route: "", es: null, dict: {}, lang: "en" };
const t = (k) => S.dict[k] || k;          // i18n: English text is the key; admin overrides come from /i18n/{lang}
async function loadLang(lang) {
  S.lang = ["en", "ta", "hi"].includes(lang) ? lang : "en"; document.documentElement.lang = S.lang;
  try { S.dict = await (await fetch(`/api/v1/i18n/${S.lang}`)).json(); } catch (_) { S.dict = {}; }
  $("#global-ask-input").placeholder = t("Ask about this project… e.g. Why not Vendor B?"); $("#switch-user").textContent = t("Switch user");
}

async function api(path, opts = {}) {
  const o = { credentials: "same-origin", headers: {}, ...opts };
  if (o.body && !(o.body instanceof FormData)) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(o.body); }
  const r = await fetch("/api/v1" + path, o);
  if (r.status === 204) return null;
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) { const e = new Error((data && (data.detail || data.title)) || r.statusText); e.status = r.status; e.data = data; throw e; }
  return data;
}
function toast(msg) { const t = $("#toast"); t.textContent = msg; t.hidden = false; clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), 3500); }
function fail(e) { toast(e.data?.errors ? e.data.errors.map((x) => x.message || JSON.stringify(x)).join("; ") : e.message); }
const inr = (x) => (x == null ? "—" : x >= 1e7 ? `INR ${(x / 1e7).toFixed(2)} Cr` : x >= 1e5 ? `INR ${(x / 1e5).toFixed(2)} lakh` : `INR ${Math.round(x).toLocaleString(LOCALE())}`);
const pct = (x) => `${Math.round(x * 100)}%`;
const chip = (label, cls) => `<span class="chip ${esc(cls || label)}">${esc(label)}</span>`;
const trustChip = (l) => chip(t({ VERIFIED: "Verified", HIGH_RISK: "High risk", UNVERIFIED: "Unverified", NOT_CHECKED: "Not checked" }[l] || l), l);
const LOCALE = () => ({ ta: "ta-IN", hi: "hi-IN" }[S.lang] || "en-IN");                     // NFR-08: dates per locale
const fmtDate = (d) => (d ? new Date(d).toLocaleString(LOCALE(), { dateStyle: "medium", timeStyle: "short" }) : "—");
function beacon(name, props = {}) { try { navigator.sendBeacon("/api/v1/t", new Blob([JSON.stringify({ events: [{ name, path: location.hash, ...props }] })], { type: "application/json" })); } catch (_) {} }

/* ------------------------------------------------------------------ boot */
async function boot() {
  try { S.rc = await api("/runtime-config"); } catch (_) {}
  applyRuntime();
  try { S.me = await api("/me"); } catch (e) { await loadLang(localStorageGet("pd_lang") || (navigator.language || "en").slice(0, 2)); return welcome(); }
  await loadLang(S.me.language);
  applyTheme(S.me.theme);
  $("#me-btn").textContent = S.me.name; $("#me-btn").setAttribute("aria-label", `${S.me.name}, account menu`); $("#me-email").textContent = S.me.email;
  await loadProjects();
  window.addEventListener("hashchange", route);
  route();
}
function applyTheme(t) {
  const theme = t && t !== "system" ? t : S.rc["ui.default_theme"] !== "system" ? S.rc["ui.default_theme"] : matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  document.documentElement.dataset.theme = theme;
}
async function loadAnnouncements() {
  try {
    const a = await api(`/announcements/active${S.project ? `?project_id=${S.project.id}` : ""}`);
    const b = $("#banner"), m = S.rc["maintenance.on"] ? S.rc["maintenance.message"] : null;
    const msgs = [m, S.rc["content.banner"], ...a.map((x) => x.text)].filter(Boolean);
    b.hidden = !msgs.length; b.textContent = msgs.join("  ·  ");
    b.style.background = a.some((x) => x.tone === "critical") ? "var(--bad-bg)" : ""; b.style.color = a.some((x) => x.tone === "critical") ? "var(--bad)" : "";
  } catch (_) {}
}
function applyRuntime() {
  $("#product-name").textContent = S.rc["content.product_name"] || "Procurement Desk";
  const b = $("#banner"), msg = S.rc["maintenance.on"] ? S.rc["maintenance.message"] : S.rc["content.banner"];
  b.hidden = !msg; b.textContent = msg || "";
  renderNav(); loadAnnouncements();
}
function feature(f) { return S.rc[`features.${f}`] !== false; }
function renderNav() {
  const items = (S.rc["ui.nav"] || []).filter((n) => n.visible !== false).filter((n) => n.key !== "alerts" || feature("global_watch")).filter((n) => n.key !== "ask" || feature("ask_why"));
  $("#nav-items").innerHTML = items.map((n) => `<a href="#/${n.key}" data-key="${n.key}">${esc(t(n.label))}<span class="count" data-count="${n.key}" hidden></span></a>`).join("");
  markNav();
}
function markNav() { const k = (location.hash.split("/")[1] || "home").replace(/^(package|item)$/, (m) => m + "s"); document.querySelectorAll("#nav-items a").forEach((a) => a.classList.toggle("active", a.dataset.key === k)); }

async function loadProjects() {
  S.projects = await api("/projects");
  const sel = $("#project-select"); $("#proj-pick").hidden = !S.projects.length;
  const saved = localStorageGet("pd_project");
  S.project = S.projects.find((p) => p.id === saved) || S.projects[0] || null;
  sel.innerHTML = S.projects.map((p) => `<option value="${p.id}" ${S.project && p.id === S.project.id ? "selected" : ""}>${esc(p.name)}</option>`).join("");
  sel.onchange = () => { S.project = S.projects.find((p) => p.id === sel.value); localStorageSet("pd_project", sel.value); connectSSE(); location.hash = "#/home"; route(); };
  connectSSE(); refreshStrip();
}
function localStorageGet(k) { try { return localStorage.getItem(k); } catch (_) { return null; } }
function localStorageSet(k, v) { try { localStorage.setItem(k, v); } catch (_) {} }

function connectSSE() {
  if (S.es) S.es.close();
  if (!S.project) return;
  S.es = new EventSource(`/api/v1/events/stream?project_id=${S.project.id}`);
  let t;
  const refresh = () => { clearTimeout(t); t = setTimeout(() => { refreshStrip(); route(true); }, 600); };
  ["run.finished", "alert.created", "decision.created", "risk.updated", "bid.received"].forEach((ev) => S.es.addEventListener(ev, refresh));
  S.es.addEventListener("config.changed", async () => { S.rc = await api("/runtime-config"); await loadLang(S.lang); applyRuntime(); refreshStrip(); route(true); });
}
async function refreshStrip() {
  if (!S.project) { $("#agent-strip").innerHTML = ""; return; }
  try { S.agents = await api(`/agents?project_id=${S.project.id}`); } catch (_) { return; }
  $("#agent-strip").innerHTML = S.agents.map((a) => `<span class="agent ${a.status}" title="${esc(a.message || a.last_run?.summary || "No runs yet")}">${a.code} ${esc(a.name)}</span>`).join("");
  $("#global-ask").hidden = !feature("ask_why");
}

/* ------------------------------------------------------------------ welcome (UJ-01) */
async function welcome() {
  $("#app").classList.remove("shell"); $("#nav").hidden = true; $(".top").hidden = true;
  let notice = {}; try { notice = await api("/public/welcome"); } catch (_) {}
  $("#view").innerHTML = `<div class="welcome card"><h1>${t("Welcome to Procurement Desk")}</h1><p class="muted">${t("Enter your name and email to start. No password needed.")}</p>
    <form id="start"><label>${t("Your name")}<input name="name" required minlength="2" maxlength="80" autocomplete="name"></label>
    <label>${t("Your email")}<input name="email" type="email" required autocomplete="email"></label><div class="err" id="start-err"></div>
    <label>${t("Language")}<select id="lang-pick"><option value="en">English</option><option value="ta">தமிழ்</option><option value="hi">हिन्दी</option></select></label>
    <button>${t("Start")}</button></form><p class="small muted">${esc(notice.notice || "")} <a href="${esc(notice.privacy_url || "/privacy")}">${t("Privacy notice")}</a></p></div>`;
  $("#lang-pick").value = S.lang; $("#lang-pick").onchange = async (e) => { localStorageSet("pd_lang", e.target.value); await loadLang(e.target.value); welcome(); };
  $("#start").onsubmit = async (ev) => {
    ev.preventDefault(); const f = new FormData(ev.target);
    try { await api("/identify", { method: "POST", body: { name: f.get("name"), email: f.get("email") } }); await api("/me", { method: "PATCH", body: { language: S.lang } }); location.reload(); }
    catch (e) { $("#start-err").textContent = e.data?.errors ? e.data.errors.map((x) => x.message).join("; ") : e.message; }
  };
}

/* ------------------------------------------------------------------ router */
async function route(soft = false) {
  const [, page = "home", id] = location.hash.split("/");
  markNav();
  if (!soft) { beacon("page_view"); $("#view").innerHTML = `<p class="muted">Loading…</p>`; }
  try {
    if (!S.project && !["home", "new"].includes(page)) return home();
    await ({ home, new: newProject, packages, package: pkgView, items, item: itemView, alerts, agents: agentsView, ask: askView, settings }[page] || home)(id);
  } catch (e) { $("#view").innerHTML = `<div class="card badbox"><h2>${t("Something went wrong")}</h2><p>${esc(e.message)}</p></div>`; }
}

/* ------------------------------------------------------------------ home */
async function home() {
  const h = new Date().getHours(), greet = t(h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening");
  if (!S.project) {
    $("#view").innerHTML = `<h1>${greet}, ${esc(S.me.name)}</h1><p class="muted">${t("Start with the demo, or set up your own project.")}</p>
      <div class="big">${feature("demo_project") ? `<button id="demo">${t("Try the demo project")}<br><span class="small">${t("Sample switchgear package, bids, submittal, routes")}</span></button>` : ""}
      <button class="ghost" id="newp">${t("Start a new project")}<br><span class="small">${t("Upload specs, schedule and procurement log")}</span></button></div>`;
    $("#demo") && ($("#demo").onclick = async () => { $("#demo").disabled = true; $("#demo").textContent = "Loading the demo…"; try { const p = await api("/projects/demo", { method: "POST" }); localStorageSet("pd_project", p.id); await loadProjects(); location.hash = "#/home"; route(); } catch (e) { fail(e); } });
    $("#newp").onclick = () => (location.hash = "#/new");
    return;
  }
  const pid = S.project.id;
  const [dec, al, its, pks] = await Promise.all([api(`/decisions/pending?project_id=${pid}`), feature("global_watch") ? api(`/alerts?project_id=${pid}`) : [], api(`/projects/${pid}/items`), api(`/projects/${pid}/packages`)]);
  pks.forEach((p) => (_pk[p.code] = p.id));
  const open = al.filter((a) => a.status === "open");
  const cnt = document.querySelector('[data-count="alerts"]'); if (cnt) { cnt.hidden = !open.length; cnt.textContent = open.length; }
  const risky = its.filter((i) => i.risk).slice(0, 5);
  $("#view").innerHTML = `<h1>${greet}, ${esc(S.me.name)}</h1><p class="muted">${esc(S.project.name)}</p>
    <div class="grid g2"><div><h2>${t("Needs you")}</h2>${dec.length ? dec.map(decisionCard).join("") : `<div class="card muted">${t("Nothing waiting for you.")}</div>`}
      ${open.length ? `<h2>${t("Alerts")}</h2>${open.slice(0, 3).map((a) => `<div class="card ${a.severity >= 8 ? "badbox" : "warnbox"}"><b>Severity ${a.severity}</b> ${esc(a.message)} <a href="#/alerts">${t("Open")}</a></div>`).join("")}` : ""}</div>
    <div><h2>${t("Items most at risk")}</h2><div class="card">${risky.length ? `<table><tr><th>${t("Item")}</th><th>${t("Required on site")}</th><th>${t("Late chance")}</th></tr>${risky.map((i) => `<tr><td><a href="#/item/${i.id}">${esc(i.code)}</a> ${esc(i.name)}</td><td>${esc(i.required_on_site)}</td><td>${riskChip(i.risk.p_late)}</td></tr>`).join("")}</table>` : `<p class="muted">${t("No risk results yet.")}</p>`}
      ${its.filter((i) => i.date_needed).map((i) => `<p class="small">${chip("date needed", "")} <a href="#/item/${i.id}">${esc(i.code)}</a> has no required-on-site date, so it is left out of risk.</p>`).join("")}</div></div></div>`;
  bindDecisions();
}
const riskChip = (p) => chip(`${pct(p)} late`, p >= 0.6 ? "bad" : p >= 0.3 ? "warn" : "ok");
function decisionCard(d) {
  if (d.type === "award") return `<div class="card rec"><b>${esc(d.subject.summary)}</b><div class="row" style="margin-top:8px"><a class="btn" href="#/package/${pkgIdByCode(d.subject.package_code)}">${t("Review")}</a></div></div>`;
  if (d.type === "email_match") return `<div class="card warnbox"><b>${esc(d.subject.summary)}</b><div class="row" style="margin-top:8px">${(d.subject.options || []).map((o) => `<button class="ghost" data-dec="${d.id}" data-chosen="${esc(o)}">Yes, ${esc(o)}</button>`).join("")}<button class="ghost" data-dec="${d.id}" data-chosen="not_a_bid">${t("Not a bid")}</button></div></div>`;
  return `<div class="card warnbox">${esc(d.subject.summary || d.type)}</div>`;
}
let _pk = {};
function pkgIdByCode(code) { return _pk[code] || ""; }
function bindDecisions() {
  document.querySelectorAll("[data-dec]").forEach((b) => (b.onclick = async () => { try { await api("/decisions", { method: "POST", body: { decision_id: b.dataset.dec, chosen: b.dataset.chosen } }); beacon("decision", { type: "email_match" }); route(true); } catch (e) { fail(e); } }));
}

/* ------------------------------------------------------------------ new project (UJ-02) */
async function newProject() {
  $("#view").innerHTML = `<h1>${t("Start a new project")}</h1><form class="card" id="np"><div class="grid g2"><label>${t("Project name")}<input name="name" required minlength="2"></label><label>${t("Site city")}<input name="site_city"></label>
    <label>${t("Currency")}<input name="currency" value="INR" maxlength="3"></label><label>${t("Time zone")}<input name="timezone" value="Asia/Kolkata"></label></div><button>${t("Create project")}</button></form>
    <div id="np2"></div>`;
  $("#np").onsubmit = async (ev) => {
    ev.preventDefault(); const f = Object.fromEntries(new FormData(ev.target));
    try {
      const p = await api("/projects", { method: "POST", body: f }); localStorageSet("pd_project", p.id); await loadProjects();
      $("#np").remove();
      $("#np2").innerHTML = `<div class="card"><h2>${t("Upload project files")}</h2><p class="muted small">Specs (PDF), schedule (CSV with required_on_site), procurement log (CSV). Many files at once.</p>
        <input type="file" id="files" multiple accept=".pdf,.csv"><div style="margin-top:10px"><button id="up">${t("Upload and propose")}</button></div></div><div id="props"></div>`;
      $("#up").onclick = async () => {
        const fd = new FormData(); [...$("#files").files].forEach((x) => fd.append("files", x));
        try { const r = await api(`/projects/${p.id}/files`, { method: "POST", body: fd }); beacon("file_upload"); showProposals(p.id, r.proposals, r.uploaded); } catch (e) { fail(e); }
      };
    } catch (e) { fail(e); }
  };
}
function showProposals(pid, prop, uploaded) {
  const sus = uploaded.filter((u) => u.suspicious_content.length);
  $("#props").innerHTML = `${sus.length ? `<div class="card warnbox">Suspicious content was found and will be ignored: ${sus.map((u) => esc(u.filename)).join(", ")}</div>` : ""}
   <div class="card"><h2>${t("Proposed packages")}</h2>${prop.packages.map((k) => `<label class="row"><input type="checkbox" data-pkg="${esc(k.code)}" checked style="width:auto"> <b>${esc(k.code)}</b> ${esc(k.title)} <span class="small muted">from ${esc(k.source.filename)} p.${k.source.page}</span></label>`).join("") || `<p class="muted">${t("None found.")}</p>`}
   <h2>${t("Proposed items")}</h2>${prop.items.map((i) => `<label class="row"><input type="checkbox" data-item="${esc(i.code)}" checked style="width:auto"> <b>${esc(i.code)}</b> ${esc(i.name)} ${i.required_on_site ? `<span class="muted small">needed ${esc(i.required_on_site)}</span>` : chip("date needed", "")} <span class="small muted">${esc(i.source.file)} row ${i.source.row}</span></label>`).join("") || `<p class="muted">${t("None found.")}</p>`}
   ${prop.questions.map((q) => `<p class="warnbox card">${esc(q.question)} <span class="muted small">(match confidence ${q.confidence})</span></p>`).join("")}
   <button id="confirm">${t("Create")}</button></div>`;
  $("#confirm").onclick = async () => {
    const pk = [...document.querySelectorAll("[data-pkg]:checked")].map((x) => x.dataset.pkg), it = [...document.querySelectorAll("[data-item]:checked")].map((x) => x.dataset.item);
    try { await api(`/projects/${pid}/proposals/confirm`, { method: "POST", body: { package_codes: pk, item_codes: it } }); toast(t("Project set up.")); location.hash = "#/packages"; } catch (e) { fail(e); }
  };
}

/* ------------------------------------------------------------------ packages */
async function packages() {
  const ps = await api(`/projects/${S.project.id}/packages`);
  ps.forEach((p) => (_pk[p.code] = p.id));
  $("#view").innerHTML = `<div class="row space"><h1>${t("Packages and bids")}</h1></div>
    <div class="card"><table><tr><th>${t("Package")}</th><th>RFQ</th><th>${t("Status")}</th><th>${t("Deadline")}</th></tr>${ps.map((p) => `<tr><td><a href="#/package/${p.id}">${esc(p.code)}</a> ${esc(p.title)}</td><td class="mono">${esc(p.rfq_ref)}</td><td>${chip(p.status, "")}</td><td>${fmtDate(p.deadline)}</td></tr>`).join("")}</table></div>
    <form class="card" id="newpkg"><h2>${t("New package")}</h2><div class="grid g3"><label>${t("Code")}<input name="code" required pattern="[A-Za-z0-9-]+" placeholder="SWG-02"></label><label>${t("Title")}<input name="title" required></label><label>${t("Category")}<input name="category" value="switchgear"></label></div><button>${t("Create package")}</button></form>`;
  $("#newpkg").onsubmit = async (ev) => { ev.preventDefault(); try { await api(`/projects/${S.project.id}/packages`, { method: "POST", body: Object.fromEntries(new FormData(ev.target)) }); packages(); } catch (e) { fail(e); } };
}

async function pkgView(id) {
  const pid = S.project.id;
  const [p, bids, vendors, clar, dec, docs] = await Promise.all([api(`/packages/${id}`), api(`/packages/${id}/bids`), api(`/packages/${id}/vendors`), api(`/packages/${id}/clarifications`), api(`/decisions/pending?project_id=${pid}`), api(`/projects/${pid}/documents`)]);
  let lev = null; try { lev = await api(`/packages/${id}/leveling`); } catch (_) {}
  const award = dec.find((d) => d.type === "award" && d.subject.package_code === p.code);
  const steps = [["Bids received", bids.bids.length > 0], ["Vendors checked", vendors.some((v) => v.label !== "NOT_CHECKED")], ["Bids compared", !!lev], ["Award: your decision", p.status === "awarded"]];
  const nowIdx = steps.findIndex((s) => !s[1]);
  $("#view").innerHTML = `<div class="row space"><div><h1>${esc(p.code)} · ${esc(p.title)}</h1><span class="mono muted">${esc(p.rfq_ref)}</span> ${chip(p.status, "")} ${p.awarded_vendor ? `Awarded to <b>${esc(p.awarded_vendor)}</b>` : ""}</div></div>
    <div class="tracker">${steps.map((s, i) => `<div class="${s[1] ? "on" : i === nowIdx ? "now" : ""}">${s[0]}</div>`).join("")}</div>
    ${p.opened_early_by ? `<p class="small warnbox card">Opened early by ${esc(p.opened_early_by)}</p>` : ""}
    <div id="lev"></div>
    <div class="grid g2"><div class="card"><h2>${t("Vendors")}</h2>${vendors.length ? `<table>${vendors.map((v) => `<tr><td>${v.id ? `<button class="link" data-vendor="${v.id}">${esc(v.name)}</button>` : esc(v.name)}</td><td>${trustChip(v.label)}</td><td class="small muted">${v.ml_risk_score != null ? `ML risk ${v.ml_risk_score < 0.01 ? "<1%" : pct(v.ml_risk_score)}` : ""}</td></tr>`).join("")}</table>` : `<p class="muted">${t("Vendor checks run when bids close.")}</p>`}</div>
      <div class="card"><h2>${t("Bids")}</h2><table><tr><th>${t("Vendor")}</th><th>${t("Version")}</th><th>${t("Received")}</th><th>${t("Status")}</th></tr>${bids.bids.map((b) => `<tr><td>${esc(b.vendor)}</td><td>v${b.version} ${b.late ? chip("late", "bad") : ""}</td><td>${fmtDate(b.received_at)}<div class="small mono muted">${esc(b.receipt_no)}</div></td><td>${chip(b.status, b.status === "sealed" ? "" : "ok")}</td></tr>`).join("")}</table>
        ${bids.not_yet_submitted.length ? `<p class="small">Not yet submitted: ${bids.not_yet_submitted.map(esc).join(", ")}</p>` : ""}
        ${p.status === "open" ? `<div class="row"><button class="ghost" id="early">${t("Open early")}</button><span class="small muted">Bids stay sealed until ${fmtDate(p.deadline)}.</span></div>` : ""}
        <details><summary>${t("Upload a bid received another way")}</summary><div class="row" style="margin-top:8px"><input id="ub-v" placeholder="${t("Vendor name")}"><input type="file" id="ub-f" accept=".pdf"><button class="ghost" id="ub">${t("Upload")}</button></div></details></div></div>
    ${feature("bid_links") ? `<div class="card"><h2>${t("Invite bidders")}</h2>${bids.tracker.length ? `<table><tr><th>${t("Vendor")}</th><th>${t("Status")}</th><th>${t("Opened")}</th><th>${t("Submitted")}</th><th></th></tr>${bids.tracker.map((t) => `<tr><td>${esc(t.vendor)}<div class="small muted">${esc(t.email)}</div></td><td>${chip(t.status, "")}</td><td>${fmtDate(t.opened_at)}</td><td>${fmtDate(t.submitted_at)}</td><td>${["invited", "opened"].includes(t.status) ? `<button class="ghost" data-remind="${t.id}">${t("Remind")}</button>` : ""}</td></tr>`).join("")}</table>` : ""}
      <form id="inv"><label>${t("Vendors (one per line: Name, email)")}<textarea name="vendors" rows="3" placeholder="Vendor D Electricals, bids@vendor-d.example"></textarea></label>
      <div class="grid g2"><label>${t("Bid deadline")}<input type="datetime-local" name="deadline" required></label><label>${t("Grace hours")}<input type="number" name="grace" value="0" min="0" max="72"></label></div>
      <button>${t("Preview invitations")}</button></form><div id="inv-prev"></div></div>` : ""}
    <div class="card"><h2>${t("Clarifications")}</h2>${clar.length ? clar.map((c) => `<div class="card"><b>${esc(c.vendor || "")}</b>: ${esc(c.question)}${c.answer ? `<p><i>${t("Answer:")}</i> ${esc(c.answer)} ${c.shared_with_all ? chip("shared with all", "") : ""}</p>` : `<form data-clar="${c.id}"><textarea name="answer" rows="2" required></textarea><label class="row"><input type="checkbox" name="all" style="width:auto"> Share with all bidders</label><button>${t("Send answer")}</button></form>`}</div>`).join("") : `<p class="muted">${t("No questions from vendors.")}</p>`}</div>`;
  if (lev) renderLeveling(lev, award, vendors, docs, p);
  document.querySelectorAll("[data-vendor]").forEach((b) => (b.onclick = () => vendorDrawer(b.dataset.vendor)));
  document.querySelectorAll("[data-remind]").forEach((b) => (b.onclick = async () => { try { await api(`/invites/${b.dataset.remind}/remind`, { method: "POST" }); toast(t("Reminder sent.")); } catch (e) { fail(e); } }));
  document.querySelectorAll("[data-clar]").forEach((f) => (f.onsubmit = async (ev) => { ev.preventDefault(); const d = new FormData(f); try { await api(`/clarifications/${f.dataset.clar}`, { method: "PATCH", body: { answer: d.get("answer"), shared_with_all: !!d.get("all") } }); pkgView(id); } catch (e) { fail(e); } }));
  $("#early") && ($("#early").onclick = async () => { const reason = prompt("Opening bids before the deadline is logged with your name. Reason:"); if (!reason) return; try { await api(`/packages/${id}/open-early`, { method: "POST", body: { reason } }); pkgView(id); } catch (e) { fail(e); } });
  $("#ub").onclick = async () => { const fd = new FormData(); fd.append("vendor_name", $("#ub-v").value); fd.append("file", $("#ub-f").files[0]); try { await api(`/packages/${id}/bids/upload`, { method: "POST", body: fd }); pkgView(id); } catch (e) { fail(e); } };
  $("#inv") && ($("#inv").onsubmit = async (ev) => {
    ev.preventDefault(); const f = new FormData(ev.target);
    const vendors = f.get("vendors").split("\n").map((l) => l.split(",").map((x) => x.trim())).filter((x) => x[0] && x[1]).map(([name, email]) => ({ name, email }));
    try {
      const out = await api(`/packages/${id}/invites`, { method: "POST", body: { vendors, deadline: new Date(f.get("deadline")).toISOString(), grace_hours: +f.get("grace") } });
      $("#inv-prev").innerHTML = `<h3>${t("Preview")}</h3>${out.map((o) => `<div class="card"><div class="small muted">To ${esc(o.email)}</div><b>${esc(o.preview.subject)}</b><pre class="small" style="white-space:pre-wrap">${esc(o.preview.body)}</pre></div>`).join("")}<button id="send">${t("Send invitations")}</button>`;
      $("#send").onclick = async () => { try { const r = await api(`/packages/${id}/invites/send`, { method: "POST" }); toast(`Sent to ${r.sent.length} vendor(s).`); pkgView(id); } catch (e) { fail(e); } };
    } catch (e) { fail(e); }
  });
}

function renderLeveling(lev, award, vendors, docs, p) {
  const r = lev.result, vs = r.vendors.filter((v) => v.quoted_total != null), src = Object.fromEntries(lev.sources.map((s) => [s.id, s]));
  const label = Object.fromEntries(vendors.map((v) => [v.name, v.label]));
  const scopes = [...new Set(vs.flatMap((v) => v.adders.map((a) => a.scope)))];
  const cell = (val, sid) => `<td class="num ${sid ? "cell-link" : ""}" ${sid ? `data-src="${sid}" title="${t("Open the source")}"` : ""}>${val}</td>`;
  const rec = r.recommended;
  $("#lev").innerHTML = `<div class="card"><div class="row space"><h2>${t("Leveled comparison")}</h2><span class="small muted">confidence ${lev.confidence} (${lev.confidence_band})</span></div>
    ${r.suspicious_content.map((s) => `<p class="warnbox card small">Suspicious text in ${esc(s.document)} page ${s.page} was flagged and ignored: “${esc(s.text)}”</p>`).join("")}
    <table><tr><th></th>${vs.map((v) => `<th class="num">${esc(v.vendor)}</th>`).join("")}</tr>
    <tr><td>${t("Quoted price")}</td>${vs.map((v) => cell(inr(v.quoted_total), v.quoted_source_id)).join("")}</tr>
    ${scopes.map((sc) => `<tr><td>+ ${esc(sc)}</td>${vs.map((v) => { const a = v.adders.find((x) => x.scope === sc); return a ? cell(`${inr(a.amount)} <div class="small muted">${a.basis.replace("_", " ")}</div>`, a.source_ids[0]) : cell("included"); }).join("")}</tr>`).join("")}
    <tr class="total"><td>${t("True price")}</td>${vs.map((v) => `<td class="num">${inr(v.leveled_total)}</td>`).join("")}</tr>
    <tr><td>${t("Delivery")}</td>${vs.map((v) => cell(v.delivery_weeks ? `${v.delivery_weeks} weeks` : "—")).join("")}</tr>
    ${["validity", "warranty", "payment_terms", "price_escalation", "taxes"].map((cat) => `<tr><td>${cat.replace("_", " ")}</td>${vs.map((v) => { const c = v.conditions.find((x) => x.category === cat); return c ? cell(esc(c.text), c.source_ids[0]) : cell("—"); }).join("")}</tr>`).join("")}
    <tr><td>${t("Vendor trust")}</td>${vs.map((v) => `<td class="num">${trustChip(label[v.vendor] || v.trust_label)}</td>`).join("")}</tr></table></div>
    ${rec ? `<div class="card rec"><h2>Recommended: ${esc(rec.vendor)}</h2><p>${esc(rec.reason)}.</p><p class="muted">${esc(rec.narrative || "")}</p>
      ${award ? `<div class="row"><button id="confirm-award">${t("Confirm award")}</button><select id="other-v" style="width:auto" aria-label="Vendor to award">${vs.map((v) => `<option ${v.vendor === rec.vendor ? "selected" : ""}>${esc(v.vendor)}</option>`).join("")}</select><input id="award-reason" placeholder="${t("Reason (required for another vendor or a high-risk vendor)")}" style="flex:1"><button class="ghost" id="other-award">${t("Choose this vendor")}</button></div>` : p.awarded_vendor ? `<p>${t("Awarded to")}<b>${esc(p.awarded_vendor)}</b>${p.award_reason ? `: ${esc(p.award_reason)}` : ""}.</p>` : ""}
      <div class="row" style="margin-top:8px">${feature("ask_why") ? `<button class="ghost" data-ask="Why not Vendor B?">${t("Ask why: Why not Vendor B?")}</button><button class="ghost" data-ask="Where does the INR 18 lakh freight come from?">Where does the 18 lakh freight come from?</button>` : ""}</div></div>` : ""}
    ${r.clarification_drafts.length ? `<div class="card"><h2>${t("Clarification drafts")}</h2><ul>${r.clarification_drafts.map((c) => `<li>${esc(c)}</li>`).join("")}</ul><p class="small muted">Review and send these from your email; nothing is sent automatically.</p></div>` : ""}`;
  document.querySelectorAll("[data-src]").forEach((td) => (td.onclick = () => openSource(src[td.dataset.src])));
  document.querySelectorAll("[data-ask]").forEach((b) => (b.onclick = () => askDrawer(b.dataset.ask, { agent: ["A3_bid_leveling"] })));
  const doAward = async (chosen, reason) => { try { await api("/decisions", { method: "POST", body: { decision_id: award.id, chosen, reason } }); beacon("decision", { type: "award" }); toast(t("Award confirmed. Lead time and risk are being updated.")); route(true); } catch (e) { fail(e); } };
  $("#confirm-award") && ($("#confirm-award").onclick = () => doAward(rec.vendor, $("#award-reason").value || null));
  $("#other-award") && ($("#other-award").onclick = () => doAward($("#other-v").value, $("#award-reason").value || null));
}

async function vendorDrawer(vid) {
  const v = await api(`/vendors/${vid}`), a = v.assessment?.result || {};
  openDrawer(v.name, `<p>${trustChip(v.label)} <span class="muted small">${a.checks_completed_pct ?? "?"}% of checks completed${v.ml_risk_score != null ? ` · ML risk ${v.ml_risk_score < 0.01 ? "<1%" : pct(v.ml_risk_score)}` : ""}</span></p>
    ${(a.reasons || []).length ? `<h3>${t("Reasons")}</h3><ul>${a.reasons.map((r) => `<li>${esc(r.text)} ${chip(r.severity || "", r.severity === "hard" ? "bad" : "warn")}</li>`).join("")}</ul>` : ""}
    <h3>${t("Checks")}</h3><table><tr><th>${t("Check")}</th><th>${t("Result")}</th><th>${t("Source")}</th><th>${t("Checked")}</th></tr>${v.checks.map((c) => `<tr><td>${esc(c.type.replace(/_/g, " "))}<div class="small muted">${esc(c.evidence || "")}</div></td><td>${chip(c.result.replace("_", " "), c.result === "pass" ? "ok" : c.result === "fail" ? "bad" : "")}</td><td class="small">${c.source_name ? (c.source_url && !c.source_url.startsWith("mock") ? `<a href="${esc(c.source_url)}" target="_blank" rel="noopener">${esc(c.source_name)}</a>` : esc(c.source_name)) : "not checked"}</td><td class="small">${esc(c.checked_at || "—")}</td></tr>`).join("")}</table>
    ${(a.next_steps || []).length ? `<h3>${t("Next steps")}</h3>${a.next_steps.map((s) => `<details class="card"><summary>${esc(s.text)}</summary><b>${esc(s.email_draft.subject)}</b><pre class="small" style="white-space:pre-wrap">${esc(s.email_draft.body)}</pre></details>`).join("")}` : ""}
    ${feature("ask_why") ? `<button class="ghost" id="vask">${t("Ask why")}</button>` : ""}`);
  $("#vask") && ($("#vask").onclick = () => askDrawer(`Why is ${v.name.split(" (")[0].split(" ").slice(0, 2).join(" ")} ${v.label.toLowerCase().replace("_", " ")}?`));
}

/* ------------------------------------------------------------------ items (UJ-10, UJ-12) */
async function items() {
  const its = await api(`/projects/${S.project.id}/items`);
  $("#view").innerHTML = `<h1>${t("Items")}</h1><div class="card"><table><tr><th>${t("Item")}</th><th>${t("Vendor")}</th><th>${t("Required on site")}</th><th>${t("Submittal")}</th><th>${t("Late chance")}</th></tr>
    ${its.map((i) => `<tr><td><a href="#/item/${i.id}">${esc(i.code)}</a> ${esc(i.name)}</td><td>${esc(i.vendor || "—")}</td><td>${i.date_needed ? chip("date needed", "") : esc(i.required_on_site)}</td><td>${chip(i.submittal_state.replace("_", " "), i.submittal_state === "approved" ? "ok" : i.submittal_state === "rejected" ? "bad" : "")}</td><td>${i.risk ? riskChip(i.risk.p_late) : "—"}</td></tr>`).join("")}</table></div>`;
}

async function itemView(id) {
  const [it, pp] = await Promise.all([api(`/items/${id}`), api(`/items/${id}/passport`)]);
  const lt = it.lead_time?.result, rk = it.risk?.status === "ok" ? it.risk.result : null, sub = it.submittal, alt = it.alternatives;
  $("#view").innerHTML = `<div class="row space"><div><h1>${esc(it.code)} · ${esc(it.name)}</h1><span class="muted">${esc(it.vendor || "No vendor yet")}${it.route?.length ? " · " + it.route.map(esc).join(" › ") : ""}</span></div>${rk ? riskChip(rk.p_late) : ""}</div>
    ${it.date_needed ? `<form class="card warnbox" id="ros"><b>${t("Date needed.")}</b> This item has no required-on-site date, so it is left out of risk. <div class="row"><input type="date" name="d" required style="width:auto"><input type="number" name="f" placeholder="${t("Total float (days)")}" style="width:180px"><button>${t("Save")}</button></div></form>` : ""}
    ${it.alerts.length ? it.alerts.map((a) => `<div class="card ${a.severity >= 8 ? "badbox" : "warnbox"}">Severity ${a.severity}: ${esc(a.message)}</div>`).join("") : ""}
    <div class="grid g2"><div>
      <div class="card"><h2>${t("Delivery risk")}</h2>${rk ? riskPanel(rk) : `<p class="muted">${esc(it.risk?.summary || "Risk appears once a lead-time range and a required-on-site date exist.")}</p>`}</div>
      <div class="card"><h2>${t("Lead time")}</h2>${lt?.weeks ? `<p><b>${lt.weeks.p10}–${lt.weeks.p90} weeks</b> (most likely ${lt.weeks.p50}) after release on ${esc(lt.release_date)} <span class="muted small">(${esc(lt.release_date_basis)})</span></p>
        <p class="small">Method: ${chip(lt.method, lt.method === "ml" ? "ok" : "warn")} · vendor quote ${lt.vendor_quote_weeks} weeks · ${esc(lt.note)}</p><ul>${lt.drivers.map((d) => `<li>${esc(d.text)}</li>`).join("")}</ul>` : `<p class="muted">${esc(it.lead_time?.summary || "No estimate yet.")}</p>`}</div>
    </div><div>
      <div class="card"><h2>${t("Passport")}</h2><ul class="timeline">${pp.map((e) => `<li><b>${esc(e.event.replace(/_/g, " "))}</b> <span class="small muted">${fmtDate(e.at)} · ${esc(e.agent)}</span><div class="small">${esc(e.summary)}</div></li>`).join("") || `<li class="muted">${t("No events yet.")}</li>`}</ul></div>
    </div></div>
    <div class="card"><div class="row space"><h2>${t("Submittal check")}</h2><label class="row" style="margin:0"><input type="file" id="subf" accept=".pdf" style="width:auto"><button class="ghost" id="subup">${t("Upload submittal")}</button></label></div>${sub ? submittalPanel(sub) : `<p class="muted">${t("No submittal reviewed yet.")}</p>`}</div>
    ${feature("alternatives") && (alt || (rk && rk.p_late >= (S.rc["agents.A8.trigger_p_late"] ?? 0.6))) ? `<div class="card"><h2>${t("Alternatives")}</h2><div id="alts">${alt ? altPanel(alt) : `<button id="see-alt">${t("See alternatives")}</button>`}</div></div>` : ""}`;
  $("#ros") && ($("#ros").onsubmit = async (ev) => { ev.preventDefault(); const f = new FormData(ev.target); try { await api(`/items/${id}`, { method: "PATCH", body: { required_on_site: f.get("d"), total_float_days: f.get("f") ? +f.get("f") : null } }); itemView(id); } catch (e) { fail(e); } });
  $("#subup").onclick = async () => { const fd = new FormData(); fd.append("file", $("#subf").files[0]); try { await api(`/items/${id}/submittals`, { method: "POST", body: fd }); beacon("file_upload"); itemView(id); } catch (e) { fail(e); } };
  $("#see-alt") && ($("#see-alt").onclick = async () => { try { $("#alts").innerHTML = altPanel(await api(`/items/${id}/alternatives`)); } catch (e) { fail(e); } });
  if (sub) { const src = Object.fromEntries(sub.sources.map((s) => [s.id, s])); document.querySelectorAll("[data-ssrc]").forEach((el) => (el.onclick = () => openSource(src[el.dataset.ssrc]))); }
  document.querySelectorAll("[data-wi]").forEach((cb) => (cb.onchange = () => whatIf(id, rk)));
}
function riskPanel(r) {
  const d = (s) => new Date(s).getTime(), lo = Math.min(d(r.arrival.p10), d(r.required_on_site)) - 864e5 * 20, hi = Math.max(d(r.arrival.p90), d(r.required_on_site)) + 864e5 * 20, x = (s) => ((d(s) - lo) / (hi - lo)) * 100;
  return `<p><b>${pct(r.p_late)}</b> chance of arriving after ${esc(r.required_on_site)} · expected delay ${r.expected_delay_days} days · ${r.n_sims.toLocaleString()} simulations, seed ${r.seed}</p>
    <div class="bar" aria-label="Arrival range"><div class="range" style="left:${x(r.arrival.p10)}%;width:${x(r.arrival.p90) - x(r.arrival.p10)}%"></div><div class="p50" style="left:${x(r.arrival.p50)}%"></div><div class="ros" style="left:${x(r.required_on_site)}%"></div>
      <span class="lbl" style="left:${x(r.arrival.p10)}%">${esc(r.arrival.p10)}</span><span class="lbl" style="left:${x(r.arrival.p90)}%">${esc(r.arrival.p90)}</span><span class="lbl" style="left:${x(r.required_on_site)}%;color:var(--bad);top:-16px">needed ${esc(r.required_on_site)}</span></div>
    <p class="small muted">${esc(r.narrative)}</p><h3>${t("Top reasons")}</h3><ul>${r.drivers.map((x) => `<li>${esc(x.text)}</li>`).join("")}</ul>
    ${feature("what_if") ? `<h3>${t("What if?")}</h3>${r.actions.map((a) => `<label class="row" style="color:var(--ink)"><input type="checkbox" data-wi="${a.action}" style="width:auto"> ${esc(a.label)} <span class="muted small">late chance ${pct(r.p_late)} → ${pct(a.p_late_after)}, saves ${a.days_saved_p50} days</span></label>`).join("")}<p id="wi-out" class="small"></p>` : ""}`;
}
async function whatIf(id, base) {
  const actions = [...document.querySelectorAll("[data-wi]:checked")].map((c) => c.dataset.wi);
  if (!actions.length) { $("#wi-out").textContent = ""; return; }
  try { const r = (await api(`/items/${id}/risk/what-if`, { method: "POST", body: { actions } })).result; $("#wi-out").innerHTML = `With ${actions.length} action(s): late chance <b>${pct(base.p_late)} → ${pct(r.p_late)}</b>, most likely arrival ${esc(r.arrival.p50)}.`; } catch (e) { fail(e); }
}
function submittalPanel(e) {
  const r = e.result;
  return `<p><b>${esc(e.summary)}</b> ${chip(r.overall.replace(/_/g, " "), r.overall === "APPROVED" ? "ok" : r.overall === "REVISE_AND_RESUBMIT" ? "bad" : "warn")}</p>
    <table><tr><th>${t("Clause")}</th><th>${t("Spec requires")}</th><th>${t("Submittal states")}</th><th>${t("Verdict")}</th><th>${t("Rule")}</th></tr>${r.checks.map((c) => `<tr><td>${esc(c.req_code)} ${esc(c.parameter)}</td><td class="cell-link" data-ssrc="${c.spec_source_id}">${esc(c.spec)}</td><td class="${c.submittal_source_id ? "cell-link" : ""}" ${c.submittal_source_id ? `data-ssrc="${c.submittal_source_id}"` : ""}>${esc(c.submittal || "—")}</td><td>${chip(c.verdict)}</td><td class="small mono">${esc(c.rule)}</td></tr>`).join("")}</table>
    ${r.not_in_submittal.length ? `<p class="small">Not stated in the submittal: ${r.not_in_submittal.map(esc).join(", ")}</p>` : ""}${r.not_in_spec.length ? `<p class="small">Not covered by the spec: ${r.not_in_spec.map(esc).join(", ")}</p>` : ""}
    ${r.comment_draft.length ? `<details><summary>${t("Draft response to vendor")}</summary><textarea rows="6">${esc(r.comment_draft.join("\n"))}</textarea></details>` : ""}`;
}
function altPanel(e) {
  const r = e.result;
  if (!r.alternatives.length) return `<p>${esc(e.summary)}</p>${r.request_draft ? `<details><summary>${t("Draft request to vendors")}</summary><b>${esc(r.request_draft.subject)}</b><pre class="small" style="white-space:pre-wrap">${esc(r.request_draft.body)}</pre></details>` : ""}`;
  return `<p>${esc(e.summary)}</p>${r.alternatives.map((a) => `<details class="card"><summary><b>${esc(a.product)}</b> by ${esc(a.manufacturer || "")} · meets ${a.requirements_met} of ${a.requirements_total} ${a.all_mandatory_met ? chip("all mandatory met", "ok") : chip("falls short", "bad")} ${a.needs_review.length ? chip(`needs review: ${a.needs_review.join(", ")}`, "warn") : ""}</summary>
    <table>${a.checks.map((c) => `<tr><td>${esc(c.parameter)}</td><td>${esc(c.spec)}</td><td>${chip(c.verdict)}</td><td class="small mono">${esc(c.rule)}</td></tr>`).join("")}</table><p class="small muted">Datasheet: ${esc(a.datasheet)}</p></details>`).join("")}
    ${r.category_lead_time ? `<p class="small muted">Lead time ${r.category_lead_time.low_weeks}–${r.category_lead_time.high_weeks} weeks (${esc(r.category_lead_time.label)}).</p>` : ""}`;
}

/* ------------------------------------------------------------------ alerts (UJ-11) */
async function alerts() {
  const al = await api(`/alerts?project_id=${S.project.id}`);
  $("#view").innerHTML = `<div class="row space"><h1>${t("Alerts")}</h1><button class="ghost" id="poll">${t("Check routes now")}</button></div>${al.map((a) => `<div class="card ${a.severity >= 8 ? "badbox" : "warnbox"}">
    <div class="row space"><b>Severity ${a.severity}</b>${chip(a.status, a.status === "open" ? "bad" : "")}</div><p>${esc(a.message)}</p>
    <p class="small">Sent by: ${a.channels.map(esc).join(", ")} · affects ${a.affected_items.map(esc).join(", ") || "no items"}</p>
    ${a.event ? `<details><summary>${a.event.sources_count} source(s)</summary><ul>${a.event.source_ids.map((sid, i) => `<li class="small">source ${i + 1}</li>`).join("")}</ul></details>` : ""}
    ${a.status === "open" ? `<div class="row"><button data-ack="${a.id}">${t("Mark as handled")}</button><button class="ghost" data-snooze="${a.id}">Remind me in 4 hours</button></div>` : ""}</div>`).join("") || `<div class="card muted">${t("No alerts.")}</div>`}`;
  document.querySelectorAll("[data-ack]").forEach((b) => (b.onclick = async () => { await api(`/alerts/${b.dataset.ack}/ack`, { method: "POST" }); alerts(); }));
  document.querySelectorAll("[data-snooze]").forEach((b) => (b.onclick = async () => { await api(`/alerts/${b.dataset.snooze}/snooze`, { method: "POST", body: { hours: 4 } }); alerts(); }));
  $("#poll").onclick = async () => { try { await api(`/watch/poll?project_id=${S.project.id}`, { method: "POST" }); alerts(); } catch (e) { fail(e); } };
  const evs = await api(`/watch/events?project_id=${S.project.id}`);
  $("#view").insertAdjacentHTML("beforeend", `<div class="card"><h2>${t("Watch events")}</h2><table><tr><th>${t("Place")}</th><th>${t("Event")}</th><th>${t("Severity")}</th><th>${t("Status")}</th><th>${t("Sources")}</th></tr>${evs.map((e) => `<tr><td>${esc(e.location)}</td><td>${esc(e.category.replace(/_/g, " "))}</td><td>${e.severity_final}${e.capped_single_source ? ` <span class="small muted">(capped, single source)</span>` : ""}</td><td>${chip(e.status, "")}</td><td>${e.sources_count}</td></tr>`).join("")}</table></div>`);
}

/* ------------------------------------------------------------------ agents */
async function retryJob(id) { try { await api(`/runs/dead-letter/${id}/retry`, { method: "POST" }); agentsView(); } catch (e) { fail(e); } }
async function agentsView() {
  const runs = await api(`/runs?project_id=${S.project.id}&limit=40`);
  const dl = runs.dead_letter || [];
  $("#view").innerHTML = `<h1>${t("Agents")}</h1>${dl.length ? `<div class="card badbox"><h2>Failed background jobs</h2><table>${dl.map((d) => `<tr><td>${esc(d.event)}</td><td class="small">${esc(d.error)}</td><td>${d.attempts} tries</td><td><button class="ghost" data-retry="${d.id}">Retry</button></td></tr>`).join("")}</table></div>` : ""}<div class="grid g3">${S.agents.map((a) => `<div class="card"><b>${a.code} ${esc(a.name)}</b> ${chip(a.status.replace(/_/g, " "), a.status === "done" ? "ok" : a.status === "waiting_for_you" ? "warn" : "")}<p class="small muted">${esc(a.message || a.last_run?.summary || "No runs yet")}</p></div>`).join("")}</div>
    <div class="card"><h2>${t("Activity")}</h2><table><tr><th>${t("When")}</th><th>${t("Agent")}</th><th>${t("Subject")}</th><th>${t("Status")}</th><th>${t("Summary")}</th><th class="num">ms</th></tr>${runs.items.map((r) => `<tr><td class="small">${fmtDate(r.started_at)}</td><td>${esc(r.agent)}</td><td class="mono">${esc(r.subject)}</td><td>${chip(r.status, r.status === "ok" ? "ok" : r.status === "needs_human" ? "warn" : "")}</td><td class="small">${esc(r.summary)}</td><td class="num">${r.latency_ms}</td></tr>`).join("")}</table></div>`;
  document.querySelectorAll("[data-retry]").forEach((b) => (b.onclick = () => retryJob(b.dataset.retry)));
}

/* ------------------------------------------------------------------ Ask why */
async function askView() {
  $("#view").innerHTML = `<h1>${t("Ask")}</h1><form class="card" id="askf"><label>${t("Question")}<input name="q" required placeholder="${t("Which vendor excluded freight?")}"></label><button>${t("Ask")}</button></form><div id="ans"></div>`;
  $("#askf").onsubmit = async (ev) => { ev.preventDefault(); $("#ans").innerHTML = await renderAnswer(new FormData(ev.target).get("q")); bindCites(); };
}
let _lastSources = {};
async function renderAnswer(q, scope) {
  beacon("ask_why");
  try {
    const a = await api("/ask", { method: "POST", body: { project_id: S.project.id, question: q, scope } });
    _lastSources = Object.fromEntries(a.sources.map((s) => [s.id, s]));
    const body = esc(a.answer).replace(/\[(S\d+)\]/g, (m, id) => `<span class="cite" data-cite="${id}" role="button" tabindex="0">${id}</span>`);
    return `<div class="card ${a.abstain ? "warnbox" : ""}"><p class="answer">${body}</p><p class="small muted">${esc(a.grounding_report?.status || "")}</p>
      ${a.sources.length ? `<h3>${t("Sources")}</h3><ul>${a.sources.map((s) => `<li class="small"><span class="cite" data-cite="${s.id}">${s.id}</span> ${s.type === "document" ? `${esc(s.filename)} p.${s.page} line ${s.line_start}` : `decision record (${esc(s.agent)})`} ${s.verified ? chip("verified", "ok") : ""}</li>`).join("")}</ul>` : ""}
      <details class="tech"><summary>${t("Show technical details")}</summary><pre class="mono" style="white-space:pre-wrap">${esc(JSON.stringify({ ...a.technical, latency_ms: a.latency_ms, grounding_report: a.grounding_report }, null, 2))}</pre></details></div>`;
  } catch (e) { return `<div class="card badbox">${esc(e.message)}</div>`; }
}
function bindCites() { document.querySelectorAll("[data-cite]").forEach((c) => (c.onclick = () => { const s = _lastSources[c.dataset.cite]; if (s?.type === "document") openSource(s); else toast(t("This comes from the agent's decision record.")); })); }
async function askDrawer(q, scope) { openDrawer("Ask why", `<p><b>${esc(q)}</b></p><div id="dans">Thinking…</div>`); $("#dans").innerHTML = await renderAnswer(q, scope); bindCites(); }

/* ------------------------------------------------------------------ PDF viewer with highlight */
async function openSource(s) {
  if (!s) return;
  if (s.type !== "document" || !s.filename) { openDrawer("Source", `<p>${esc(s.description || "Computed value")}</p>${s.url && !String(s.url).startsWith("mock") ? `<a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.url)}</a>` : ""}`); return; }
  try {
    const d = await api(`/documents/by-name/${S.project.id}/${encodeURIComponent(s.filename)}`);
    const h = await api(`/documents/${d.id}/highlight?page=${s.page}&line_start=${s.line_start}&line_end=${s.line_end || s.line_start}`);
    openDrawer(`${s.filename} · page ${s.page}`, `<p class="small">“${esc(s.quote || "")}” ${s.verified ? chip("quote verified", "ok") : chip("not verified", "bad")}</p>
      <div class="pdfpage" id="pg"><img src="/api/v1/documents/${d.id}/page/${s.page}.png" alt="Page ${s.page} of ${esc(s.filename)}">${h.boxes.map((b) => `<div class="hl" data-bb="${b.bbox.join(",")}"></div>`).join("")}</div>`);
    const img = $("#pg img");
    const place = () => { const k = img.clientWidth / h.page_size[0]; document.querySelectorAll("#pg .hl").forEach((el) => { const [x0, y0, x1, y1] = el.dataset.bb.split(",").map(Number); Object.assign(el.style, { left: x0 * k - 2 + "px", top: y0 * k - 2 + "px", width: (x1 - x0) * k + 4 + "px", height: (y1 - y0) * k + 4 + "px" }); }); };
    img.onload = place; window.addEventListener("resize", place, { once: true });
  } catch (e) { fail(e); }
}
function openDrawer(title, html) { $("#drawer-title").textContent = title; $("#drawer-body").innerHTML = html; $("#drawer").hidden = false; $("#drawer-close").focus(); }

/* ------------------------------------------------------------------ settings (UJ-13) */
async function settings() {
  const [st, ig] = await Promise.all([api("/settings"), api("/integrations")]);
  $("#view").innerHTML = `<h1>${t("Settings")}</h1><div class="grid g2">
    <form class="card" id="prof"><h2>${t("Profile")}</h2><label>${t("Name")}<input name="name" value="${esc(st.profile.name)}" minlength="2"></label><label>${t("Email")}<input value="${esc(st.profile.email)}" disabled></label>
      <label>${t("Theme")}<select name="theme">${["system", "light", "dark"].map((t) => `<option ${st.profile.theme === t ? "selected" : ""}>${t}</option>`).join("")}</select></label>
      <label>${t("Language")}<select name="language">${[["en", "English"], ["ta", "தமிழ்"], ["hi", "हिन्दी"]].map(([v, l]) => `<option value="${v}" ${S.lang === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
      <label>${t("Phone for SMS / calls")}<input name="phone" value="${esc(st.profile.phone || "")}" placeholder="+91…"></label>
      <label>${t("Alert channels")}<select name="ch" multiple size="3">${["dashboard", "email", "sms"].map((c) => `<option ${(S.me.notify_channels || []).includes(c) ? "selected" : ""}>${c}</option>`).join("")}</select></label><button>${t("Save")}</button></form>
    <div class="card"><h2>${t("Integrations")}</h2><table>${Object.entries(ig.email).map(([k, v]) => `<tr><td>${k}</td><td>${chip(v.connected ? "connected" : "not connected", v.connected ? "ok" : "")}</td><td>${!v.connected && k !== "imap" ? `<button class="ghost" data-oauth="${k}">${t("Connect")}</button>` : ""}</td></tr>`).join("")}
      <tr><td>${t("SMTP email")}</td><td>${chip(ig.smtp_configured ? "configured" : "outbox only", ig.smtp_configured ? "ok" : "")}</td><td></td></tr><tr><td>${t("Twilio SMS / calls")}</td><td>${chip(ig.twilio_configured ? "configured" : "outbox only", ig.twilio_configured ? "ok" : "")}</td><td></td></tr></table>
      <p class="small muted">Mailbox access is read-only; the app never sends from your mailbox.</p><button class="ghost" id="testalert">${t("Send a test alert")}</button></div>
    <div class="card"><h2>${t("AI and models")}</h2><p class="small">${esc(st.ai_models.note)}</p><table><tr><th>${t("Model")}</th><th>${t("Active")}</th><th>${t("Key metrics")}</th></tr>${Object.entries(st.ai_models.ml_models).map(([k, m]) => `<tr><td>${esc(k)}</td><td>${chip(m.active ? "active" : "inactive", m.active ? "ok" : "")}</td><td class="small mono">${esc(Object.entries(m.metrics).map(([a, b]) => `${a}=${(+b).toFixed(3)}`).join(" "))}</td></tr>`).join("")}</table></div>
    <div class="card"><h2>${t("Data")}</h2>${S.project ? `<p>${esc(S.project.name)}</p><div class="row">${feature("project_export") ? `<a class="btn" href="/api/v1/projects/${S.project.id}/export">${t("Export project (ZIP)")}</a>` : ""}<button class="danger" id="delp">${t("Delete project")}</button></div>` : `<p class="muted">${t("No project.")}</p>`}<p class="small muted">Version ${esc(st.about.app_version)}</p></div></div>`;
  $("#prof").onsubmit = async (ev) => { ev.preventDefault(); const f = new FormData(ev.target); try { S.me = await api("/me", { method: "PATCH", body: { name: f.get("name"), theme: f.get("theme"), language: f.get("language"), phone: f.get("phone") || null, notify_channels: f.getAll("ch") } }); applyTheme(S.me.theme); if (S.me.language !== S.lang) { await loadLang(S.me.language); renderNav(); settings(); } $("#me-btn").textContent = S.me.name; toast(t("Saved.")); } catch (e) { fail(e); } };
  $("#testalert").onclick = async () => { await api("/integrations/test-alert", { method: "POST" }); toast(t("Test alert sent.")); };
  document.querySelectorAll("[data-oauth]").forEach((b) => (b.onclick = async () => { try { location.href = (await api(`/integrations/${b.dataset.oauth}/connect`)).authorize_url; } catch (e) { fail(e); } }));
  $("#delp") && ($("#delp").onclick = async () => { if (!confirm(`Delete "${S.project.name}" and all its documents? This cannot be undone.`)) return; await api(`/projects/${S.project.id}`, { method: "DELETE" }); localStorageSet("pd_project", ""); await loadProjects(); location.hash = "#/home"; });
}

/* ------------------------------------------------------------------ chrome */
$("#drawer-close").onclick = () => ($("#drawer").hidden = true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#drawer").hidden = true; });
$("#me-btn").onclick = () => ($("#me-menu").hidden = !$("#me-menu").hidden);
$("#switch-user").onclick = async () => { await api("/logout", { method: "POST" }); location.href = "/"; };
$("#global-ask").onsubmit = (e) => { e.preventDefault(); const q = $("#global-ask-input").value.trim(); if (q && S.project) askDrawer(q); };
boot();
