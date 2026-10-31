"use client";

import { ArrowRight, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "/api/v2";
type Health = { status: string; service: string; dependencies: Record<string, string> };
const workflows = [
  { href: "/library", title: "整理研究依据", description: "上传论文 PDF，保留方法、数据集与研究结论，让每次检索都有据可循。", action: "打开论文库" },
  { href: "/chat", title: "推进一个研究问题", description: "围绕项目比较论文、梳理思路，形成有来源的实验建议与工作笔记。", action: "开始研究对话" },
  { href: "/draft", title: "把思路写进论文", description: "编辑 LaTeX 文件，审阅候选修改，在同一个工作区编译与预览。", action: "进入论文草稿" },
];

export default function HomePage() {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const loadHealth = useCallback(async () => {
    setLoading(true);
    try {
      const response = await fetch(`${API_BASE}/health`, { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      setHealth(await response.json() as Health);
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "无法连接后端");
    } finally { setLoading(false); }
  }, []);
  useEffect(() => { void loadHealth(); }, [loadHealth]);

  return <main className="workspace-page">
    <div className="page-heading">
      <div><h1>研究总览</h1><p className="page-description">从一篇论文出发，让阅读、研究与写作连在一起。</p></div>
      <Link className="button-primary" href="/chat">研究对话 <ArrowRight size={16} /></Link>
    </div>
    <div className="overview-grid">
      <section className="workspace-panel workflow-panel">
        <h2 className="section-heading">继续你的研究</h2>
        <div className="workflow-list">{workflows.map((item) => <Link className="workflow-link" href={item.href} key={item.href} aria-label={item.action}>
          <div><h3>{item.title}</h3><p>{item.description}</p></div><ArrowRight size={18} />
        </Link>)}</div>
      </section>
      <aside className="overview-aside">
        <section className="overview-note"><h2 className="section-heading">以项目为线索</h2><p>论文库保存共同的研究依据。每个项目保留自己的对话、材料和工作笔记，写作修改经你审阅后再接受。</p><Link href="/profile" className="mt-4 inline-flex items-center gap-2 font-medium">完善研究画像 <ArrowRight size={15} /></Link></section>
        <section className="workspace-panel health-panel" aria-busy={loading}>
          <div className="health-heading"><h2 className="section-heading">服务状态</h2><button aria-label="刷新状态" title="刷新状态" onClick={() => void loadHealth()} disabled={loading} className="rounded p-2 text-slate-500" type="button"><RefreshCw size={16} className={loading ? "animate-spin" : ""} /></button></div>
          <dl className="mt-2">{["Postgres", "Redis", "Qdrant"].map((name) => {
            const value = health?.dependencies[name.toLowerCase()];
            const ready = !error && !!value && ["ok", "healthy", "connected", "ready", "up"].includes(value.toLowerCase());
            return <div className="health-row" key={name}><dt>{name}</dt><dd className={`health-state ${ready ? "is-ready" : ""}`}>{loading ? "检查中" : error ? "无法获取" : ready ? "已连接" : value ?? "未提供"}</dd></div>;
          })}</dl>
          {error && <p className="health-error" role="status">暂时无法获取服务状态，请稍后重试。<span className="block">{error}</span></p>}
        </section>
      </aside>
    </div>
  </main>;
}
