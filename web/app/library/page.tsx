"use client";

import { FileUp, RefreshCw, Search, Trash2 } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "@/lib/api";
import type { Paper } from "@/lib/types";

export default function LibraryPage() {
  const inputRef = useRef<HTMLInputElement>(null);
  const [papers, setPapers] = useState<Paper[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const deleting = useRef(new Set<string>());
  const [deletingIds, setDeletingIds] = useState<Set<string>>(new Set());
  const [feedback, setFeedback] = useState("");
  useEffect(() => { setQuery(new URLSearchParams(window.location.search).get("q") ?? ""); }, []);
  function search(value: string) {
    setQuery(value);
    const url = new URL(window.location.href);
    if (value) url.searchParams.set("q", value); else url.searchParams.delete("q");
    window.history.replaceState(null, "", url);
  }
  const filtered = papers.filter((paper) => [paper.title, ...paper.authors, ...(paper.tags.directions ?? []), ...(paper.tags.proposed_methods ?? []), ...(paper.tags.compared_methods ?? [])].join(" ").toLowerCase().includes(query.trim().toLowerCase()));

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setPapers(await api.listPapers());
      setError(null);
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "加载失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function upload(files: File[]) {
    if (busy) return;
    setBusy(true); setError(null);
    const failures: string[] = [];
    for (const [index, file] of files.entries()) {
      setFeedback(`正在上传 ${index + 1}/${files.length}：${file.name}`);
      try {
        if (!file.name.toLowerCase().endsWith(".pdf")) throw new Error("请选择 PDF 文件");
        if (file.size > 1024 ** 3) throw new Error("单份 PDF 最大支持 1 GiB");
        await api.uploadPaper(file);
      } catch (cause) { failures.push(`${file.name}：${cause instanceof Error ? cause.message : "上传失败"}`); }
    }
    await load();
    setFeedback(`${files.length - failures.length} 个文件已提交解析，处理状态会自动更新。`);
    if (failures.length) setError(failures.join("；"));
    setBusy(false);
    if (inputRef.current) inputRef.current.value = "";
  }

  useEffect(() => {
    if (!papers.some((paper) => ["queued", "processing", "indexing"].includes(paper.status))) return;
    const timer = window.setInterval(() => { void api.listPapers().then(setPapers).catch(() => setError("处理状态更新失败，请刷新重试。")); }, 4000);
    return () => window.clearInterval(timer);
  }, [papers]);

  async function remove(paper: Paper) {
    const paperId = paper.paper_id;
    if (deleting.current.has(paperId)) return;
    if (!window.confirm(`永久删除论文“${paper.title}”？这将删除论文、文本分块、图谱关系和向量索引，无法撤销。`)) return;
    deleting.current.add(paperId); setDeletingIds(new Set(deleting.current)); setError(null);
    try {
      await api.deletePaper(paperId);
      setPapers((current) => current.filter((item) => item.paper_id !== paperId));
      setFeedback(`已删除“${paper.title}”。`);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "删除失败，请重试。"); }
    finally { deleting.current.delete(paperId); setDeletingIds(new Set(deleting.current)); }
  }

  return (
    <main className="workspace-page">
      <div className="page-heading">
        <div>
          <h1 className="text-xl font-semibold">论文库</h1>
          <p className="page-description">你的研究依据，从每一篇论文积累。单份 PDF 最大 1 GiB。</p>
        </div>
        <div className="flex gap-2">
          <input
            accept=".pdf"
            multiple
            className="hidden"
            onChange={(event) => {
              const files = Array.from(event.target.files ?? []);
              if (files.length) void upload(files);
            }}
            ref={inputRef}
            type="file"
          />
          <button
            className="inline-flex items-center gap-2 rounded-md border border-slate-300 bg-white px-3 py-2 text-sm hover:bg-slate-50"
            disabled={loading}
            onClick={() => void load()}
            type="button"
          >
            <RefreshCw className={loading ? "animate-spin" : ""} size={16} />
            刷新
          </button>
          <button
            className="inline-flex items-center gap-2 rounded-md bg-neutral-900 px-3 py-2 text-sm font-medium text-white hover:bg-neutral-800 disabled:opacity-60"
            disabled={busy}
            onClick={() => inputRef.current?.click()}
            type="button"
          >
            <FileUp size={16} />
            上传 PDF
          </button>
        </div>
      </div>

      {feedback && <p role="status" className="mb-4 text-sm text-slate-600">{feedback}</p>}
      {error ? (
        <div role="alert" className="mb-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          {error}
        </div>
      ) : null}

      <div className="library-tools">
        <label className="library-search"><Search size={17} aria-hidden="true" /><input type="search" aria-label="搜索论文" placeholder="搜索标题、作者、方向或方法" value={query} onChange={(event) => search(event.target.value)} /></label>
        <p className="text-sm text-slate-500" aria-live="polite">{loading ? "正在加载论文…" : error && !papers.length ? "论文数量暂不可用" : query.trim() ? `${filtered.length} / ${papers.length} 篇论文` : `${papers.length} 篇索引论文`}</p>
      </div>
      <div onDragOver={(event) => event.preventDefault()} onDrop={(event) => { event.preventDefault(); if (!busy) void upload(Array.from(event.dataTransfer.files)); }} className="overflow-hidden rounded-lg border border-slate-200 bg-white" aria-busy={loading}>
        <table className="library-table w-full border-collapse text-left text-sm">
          <thead className="bg-slate-50 text-xs uppercase text-slate-500">
            <tr>
              <th className="px-4 py-3 font-medium">论文</th>
              <th className="hidden px-4 py-3 font-medium md:table-cell">方向</th>
              <th className="px-4 py-3 font-medium">状态</th>
              <th className="px-4 py-3 font-medium">操作</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map((paper) => (
              <tr className="border-t border-slate-100" key={paper.paper_id}>
                <td className="max-w-xl px-4 py-3">
                  <Link
                    className="font-medium text-slate-900 hover:text-teal-700"
                    href={`/library/${encodeURIComponent(paper.paper_id)}`}
                  >
                    {paper.title}
                  </Link>
                  <div className="mt-2 break-words text-xs text-slate-500">
                    {paper.authors.join(", ")} {paper.year ? `· ${paper.year}` : ""}
                  </div>
                </td>
                <td className="hidden px-4 py-3 md:table-cell">
                  <div className="flex flex-wrap gap-1">
                    {(paper.tags.directions ?? []).slice(0, 3).map((item) => (
                      <span
                        className="rounded bg-teal-50 px-2 py-0.5 text-xs text-teal-800"
                        key={item}
                      >
                        {item}
                      </span>
                    ))}
                  </div>
                </td>
                <td className="px-4 py-3">
                  <span className="rounded bg-slate-100 px-2 py-1 text-xs text-slate-700">
                    {({ ready: "已索引", indexed: "已索引", queued: "等待处理", processing: "正在解析", indexing: "正在索引", failed: "处理失败" } as Record<string, string>)[paper.status] ?? paper.status}
                  </span>
                  {!!paper.ingestion?.batches_total && <p className="mt-2 text-xs text-slate-500" aria-live="polite">解析批次 {paper.ingestion.batches_completed}/{paper.ingestion.batches_total}</p>}
                  {paper.ingestion?.error_code && <p className="mt-1 text-xs text-amber-700">处理代码：{paper.ingestion.error_code}</p>}
                  {paper.error && <p className="mt-2 text-xs text-rose-700">{paper.error}。请重新上传重试。</p>}
                </td>
                <td className="px-4 py-3">
                  <button
                    aria-label={deletingIds.has(paper.paper_id) ? "正在删除论文" : "删除论文"}
                    className="rounded-md p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-700"
                    disabled={deletingIds.has(paper.paper_id)}
                    onClick={() => void remove(paper)}
                    title="删除论文"
                    type="button"
                  >
                    {deletingIds.has(paper.paper_id) ? "删除中…" : <Trash2 size={16} />}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {loading ? <div className="library-empty text-slate-500" role="status">正在加载论文…</div> : null}
        {!loading && filtered.length === 0 ? (
          <div className="library-empty">
            <h2>{error ? "论文暂时无法加载" : query.trim() ? "没有找到匹配的论文" : "收下你的第一篇论文"}</h2>
            <p>{error ? "请检查连接后刷新重试。" : query.trim() ? "试试其他标题、作者或研究方向。" : "上传 PDF，开始整理方法、数据集与研究结论。"}</p>
            {query.trim() ? <button type="button" className="button-secondary mt-5" onClick={() => search("")}>清除搜索</button> : !error && <button type="button" className="button-secondary mt-5" disabled={busy} onClick={() => inputRef.current?.click()}>选择 PDF 文件</button>}
          </div>
        ) : null}
      </div>
    </main>
  );
}

