"use client";
import { useEffect, useState } from "react";
import { api, errorText, store } from "@/lib/api";
import { useApp, useLoad } from "@/lib/app";
import { AskAnswer, Chip, useFmtDate } from "../ui";
import { AiModelsCard, PreferencesCard } from "./extra";

export function AlertsView() {
  const { t, project, toast, tick } = useApp();
  const [d, , reload] = useLoad(async () => {
    const pid = project!.id; const [al, evs] = await Promise.all([api(`/alerts?project_id=${pid}`), api(`/watch/events?project_id=${pid}`)]); return { al, evs };
  }, [project?.id, tick]);
  const act = async (fn: () => Promise<any>) => { try { await fn(); reload(); } catch (e) { toast(errorText(e)); } };
  return (
    <><div className="row space"><h1>{t("Alerts")}</h1><button className="ghost" id="poll" onClick={() => act(() => api(`/watch/poll?project_id=${project!.id}`, { method: "POST" }))}>{t("Check routes now")}</button></div>
      {!d ? <p className="muted">{t("Loading…")}</p> : (<>
        {d.al.length ? d.al.map((a: any) => (
          <div key={a.id} className={`card ${a.severity >= 8 ? "badbox" : "warnbox"}`}>
            <div className="row space"><b>{t("Severity")} {a.severity}</b><Chip label={a.status} cls={a.status === "open" ? "bad" : ""} /></div><p>{a.message}</p>
            <p className="small">Sent by: {a.channels.join(", ")} · affects {a.affected_items.join(", ") || "no items"}</p>
            {a.event && <details><summary>{a.event.sources_count} source(s)</summary><ul>{a.event.source_ids.map((s: string, i: number) => <li key={s} className="small">source {i + 1}</li>)}</ul></details>}
            {a.status === "open" && <div className="row"><button data-ack={a.id} onClick={() => act(() => api(`/alerts/${a.id}/ack`, { method: "POST" }))}>{t("Mark as handled")}</button>
              <button className="ghost" data-snooze={a.id} onClick={() => act(() => api(`/alerts/${a.id}/snooze`, { method: "POST", body: { hours: 4 } }))}>Remind me in 4 hours</button></div>}
          </div>)) : <div className="card muted">{t("No alerts.")}</div>}
        <div className="card"><h2>{t("Watch events")}</h2><table><thead><tr><th>{t("Place")}</th><th>{t("Event")}</th><th>{t("Severity")}</th><th>{t("Status")}</th><th>{t("Sources")}</th></tr></thead><tbody>
          {d.evs.map((e: any) => <tr key={e.id}><td>{e.location}</td><td>{e.category.replace(/_/g, " ")}</td><td>{e.severity_final}{e.capped_single_source && <span className="small muted"> (capped, single source)</span>}</td><td><Chip label={e.status} cls="" /></td><td>{e.sources_count}</td></tr>)}</tbody></table></div></>)}
    </>);
}

export function AgentsView() {
  const { t, project, agents, toast, tick } = useApp();
  const fmt = useFmtDate();
  const [runs, , reload] = useLoad(() => api(`/runs?project_id=${project!.id}&limit=40`), [project?.id, tick]);
  const dl = runs?.dead_letter || [];
  return (
    <><h1>{t("Agents")}</h1>
      {dl.length > 0 && <div className="card badbox"><h2>Failed background jobs</h2><table><tbody>{dl.map((d: any) => <tr key={d.id}><td>{d.event}</td><td className="small">{d.error}</td><td>{d.attempts} tries</td>
        <td><button className="ghost" data-retry={d.id} onClick={async () => { try { await api(`/runs/dead-letter/${d.id}/retry`, { method: "POST" }); reload(); } catch (e) { toast(errorText(e)); } }}>Retry</button></td></tr>)}</tbody></table></div>}
      <div className="grid g3">{agents.map((a) => <div key={a.code} className="card"><b>{a.code} {a.name}</b> <Chip label={a.status.replace(/_/g, " ")} cls={a.status === "done" ? "ok" : a.status === "waiting_for_you" ? "warn" : ""} />
        <p className="small muted">{a.message || a.last_run?.summary || t("No runs yet")}</p></div>)}</div>
      <div className="card"><h2>{t("Activity")}</h2><table><thead><tr><th>{t("When")}</th><th>{t("Agent")}</th><th>{t("Subject")}</th><th>{t("Status")}</th><th>{t("Summary")}</th><th className="num">ms</th></tr></thead><tbody>
        {(runs?.items || []).map((r: any) => <tr key={r.id}><td className="small">{fmt(r.started_at)}</td><td>{r.agent}</td><td className="mono">{r.subject}</td><td><Chip label={r.status} cls={r.status === "ok" ? "ok" : r.status === "needs_human" ? "warn" : ""} /></td><td className="small">{r.summary}</td><td className="num">{r.latency_ms}</td></tr>)}</tbody></table></div>
    </>);
}

export function AskView() {
  const { t } = useApp();
  const [q, setQ] = useState<string | null>(null);
  const [n, setN] = useState(0);
  return (
    <><h1>{t("Ask")}</h1>
      <form className="card" id="askf" onSubmit={(e) => { e.preventDefault(); setQ(String(new FormData(e.currentTarget).get("q"))); setN(n + 1); }}>
        <label>{t("Question")}<input name="q" required placeholder={t("Which vendor excluded freight?")} /></label><button>{t("Ask")}</button></form>
      <div id="ans">{q && <AskAnswer key={n} question={q} />}</div></>);
}

export function SettingsView() {
  const { t, me, setMe, project, feature, toast, lang, setLang, reloadProjects } = useApp();
  const [d] = useLoad(async () => { const [st, ig] = await Promise.all([api("/settings"), api("/integrations")]); return { st, ig }; }, []);
  if (!d) return <p className="muted">{t("Loading…")}</p>;
  const { st, ig } = d;
  return (
    <><h1>{t("Settings")}</h1><div className="grid g2">
      <form className="card" id="prof" onSubmit={async (e) => {
        e.preventDefault(); const f = new FormData(e.currentTarget);
        try { const m = await api("/me", { method: "PATCH", body: { name: f.get("name"), theme: f.get("theme"), language: f.get("language"), phone: f.get("phone") || null, notify_channels: f.getAll("ch") } });
          setMe(m); if (m.language !== lang) await setLang(m.language); toast(t("Saved.")); } catch (er) { toast(errorText(er)); }
      }}>
        <h2>{t("Profile")}</h2>
        <label>{t("Name")}<input name="name" defaultValue={st.profile.name} minLength={2} /></label><label>{t("Email")}<input defaultValue={st.profile.email} disabled /></label>
        <label>{t("Theme")}<select name="theme" defaultValue={st.profile.theme}>{["system", "light", "dark"].map((x) => <option key={x}>{x}</option>)}</select></label>
        <label>{t("Language")}<select name="language" defaultValue={lang}><option value="en">English</option><option value="ta">தமிழ்</option><option value="hi">हिन्दी</option></select></label>
        <label>{t("Phone for SMS / calls")}<input name="phone" defaultValue={st.profile.phone || ""} placeholder="+91…" /></label>
        <label>{t("Alert channels")}<select name="ch" multiple size={3} defaultValue={me?.notify_channels || []}>{["dashboard", "email", "sms"].map((c) => <option key={c}>{c}</option>)}</select></label>
        <button>{t("Save")}</button></form>
      <div className="card"><h2>{t("Integrations")}</h2><table><tbody>
        {Object.entries(ig.email).map(([k, v]: any) => <tr key={k}><td>{k}</td><td><Chip label={v.connected ? "connected" : "not connected"} cls={v.connected ? "ok" : ""} /></td>
          <td>{!v.connected && k !== "imap" && <button className="ghost" data-oauth={k} onClick={async () => { try { location.href = (await api(`/integrations/${k}/connect`)).authorize_url; } catch (e) { toast(errorText(e)); } }}>{t("Connect")}</button>}</td></tr>)}
        <tr><td>{t("SMTP email")}</td><td><Chip label={ig.smtp_configured ? "configured" : "outbox only"} cls={ig.smtp_configured ? "ok" : ""} /></td><td /></tr>
        <tr><td>{t("Twilio SMS / calls")}</td><td><Chip label={ig.twilio_configured ? "configured" : "outbox only"} cls={ig.twilio_configured ? "ok" : ""} /></td><td /></tr></tbody></table>
        <p className="small muted">Mailbox access is read-only; the app never sends from your mailbox.</p>
        <button className="ghost" id="testalert" onClick={async () => { await api("/integrations/test-alert", { method: "POST" }); toast(t("Test alert sent.")); }}>{t("Send a test alert")}</button></div>
      <AiModelsCard ai={st.ai_models} />
      <PreferencesCard />
      <div className="card"><h2>{t("Data")}</h2>{project ? (<><p>{project.name}</p><div className="row">
        {feature("project_export") && <a className="btn" href={`/api/v1/projects/${project.id}/export`}>{t("Export project (ZIP)")}</a>}
        <button className="danger" id="delp" onClick={async () => { if (!confirm(`Delete "${project.name}" and all its documents? This cannot be undone.`)) return;
          await api(`/projects/${project.id}`, { method: "DELETE" }); store.set("pd_project", ""); await reloadProjects(); location.href = "/"; }}>{t("Delete project")}</button></div></>)
        : <p className="muted">{t("No project.")}</p>}<p className="small muted">Version {st.about.app_version}</p></div>
    </div></>);
}

/** Vendor bid portal (UJ-04): token-scoped, no sign-in. */
export function PortalView({ token }: { token: string }) {
  const [p, setP] = useState<any>(undefined);
  const [scope, setScope] = useState<Record<string, { treatment: string; amount?: number }>>({});
  const [err, setErr] = useState("");
  const [rcpt, setRcpt] = useState<any>(null);
  const [asked, setAsked] = useState(false);
  const [left, setLeft] = useState("");
  const load = async () => { const r = await fetch(`/api/v1/portal/${token}`); setP(r.ok ? await r.json() : null); };
  useEffect(() => { document.documentElement.dataset.theme = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"; document.title = "Submit your bid"; load(); }, [token]); // eslint-disable-line
  useEffect(() => {
    if (!p?.closes_at || p.closed) return; const closes = new Date(p.closes_at).getTime();
    const tk = () => { const ms = closes - Date.now(); if (ms <= 0) { load(); return; } setLeft(`(${Math.floor(ms / 864e5)}d ${Math.floor(ms / 36e5) % 24}h ${Math.floor(ms / 6e4) % 60}m left)`); };
    tk(); const iv = setInterval(tk, 30000); return () => clearInterval(iv);
  }, [p]); // eslint-disable-line
  if (p === undefined) return <p className="muted">Loading…</p>;
  if (p === null) return <div className="card badbox"><h1>This bid link is not valid</h1><p>Please contact the buyer for a new link.</p></div>;
  return (
    <>{rcpt && <div className="card rec"><h2>Bid received</h2>Receipt <b className="mono">{rcpt.receipt_no}</b> · version {rcpt.version} · {new Date(rcpt.received_at).toLocaleString()}. A copy has been emailed to you.</div>}
      <h1>{p.package.title}</h1><p className="muted">{p.project} · <span className="mono">{p.package.rfq_ref}</span> · for {p.vendor}</p>
      <div className={`card ${p.closed ? "badbox" : "rec"}`}>{p.closed ? <b>Bidding has closed.</b> : <>Bids close <b>{p.closes_at ? new Date(p.closes_at).toLocaleString() : "—"}</b> <span id="cd" className="muted">{left}</span></>}</div>
      {p.spec_files.length > 0 && <div className="card"><h2>Specification</h2>{p.spec_files.map((f: any) => <div key={f.id}><a href={`/api/v1/portal/${token}/files/${f.id}`}>{f.filename}</a></div>)}</div>}
      {p.submissions.length > 0 && <div className="card"><h2>Your submissions</h2>{p.submissions.map((s: any) => <div key={s.version}>Version {s.version} · receipt <span className="mono">{s.receipt_no}</span> · {new Date(s.received_at).toLocaleString()}</div>)}
        <p className="small muted">You may replace your bid before the deadline; every version is kept.</p></div>}
      {!p.closed && (<>
        <form className="card" id="bid" onSubmit={async (e) => {
          e.preventDefault(); const fd = new FormData(e.currentTarget);
          const sc = Object.fromEntries(p.scope_lines.map((l: any) => [l.code, scope[l.code] || { treatment: "included" }]));
          fd.set("scope", JSON.stringify(sc)); if (!(fd.getAll("files")[0] as File)?.size) fd.delete("files");
          const r = await fetch(`/api/v1/portal/${token}/submit`, { method: "POST", body: fd }); const j = await r.json();
          if (!r.ok) { setErr(j.errors ? j.errors.map((x: any) => `${x.field}: ${x.message}`).join("; ") : j.detail || j.title); return; }
          setErr(""); setRcpt(j); window.scrollTo(0, 0); setTimeout(load, 4000);
        }}>
          <h2>Your bid</h2><div className="grid g2">
            <label>Company legal name<input name="legal_name" required minLength={2} /></label><label>GSTIN or tax ID<input name="tax_id" /></label>
            <label>Contact person<input name="contact_person" required /></label><label>Phone<input name="phone" required /></label>
            <label>Total price<input name="total_price" type="number" min={1} step="any" required /></label><label>Currency<input name="currency" defaultValue="INR" maxLength={3} /></label>
            <label>Delivery (weeks after approved drawings)<input name="delivery_weeks" type="number" min={1} required /></label><label>Price validity (days)<input name="validity_days" type="number" min={1} required /></label></div>
          <h3>Scope checklist</h3><table><tbody>{p.scope_lines.map((l: any) => { const s = scope[l.code] || { treatment: "included" }; return (
            <tr key={l.code}><td>{l.description}</td><td><select data-scope={l.code} aria-label={`${l.description} treatment`} style={{ width: "auto" }} value={s.treatment} onChange={(e) => setScope({ ...scope, [l.code]: { treatment: e.target.value, amount: s.amount } })}>
              <option value="included">Included</option><option value="excluded">Excluded</option><option value="priced_separately">Priced separately</option></select></td>
              <td>{s.treatment === "priced_separately" && <input type="number" min={0} data-amt={l.code} aria-label={`${l.description} amount`} placeholder="Amount" onChange={(e) => setScope({ ...scope, [l.code]: { ...s, amount: +e.target.value } })} />}</td></tr>); })}</tbody></table>
          <label style={{ marginTop: 12 }}>Files (PDF, DOCX, XLSX, images, ZIP; max 50 MB each)<input type="file" name="files" multiple /></label>
          <div className="err" id="err">{err}</div><button>Submit bid</button></form>
        {asked ? <div className="card"><p>Thank you. Your question has been sent to the buyer.</p></div> : (
          <form className="card" id="q" onSubmit={async (e) => { e.preventDefault(); const r = await fetch(`/api/v1/portal/${token}/question`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question: new FormData(e.currentTarget).get("question") }) }); if (r.ok) setAsked(true); }}>
            <h2>Ask a clarification question</h2><textarea name="question" rows={3} minLength={5} required aria-label="Question" /><button className="ghost">Send question</button></form>)}
      </>)}
      {p.clarifications.length > 0 && <div className="card"><h2>Clarifications shared with all bidders</h2>{p.clarifications.map((c: any, i: number) => <p key={i}><b>Q:</b> {c.question}<br /><b>A:</b> {c.answer}</p>)}</div>}
    </>);
}
