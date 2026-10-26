"use client";

import { PlugZap, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api } from "@/lib/api";
import type { ModelProfilesResponse } from "@/lib/types";

const roleNames: Record<string, string> = { search: "检索", read: "阅读", analyse: "分析", writing: "写作", default: "默认对话", main: "主助手", researcher: "资料助手", writer: "写作助手", reviewer: "审核助手" };

export default function SettingsPage() {
  const [profiles, setProfiles] = useState<ModelProfilesResponse | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [testing, setTesting] = useState<string | null>(null);

  const loadModels = useCallback(async () => {
    setLoading(true);
    try {
      setProfiles(await api.getModelProfiles());
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "加载失败");
    } finally { setLoading(false); }
  }, []);
  useEffect(() => { void loadModels(); }, [loadModels]);

  async function testRole(role: string) {
    setTesting(role);
    setResult(null);
    try {
      const response = await api.testModelProfile(role);
      setResult(
        response.ok
          ? `${roleNames[role] ?? role}: ${response.model} · ${response.response ?? "ok"}`
          : `${roleNames[role] ?? role}: ${response.error ?? "failed"}`,
      );
      setError(null);
    } catch (testError) {
      setError(testError instanceof Error ? testError.message : "测试失败");
    } finally { setTesting(null); }
  }

  return (
    <main className="workspace-page">
      <div className="page-heading">
        <div><h1>模型设置</h1><p className="page-description">查看研究角色使用的模型，检查服务是否就绪。</p></div>
        <button type="button" className="button-secondary" onClick={() => void loadModels()} disabled={loading || testing !== null}><RefreshCw size={16} className={loading ? "animate-spin" : ""} />刷新配置</button>
      </div>
      <div className="settings-sections">
        <div className="settings-section-info">
          <h2 className="section-heading">角色与模型</h2>
          <p>研究流程中的不同角色使用各自固定的模型配置。</p>
          <p className="text-xs">API 服务<br />{loading ? "正在加载…" : profiles?.base_url ?? (error ? "暂时无法读取" : "未配置")}</p>
        </div>
        <div className="workspace-panel" aria-busy={loading}>
          {loading && <p className="p-5 text-slate-500" role="status">正在加载模型配置…</p>}
          {!loading && !Object.keys(profiles?.profiles ?? {}).length && <p className="p-5 text-slate-500">{error ? "暂时无法读取模型配置。" : "尚无可用的模型配置。"}</p>}
          {Object.entries(profiles?.profiles ?? {}).map(([role, profile]) => (
            <div
              className="settings-role"
              key={role}
            >
              <div className="flex min-w-0 flex-1 items-center justify-between gap-5">
                <div>
                  <div className="text-sm font-semibold">{roleNames[role] ?? role}</div><div className="mt-1 text-xs text-slate-500">角色标识：{role}</div>
                  <div className="role-model text-xs">
                    {profile.model}
                  </div>
                </div>
                <span
                  className={`shrink-0 whitespace-nowrap rounded px-2 py-1 text-xs ${
                    profile.configured
                      ? "bg-teal-50 text-teal-800"
                      : "bg-amber-50 text-amber-800"
                  }`}
                >
                  {profile.configured ? "已配置" : "缺少 Key"}
                </span>
              </div>
              <button
                className="button-secondary shrink-0 text-xs"
                disabled={testing !== null || !profile.configured}
                title={!profile.configured ? "请先在服务端配置 API Key" : undefined}
                onClick={() => void testRole(role)}
                type="button"
              >
                <PlugZap size={14} />
                {testing === role ? "正在测试…" : "测试连通性"}
              </button>
            </div>
          ))}
        </div>
      </div>
        {result ? (
          <div role="status" className="mt-5 rounded-md border border-teal-200 bg-teal-50 px-4 py-3 text-sm text-teal-900">
            {result}
          </div>
        ) : null}
        {error ? (
          <div role="alert" className="mt-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
            {error}
          </div>
        ) : null}
    </main>
  );
}

