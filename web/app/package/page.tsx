"use client";
import { Suspense } from "react";
import { Shell } from "@/components/Shell";
import { PackageView } from "@/components/views/packages";
import { useQuery } from "@/lib/app";
function Inner() { const id = useQuery("id"); return id ? <PackageView key={id} id={id} /> : null; }
export default function Page() { return <Shell><Suspense><Inner /></Suspense></Shell>; }
