"use client";

import { CheckCircle2, CircleAlert, Clock3, PlugZap, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "@/lib/api";
import type { ModelProfilesResponse } from "@/lib/types";

const roleNames: Record<string, string> = { search: "检索", read: "阅读", analyse: "分析", writing: "写作", default: "默认对话", main: "主助手", researcher: "资料助手", writer: "写作助手", reviewer: "审核助手" };

export default function SettingsPage() {
  const [profiles, setProfiles] = useState<ModelProfilesResponse | null>(null);
  const [results, setResults] = useState<Record<string, { status: "success" | "failure" | "timeout"; message: string; time: string; duration: number }>>({});
  const testingRef = useRef(false);
  const [updatedAt, setUpdatedAt] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [testing, setTesting] = useState<string | null>(null);

  const loadModels = useCallback(async () => {
    setLoading(true);
    try {
      setProfiles(await api.getModelProfiles());
      setResults({}); setUpdatedAt(new Date().toLocaleTimeString());
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "加载失败");
    } finally { setLoading(false); }
  }, []);
  useEffect(() => { void loadModels(); }, [loadModels]);

  async function testRole(role: string) {
    if (testingRef.current) return;
    testingRef.current = true;
    setTesting(role);
    const start = performance.now();
    const store = (status: "success" | "failure" | "timeout", message: string) => setResults((current) => ({ ...current, [role]: { status, message, time: new Date().toLocaleTimeString(), duration: Math.round(performance.now() - start) } }));
    try {
      const response = await api.testModelProfile(role);
      const message = response.ok ? `${response.model} · ${response.response ?? "连接成功"}` : response.error ?? "连接失败";
      store(response.ok ? "success" : /timeout|timed out|超时/i.test(message) ? "timeout" : "failure", message);
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "测试失败";
      store(/timeout|timed out|超时/i.test(message) ? "timeout" : "failure", message);
    } finally { testingRef.current = false; setTesting(null); }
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
          <p>配置由服务端维护，本页用于查看和诊断。</p>{updatedAt && <p className="text-xs">配置更新时间：{updatedAt}</p>}
          <p className="text-xs">API 服务<br />{loading ? "正在加载…" : profiles?.base_url ?? (error ? "暂时无法读取" : "未配置")}</p>
        </div>
        <div className="workspace-panel" aria-busy={loading}>
          {loading && <p className="p-5 text-slate-500" role="status">正在加载模型配置…</p>}
          {!loading && !Object.keys(profiles?.profiles ?? {}).length && <p className="p-5 text-slate-500">{error ? "暂时无法读取模型配置。" : "尚无可用的模型配置。"}</p>}
          {Object.entries(profiles?.profiles ?? {}).map(([role, profile]) => (
            <div
              className="settings-role flex-wrap"
              key={role}
            >
              <div className="flex min-w-0 flex-1 items-center justify-between gap-5">
                <div>
                  <div className="text-sm font-semibold">{roleNames[role] ?? role}</div><div className="mt-1 text-xs text-slate-500">角色标识：{role}</div>
                  <div className="role-model text-xs">
                    {profile.model}
                  </div>
                  {profile.capabilities && <p className="mt-2 text-xs leading-5 text-slate-500 tabular-nums">上下文窗口 {profile.capabilities.context_window?.toLocaleString() ?? "未知"} Token · 最大输出 {profile.capabilities.max_output_tokens?.toLocaleString() ?? "未知"} Token<br />有效输入预算 {profile.capabilities.input_budget?.toLocaleString() ?? "未知"} · 来源：{profile.capabilities.source || "未提供"}</p>}
                  {profile.configuration_error && <p role="alert" className="mt-2 text-xs text-amber-800">{profile.configuration_error}。请在服务端补充模型窗口配置后启用新预算策略。</p>}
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
              {results[role] && <div role={results[role].status === "success" ? "status" : "alert"} className={`w-full rounded p-3 text-sm ${results[role].status === "success" ? "bg-teal-50 text-teal-900" : results[role].status === "timeout" ? "bg-amber-50 text-amber-900" : "bg-rose-50 text-rose-900"}`}>
                <span className="inline-flex items-center gap-2">{results[role].status === "success" ? <CheckCircle2 size={15} /> : results[role].status === "timeout" ? <Clock3 size={15} /> : <CircleAlert size={15} />}{results[role].status === "success" ? "连接成功" : results[role].status === "timeout" ? "连接超时" : "连接失败"}</span>
                <p className="mt-1 break-words">{results[role].message}</p><p className="mt-1 text-xs">测试时间 {results[role].time} · 耗时 {results[role].duration} ms</p>
              </div>}
            </div>
          ))}
        </div>
      </div>
        {error ? (
          <div role="alert" className="mt-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
            {error}
          </div>
        ) : null}
    </main>
  );
}

