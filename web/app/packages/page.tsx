"use client";
import { Shell } from "@/components/Shell";
import { PackagesView } from "@/components/views/packages";
export default function Page() { return <Shell requireProject={true}><PackagesView /></Shell>; }
