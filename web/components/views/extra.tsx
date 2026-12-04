"use client";
/** Screens and panels added to close spec gaps: Activity log, technical details, route strip, submittal split view,
 *  package Questions/Files tabs, AI budget banner, mobile bottom bar, Settings preferences + AI models. */
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ReactNode, useEffect, useState } from "react";
import { api, errorText } from "@/lib/api";
import { useApp, useLoad } from "@/lib/app";
import { Chip, PdfHighlight, useFmtDate } from "../ui";

// ------------------------------------------------------------------ technical details (envelope run_meta)
export function TechDetails({ env }: { env: any }) {
  const { t } = useApp();
  if (!env) return null;
  const m = env.run_meta || {};
  const rows: [string, ReactNode][] = [
    [t("Run"), <span className="mono" key="r">{env.run_id}</span>], [t("Agent"), `${env.agent} v${env.agent_version}`],
    [t("Confidence"), `${env.confidence} (${env.confidence_band})`], [t("Models"), (m.models || []).join(", ") || t("rules only (no LLM)")],
    [t("Tokens"), `${m.tokens_in || 0} in · ${m.tokens_out || 0} out${m.cached_tokens ? ` · ${m.cached_tokens} cached` : ""}`],
    [t("Cost"), `USD ${(m.cost_usd || 0).toFixed(4)}`], [t("Time"), `${m.latency_ms ?? "?"} ms`], [t("Temperature"), String(m.temperature ?? 0)],
    [t("Prompt versions"), Object.entries(m.prompt_versions || {}).map(([k, v]) => `${k}@${v}`).join(", ") || "—"],
    [t("Sources"), String((env.sources || []).length)]];
  return (
    <details className="tech"><summary>{t("Technical details")}</summary>
      <table className="small"><tbody>{rows.map(([k, v]) => <tr key={k}><th scope="row">{k}</th><td>{v}</td></tr>)}</tbody></table>
      {(env.warnings || []).length > 0 && <ul className="small">{env.warnings.map((w: string) => <li key={w}>{w}</li>)}</ul>}
    </details>);
}

// ------------------------------------------------------------------ activity log (every agent run, paged)
export function ActivityView() {
  const { t, project, tick, drawer } = useApp();
  const fmt = useFmtDate();
  const [agent, setAgent] = useState("");
  const [status, setStatus] = useState("");
  const [rows, setRows] = useState<any[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const load = async (cursor?: string | null) => {
    setBusy(true);
    try {
      const q = new URLSearchParams({ project_id: project!.id, limit: "50" });
      if (agent) q.set("agent", agent); if (status) q.set("status", status); if (cursor) q.set("cursor", cursor);
      const r = await api(`/runs?${q}`);
      setRows((old) => (cursor ? [...old, ...r.items] : r.items)); setNext(r.next_cursor); setErr("");
    } catch (e) { setErr(errorText(e)); } finally { setBusy(false); }
  };
  useEffect(() => { load(); }, [project?.id, agent, status, tick]); // eslint-disable-line react-hooks/exhaustive-deps
  const open = async (id: string) => {
    try { const r = await api(`/runs/${id}`); drawer(`${r.agent} · ${r.subject}`, <><p>{r.envelope?.summary}</p><p className="small muted">{t("Trigger")}: {r.trigger}</p><TechDetails env={r.envelope} /></>); }
    catch (e) { setErr(errorText(e)); }
  };
  return (
    <><h1>{t("Activity log")}</h1>
      <div className="card row">
        <label>{t("Agent")}<select value={agent} onChange={(e) => setAgent(e.target.value)} style={{ width: "auto" }}>
          <option value="">{t("All")}</option>{["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8"].map((a) => <option key={a}>{a}</option>)}</select></label>
        <label>{t("Status")}<select value={status} onChange={(e) => setStatus(e.target.value)} style={{ width: "auto" }}>
          <option value="">{t("All")}</option>{["ok", "needs_human", "insufficient_data", "failed"].map((s) => <option key={s} value={s}>{s.replace("_", " ")}</option>)}</select></label>
      </div>
      {err && <div className="card badbox">{err}</div>}
      <div className="card"><table><thead><tr><th>{t("When")}</th><th>{t("Agent")}</th><th>{t("Subject")}</th><th>{t("Status")}</th><th>{t("Summary")}</th><th /></tr></thead><tbody>
        {rows.map((r) => <tr key={r.id}><td className="small">{fmt(r.started_at)}</td><td>{r.agent}</td><td className="mono">{r.subject}</td>
          <td><Chip label={r.status.replace("_", " ")} cls={r.status === "ok" ? "ok" : r.status === "failed" ? "bad" : "warn"} /></td><td className="small">{r.summary}</td>
          <td><button className="ghost" data-run={r.id} onClick={() => open(r.id)}>{t("Details")}</button></td></tr>)}</tbody></table>
        {!rows.length && !busy && <p className="muted">{t("No activity yet.")}</p>}
        {next && <button className="ghost" id="more" disabled={busy} onClick={() => load(next)}>{busy ? "…" : t("Load more")}</button>}</div>
    </>);
}

// ------------------------------------------------------------------ route strip (origin → ports → site, alert markers)
export function RouteStrip({ route, origin, alerts }: { route: string[]; origin?: string | null; alerts: any[] }) {
  const { t } = useApp();
  const stops = [origin, ...(route || []), t("Site")].filter(Boolean) as string[];
  if (stops.length < 2) return null;
  const hit = (s: string) => alerts.find((a: any) => a.status !== "handled" && String(a.message || "").toLowerCase().includes(s.toLowerCase()));
  return (
    <ol className="routestrip" aria-label={t("Route")}>
      {stops.map((s, i) => { const a = hit(s); return (
        <li key={`${s}-${i}`} className={a ? (a.severity >= 8 ? "bad" : "warn") : ""} title={a ? a.message : undefined}>
          <span className="dot" aria-hidden="true" />{s}{a && <span className="sr-only"> ({t("Severity")} {a.severity})</span>}</li>); })}
    </ol>);
}

// ------------------------------------------------------------------ submittal split view (spec left, submittal right)
export function SubmittalSplit({ e }: { e: any }) {
  const { t, project } = useApp();
  const r = e.result, src = Object.fromEntries(e.sources.map((s: any) => [s.id, s]));
  const [i, setI] = useState(0);
  const c = r.checks[i];
  if (!c) return null;
  const spec = src[c.spec_source_id], sub = c.submittal_source_id ? src[c.submittal_source_id] : null;
  const pane = (s: any, label: string) => (
    <div className="card"><h3>{label}</h3>{s?.type === "document" && s.filename ? <PdfHighlight projectId={project!.id} src={s} /> : <p className="muted">{t("Not stated")}</p>}</div>);
  return (
    <div className="split">
      <div className="row"><label>{t("Clause")}<select aria-label={t("Clause")} value={i} onChange={(ev) => setI(+ev.target.value)} style={{ width: "auto" }}>
        {r.checks.map((x: any, k: number) => <option key={k} value={k}>{x.req_code} {x.parameter} · {x.verdict}</option>)}</select></label>
        <button className="ghost" disabled={i === 0} onClick={() => setI(i - 1)} aria-label={t("Previous clause")}>‹</button>
        <button className="ghost" disabled={i >= r.checks.length - 1} onClick={() => setI(i + 1)} aria-label={t("Next clause")}>›</button>
        <Chip label={c.verdict} /> <span className="small mono">{c.rule}</span></div>
      <div className="grid g2">{pane(spec, `${t("Spec requires")}: ${c.spec}`)}{pane(sub, `${t("Submittal states")}: ${c.submittal || "—"}`)}</div>
    </div>);
}

// ------------------------------------------------------------------ package tabs: Questions, Files
export function Tabs({ tabs }: { tabs: [string, string, ReactNode][] }) {
  const [cur, setCur] = useState(tabs[0][0]);
  return (
    <>
      <div className="tabs" role="tablist">{tabs.map(([k, label]) => (
        <button key={k} role="tab" id={`tab-${k}`} aria-selected={cur === k} aria-controls={`panel-${k}`} className={cur === k ? "on" : ""} onClick={() => setCur(k)}>{label}</button>))}</div>
      {tabs.map(([k, , body]) => <div key={k} role="tabpanel" id={`panel-${k}`} aria-labelledby={`tab-${k}`} hidden={cur !== k}>{body}</div>)}
    </>);
}

export function QuestionsTab({ pkgId, clar, invited, onChange }: { pkgId: string; clar: any[]; invited: string[]; onChange: () => void }) {
  const { t, toast } = useApp();
  const fmt = useFmtDate();
  const call = async (fn: () => Promise<any>, msg: string) => { try { await fn(); toast(t(msg)); onChange(); } catch (e) { toast(errorText(e)); } };
  return (
    <div className="card"><h2>{t("Questions")}</h2>
      {clar.length ? clar.map((c: any) => <div key={c.id} className="card"><b>{c.vendor || t("Buyer note")}</b>: {c.question} <span className="small muted">{fmt(c.created_at)}</span>
        {c.answer ? <p><i>{t("Answer:")}</i> {c.answer} {c.shared_with_all && <Chip label={t("shared with all")} cls="" />}</p> : (
          <form onSubmit={(e) => { e.preventDefault(); const f = new FormData(e.currentTarget); call(() => api(`/clarifications/${c.id}`, { method: "PATCH", body: { answer: f.get("answer"), shared_with_all: !!f.get("all") } }), "Answer sent."); }}>
            <textarea name="answer" rows={2} required aria-label={t("Answer")} /><label className="row"><input type="checkbox" name="all" style={{ width: "auto" }} /> {t("Share with all bidders")}</label><button>{t("Send answer")}</button></form>)}</div>)
        : <p className="muted">{t("No questions from vendors.")}</p>}
      <form id="addq" onSubmit={(e) => { e.preventDefault(); const f = e.currentTarget, d = new FormData(f);
        call(async () => { await api(`/packages/${pkgId}/clarifications`, { method: "POST", body: { question: d.get("question"), answer: d.get("answer") || null, vendor: d.get("vendor") || null, shared_with_all: !!d.get("all") } }); f.reset(); }, "Saved."); }}>
        <h3>{t("Add a question or addendum")}</h3>
        <label>{t("Question")}<textarea name="question" rows={2} required minLength={3} /></label>
        <label>{t("Answer (optional)")}<textarea name="answer" rows={2} /></label>
        <div className="grid g2"><label>{t("From vendor (optional)")}<select name="vendor"><option value="">{t("Buyer note")}</option>{invited.map((v) => <option key={v}>{v}</option>)}</select></label>
          <label className="row"><input type="checkbox" name="all" style={{ width: "auto" }} /> {t("Share with all bidders")}</label></div>
        <button>{t("Save")}</button></form>
    </div>);
}

export function FilesTab({ pkgId }: { pkgId: string }) {
  const { t, project, tick } = useApp();
  const [docs, err] = useLoad(() => api<any[]>(`/projects/${project!.id}/documents`), [project?.id, tick]);
  if (err) return <div className="card badbox">{errorText(err)}</div>;
  const mine = (docs || []).filter((d) => d.package_id === pkgId);
  return (
    <div className="card"><h2>{t("Files")}</h2>{mine.length ? <table><thead><tr><th>{t("File")}</th><th>{t("Kind")}</th><th>{t("Vendor")}</th><th className="num">{t("Pages")}</th></tr></thead><tbody>
      {mine.map((d) => <tr key={d.id}><td><a href={`/api/v1/documents/${d.id}/file`} target="_blank" rel="noopener">{d.filename}</a>
        {d.suspicious_content.length > 0 && <Chip label={t("suspicious text flagged")} cls="warn" />}</td><td>{d.kind}</td><td>{d.vendor_name || "—"}</td><td className="num">{d.pages ?? "—"}</td></tr>)}</tbody></table>
      : <p className="muted">{t("No files for this package yet.")}</p>}</div>);
}

// ------------------------------------------------------------------ AI budget banner (80% warning, 100% rules-only)
export function BudgetBanner() {
  const { t, me } = useApp();
  const [st, setSt] = useState<any>(null);
  useEffect(() => { if (me) api("/settings/models").then(setSt).catch(() => {}); }, [me]);
  if (!st || !st.budget_usd || st.budget_state === "ok") return null;
  const over = st.budget_state === "exhausted";
  return (
    <div className="banner" role="status" id="budget-banner" style={over ? { background: "var(--bad-bg)", color: "var(--bad)" } : undefined}>
      {over ? t("AI budget for this month is used up: the app now runs on rules only until the 1st.")
        : t("AI spend has passed 80% of this month's budget.")} (USD {st.spent_usd_month} / {st.budget_usd})</div>);
}

// ------------------------------------------------------------------ mobile bottom bar (<= 860 px)
const BAR: [string, string, string][] = [["home", "/", "⌂"], ["items", "/items/", "▤"], ["alerts", "/alerts/", "⚠"], ["ask", "/ask/", "?"], ["settings", "/settings/", "⚙"]];
export function MobileBar({ nav }: { nav: any[] }) {
  const { t } = useApp();
  const path = usePathname();
  const label = Object.fromEntries(nav.map((n) => [n.key, n.label]));
  return (
    <nav className="bottombar" aria-label={t("Quick navigation")}>
      {BAR.filter(([k]) => k in label).map(([k, href, icon]) => (
        <Link key={k} href={href} className={(k === "home" ? path === "/" : path.startsWith(href.replace(/\/$/, ""))) ? "active" : ""}>
          <span aria-hidden="true">{icon}</span>{t(label[k])}</Link>))}
    </nav>);
}

// ------------------------------------------------------------------ settings: preferences + AI models
export function PreferencesCard() {
  const { t, project, toast } = useApp();
  const [st, err, reload] = useLoad(() => api(`/settings${project ? `?project_id=${project.id}` : ""}`), [project?.id]);
  if (err) return <div className="card badbox">{errorText(err)}</div>;
  if (!st) return null;
  const p = st.preferences || {}, ps = st.project?.settings || {};
  return (
    <form className="card" id="prefs" onSubmit={async (e) => {
      e.preventDefault(); const f = new FormData(e.currentTarget);
      const prefs: any = { "notify.min_severity": +String(f.get("sev")), "notify.daily_digest": !!f.get("digest"), "ui.density": f.get("density"),
        "ui.show_technical_details": !!f.get("tech") };
      if (f.get("quiet")) prefs["notify.quiet_hours"] = f.get("quiet");
      const body: any = { preferences: prefs };
      if (project) body.project_id = project.id, body.project_settings = { "leadtime.buffer_days": +String(f.get("buffer")), "watch.min_alert_severity": +String(f.get("minsev")) };
      try { await api("/settings", { method: "PATCH", body }); toast(t("Saved.")); reload(); } catch (er) { toast(errorText(er)); }
    }}>
      <h2>{t("Preferences")}</h2>
      <label>{t("Alert me from severity")}<input name="sev" type="number" min={1} max={10} defaultValue={p["notify.min_severity"] ?? 8} /></label>
      <label>{t("Quiet hours (HH:MM-HH:MM)")}<input name="quiet" pattern="([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d" placeholder="22:00-07:00" defaultValue={p["notify.quiet_hours"] || ""} /></label>
      <label className="row"><input type="checkbox" name="digest" style={{ width: "auto" }} defaultChecked={!!p["notify.daily_digest"]} /> {t("Daily email digest")}</label>
      <label>{t("Density")}<select name="density" defaultValue={p["ui.density"] || "comfortable"}><option value="comfortable">{t("Comfortable")}</option><option value="compact">{t("Compact")}</option></select></label>
      <label className="row"><input type="checkbox" name="tech" style={{ width: "auto" }} defaultChecked={!!p["ui.show_technical_details"]} /> {t("Show technical details on results")}</label>
      {project && <><h3>{project.name}</h3>
        <label>{t("Lead-time buffer (days)")}<input name="buffer" type="number" min={0} max={120} defaultValue={ps["leadtime.buffer_days"] ?? 0} /></label>
        <label>{t("Project alerts from severity")}<input name="minsev" type="number" min={1} max={10} defaultValue={ps["watch.min_alert_severity"] ?? 8} /></label></>}
      <button>{t("Save")}</button></form>);
}

export function AiModelsCard({ ai }: { ai: any }) {
  const { t } = useApp();
  const roles = Object.entries(ai.roles || {});
  return (
    <div className="card" id="ai-models"><h2>{t("AI and models")}</h2>
      {ai.note && <p className="small">{t(ai.note)}</p>}
      <p className="small">{t("Mode")}: <b>{ai.mode}</b>{ai.budget_usd ? <> · {t("Budget")}: USD {ai.spent_usd_month} / {ai.budget_usd} <Chip label={ai.budget_state} cls={ai.budget_state === "ok" ? "ok" : ai.budget_state === "warning" ? "warn" : "bad"} /></> : null}</p>
      {roles.length > 0 && <table><thead><tr><th>{t("Role")}</th><th>{t("Cloud model")}</th><th>{t("Local model")}</th><th>{t("Available")}</th></tr></thead><tbody>
        {roles.map(([k, r]: any) => <tr key={k}><td>{k}</td><td className="small mono">{r.cloud || "—"}</td><td className="small mono">{r.local || "—"}</td>
          <td><Chip label={r.available ? t("yes") : t("no")} cls={r.available ? "ok" : ""} /></td></tr>)}</tbody></table>}
      <h3>{t("Prediction models")}</h3>
      <table><thead><tr><th>{t("Model")}</th><th>{t("Active")}</th><th>{t("Key metrics")}</th></tr></thead><tbody>
        {Object.entries(ai.ml_models || {}).map(([k, m]: any) => <tr key={k}><td>{k}</td><td><Chip label={m.active ? "active" : "inactive"} cls={m.active ? "ok" : ""} /></td>
          <td className="small mono">{Object.entries(m.metrics).filter(([, b]) => typeof b === "number").map(([a, b]: any) => `${a}=${b.toFixed(3)}`).join(" ")}</td></tr>)}</tbody></table>
    </div>);
}
