"use client";

import { Search } from "lucide-react";
import Link from "next/link";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";

import { api } from "@/lib/api";
import type { GraphResponse } from "@/lib/types";

const text = (value: unknown) => typeof value === "string" ? value : "";
const nodeType = (node: Record<string, unknown>) => text(node.type) || (node.paper_id ? "Paper" : "Node");
const nodeLabel = (node: Record<string, unknown>) => text(node.label) || text(node.name) || text(node.title) || text(node.paper_id) || text(node.id) || "未命名节点";
const typeNames: Record<string, string> = { Paper: "论文", Direction: "研究方向", Method: "方法", Node: "节点" };
const relations: Record<string, string> = { BELONGS_TO: "所属方向", PROPOSES: "提出", COMPARES_WITH: "对比", IMPROVES_ON: "改进自" };

export default function GraphPage() {
  const [paperId, setPaperId] = useState("");
  const [graph, setGraph] = useState<GraphResponse | null>(null);
  const [error, setError] = useState<string | null>(null), [loading, setLoading] = useState(false);
  const request = useRef(0);
  const load = useCallback(async (value: string) => {
    const id = ++request.current, trimmed = value.trim();
    if (!trimmed) { setError("请输入论文 ID。"); return; }
    setLoading(true); setError(null);
    try { const next = await api.getGraph(trimmed); if (id === request.current) setGraph(next); }
    catch (cause) { if (id === request.current) setError(cause instanceof Error ? `图谱加载失败：${cause.message}` : "图谱加载失败，请重试。"); }
    finally { if (id === request.current) setLoading(false); }
  }, []);
  useEffect(() => {
    const initial = new URLSearchParams(window.location.search).get("paper_id");
    if (initial) { setPaperId(initial); void load(initial); }
    return () => { request.current++; };
  }, [load]);
  function submit(event: FormEvent) { event.preventDefault(); void load(paperId); }
  const labels = new Map<string, string>();
  for (const node of graph?.nodes ?? []) {
    const label = nodeLabel(node);
    for (const key of [node.id, node.paper_id, node.name]) if (typeof key === "string") labels.set(key, label);
  }
  if (graph?.paper) labels.set(graph.paper.paper_id, graph.paper.title);

  return <main className="workspace-page">
    <div className="page-heading"><div><h1>知识图谱</h1><p className="page-description">沿着一篇论文，查看研究方向、方法与它们的关系。</p></div></div>
    <form className="mb-6 flex max-w-2xl gap-2" onSubmit={submit}>
      <input aria-label="论文 ID" className="min-w-0 flex-1 rounded-md border border-slate-300 px-3 py-2 text-sm outline-none focus:border-teal-600" onChange={(event) => setPaperId(event.target.value)} placeholder="输入论文 ID" value={paperId} required />
      <button className="button-primary" disabled={loading} type="submit"><Search size={16} />{loading ? "查询中…" : "查询"}</button>
    </form>
    {error && <div role="alert" className="mb-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">{error}</div>}
    <div className="grid gap-5 lg:grid-cols-2" aria-busy={loading}>
      <section className="workspace-panel p-5"><h2 className="section-heading">节点</h2><div className="mt-4 space-y-2">
        {!graph?.nodes.length && <p className="rounded-md bg-slate-50 p-4 text-sm text-slate-500">{loading ? "正在加载关联节点…" : graph ? "这篇论文暂无关联节点。" : "查询论文后，在这里查看方向与方法。"}</p>}
        {(graph?.nodes ?? []).map((node, index) => { const type = nodeType(node), label = nodeLabel(node), id = text(node.paper_id) || text(node.id); return <div className="rounded-md border border-slate-200 px-3 py-3 text-sm" key={`${type}-${id || index}`}><span className="mr-2 inline-block shrink-0 rounded bg-slate-100 px-2 py-0.5 text-xs">{typeNames[type] ?? type}</span>{type === "Paper" && id ? <Link className="break-words hover:text-teal-700" href={`/library/${encodeURIComponent(id)}`}>{label}</Link> : <span className="break-words">{label}</span>}</div>; })}
      </div></section>
      <section className="workspace-panel p-5"><h2 className="section-heading">关系</h2><div className="mt-4 space-y-3">
        {!graph?.edges.length && <p className="rounded-md bg-slate-50 p-4 text-sm text-slate-500">{loading ? "正在加载关系…" : graph ? "这篇论文暂无关联关系。" : "方法的提出、比较与改进关系会显示在这里。"}</p>}
        {(graph?.edges ?? []).map((edge, index) => <div className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-3 text-sm" key={`${edge.type}-${index}`}><span className="break-words rounded border border-slate-200 px-3 py-2" title={edge.source}>{edge.source_label || labels.get(edge.source) || edge.source}</span><span className="whitespace-nowrap text-xs text-slate-500" title={edge.type}>{relations[edge.type] ?? edge.type}</span><span className="break-words rounded border border-slate-200 px-3 py-2 text-right" title={edge.target}>{edge.target_label || labels.get(edge.target) || edge.target}</span></div>)}
      </div></section>
    </div>
  </main>;
}
