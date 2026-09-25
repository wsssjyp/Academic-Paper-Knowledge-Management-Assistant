"use client";

import { GitBranch, Search } from "lucide-react";
import { FormEvent, useState } from "react";

import { api } from "@/lib/api";
import type { GraphResponse } from "@/lib/types";

export default function GraphPage() {
  const [paperId, setPaperId] = useState("");
  const [graph, setGraph] = useState<GraphResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    try {
      setGraph(await api.getGraph(paperId.trim()));
      setError(null);
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "查询失败");
    }
  }

  return (
    <main className="mx-auto max-w-6xl px-5 py-7">
      <div className="mb-6 flex items-center gap-2">
        <GitBranch className="text-teal-700" size={20} />
        <h1 className="text-xl font-semibold">知识图谱</h1>
      </div>
      <form className="mb-6 flex max-w-2xl gap-2" onSubmit={submit}>
        <input
          className="min-w-0 flex-1 rounded-md border border-slate-300 px-3 py-2 text-sm outline-none focus:border-teal-600"
          onChange={(event) => setPaperId(event.target.value)}
          placeholder="paper_id"
          value={paperId}
        />
        <button
          className="inline-flex items-center gap-2 rounded-md bg-teal-700 px-4 py-2 text-sm font-medium text-white"
          type="submit"
        >
          <Search size={16} />
          查询
        </button>
      </form>
      {error ? (
        <div className="mb-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          {error}
        </div>
      ) : null}
      <div className="grid gap-5 lg:grid-cols-2">
        <section className="rounded-lg border border-slate-200 bg-white p-5">
          <h2 className="text-sm font-semibold">节点</h2>
          <div className="mt-4 space-y-2">
            {(graph?.nodes ?? []).map((node, index) => (
              <div
                className="rounded-md border border-slate-200 px-3 py-2 text-sm"
                key={`${node.type}-${index}`}
              >
                <span className="mr-2 rounded bg-slate-100 px-2 py-0.5 text-xs">
                  {node.type ?? "Node"}
                </span>
                {node.name ?? String(node)}
              </div>
            ))}
          </div>
        </section>
        <section className="rounded-lg border border-slate-200 bg-white p-5">
          <h2 className="text-sm font-semibold">关系</h2>
          <div className="mt-4 space-y-2">
            {(graph?.edges ?? []).map((edge, index) => (
              <div
                className="grid grid-cols-[1fr_auto_1fr] items-center gap-2 text-xs"
                key={`${edge.type}-${index}`}
              >
                <span className="truncate rounded border border-slate-200 px-2 py-1">
                  {edge.source}
                </span>
                <span className="rounded bg-teal-50 px-2 py-1 text-teal-800">
                  {edge.type}
                </span>
                <span className="truncate rounded border border-slate-200 px-2 py-1 text-right">
                  {edge.target}
                </span>
              </div>
            ))}
          </div>
        </section>
      </div>
    </main>
  );
}
