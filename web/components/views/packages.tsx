"use client";
import Link from "next/link";
import { useState } from "react";
import { api, beacon, errorText, inr } from "@/lib/api";
import { useApp, useLoad } from "@/lib/app";
import { AskAnswer, Chip, TrustChip, useFmtDate, useOpenSource } from "../ui";
import { FilesTab, QuestionsTab, Tabs, TechDetails } from "./extra";

export function PackagesView() {
  const { t, project, toast } = useApp();
  const fmt = useFmtDate();
  const [ps, , reload] = useLoad(() => api<any[]>(`/projects/${project!.id}/packages`), [project?.id]);
  return (
    <><h1>{t("Packages and bids")}</h1>
      <div className="card"><table><thead><tr><th>{t("Package")}</th><th>RFQ</th><th>{t("Status")}</th><th>{t("Deadline")}</th></tr></thead>
        <tbody>{(ps || []).map((p) => <tr key={p.id}><td><Link href={`/package/?id=${p.id}`}>{p.code}</Link> {p.title}</td><td className="mono">{p.rfq_ref}</td><td><Chip label={p.status} cls="" /></td><td>{fmt(p.deadline)}</td></tr>)}</tbody></table></div>
      <form className="card" onSubmit={async (e) => { e.preventDefault(); const f = e.currentTarget; try { await api(`/projects/${project!.id}/packages`, { method: "POST", body: Object.fromEntries(new FormData(f)) }); f.reset(); reload(); } catch (er) { toast(errorText(er)); } }}>
        <h2>{t("New package")}</h2>
        <div className="grid g3"><label>{t("Code")}<input name="code" required pattern="[A-Za-z0-9-]+" placeholder="SWG-02" /></label><label>{t("Title")}<input name="title" required /></label><label>{t("Category")}<input name="category" defaultValue="switchgear" /></label></div>
        <button>{t("Create package")}</button></form></>);
}

function Leveling({ lev, award, vendors, pkg, onDone }: any) {
  const { t, toast, feature, drawer } = useApp();
  const open = useOpenSource();
  const [other, setOther] = useState(lev.result.recommended?.vendor || "");
  const [reason, setReason] = useState("");
  const r = lev.result, vs = r.vendors.filter((v: any) => v.quoted_total != null), src = Object.fromEntries(lev.sources.map((s: any) => [s.id, s]));
  const label = Object.fromEntries(vendors.map((v: any) => [v.name, v.label]));
  const scopes: string[] = Array.from(new Set(vs.flatMap((v: any) => v.adders.map((a: any) => a.scope))));
  const Cell = ({ children, sid }: any) => sid ? <td className="num cell-link" data-src={sid} title={t("Open the source")} onClick={() => open(src[sid])}>{children}</td> : <td className="num">{children}</td>;
  const rec = r.recommended;
  const isRisky = (v: string) => (label[v] || vs.find((x: any) => x.vendor === v)?.trust_label) === "HIGH_RISK";
  const minReason = (v: string) => (isRisky(v) ? 20 : rec && v !== rec.vendor ? 10 : 0);       // BR: other vendor / HIGH_RISK needs a typed reason
  const otherRisk = isRisky(other);
  const [ack, setAck] = useState(false);
  const reasonOk = reason.trim().length >= minReason(other);
  const doAward = async (chosen: string) => {
    if (reason.trim().length < minReason(chosen)) {
      toast(t(isRisky(chosen) ? "A high-risk vendor needs a reason of at least 20 characters." : "Please give a reason of at least 10 characters.")); return;
    }
    if (isRisky(chosen) && !ack) { toast(t("Confirm that you accept the vendor's red flags.")); return; }
    try { await api("/decisions", { method: "POST", body: { decision_id: award.id, chosen, reason: reason || null } }); beacon("decision", { type: "award" });
      toast(t("Award confirmed. Lead time and risk are being updated.")); onDone(); } catch (e) { toast(errorText(e)); }
  };
  const ask = (q: string) => drawer(t("Ask why"), <><p><b>{q}</b></p><AskAnswer question={q} scope={{ agent: ["A3_bid_leveling"] }} /></>);
  return (
    <>
      <div className="card"><div className="row space"><h2>{t("Leveled comparison")}</h2><span className="small muted">confidence {lev.confidence} ({lev.confidence_band})</span></div>
        {r.suspicious_content.map((s: any, i: number) => <p key={i} className="warnbox card small">Suspicious text in {s.document} page {s.page} was flagged and ignored: “{s.text}”</p>)}
        <table><thead><tr><th></th>{vs.map((v: any) => <th key={v.vendor} className="num">{v.vendor}</th>)}</tr></thead><tbody>
          <tr><td>{t("Quoted price")}</td>{vs.map((v: any) => <Cell key={v.vendor} sid={v.quoted_source_id}>{inr(v.quoted_total)}</Cell>)}</tr>
          {scopes.map((sc) => <tr key={sc}><td>+ {sc}</td>{vs.map((v: any) => { const a = v.adders.find((x: any) => x.scope === sc);
            return a ? <Cell key={v.vendor} sid={a.source_ids[0]}>{inr(a.amount)}<div className="small muted">{a.basis.replace("_", " ")}</div></Cell> : <Cell key={v.vendor}>included</Cell>; })}</tr>)}
          <tr className="total"><td>{t("True price")}</td>{vs.map((v: any) => <td key={v.vendor} className="num">{inr(v.leveled_total)}</td>)}</tr>
          <tr><td>{t("Delivery")}</td>{vs.map((v: any) => <Cell key={v.vendor}>{v.delivery_weeks ? `${v.delivery_weeks} weeks` : "—"}</Cell>)}</tr>
          {["validity", "warranty", "payment_terms", "price_escalation", "taxes"].map((cat) => <tr key={cat}><td>{cat.replace("_", " ")}</td>{vs.map((v: any) => { const c = v.conditions.find((x: any) => x.category === cat);
            return c ? <Cell key={v.vendor} sid={c.source_ids[0]}>{c.text}</Cell> : <Cell key={v.vendor}>—</Cell>; })}</tr>)}
          <tr><td>{t("Vendor trust")}</td>{vs.map((v: any) => <td key={v.vendor} className="num"><TrustChip label={label[v.vendor] || v.trust_label} /></td>)}</tr>
        </tbody></table><TechDetails env={lev} /></div>
      {rec && (
        <div className="card rec"><h2>{t("Recommended")}: {rec.vendor}</h2><p>{rec.reason}.</p><p className="muted">{rec.narrative}</p>
          {award ? (
            <div className="row"><button id="confirm-award" onClick={() => doAward(rec.vendor)}>{t("Confirm award")}</button>
              <select id="other-v" aria-label="Vendor to award" style={{ width: "auto" }} value={other} onChange={(e) => setOther(e.target.value)}>{vs.map((v: any) => <option key={v.vendor}>{v.vendor}</option>)}</select>
              <input aria-label="Reason" placeholder={t("Reason (required for another vendor or a high-risk vendor)")} style={{ flex: 1 }} value={reason} onChange={(e) => setReason(e.target.value)} />
              <button className="ghost" id="choose-other" disabled={other === rec.vendor || !reasonOk || (otherRisk && !ack)} onClick={() => doAward(other)}>{t("Choose another vendor")}</button></div>
          ) : null}
          {award && other !== rec.vendor && (
            <p className={`small ${otherRisk ? "badbox card" : "muted"}`} id="other-why">
              {otherRisk ? <>{t("This vendor is HIGH RISK. Your reason and name are recorded with the award.")}{" "}
                <label className="row" style={{ display: "inline-flex" }}><input type="checkbox" style={{ width: "auto" }} checked={ack} onChange={(e) => setAck(e.target.checked)} /> {t("I have read the red flags and accept them")}</label></>
                : t("Choosing a vendor other than the recommendation needs a reason; it is recorded with your name.")}
              {" "}<span>({reason.trim().length}/{otherRisk ? 20 : 10})</span></p>
          )}
          {!award && pkg.awarded_vendor ? <p>{t("Awarded to")} <b>{pkg.awarded_vendor}</b>{pkg.award_reason ? `: ${pkg.award_reason}` : ""}.</p> : null}
          {feature("ask_why") && <div className="row" style={{ marginTop: 8 }}><button className="ghost" onClick={() => ask("Why not Vendor B?")}>{t("Ask why: Why not Vendor B?")}</button>
            <button className="ghost" onClick={() => ask("Where does the INR 18 lakh freight come from?")}>Where does the 18 lakh freight come from?</button></div>}
        </div>)}
      {r.clarification_drafts.length > 0 && <div className="card"><h2>{t("Clarification drafts")}</h2><ul>{r.clarification_drafts.map((c: string) => <li key={c}>{c}</li>)}</ul></div>}
    </>);
}

function VendorDrawer({ vid }: { vid: string }) {
  const { t } = useApp();
  const [v] = useLoad(() => api(`/vendors/${vid}`), [vid]);
  if (!v) return <p className="muted">…</p>;
  const a = v.assessment?.result || {};
  return (
    <><p><TrustChip label={v.label} /> <span className="muted small">{a.checks_completed_pct ?? "?"}% of checks completed{v.ml_risk_score != null ? ` · ML risk ${v.ml_risk_score < 0.01 ? "<1%" : Math.round(v.ml_risk_score * 100) + "%"}` : ""}</span></p>
      {(a.reasons || []).length > 0 && <><h3>{t("Reasons")}</h3><ul>{a.reasons.map((r: any) => <li key={r.code}>{r.text} <Chip label={r.severity || ""} cls={r.severity === "hard" ? "bad" : "warn"} /></li>)}</ul></>}
      <h3>{t("Checks")}</h3><table><thead><tr><th>{t("Check")}</th><th>{t("Result")}</th><th>{t("Source")}</th><th>{t("Checked")}</th></tr></thead><tbody>
        {v.checks.map((c: any) => <tr key={c.type}><td>{c.type.replace(/_/g, " ")}<div className="small muted">{c.evidence}</div></td><td><Chip label={c.result.replace("_", " ")} cls={c.result === "pass" ? "ok" : c.result === "fail" ? "bad" : ""} /></td><td className="small">{c.source_name || "not checked"}</td><td className="small">{c.checked_at || "—"}</td></tr>)}</tbody></table>
      {(a.next_steps || []).length > 0 && <><h3>{t("Next steps")}</h3>{a.next_steps.map((s: any) => <details key={s.text} className="card"><summary>{s.text}</summary><b>{s.email_draft.subject}</b><pre className="small" style={{ whiteSpace: "pre-wrap" }}>{s.email_draft.body}</pre></details>)}</>}</>);
}

export function PackageView({ id }: { id: string }) {
  const { t, project, toast, feature, tick, drawer } = useApp();
  const fmt = useFmtDate();
  const [d, err, reload] = useLoad(async () => {
    const pid = project!.id;
    const [p, bids, vendors, clar, dec] = await Promise.all([api(`/packages/${id}`), api(`/packages/${id}/bids`), api(`/packages/${id}/vendors`), api(`/packages/${id}/clarifications`), api(`/decisions/pending?project_id=${pid}`)]);
    let lev = null; try { lev = await api(`/packages/${id}/leveling`); } catch { /* not leveled yet */ }
    return { p, bids, vendors, clar, dec, lev };
  }, [id, tick]);
  const [preview, setPreview] = useState<any[] | null>(null);
  if (err) return <div className="card badbox">{errorText(err)}</div>;
  if (!d) return <p className="muted">{t("Loading…")}</p>;
  const { p, bids, vendors, clar, dec, lev } = d;
  const award = dec.find((x: any) => x.type === "award" && x.subject.package_code === p.code);
  const steps: [string, boolean][] = [["Bids received", bids.bids.length > 0], ["Vendors checked", vendors.some((v: any) => v.label !== "NOT_CHECKED")], ["Bids compared", !!lev], ["Award: your decision", p.status === "awarded"]];
  const nowIdx = steps.findIndex((s) => !s[1]);
  const call = async (fn: () => Promise<any>, msg?: string) => { try { await fn(); if (msg) toast(t(msg)); reload(); } catch (e) { toast(errorText(e)); } };
  return (
    <>
      <div><h1>{p.code} · {p.title}</h1><span className="mono muted">{p.rfq_ref}</span> <Chip label={p.status} cls="" /> {p.awarded_vendor && <>{t("Awarded to")} <b>{p.awarded_vendor}</b></>}</div>
      <div className="tracker">{steps.map((s, i) => <div key={s[0]} className={s[1] ? "on" : i === nowIdx ? "now" : ""}>{t(s[0])}</div>)}</div>
      {p.opened_early_by && <p className="small warnbox card">Opened early by {p.opened_early_by}</p>}
      <Tabs tabs={[
        ["overview", t("Overview"), <>
      {lev && <Leveling lev={lev} award={award} vendors={vendors} pkg={p} onDone={reload} />}
      <div className="grid g2">
        <div className="card"><h2>{t("Vendors")}</h2>{vendors.length ? <table><tbody>{vendors.map((v: any) => <tr key={v.name}><td>{v.id ? <button className="link" data-vendor={v.id} onClick={() => drawer(v.name, <VendorDrawer vid={v.id} />)}>{v.name}</button> : v.name}</td><td><TrustChip label={v.label} /></td></tr>)}</tbody></table> : <p className="muted">{t("Vendor checks run when bids close.")}</p>}</div>
        <div className="card"><h2>{t("Bids")}</h2>
          <table><thead><tr><th>{t("Vendor")}</th><th>{t("Version")}</th><th>{t("Received")}</th><th>{t("Status")}</th></tr></thead><tbody>
            {bids.bids.map((b: any) => <tr key={b.id}><td>{b.vendor}</td><td>v{b.version} {b.late && <Chip label={t("late")} cls="bad" />}</td><td>{fmt(b.received_at)}<div className="small mono muted">{b.receipt_no}</div></td><td><Chip label={b.status} cls={b.status === "sealed" ? "" : "ok"} /></td></tr>)}</tbody></table>
          {bids.not_yet_submitted.length > 0 && <p className="small">Not yet submitted: {bids.not_yet_submitted.join(", ")}</p>}
          {p.status === "open" && <button className="ghost" id="early" onClick={() => { const reason = prompt("Opening bids before the deadline is logged with your name. Reason:"); if (reason) call(() => api(`/packages/${id}/open-early`, { method: "POST", body: { reason } })); }}>{t("Open early")}</button>}
        </div>
      </div>
      {feature("bid_links") && (
        <div className="card"><h2>{t("Invite bidders")}</h2>
          {bids.tracker.length > 0 && <table><thead><tr><th>{t("Vendor")}</th><th>{t("Status")}</th><th>{t("Opened")}</th><th>{t("Submitted")}</th><th></th></tr></thead><tbody>
            {bids.tracker.map((x: any) => <tr key={x.id}><td>{x.vendor}<div className="small muted">{x.email}</div></td><td><Chip label={x.status} cls="" /></td><td>{fmt(x.opened_at)}</td><td>{fmt(x.submitted_at)}</td>
              <td>{["invited", "opened"].includes(x.status) && <button className="ghost" onClick={() => call(() => api(`/invites/${x.id}/remind`, { method: "POST" }), "Reminder sent.")}>{t("Remind")}</button>}</td></tr>)}</tbody></table>}
          <form onSubmit={async (e) => {
            e.preventDefault(); const f = new FormData(e.currentTarget);
            const vendors = String(f.get("vendors")).split("\n").map((l) => l.split(",").map((x) => x.trim())).filter((x) => x[0] && x[1]).map(([name, email]) => ({ name, email }));
            try { setPreview(await api(`/packages/${id}/invites`, { method: "POST", body: { vendors, deadline: new Date(String(f.get("deadline"))).toISOString(), grace_hours: +String(f.get("grace")) } })); } catch (er) { toast(errorText(er)); }
          }}>
            <label>{t("Vendors (one per line: Name, email)")}<textarea name="vendors" rows={3} placeholder="Vendor D Electricals, bids@vendor-d.example" /></label>
            <div className="grid g2"><label>{t("Bid deadline")}<input type="datetime-local" name="deadline" required /></label><label>{t("Grace hours")}<input type="number" name="grace" defaultValue={0} min={0} max={72} /></label></div>
            <button>{t("Preview invitations")}</button></form>
          {preview && <><h3>{t("Preview")}</h3>{preview.map((o) => <div key={o.id} className="card"><div className="small muted">To {o.email}</div><b>{o.preview.subject}</b><pre className="small" style={{ whiteSpace: "pre-wrap" }}>{o.preview.body}</pre></div>)}
            <button onClick={() => call(async () => { const r = await api(`/packages/${id}/invites/send`, { method: "POST" }); toast(`Sent to ${r.sent.length} vendor(s).`); setPreview(null); })}>{t("Send invitations")}</button></>}
        </div>)}
        </>],
        ["questions", `${t("Questions")} (${clar.length})`, <QuestionsTab pkgId={id} clar={clar} invited={bids.tracker.map((x: any) => x.vendor)} onChange={reload} />],
        ["files", t("Files"), <FilesTab pkgId={id} />]]} />
    </>);
}
