"use client";

import { PlugZap, Settings } from "lucide-react";
import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import type { ModelProfilesResponse } from "@/lib/types";

export default function SettingsPage() {
  const [profiles, setProfiles] = useState<ModelProfilesResponse | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .getModelProfiles()
      .then(setProfiles)
      .catch((loadError: unknown) =>
        setError(loadError instanceof Error ? loadError.message : "加载失败"),
      );
  }, []);

  async function testRole(role: string) {
    setResult(null);
    try {
      const response = await api.testModelProfile(role);
      setResult(
        response.ok
          ? `${role}: ${response.model} · ${response.response ?? "ok"}`
          : `${role}: ${response.error ?? "failed"}`,
      );
      setError(null);
    } catch (testError) {
      setError(testError instanceof Error ? testError.message : "测试失败");
    }
  }

  return (
    <main className="mx-auto max-w-5xl px-5 py-7">
      <div className="mb-6 flex items-center gap-2">
        <Settings className="text-teal-700" size={20} />
        <h1 className="text-xl font-semibold">模型设置</h1>
      </div>
      <div className="rounded-lg border border-slate-200 bg-white p-6">
        <div className="mb-5 text-sm text-slate-500">
          API：{profiles?.base_url ?? "未配置"}
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          {Object.entries(profiles?.profiles ?? {}).map(([role, profile]) => (
            <div
              className="rounded-md border border-slate-200 p-4"
              key={role}
            >
              <div className="flex items-center justify-between gap-3">
                <div>
                  <div className="text-sm font-semibold">{role}</div>
                  <div className="mt-1 text-xs text-slate-500">
                    {profile.model}
                  </div>
                </div>
                <span
                  className={`rounded px-2 py-1 text-xs ${
                    profile.configured
                      ? "bg-teal-50 text-teal-800"
                      : "bg-amber-50 text-amber-800"
                  }`}
                >
                  {profile.configured ? "已配置" : "缺少 Key"}
                </span>
              </div>
              <button
                className="mt-4 inline-flex items-center gap-2 rounded-md border border-slate-300 px-3 py-1.5 text-xs hover:bg-slate-50"
                onClick={() => void testRole(role)}
                type="button"
              >
                <PlugZap size={14} />
                测试连通性
              </button>
            </div>
          ))}
        </div>
        {result ? (
          <div className="mt-5 rounded-md border border-teal-200 bg-teal-50 px-4 py-3 text-sm text-teal-900">
            {result}
          </div>
        ) : null}
        {error ? (
          <div className="mt-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
            {error}
          </div>
        ) : null}
      </div>
    </main>
  );
}

