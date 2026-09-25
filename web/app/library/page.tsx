"use client";

import { FileUp, RefreshCw, Trash2 } from "lucide-react";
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

  async function upload(file: File) {
    setBusy(true);
    try {
      await api.uploadPaper(file);
      await load();
    } catch (uploadError) {
      setError(uploadError instanceof Error ? uploadError.message : "上传失败");
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  async function remove(paperId: string) {
    setBusy(true);
    try {
      await api.deletePaper(paperId);
      setPapers((current) => current.filter((paper) => paper.paper_id !== paperId));
    } catch (removeError) {
      setError(removeError instanceof Error ? removeError.message : "删除失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto max-w-7xl px-5 py-7">
      <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">论文库</h1>
          <p className="mt-1 text-sm text-slate-500">{papers.length} 篇索引论文</p>
        </div>
        <div className="flex gap-2">
          <input
            accept=".pdf"
            className="hidden"
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) void upload(file);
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
            className="inline-flex items-center gap-2 rounded-md bg-teal-700 px-3 py-2 text-sm font-medium text-white hover:bg-teal-800 disabled:opacity-60"
            disabled={busy}
            onClick={() => inputRef.current?.click()}
            type="button"
          >
            <FileUp size={16} />
            上传 PDF
          </button>
        </div>
      </div>

      {error ? (
        <div className="mb-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          {error}
        </div>
      ) : null}

      <div className="overflow-hidden rounded-lg border border-slate-200 bg-white">
        <table className="w-full border-collapse text-left text-sm">
          <thead className="bg-slate-50 text-xs uppercase text-slate-500">
            <tr>
              <th className="px-4 py-3 font-medium">论文</th>
              <th className="hidden px-4 py-3 font-medium md:table-cell">方向</th>
              <th className="px-4 py-3 font-medium">状态</th>
              <th className="px-4 py-3 font-medium">操作</th>
            </tr>
          </thead>
          <tbody>
            {papers.map((paper) => (
              <tr className="border-t border-slate-100" key={paper.paper_id}>
                <td className="max-w-xl px-4 py-3">
                  <Link
                    className="font-medium text-slate-900 hover:text-teal-700"
                    href={`/library/${encodeURIComponent(paper.paper_id)}`}
                  >
                    {paper.title}
                  </Link>
                  <div className="mt-1 truncate text-xs text-slate-500">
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
                    {paper.status}
                  </span>
                </td>
                <td className="px-4 py-3">
                  <button
                    aria-label="删除论文"
                    className="rounded-md p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-700"
                    onClick={() => void remove(paper.paper_id)}
                    title="删除论文"
                    type="button"
                  >
                    <Trash2 size={16} />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!loading && papers.length === 0 ? (
          <div className="px-4 py-12 text-center text-sm text-slate-500">
            暂无论文
          </div>
        ) : null}
      </div>
    </main>
  );
}

