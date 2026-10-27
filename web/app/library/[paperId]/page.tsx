"use client";

import { ArrowLeft, Network } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";

import { graphLabels, relationNames } from "@/lib/graph-labels";
import { api } from "@/lib/api";
import type { GraphResponse, Paper } from "@/lib/types";

export default function PaperDetailPage() {
  const params = useParams<{ paperId: string }>();
  const [paper, setPaper] = useState<Paper | null>(null);
  const [graph, setGraph] = useState<GraphResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [graphError, setGraphError] = useState<string | null>(null);
  const [graphLoading, setGraphLoading] = useState(false);
  const [retryGraph, setRetryGraph] = useState(0);
  const labels = graphLabels(graph);

  useEffect(() => {
    if (!params.paperId) return;
    let live = true;
    setPaper(null); setError(null);
    void api.getPaper(params.paperId).then((next) => { if (live) setPaper(next); }).catch((cause) => { if (live) setError(cause instanceof Error ? cause.message : "论文加载失败"); });
    return () => { live = false; };
  }, [params.paperId]);
  useEffect(() => {
    let live = true;
    setGraph(null); setGraphError(null); setGraphLoading(true);
    void api.getGraph(params.paperId).then((next) => { if (live) setGraph(next); }).catch((cause) => { if (live) setGraphError(cause instanceof Error ? cause.message : "关系加载失败"); }).finally(() => { if (live) setGraphLoading(false); });
    return () => { live = false; };
  }, [params.paperId, retryGraph]);

  const tags = paper
    ? [
        ...(paper.tags.directions ?? []),
        ...(paper.tags.proposed_methods ?? []),
        ...(paper.tags.datasets ?? []),
      ]
    : [];

  return (
    <main className="workspace-page paper-detail">
      <Link
        className="mb-5 inline-flex items-center gap-2 text-sm text-slate-500 hover:text-teal-700"
        href="/library"
      >
        <ArrowLeft size={15} />
        论文库
      </Link>
      {error ? (
        <div className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          {error}
        </div>
      ) : null}
      {paper ? (
        <article className="rounded-lg border border-slate-200 bg-white p-6">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="max-w-3xl">
              <h1 className="text-2xl font-semibold leading-tight">{paper.title}</h1>
              <p className="mt-2 text-sm text-slate-500">
                {paper.authors.join(", ")} {paper.year ? `· ${paper.year}` : ""}
              </p>
            </div>
            <span className="rounded bg-slate-100 px-2 py-1 text-xs">{({ ready: "已索引", indexed: "已索引", queued: "等待处理", processing: "正在解析", indexing: "正在索引", failed: "处理失败" } as Record<string, string>)[paper.status] ?? paper.status}</span>
          </div>
          <div className="mt-5 flex flex-wrap gap-2">
            {tags.map((tag) => (
              <span
                className="rounded bg-teal-50 px-2 py-1 text-xs text-teal-800"
                key={tag}
              >
                {tag}
              </span>
            ))}
          </div>
          <section className="mt-7">
            <h2 className="text-sm font-semibold">摘要</h2>
            <p className="mt-3 whitespace-pre-wrap text-sm leading-7 text-slate-600">
              {paper.abstract || "暂无摘要"}
            </p>
          </section>
          <section className="mt-8 border-t border-slate-100 pt-6">
            <Link className="mb-4 inline-flex text-sm font-medium text-teal-800 underline" href={`/graph?paper_id=${encodeURIComponent(paper.paper_id)}`}>查看知识图谱 →</Link>
            <div className="mb-4 flex items-center gap-2 text-sm font-semibold">
              <Network size={16} />
              关系上下文
            </div>
            {graphError && <p role="alert" className="mb-3 text-sm text-amber-800">关系加载失败：{graphError} <button type="button" className="underline" onClick={() => setRetryGraph((value) => value + 1)}>重试关系加载</button></p>}
            <div className="grid gap-2" aria-busy={graphLoading}>
              {(graph?.edges ?? []).map((edge, index) => (
                <div
                  className="grid grid-cols-[1fr_auto_1fr] items-center gap-3 rounded-md border border-slate-200 px-3 py-2 text-xs"
                  key={`${edge.type}-${edge.target}-${index}`}
                >
                  <span className="truncate">{edge.source_label || labels.get(edge.source) || edge.source}</span>
                  <span className="rounded bg-slate-100 px-2 py-1">{relationNames[edge.type] ?? edge.type}</span>
                  <span className="truncate text-right">{edge.target_label || labels.get(edge.target) || edge.target}</span>
                </div>
              ))}
              {!graphError && (graph?.edges ?? []).length === 0 ? (
                <div className="text-sm text-slate-500">{graphLoading ? "正在加载关系…" : "暂无关系"}</div>
              ) : null}
            </div>
          </section>
        </article>
      ) : null}
    </main>
  );
}
