"use client";

import { Save, UserRound } from "lucide-react";
import { useEffect, useState } from "react";

import { api } from "@/lib/api";

type ProfileDraft = {
  directions: string;
  methods: string;
  datasets: string;
  constraints: string;
};

const emptyDraft: ProfileDraft = {
  directions: "",
  methods: "",
  datasets: "",
  constraints: "",
};

function toDraft(value: Record<string, unknown>): ProfileDraft {
  const text = (key: string) =>
    Array.isArray(value[key]) ? (value[key] as string[]).join(", ") : "";
  return {
    directions: text("directions"),
    methods: text("methods"),
    datasets: text("datasets"),
    constraints: typeof value.constraints === "string" ? value.constraints : "",
  };
}

export default function ProfilePage() {
  const [draft, setDraft] = useState<ProfileDraft>(emptyDraft);
  const [scope, setScope] = useState<"global" | "thread">("global");
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .getProfile()
      .then((profile) => setDraft(toDraft(profile.global_profile)))
      .catch((loadError: unknown) =>
        setError(loadError instanceof Error ? loadError.message : "加载失败"),
      );
  }, []);

  async function save() {
    try {
      await api.saveProfile(
        {
          directions: draft.directions.split(",").map((item) => item.trim()).filter(Boolean),
          methods: draft.methods.split(",").map((item) => item.trim()).filter(Boolean),
          datasets: draft.datasets.split(",").map((item) => item.trim()).filter(Boolean),
          constraints: draft.constraints.trim(),
        },
        scope,
      );
      setStatus("已保存");
      setError(null);
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : "保存失败");
    }
  }

  return (
    <main className="mx-auto max-w-4xl px-5 py-7">
      <div className="mb-6 flex items-center gap-2">
        <UserRound className="text-teal-700" size={20} />
        <h1 className="text-xl font-semibold">研究画像</h1>
      </div>
      <div className="rounded-lg border border-slate-200 bg-white p-6">
        <div className="mb-5 inline-flex rounded-md border border-slate-300 p-1">
          {(["global", "thread"] as const).map((item) => (
            <button
              className={`rounded px-3 py-1.5 text-sm ${
                scope === item ? "bg-teal-50 text-teal-800" : "text-slate-600"
              }`}
              key={item}
              onClick={() => setScope(item)}
              type="button"
            >
              {item === "global" ? "全局" : "当前线程"}
            </button>
          ))}
        </div>
        <div className="grid gap-5">
          {[
            ["directions", "研究方向"],
            ["methods", "方法偏好"],
            ["datasets", "数据集偏好"],
          ].map(([field, label]) => (
            <label className="grid gap-2 text-sm" key={field}>
              <span className="font-medium">{label}</span>
              <input
                className="rounded-md border border-slate-300 px-3 py-2 outline-none focus:border-teal-600"
                onChange={(event) =>
                  setDraft((current) => ({ ...current, [field]: event.target.value }))
                }
                value={draft[field as keyof ProfileDraft]}
              />
            </label>
          ))}
          <label className="grid gap-2 text-sm">
            <span className="font-medium">约束条件</span>
            <textarea
              className="min-h-24 rounded-md border border-slate-300 px-3 py-2 outline-none focus:border-teal-600"
              onChange={(event) =>
                setDraft((current) => ({ ...current, constraints: event.target.value }))
              }
              value={draft.constraints}
            />
          </label>
        </div>
        {error ? (
          <div className="mt-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
            {error}
          </div>
        ) : null}
        {status ? (
          <div className="mt-5 rounded-md border border-teal-200 bg-teal-50 px-4 py-3 text-sm text-teal-900">
            {status}
          </div>
        ) : null}
        <button
          className="mt-6 inline-flex items-center gap-2 rounded-md bg-teal-700 px-4 py-2 text-sm font-medium text-white"
          onClick={() => void save()}
          type="button"
        >
          <Save size={16} />
          保存画像
        </button>
      </div>
    </main>
  );
}

