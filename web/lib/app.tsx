"use client";
import { useSearchParams } from "next/navigation";
import { createContext, ReactNode, useCallback, useContext, useEffect, useRef, useState } from "react";
import { api, store } from "./api";

export type Me = { id: string; name: string; email: string; theme: string; language: string; phone?: string; notify_channels?: string[] };
export type Project = { id: string; name: string; is_demo: boolean };
export type Agent = { code: string; name: string; mode: string; status: string; message?: string; last_run?: { summary: string } };

type Ctx = {
  me: Me | null | undefined; setMe: (m: Me) => void; project: Project | null; projects: Project[]; selectProject: (id: string) => void;
  reloadProjects: () => Promise<void>; rc: Record<string, any>; t: (k: string) => string; lang: string; setLang: (l: string) => Promise<void>;
  agents: Agent[]; refreshAgents: () => void; tick: number; toast: (m: string) => void; drawer: (title: string, body: ReactNode) => void;
  feature: (f: string) => boolean; locale: string;
};
const C = createContext<Ctx>(null as any);
export const useApp = () => useContext(C);

export function AppProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null | undefined>(undefined);
  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState<Project | null>(null);
  const [rc, setRc] = useState<Record<string, any>>({});
  const [dict, setDict] = useState<Record<string, string>>({});
  const [lang, setLangState] = useState("en");
  const [agents, setAgents] = useState<Agent[]>([]);
  const [tick, setTick] = useState(0);
  const [toastMsg, setToast] = useState<string | null>(null);
  const [dr, setDr] = useState<{ title: string; body: ReactNode } | null>(null);
  const [banner, setBanner] = useState<{ text: string; critical: boolean } | null>(null);
  const es = useRef<EventSource | null>(null);

  const t = useCallback((k: string) => dict[k] || k, [dict]);
  const setLang = useCallback(async (l: string) => {
    const lg = ["en", "ta", "hi"].includes(l) ? l : "en";
    setLangState(lg); document.documentElement.lang = lg;
    try { setDict(await api(`/i18n/${lg}`)); } catch { setDict({}); }
  }, []);
  const toast = useCallback((m: string) => { setToast(m); setTimeout(() => setToast(null), 3500); }, []);
  const drawer = useCallback((title: string, body: ReactNode) => setDr({ title, body }), []);
  const feature = useCallback((f: string) => rc[`features.${f}`] !== false, [rc]);

  const applyTheme = (th?: string, cfg: Record<string, any> = rc) => {
    const d = cfg["ui.default_theme"];
    const theme = th && th !== "system" ? th : d && d !== "system" ? d : matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    document.documentElement.dataset.theme = theme;
  };
  const reloadProjects = useCallback(async () => {
    const ps = await api<Project[]>("/projects");
    setProjects(ps);
    const saved = store.get("pd_project");
    setProject(ps.find((p) => p.id === saved) || ps[0] || null);
  }, []);
  const refreshAgents = useCallback(() => {
    if (project) api<Agent[]>(`/agents?project_id=${project.id}`).then(setAgents).catch(() => {});
  }, [project]);
  const loadBanner = useCallback(async (cfg: Record<string, any>) => {
    try {
      const a = await api<any[]>(`/announcements/active${project ? `?project_id=${project.id}` : ""}`);
      const msgs = [cfg["maintenance.on"] ? cfg["maintenance.message"] : null, cfg["content.banner"], ...a.map((x) => x.text)].filter(Boolean);
      setBanner(msgs.length ? { text: msgs.join("  ·  "), critical: a.some((x) => x.tone === "critical") } : null);
    } catch { /* banner is optional */ }
  }, [project]);

  useEffect(() => {
    (async () => {
      let cfg = {};
      try { cfg = await api("/runtime-config"); setRc(cfg); } catch { /* defaults */ }
      try {
        const m = await api<Me>("/me");
        setMe(m); await setLang(m.language); applyTheme(m.theme, cfg); await reloadProjects();
      } catch {
        setMe(null); await setLang(store.get("pd_lang") || (navigator.language || "en").slice(0, 2)); applyTheme(undefined, cfg);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => { refreshAgents(); loadBanner(rc); }, [project, rc, refreshAgents, loadBanner]);

  useEffect(() => {                                            // live updates (SSE)
    es.current?.close();
    if (!project) return;
    const src = new EventSource(`/api/v1/events/stream?project_id=${project.id}`);
    let tm: any;
    const bump = () => { clearTimeout(tm); tm = setTimeout(() => { setTick((x) => x + 1); refreshAgents(); }, 600); };
    ["run.finished", "alert.created", "decision.created", "risk.updated", "bid.received"].forEach((e) => src.addEventListener(e, bump));
    src.addEventListener("config.changed", async () => { const cfg = await api("/runtime-config"); setRc(cfg); await setLang(lang); bump(); });
    es.current = src;
    return () => src.close();
  }, [project, refreshAgents, setLang, lang]);

  const selectProject = (id: string) => { store.set("pd_project", id); setProject(projects.find((p) => p.id === id) || null); };
  const locale = ({ ta: "ta-IN", hi: "hi-IN" } as any)[lang] || "en-IN";

  return (
    <C.Provider value={{ me, setMe: (m) => { setMe(m); applyTheme(m.theme); }, project, projects, selectProject, reloadProjects, rc, t, lang, setLang,
      agents, refreshAgents, tick, toast, drawer, feature, locale }}>
      {banner && <div className="banner" style={banner.critical ? { background: "var(--bad-bg)", color: "var(--bad)" } : undefined}>{banner.text}</div>}
      {children}
      {dr && (
        <div className="drawer" role="dialog" aria-modal="true" aria-labelledby="drawer-title" id="drawer" onKeyDown={(e) => e.key === "Escape" && setDr(null)}>
          <div className="drawer-head"><h2 id="drawer-title">{dr.title}</h2><button className="ghost" id="drawer-close" aria-label="Close" autoFocus onClick={() => setDr(null)}>✕</button></div>
          <div id="drawer-body">{dr.body}</div>
        </div>
      )}
      {toastMsg && <div className="toast" role="status">{toastMsg}</div>}
    </C.Provider>
  );
}

/** Query parameter that follows client-side navigation (callers sit under <Suspense> for static export). */
export function useQuery(name: string): string | null {
  return useSearchParams().get(name);
}

export function useLoad<T>(fn: () => Promise<T>, deps: any[]): [T | undefined, any, () => void] {
  const [data, setData] = useState<T>();
  const [err, setErr] = useState<any>();
  const [n, setN] = useState(0);
  useEffect(() => { let live = true; fn().then((d) => live && setData(d)).catch((e) => live && setErr(e)); return () => { live = false; }; // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, n]);
  return [data, err, () => setN((x) => x + 1)];
}
