"use client";

import {
  Activity,
  BookOpen,
  Database,
  Network,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "/api/v2";

type Health = {
  status: string;
  service: string;
  dependencies: Record<string, string>;
};

export default function HomePage() {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const loadHealth = useCallback(async () => {
    setLoading(true);
    try {
      const response = await fetch(`${API_BASE}/health`, { cache: "no-store" });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      setHealth((await response.json()) as Health);
      setError(null);
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "无法连接后端");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadHealth();
  }, [loadHealth]);

  return (
    <main className="min-h-screen">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-6 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-teal-700 text-white">
              <BookOpen size={19} />
            </div>
            <div>
              <h1 className="text-lg font-semibold">论文助手 v2</h1>
              <p className="text-xs text-slate-500">Postgres + LangGraph 工作台</p>
            </div>
          </div>
          <button
            className="inline-flex items-center gap-2 rounded-md border border-slate-300 bg-white px-3 py-2 text-sm font-medium hover:bg-slate-50"
            onClick={() => void loadHealth()}
            type="button"
          >
            <RefreshCw className={loading ? "animate-spin" : ""} size={16} />
            刷新状态
          </button>
        </div>
      </header>

      <section className="mx-auto grid max-w-6xl gap-6 px-6 py-8 lg:grid-cols-[1.4fr_0.6fr]">
        <div className="rounded-lg border border-slate-200 bg-white p-6">
          <div className="mb-5 flex items-center gap-2 text-sm font-semibold text-teal-800">
            <Activity size={17} />
            运行状态
          </div>
          <div className="grid gap-3 sm:grid-cols-3">
            {[
              ["Postgres", health?.dependencies.postgres],
              ["Redis", health?.dependencies.redis],
              ["Qdrant", health?.dependencies.qdrant],
            ].map(([name, value]) => (
              <div
                className="rounded-md border border-slate-200 bg-slate-50 px-4 py-3"
                key={name}
              >
                <div className="text-xs font-medium text-slate-500">{name}</div>
                <div className="mt-2 truncate text-sm font-semibold text-slate-800">
                  {value ?? "检查中"}
                </div>
              </div>
            ))}
          </div>
          {error ? (
            <div className="mt-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
              {error}
            </div>
          ) : null}
        </div>

        <aside className="rounded-lg border border-slate-200 bg-white p-6">
          <div className="mb-4 flex items-center gap-2 text-sm font-semibold">
            <ShieldCheck size={17} />
            v2 基础层
          </div>
          <ul className="space-y-3 text-sm text-slate-600">
            <li className="flex items-start gap-3">
              <Database className="mt-0.5 text-teal-700" size={16} />
              Postgres 唯一持久化存储
            </li>
            <li className="flex items-start gap-3">
              <Network className="mt-0.5 text-teal-700" size={16} />
              Redis Streams 任务队列
            </li>
            <li className="flex items-start gap-3">
              <ShieldCheck className="mt-0.5 text-teal-700" size={16} />
              LangGraph Checkpoint / Store
            </li>
          </ul>
        </aside>
      </section>
    </main>
  );
}

