"use client";
import { Suspense } from "react";
import { PortalView } from "@/components/views/misc";
import { useQuery } from "@/lib/app";
function Inner() { const q = useQuery("t");
  // /b/{token} serves this page directly, so the token stays in the path and never reaches a query string.
  const tk = q || (typeof window !== "undefined" && window.location.pathname.startsWith("/b/") ? window.location.pathname.split("/").filter(Boolean).pop() || null : null); return tk ? <PortalView token={tk} /> : <p className="muted">Loading…</p>; }
export default function Page() {
  return <main style={{ maxWidth: 820, margin: "0 auto", padding: 24 }}><Suspense><Inner /></Suspense></main>;
}
