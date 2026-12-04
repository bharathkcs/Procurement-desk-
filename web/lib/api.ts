export class ApiError extends Error {
  status: number;
  data: any;
  constructor(msg: string, status: number, data: any) { super(msg); this.status = status; this.data = data; }
}

export async function api<T = any>(path: string, opts: { method?: string; body?: any } = {}): Promise<T> {
  const init: RequestInit = { method: opts.method || "GET", credentials: "same-origin", headers: {} };
  if (opts.body instanceof FormData) init.body = opts.body;
  else if (opts.body !== undefined) { (init.headers as any)["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
  const r = await fetch("/api/v1" + path, init);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new ApiError((data && (data.detail || data.title)) || r.statusText, r.status, data);
  return data as T;
}

export function errorText(e: any): string {
  return e?.data?.errors ? e.data.errors.map((x: any) => x.message || JSON.stringify(x)).join("; ") : e?.message || String(e);
}

export const inr = (x: number | null | undefined) =>
  x == null ? "—" : x >= 1e7 ? `INR ${(x / 1e7).toFixed(2)} Cr` : x >= 1e5 ? `INR ${(x / 1e5).toFixed(2)} lakh` : `INR ${Math.round(x).toLocaleString("en-IN")}`;
export const pct = (x: number) => `${Math.round(x * 100)}%`;

export function beacon(name: string, props: Record<string, any> = {}) {
  try {
    navigator.sendBeacon("/api/v1/t", new Blob([JSON.stringify({ events: [{ name, path: location.pathname, ...props }] })], { type: "application/json" }));
  } catch { /* analytics is best effort */ }
}

export const store = {
  get: (k: string) => { try { return localStorage.getItem(k); } catch { return null; } },
  set: (k: string, v: string) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
};
