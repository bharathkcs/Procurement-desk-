"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ReactNode, useState } from "react";
import { api, beacon, errorText, store } from "@/lib/api";
import { useApp, useLoad } from "@/lib/app";
import { Chip, RiskChip } from "../ui";

const DEFAULT_WIDGETS = [{ key: "needs_you", visible: true }, { key: "agent_status", visible: true }, { key: "top_risks", visible: true }, { key: "since_yesterday", visible: true }];

export function HomeView() {
  const { t, me, project, feature, tick, toast, rc, agents } = useApp();
  const [d, err, reload] = useLoad(async () => {
    const pid = project!.id;
    const [dec, al, its, pks, runs] = await Promise.all([api(`/decisions/pending?project_id=${pid}`), feature("global_watch") ? api(`/alerts?project_id=${pid}`) : [],
      api(`/projects/${pid}/items`), api(`/projects/${pid}/packages`), api(`/runs?project_id=${pid}&limit=30`).catch(() => ({ items: [] }))]);
    return { dec, al, its, pks, runs };
  }, [project?.id, tick]);
  if (err) return <div className="card badbox">{errorText(err)}</div>;
  if (!d) return <p className="muted">{t("Loading…")}</p>;
  const h = new Date().getHours();
  const pk = Object.fromEntries(d.pks.map((p: any) => [p.code, p.id]));
  const open = d.al.filter((a: any) => a.status === "open");
  const risky = d.its.filter((i: any) => i.risk).slice(0, 5);
  const since = Date.now() - 864e5;
  const recent = (d.runs.items || []).filter((r: any) => new Date(r.started_at).getTime() >= since && r.status !== "failed").slice(0, 6);
  const decide = async (id: string, chosen: string) => {
    try { await api("/decisions", { method: "POST", body: { decision_id: id, chosen } }); beacon("decision", { type: "email_match" }); reload(); } catch (e) { toast(errorText(e)); }
  };
  const W: Record<string, ReactNode> = {
    needs_you: (
      <div key="needs_you" id="w-needs-you">
        <h2>{t("Needs you")}</h2>
        {d.dec.length ? d.dec.map((x: any) => x.type === "award" ? (
          <div key={x.id} className="card rec"><b>{x.subject.summary}</b>
            <div className="row" style={{ marginTop: 8 }}><Link className="btn" href={`/package/?id=${pk[x.subject.package_code]}`}>{t("Review")}</Link></div></div>
        ) : x.type === "email_match" ? (
          <div key={x.id} className="card warnbox"><b>{x.subject.summary}</b>
            <div className="row" style={{ marginTop: 8 }}>{(x.subject.options || []).map((o: string) => <button key={o} className="ghost" onClick={() => decide(x.id, o)}>Yes, {o}</button>)}
              <button className="ghost" onClick={() => decide(x.id, "not_a_bid")}>{t("Not a bid")}</button></div></div>
        ) : <div key={x.id} className="card warnbox">{x.subject.summary || x.type}</div>) : <div className="card muted">{t("Nothing waiting for you.")}</div>}
        {open.length > 0 && (<><h2>{t("Alerts")}</h2>{open.slice(0, 3).map((a: any) => (
          <div key={a.id} className={`card ${a.severity >= 8 ? "badbox" : "warnbox"}`}>{a.message} <Link href="/alerts/">{t("Open")}</Link></div>))}</>)}
      </div>),
    top_risks: (
      <div key="top_risks" id="w-top-risks">
        <h2>{t("Items most at risk")}</h2>
        <div className="card">
          {risky.length ? (
            <table><thead><tr><th>{t("Item")}</th><th>{t("Required on site")}</th><th>{t("Late chance")}</th></tr></thead>
              <tbody>{risky.map((i: any) => <tr key={i.id}><td><Link href={`/item/?id=${i.id}`}>{i.code}</Link> {i.name}</td><td>{i.required_on_site}</td><td><RiskChip p={i.risk.p_late} /></td></tr>)}</tbody></table>
          ) : <p className="muted">{t("No risk results yet.")}</p>}
          {d.its.filter((i: any) => i.date_needed).map((i: any) => <p key={i.id} className="small"><Chip label={t("date needed")} cls="" /> <Link href={`/item/?id=${i.id}`}>{i.code}</Link></p>)}
        </div>
      </div>),
    agent_status: (
      <div key="agent_status" id="w-agent-status"><h2>{t("Agents")}</h2>
        <div className="card"><table><tbody>{agents.map((a) => <tr key={a.code}><td>{a.code} {a.name}</td>
          <td><Chip label={a.status.replace(/_/g, " ")} cls={a.status === "done" ? "ok" : a.status === "waiting_for_you" ? "warn" : ""} /></td></tr>)}</tbody></table>
          <Link href="/agents/">{t("Open")}</Link></div></div>),
    since_yesterday: (
      <div key="since_yesterday" id="w-since-yesterday"><h2>{t("Since yesterday")}</h2>
        <div className="card">{recent.length ? <ul>{recent.map((r: any) => <li key={r.id} className="small"><b>{r.agent}</b> {r.summary}</li>)}</ul>
          : <p className="muted">{t("Nothing new since yesterday.")}</p>}<Link href="/activity/">{t("Activity log")}</Link></div></div>),
  };
  const order = ((rc["ui.home_widgets"] as any[]) || DEFAULT_WIDGETS).filter((w) => w.visible !== false && W[w.key]);
  return (
    <>
      <h1>{t(h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening")}, {me!.name}</h1>
      <p className="muted">{project!.name}</p>
      <div className="grid g2">{order.map((w) => W[w.key])}</div>
    </>
  );
}

export function NewProjectView() {
  const { t, toast, reloadProjects } = useApp();
  const router = useRouter();
  const [pid, setPid] = useState<string | null>(null);
  const [prop, setProp] = useState<any>(null);
  const [files, setFiles] = useState<FileList | null>(null);
  const [tick, setTick] = useState<Record<string, boolean>>({});
  if (!pid) return (
    <><h1>{t("Start a new project")}</h1>
      <form className="card" onSubmit={async (e) => {
        e.preventDefault(); const f = Object.fromEntries(new FormData(e.currentTarget));
        try { const p = await api("/projects", { method: "POST", body: f }); store.set("pd_project", p.id); await reloadProjects(); setPid(p.id); } catch (er) { toast(errorText(er)); }
      }}>
        <div className="grid g2"><label>{t("Project name")}<input name="name" required minLength={2} /></label><label>{t("Site city")}<input name="site_city" /></label>
          <label>{t("Currency")}<input name="currency" defaultValue="INR" maxLength={3} /></label><label>{t("Time zone")}<input name="timezone" defaultValue="Asia/Kolkata" /></label></div>
        <button>{t("Create project")}</button></form></>);
  return (
    <><h1>{t("Upload project files")}</h1>
      <div className="card"><input type="file" multiple accept=".pdf,.csv" aria-label="Project files" onChange={(e) => setFiles(e.target.files)} />
        <div style={{ marginTop: 10 }}><button onClick={async () => {
          const fd = new FormData(); Array.from(files || []).forEach((x) => fd.append("files", x));
          try { const r = await api(`/projects/${pid}/files`, { method: "POST", body: fd }); beacon("file_upload"); setProp(r.proposals);
            setTick(Object.fromEntries([...r.proposals.packages.map((k: any) => ["p:" + k.code, true]), ...r.proposals.items.map((i: any) => ["i:" + i.code, true])])); } catch (er) { toast(errorText(er)); }
        }}>{t("Upload and propose")}</button></div></div>
      {prop && (
        <div className="card"><h2>{t("Proposed packages")}</h2>
          {prop.packages.map((k: any) => <label key={k.code} className="row"><input type="checkbox" style={{ width: "auto" }} checked={!!tick["p:" + k.code]} onChange={(e) => setTick({ ...tick, ["p:" + k.code]: e.target.checked })} /> <b>{k.code}</b> {k.title} <span className="small muted">{k.source.filename} p.{k.source.page}</span></label>)}
          <h2>{t("Proposed items")}</h2>
          {prop.items.map((i: any) => <label key={i.code} className="row"><input type="checkbox" style={{ width: "auto" }} checked={!!tick["i:" + i.code]} onChange={(e) => setTick({ ...tick, ["i:" + i.code]: e.target.checked })} /> <b>{i.code}</b> {i.name} {i.required_on_site ? <span className="small muted">{i.required_on_site}</span> : <Chip label={t("date needed")} cls="" />} <span className="small muted">{i.source.file} row {i.source.row}</span></label>)}
          {prop.questions.map((q: any) => <p key={q.item_code} className="card warnbox">{q.question} <span className="small muted">({q.confidence})</span></p>)}
          <button onClick={async () => {
            const pk = Object.keys(tick).filter((k) => k.startsWith("p:") && tick[k]).map((k) => k.slice(2));
            const it = Object.keys(tick).filter((k) => k.startsWith("i:") && tick[k]).map((k) => k.slice(2));
            try { await api(`/projects/${pid}/proposals/confirm`, { method: "POST", body: { package_codes: pk, item_codes: it } }); toast(t("Project set up.")); router.push("/packages/"); } catch (er) { toast(errorText(er)); }
          }}>{t("Create")}</button></div>)}
    </>);
}
