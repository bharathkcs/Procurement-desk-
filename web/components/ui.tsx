"use client";
import { useEffect, useRef, useState } from "react";
import { api, beacon, errorText } from "@/lib/api";
import { useApp } from "@/lib/app";

export const Chip = ({ label, cls }: { label: string; cls?: string }) => <span className={`chip ${cls ?? label}`}>{label}</span>;

export function TrustChip({ label }: { label: string }) {
  const { t } = useApp();
  const text = ({ VERIFIED: "Verified", HIGH_RISK: "High risk", UNVERIFIED: "Unverified", NOT_CHECKED: "Not checked" } as any)[label] || label;
  return <Chip label={t(text)} cls={label} />;
}

export function RiskChip({ p }: { p: number }) {
  const { t } = useApp();
  return <Chip label={`${Math.round(p * 100)}% ${t("late")}`} cls={p >= 0.6 ? "bad" : p >= 0.3 ? "warn" : "ok"} />;
}

export function useFmtDate() {
  const { locale } = useApp();
  return (d?: string | null) => (d ? new Date(d).toLocaleString(locale, { dateStyle: "medium", timeStyle: "short" }) : "—");
}

/** PDF page image with the cited line(s) highlighted (UJ-08: every cell opens the bid at the exact line). */
export function PdfHighlight({ projectId, src }: { projectId: string; src: any }) {
  const [h, setH] = useState<any>(null);
  const [docId, setDocId] = useState<string>("");
  const [err, setErr] = useState("");
  const img = useRef<HTMLImageElement>(null);
  const [k, setK] = useState(0);
  useEffect(() => {
    (async () => {
      try {
        const d = await api(`/documents/by-name/${projectId}/${encodeURIComponent(src.filename)}`);
        setDocId(d.id);
        setH(await api(`/documents/${d.id}/highlight?page=${src.page}&line_start=${src.line_start}&line_end=${src.line_end || src.line_start}`));
      } catch (e) { setErr(errorText(e)); }
    })();
  }, [projectId, src]);
  useEffect(() => {
    const r = () => img.current && h && setK(img.current.clientWidth / h.page_size[0]);
    window.addEventListener("resize", r);
    return () => window.removeEventListener("resize", r);
  }, [h]);
  if (err) return <p className="err">{err}</p>;
  if (!h) return <p className="muted">…</p>;
  return (
    <>
      <p className="small">“{src.quote}” {src.verified ? <Chip label="quote verified" cls="ok" /> : <Chip label="not verified" cls="bad" />}</p>
      <div className="pdfpage" id="pg">
        <img ref={img} src={`/api/v1/documents/${docId}/page/${src.page}.png`} alt={`Page ${src.page} of ${src.filename}`}
             onLoad={() => img.current && setK(img.current.clientWidth / h.page_size[0])} />
        {k > 0 && h.boxes.map((b: any) => (
          <div key={b.line} className="hl" style={{ left: b.bbox[0] * k - 2, top: b.bbox[1] * k - 2, width: (b.bbox[2] - b.bbox[0]) * k + 4, height: (b.bbox[3] - b.bbox[1]) * k + 4 }} />
        ))}
      </div>
    </>
  );
}

export function useOpenSource() {
  const { drawer, project, t } = useApp();
  return (s: any) => {
    if (!s) return;
    if (s.type !== "document" || !s.filename) {
      drawer(t("Source"), <><p>{s.description || t("Computed value")}</p>{s.url && !String(s.url).startsWith("mock") && <a href={s.url} target="_blank" rel="noopener">{s.url}</a>}</>);
      return;
    }
    drawer(`${s.filename} · page ${s.page}`, <PdfHighlight projectId={project!.id} src={s} />);
  };
}

export function AskAnswer({ question, scope }: { question: string; scope?: any }) {
  const { project, t, toast } = useApp();
  const open = useOpenSource();
  const [a, setA] = useState<any>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    beacon("ask_why");
    api("/ask", { method: "POST", body: { project_id: project!.id, question, scope } }).then(setA).catch((e) => setErr(errorText(e)));
  }, [project, question, scope]);
  if (err) return <div className="card badbox">{err}</div>;
  if (!a) return <p className="muted">{t("Thinking…")}</p>;
  const srcs = Object.fromEntries(a.sources.map((s: any) => [s.id, s]));
  const cite = (id: string) => { const s = srcs[id]; if (s?.type === "document") open(s); else toast(t("This comes from the agent's decision record.")); };
  const parts = String(a.answer).split(/\[(S\d+)\]/);
  return (
    <div className={`card ${a.abstain ? "warnbox" : ""}`}>
      <p className="answer">{parts.map((p, i) => i % 2 ? <span key={i} className="cite" role="button" tabIndex={0} onClick={() => cite(p)} onKeyDown={(e) => e.key === "Enter" && cite(p)}>{p}</span> : p)}</p>
      <p className="small muted">{a.grounding_report?.status}</p>
      {a.sources.length > 0 && (<><h3>{t("Sources")}</h3><ul>{a.sources.map((s: any) => (
        <li key={s.id} className="small"><span className="cite" role="button" tabIndex={0} onClick={() => cite(s.id)}>{s.id}</span>{" "}
          {s.type === "document" ? `${s.filename} p.${s.page} line ${s.line_start}` : `decision record (${s.agent})`} {s.verified && <Chip label="verified" cls="ok" />}</li>))}</ul></>)}
      <details className="tech"><summary>{t("Show technical details")}</summary>
        <pre className="mono" style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify({ ...a.technical, latency_ms: a.latency_ms, grounding_report: a.grounding_report }, null, 2)}</pre></details>
    </div>
  );
}
