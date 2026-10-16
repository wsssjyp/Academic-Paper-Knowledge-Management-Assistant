"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import DraftWorkbench from "@/components/DraftWorkbench";
function Workspace() { return <DraftWorkbench initialProjectId={useSearchParams().get("project_id") ?? undefined} />; }
export default function DraftPage() { return <Suspense fallback={<p className="p-5 text-sm text-slate-500">加载项目工作区…</p>}><Workspace /></Suspense>; }
