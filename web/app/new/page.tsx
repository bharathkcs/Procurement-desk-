"use client";
import { Shell } from "@/components/Shell";
import { NewProjectView } from "@/components/views/home";
export default function Page() { return <Shell requireProject={false}><NewProjectView /></Shell>; }
