"use client";
import { Suspense } from "react";
import { Shell } from "@/components/Shell";
import { ItemView } from "@/components/views/items";
import { useQuery } from "@/lib/app";
function Inner() { const id = useQuery("id"); return id ? <ItemView key={id} id={id} /> : null; }
export default function Page() { return <Shell><Suspense><Inner /></Suspense></Shell>; }
