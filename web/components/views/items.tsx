"use client";
import Link from "next/link";
import { useState } from "react";
import { api, beacon, errorText, pct } from "@/lib/api";
import { useApp, useLoad } from "@/lib/app";
import { Chip, RiskChip, useFmtDate, useOpenSource } from "../ui";
import { RouteStrip, SubmittalSplit, TechDetails } from "./extra";

export function ItemsView() {
  const { t, project, tick } = useApp();
  const [its] = useLoad(() => api<any[]>(`/projects/${project!.id}/items`), [project?.id, tick]);
  return (
    <><h1>{t("Items")}</h1><div className="card"><table><thead><tr><th>{t("Item")}</th><th>{t("Vendor")}</th><th>{t("Required on site")}</th><th>{t("Submittal")}</th><th>{t("Late chance")}</th></tr></thead>
      <tbody>{(its || []).map((i) => <tr key={i.id}><td><Link href={`/item/?id=${i.id}`}>{i.code}</Link> {i.name}</td><td>{i.vendor || "—"}</td>
        <td>{i.date_needed ? <Chip label={t("date needed")} cls="" /> : i.required_on_site}</td>
        <td><Chip label={i.submittal_state.replace("_", " ")} cls={i.submittal_state === "approved" ? "ok" : i.submittal_state === "rejected" ? "bad" : ""} /></td>
        <td>{i.risk ? <RiskChip p={i.risk.p_late} /> : "—"}</td></tr>)}</tbody></table></div></>);
}

function RiskPanel({ id, r }: { id: string; r: any }) {
  const { t, feature, toast } = useApp();
  const [sel, setSel] = useState<string[]>([]);
  const [out, setOut] = useState<any>(null);
  const d = (s: string) => new Date(s).getTime();
  const lo = Math.min(d(r.arrival.p10), d(r.required_on_site)) - 864e5 * 20, hi = Math.max(d(r.arrival.p90), d(r.required_on_site)) + 864e5 * 20;
  const x = (s: string) => ((d(s) - lo) / (hi - lo)) * 100;
  const toggle = async (a: string, on: boolean) => {
    const next = on ? [...sel, a] : sel.filter((s) => s !== a); setSel(next);
    if (!next.length) { setOut(null); return; }
    try { setOut({ n: next.length, r: (await api(`/items/${id}/risk/what-if`, { method: "POST", body: { actions: next } })).result }); } catch (e) { toast(errorText(e)); }
  };
  return (
    <><p><b>{pct(r.p_late)}</b> chance of arriving after {r.required_on_site} · expected delay {r.expected_delay_days} days · {r.n_sims.toLocaleString()} simulations, seed {r.seed}</p>
      <div className="bar" aria-label="Arrival range"><div className="range" style={{ left: `${x(r.arrival.p10)}%`, width: `${x(r.arrival.p90) - x(r.arrival.p10)}%` }} />
        <div className="p50" style={{ left: `${x(r.arrival.p50)}%` }} /><div className="ros" style={{ left: `${x(r.required_on_site)}%` }} />
        <span className="lbl" style={{ left: `${x(r.arrival.p10)}%` }}>{r.arrival.p10}</span><span className="lbl" style={{ left: `${x(r.arrival.p90)}%` }}>{r.arrival.p90}</span>
        <span className="lbl" style={{ left: `${x(r.required_on_site)}%`, color: "var(--bad)", top: -16 }}>needed {r.required_on_site}</span></div>
      <p className="small muted">{r.narrative}</p><h3>{t("Top reasons")}</h3><ul>{r.drivers.map((x: any) => <li key={x.text}>{x.text}</li>)}</ul>
      {feature("what_if") && (<><h3>{t("What if?")}</h3>{r.actions.map((a: any) => (
        <label key={a.action} className="row" style={{ color: "var(--ink)" }}><input type="checkbox" data-wi={a.action} style={{ width: "auto" }} checked={sel.includes(a.action)} onChange={(e) => toggle(a.action, e.target.checked)} /> {a.label}
          <span className="muted small">late chance {pct(r.p_late)} → {pct(a.p_late_after)}, saves {a.days_saved_p50} days</span></label>))}
        <p id="wi-out" className="small">{out && <>With {out.n} action(s): late chance <b>{pct(r.p_late)} → {pct(out.r.p_late)}</b>, most likely arrival {out.r.arrival.p50}.</>}</p></>)}
    </>);
}

function SubmittalPanel({ e }: { e: any }) {
  const { t } = useApp();
  const open = useOpenSource();
  const [split, setSplit] = useState(false);
  const r = e.result, src = Object.fromEntries(e.sources.map((s: any) => [s.id, s]));
  return (
    <><div className="row space"><p><b>{e.summary}</b> <Chip label={r.overall.replace(/_/g, " ")} cls={r.overall === "APPROVED" ? "ok" : r.overall === "REVISE_AND_RESUBMIT" ? "bad" : "warn"} /></p>
        <button className="ghost" id="split-toggle" aria-pressed={split} onClick={() => setSplit(!split)}>{t(split ? "Table view" : "Side by side")}</button></div>
      {split ? <SubmittalSplit e={e} /> : <table><thead><tr><th>{t("Clause")}</th><th>{t("Spec requires")}</th><th>{t("Submittal states")}</th><th>{t("Verdict")}</th><th>{t("Rule")}</th></tr></thead><tbody>
        {r.checks.map((c: any, i: number) => <tr key={i}><td>{c.req_code} {c.parameter}</td><td className="cell-link" data-ssrc={c.spec_source_id} onClick={() => open(src[c.spec_source_id])}>{c.spec}</td>
          <td className={c.submittal_source_id ? "cell-link" : ""} onClick={() => c.submittal_source_id && open(src[c.submittal_source_id])}>{c.submittal || "—"}</td><td><Chip label={c.verdict} /></td><td className="small mono">{c.rule}</td></tr>)}</tbody></table>}
      {r.not_in_submittal.length > 0 && <p className="small">Not stated in the submittal: {r.not_in_submittal.join(", ")}</p>}
      {r.not_in_spec.length > 0 && <p className="small">Not covered by the spec: {r.not_in_spec.join(", ")}</p>}
      {r.comment_draft.length > 0 && <details><summary>{t("Draft response to vendor")}</summary><textarea rows={6} aria-label="Draft response" defaultValue={r.comment_draft.join("\n")} /></details>}
      <TechDetails env={e} />
    </>);
}

function AltPanel({ e }: { e: any }) {
  const { t } = useApp();
  const r = e.result;
  if (!r.alternatives.length) return <><p>{e.summary}</p>{r.request_draft && <details><summary>{t("Draft request to vendors")}</summary><b>{r.request_draft.subject}</b><pre className="small" style={{ whiteSpace: "pre-wrap" }}>{r.request_draft.body}</pre></details>}</>;
  return (
    <><p>{e.summary}</p>{r.alternatives.map((a: any) => (
      <details key={a.product} className="card"><summary><b>{a.product}</b> by {a.manufacturer || ""} · meets {a.requirements_met} of {a.requirements_total}{" "}
        {a.all_mandatory_met ? <Chip label="all mandatory met" cls="ok" /> : <Chip label="falls short" cls="bad" />} {a.needs_review.length > 0 && <Chip label={`needs review: ${a.needs_review.join(", ")}`} cls="warn" />}</summary>
        <table><tbody>{a.checks.map((c: any, i: number) => <tr key={i}><td>{c.parameter}</td><td>{c.spec}</td><td><Chip label={c.verdict} /></td><td className="small mono">{c.rule}</td></tr>)}</tbody></table>
        <p className="small muted">Datasheet: {a.datasheet}</p></details>))}
      {r.category_lead_time && <p className="small muted">Lead time {r.category_lead_time.low_weeks}–{r.category_lead_time.high_weeks} weeks ({r.category_lead_time.label}).</p>}</>);
}

export function ItemView({ id }: { id: string }) {
  const { t, toast, feature, rc, tick } = useApp();
  const fmt = useFmtDate();
  const [d, err, reload] = useLoad(async () => { const [it, pp] = await Promise.all([api(`/items/${id}`), api(`/items/${id}/passport`)]); return { it, pp }; }, [id, tick]);
  const [file, setFile] = useState<File | null>(null);
  const [alt, setAlt] = useState<any>(null);
  if (err) return <div className="card badbox">{errorText(err)}</div>;
  if (!d) return <p className="muted">{t("Loading…")}</p>;
  const { it, pp } = d;
  const lt = it.lead_time?.result, rk = it.risk?.status === "ok" ? it.risk.result : null, sub = it.submittal, a8 = alt || it.alternatives;
  const showAlt = feature("alternatives") && (a8 || (rk && rk.p_late >= (rc["agents.A8.trigger_p_late"] ?? 0.6)));
  return (
    <>
      <div className="row space"><div><h1>{it.code} · {it.name}</h1><span className="muted">{it.vendor || "No vendor yet"}</span></div>{rk && <RiskChip p={rk.p_late} />}</div>
      {(it.route?.length || 0) > 0 && <RouteStrip route={it.route} origin={it.origin_city} alerts={it.alerts} />}
      {it.date_needed && (
        <form className="card warnbox" id="ros" onSubmit={async (e) => { e.preventDefault(); const f = new FormData(e.currentTarget);
          try { await api(`/items/${id}`, { method: "PATCH", body: { required_on_site: f.get("d"), total_float_days: f.get("f") ? +String(f.get("f")) : null } }); reload(); } catch (er) { toast(errorText(er)); } }}>
          <b>{t("Date needed.")}</b> This item has no required-on-site date, so it is left out of risk.
          <div className="row"><input type="date" name="d" required style={{ width: "auto" }} aria-label="Required on site" /><input type="number" name="f" placeholder={t("Total float (days)")} aria-label="Total float (days)" style={{ width: 180 }} /><button>{t("Save")}</button></div></form>)}
      {it.alerts.map((a: any) => <div key={a.id} className={`card ${a.severity >= 8 ? "badbox" : "warnbox"}`}>Severity {a.severity}: {a.message}</div>)}
      <div className="grid g2"><div>
        <div className="card"><h2>{t("Delivery risk")}</h2>{rk ? <><RiskPanel id={id} r={rk} /><TechDetails env={it.risk} /></> : <p className="muted">{it.risk?.summary || "Risk appears once a lead-time range and a required-on-site date exist."}</p>}</div>
        <div className="card"><h2>{t("Lead time")}</h2>{lt?.weeks ? (<><p><b>{lt.weeks.p10}–{lt.weeks.p90} weeks</b> (most likely {lt.weeks.p50}) after release on {lt.release_date} <span className="muted small">({lt.release_date_basis})</span></p>
          <p className="small">Method: <Chip label={lt.method} cls={lt.method === "ml" ? "ok" : "warn"} /> · vendor quote {lt.vendor_quote_weeks} weeks · {lt.note}</p><ul>{lt.drivers.map((x: any) => <li key={x.text}>{x.text}</li>)}</ul><TechDetails env={it.lead_time} /></>)
          : <p className="muted">{it.lead_time?.summary || "No estimate yet."}</p>}</div>
      </div><div>
        <div className="card"><h2>{t("Passport")}</h2><ul className="timeline">{pp.length ? pp.map((e: any, i: number) => <li key={i}><b>{e.event.replace(/_/g, " ")}</b> <span className="small muted">{fmt(e.at)} · {e.agent}</span><div className="small">{e.summary}</div></li>) : <li className="muted">{t("No events yet.")}</li>}</ul></div>
      </div></div>
      <div className="card"><div className="row space"><h2>{t("Submittal check")}</h2>
        <div className="row" style={{ margin: 0 }}><input type="file" id="subf" accept=".pdf" aria-label="Submittal PDF" style={{ width: "auto" }} onChange={(e) => setFile(e.target.files?.[0] || null)} />
          <button className="ghost" id="subup" onClick={async () => { if (!file) return; const fd = new FormData(); fd.append("file", file);
            try { await api(`/items/${id}/submittals`, { method: "POST", body: fd }); beacon("file_upload"); reload(); } catch (e) { toast(errorText(e)); } }}>{t("Upload submittal")}</button></div></div>
        {sub ? <SubmittalPanel e={sub} /> : <p className="muted">{t("No submittal reviewed yet.")}</p>}</div>
      {showAlt && <div className="card"><h2>{t("Alternatives")}</h2><div id="alts">{a8 ? <AltPanel e={a8} /> :
        <button id="see-alt" onClick={async () => { try { setAlt(await api(`/items/${id}/alternatives`)); } catch (e) { toast(errorText(e)); } }}>{t("See alternatives")}</button>}</div></div>}
    </>);
}
