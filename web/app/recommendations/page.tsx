"use client";

import { FlaskConical, Send } from "lucide-react";
import { FormEvent, useState } from "react";

import { api } from "@/lib/api";
import type { RecommendationResponse } from "@/lib/types";

export default function RecommendationsPage() {
  const [query, setQuery] = useState("");
  const [topK, setTopK] = useState(5);
  const [result, setResult] = useState<RecommendationResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      setResult(await api.recommend(query.trim(), topK));
      setError(null);
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "生成失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto max-w-6xl px-5 py-7">
      <div className="mb-6 flex items-center gap-2">
        <FlaskConical className="text-teal-700" size={20} />
        <h1 className="text-xl font-semibold">实验建议</h1>
      </div>
      <form
        className="mb-7 grid gap-3 rounded-lg border border-slate-200 bg-white p-5 lg:grid-cols-[1fr_120px_auto]"
        onSubmit={submit}
      >
        <input
          className="min-w-0 rounded-md border border-slate-300 px-3 py-2 text-sm outline-none focus:border-teal-600"
          onChange={(event) => setQuery(event.target.value)}
          placeholder="实验方向或研究问题"
          required
          value={query}
        />
        <input
          className="rounded-md border border-slate-300 px-3 py-2 text-sm outline-none focus:border-teal-600"
          max={20}
          min={1}
          onChange={(event) => setTopK(Number(event.target.value))}
          type="number"
          value={topK}
        />
        <button
          className="inline-flex items-center justify-center gap-2 rounded-md bg-teal-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-60"
          disabled={busy}
          type="submit"
        >
          <Send size={16} />
          生成
        </button>
      </form>
      {error ? (
        <div className="mb-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          {error}
        </div>
      ) : null}
      {result ? (
        <div className="grid gap-5 lg:grid-cols-[280px_1fr]">
          <aside className="rounded-lg border border-slate-200 bg-white p-5">
            <h2 className="text-sm font-semibold">来源</h2>
            <div className="mt-4 space-y-3">
              {result.sources.map((source) => (
                <div className="text-sm" key={source.paper_id}>
                  <div className="font-medium leading-5">{source.title}</div>
                  <div className="mt-1 text-xs text-slate-500">
                    rank {source.rank} · {source.paper_id}
                  </div>
                </div>
              ))}
            </div>
          </aside>
          <section className="space-y-4">
            <div className="rounded-lg border border-slate-200 bg-white p-5">
              <h2 className="text-sm font-semibold">摘要</h2>
              <p className="mt-3 text-sm leading-6 text-slate-600">
                {result.report.summary}
              </p>
            </div>
            {result.report.experiments.map((experiment) => (
              <article
                className="rounded-lg border border-slate-200 bg-white p-5"
                key={`${experiment.title}-${experiment.related_papers.join(",")}`}
              >
                <h3 className="font-semibold">{experiment.title}</h3>
                <p className="mt-3 text-sm leading-6 text-slate-600">
                  {experiment.objective}
                </p>
                <p className="mt-3 text-sm leading-6 text-slate-600">
                  {experiment.rationale}
                </p>
                <div className="mt-4 flex flex-wrap gap-2 text-xs">
                  {[...experiment.methods, ...experiment.datasets].map((item) => (
                    <span
                      className="rounded bg-slate-100 px-2 py-1 text-slate-700"
                      key={item}
                    >
                      {item}
                    </span>
                  ))}
                </div>
                <div className="mt-4 text-xs text-slate-500">
                  评估：{experiment.evaluation}
                </div>
              </article>
            ))}
          </section>
        </div>
      ) : null}
    </main>
  );
}

