"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { ReactNode, useEffect, useState } from "react";
import { api, beacon, errorText, store } from "@/lib/api";
import { useApp } from "@/lib/app";
import { AskAnswer } from "./ui";
import { BudgetBanner, MobileBar } from "./views/extra";

const ROUTES: Record<string, string> = { home: "/", packages: "/packages/", items: "/items/", alerts: "/alerts/", agents: "/agents/", activity: "/activity/", ask: "/ask/", settings: "/settings/" };

function Welcome() {
  const { t, lang, setLang } = useApp();
  const [notice, setNotice] = useState<any>({});
  const [err, setErr] = useState("");
  useEffect(() => { api("/public/welcome").then(setNotice).catch(() => {}); }, []);
  return (
    <main id="main" style={{ padding: "0 16px" }}>
      <div className="welcome card">
        <h1>{t("Welcome to Procurement Desk")}</h1>
        <p className="muted">{t("Enter your name and email to start. No password needed.")}</p>
        <form id="start" onSubmit={async (e) => {
          e.preventDefault(); const f = new FormData(e.currentTarget);
          try {
            await api("/identify", { method: "POST", body: { name: f.get("name"), email: f.get("email") } });
            await api("/me", { method: "PATCH", body: { language: lang } });
            location.reload();
          } catch (er) { setErr(errorText(er)); }
        }}>
          <label>{t("Your name")}<input name="name" required minLength={2} maxLength={80} autoComplete="name" /></label>
          <label>{t("Your email")}<input name="email" type="email" required autoComplete="email" /></label>
          <label>{t("Language")}<select id="lang-pick" value={lang} onChange={(e) => { store.set("pd_lang", e.target.value); setLang(e.target.value); }}>
            <option value="en">English</option><option value="ta">தமிழ்</option><option value="hi">हिन्दी</option></select></label>
          <div className="err" id="start-err">{err}</div>
          <button>{t("Start")}</button>
        </form>
        <p className="small muted">{notice.notice} <a href={notice.privacy_url || "/privacy"}>{t("Privacy notice")}</a></p>
      </div>
    </main>
  );
}

export function Shell({ children, requireProject = true }: { children: ReactNode; requireProject?: boolean }) {
  const app = useApp();
  const { me, t, project, projects, selectProject, rc, agents, feature } = app;
  const path = usePathname();
  const router = useRouter();
  const [menu, setMenu] = useState(false);
  const [q, setQ] = useState("");
  useEffect(() => { beacon("page_view"); }, [path]);
  if (me === undefined) return <p className="muted" style={{ padding: 24 }}>{t("Loading…")}</p>;
  if (me === null) return <Welcome />;
  const nav = ((rc["ui.nav"] as any[]) || []).filter((n) => n.visible !== false)
    .filter((n) => n.key !== "alerts" || feature("global_watch")).filter((n) => n.key !== "ask" || feature("ask_why"));
  const active = (k: string) => (k === "home" ? path === "/" : path.startsWith(ROUTES[k]?.replace(/\/$/, "") || "~") ||
    (k === "packages" && path.startsWith("/package")) || (k === "items" && path.startsWith("/item")));
  return (
    <div className="shell">
      <aside className="nav" aria-label="Main navigation">
        <div className="brand"><span className="logo" aria-hidden="true">◧</span><span>{t(rc["content.product_name"] || "Procurement Desk")}</span></div>
        {projects.length > 0 && (
          <label className="proj-pick">Project<select aria-label="Project" value={project?.id || ""} onChange={(e) => { selectProject(e.target.value); router.push("/"); }}>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>)}
        <nav id="nav-items">{nav.map((n) => <Link key={n.key} href={ROUTES[n.key] || "/"} className={active(n.key) ? "active" : ""}>{t(n.label)}</Link>)}</nav>
      </aside>
      <main id="main" tabIndex={-1}>
        <BudgetBanner />
        <header className="top">
          <div className="strip" role="group" aria-label="Agent status">
            {agents.map((a) => <span key={a.code} className={`agent ${a.status}`} title={a.message || a.last_run?.summary || t("No runs yet")}>{a.code} {a.name}</span>)}
          </div>
          {feature("ask_why") && project && (
            <form className="askbox" role="search" onSubmit={(e) => { e.preventDefault(); if (q.trim()) app.drawer(t("Ask why"), <><p><b>{q}</b></p><AskAnswer question={q} /></>); }}>
              <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("Ask about this project… e.g. Why not Vendor B?")} aria-label="Ask a question" />
            </form>)}
          <button className="me" aria-haspopup="menu" aria-label={`${me.name}, account menu`} onClick={() => setMenu(!menu)}>{me.name}</button>
          {menu && (
            <div className="menu" role="menu"><div className="muted">{me.email}</div>
              <button role="menuitem" onClick={async () => { await api("/logout", { method: "POST" }); location.href = "/"; }}>{t("Switch user")}</button></div>)}
        </header>
        <section id="view" aria-live="polite">{requireProject && !project ? <NoProject /> : children}</section>
      </main>
      <MobileBar nav={nav} />
    </div>
  );
}

function NoProject() {
  const { t, me, feature, reloadProjects } = useApp();
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const h = new Date().getHours();
  return (
    <>
      <h1>{t(h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening")}, {me!.name}</h1>
      <p className="muted">{t("Start with the demo, or set up your own project.")}</p>
      <div className="big">
        {feature("demo_project") && (
          <button id="demo" disabled={busy} onClick={async () => {
            setBusy(true);
            const p = await api("/projects/demo", { method: "POST" }); store.set("pd_project", p.id); await reloadProjects(); router.push("/");
          }}>{busy ? "…" : t("Try the demo project")}<br /><span className="small">{t("Sample switchgear package, bids, submittal, routes")}</span></button>)}
        <button className="ghost" onClick={() => router.push("/new/")}>{t("Start a new project")}<br /><span className="small">{t("Upload specs, schedule and procurement log")}</span></button>
      </div>
    </>
  );
}
