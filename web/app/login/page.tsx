"use client";

import { LogIn, LogOut, UserPlus } from "lucide-react";
import { useRouter } from "next/navigation";
import { FormEvent, useEffect, useRef, useState } from "react";

import { api } from "@/lib/api";
import type { AuthUser } from "@/lib/types";

type AuthMode = "login" | "register";

export default function LoginPage() {
  const router = useRouter();
  const [mode, setMode] = useState<AuthMode>("login");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [user, setUser] = useState<AuthUser | null>(null);
  const [checking, setChecking] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showPassword, setShowPassword] = useState(false);
  const pending = useRef(false);
  function destination() {
    const next = new URLSearchParams(window.location.search).get("next");
    if (!next || !next.startsWith("/") || next.startsWith("//") || /[\\\r\n]/.test(next)) return "/chat";
    const url = new URL(next, window.location.origin);
    return url.origin === window.location.origin && url.pathname !== "/login" ? `${url.pathname}${url.search}${url.hash}` : "/chat";
  }

  useEffect(() => {
    api
      .getCurrentUser()
      .then(setUser)
      .catch(() => setUser(null))
      .finally(() => setChecking(false));
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (pending.current || !username.trim() || !password) return;
    pending.current = true;

    setBusy(true);
    setError(null);
    try {
      const nextUser =
        mode === "register"
          ? await api.register(username.trim(), password, displayName.trim())
          : await api.login(username.trim(), password);
      setUser(nextUser);
      setPassword("");
      window.dispatchEvent(
        new CustomEvent<AuthUser>("paper-assistant:auth-changed", {
          detail: nextUser,
        }),
      );
      router.push(destination());
    } catch (submitError) {
      setError(
        submitError instanceof Error ? submitError.message : "认证失败",
      );
    } finally {
      pending.current = false; setBusy(false);
    }
  }

  async function logout() {
    setBusy(true);
    try {
      await api.logout();
      setUser(null);
      window.dispatchEvent(new Event("paper-assistant:auth-changed"));
      router.replace("/login");
    } catch (logoutError) {
      setError(
        logoutError instanceof Error ? logoutError.message : "退出失败",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login-page mx-auto flex min-h-[calc(100vh-64px)] items-center px-5 py-10">
      <section className="w-full rounded-lg border border-slate-200 bg-white p-6 sm:p-8">
        {checking ? (
          <div className="py-10 text-center text-sm text-slate-500">
            正在检查登录状态
          </div>
        ) : user ? (
          <div>
            <h1 className="text-xl font-semibold">已登录</h1>
            <div className="mt-2 text-sm text-slate-600">
              {user.display_name || user.username}（{user.username}）
            </div>
            <div className="mt-6 flex flex-wrap gap-2">
              <button
                className="inline-flex items-center gap-2 rounded-md bg-neutral-900 px-4 py-2 text-sm font-medium text-white"
                onClick={() => router.push(destination())}
                type="button"
              >
                进入研究对话
              </button>
              <button
                className="inline-flex items-center gap-2 rounded-md border border-slate-300 px-4 py-2 text-sm font-medium hover:bg-slate-50"
                disabled={busy}
                onClick={() => void logout()}
                type="button"
              >
                <LogOut size={16} />
                退出登录
              </button>
            </div>
            {error ? (
              <div className="mt-5 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
                {error}
              </div>
            ) : null}
          </div>
        ) : (
          <>
            <div className="mb-5 inline-flex rounded-md border border-slate-300 p-1">
              {(["login", "register"] as const).map((item) => (
                <button
                  className={`rounded px-3 py-1.5 text-sm ${
                    mode === item
                      ? "bg-neutral-100 text-slate-900"
                      : "text-slate-600 hover:bg-slate-50"
                  }`}
                  key={item}
                  disabled={busy}
                  onClick={() => {
                    setMode(item);
                    setError(null);
                  }}
                  type="button"
                >
                  {item === "login" ? "登录" : "注册"}
                </button>
              ))}
            </div>

            <h1 className="text-xl font-semibold">
              {mode === "login" ? "登录" : "注册"}
            </h1>
            <form className="mt-6 grid gap-4" onSubmit={submit}>
              <label className="grid gap-2 text-sm">
                <span className="font-medium">用户名</span>
                <input
                  autoComplete="username"
                  className="rounded-md border border-slate-300 px-3 py-2 outline-none focus:border-teal-600"
                  onChange={(event) => setUsername(event.target.value)}
                  required
                  value={username}
                />
              </label>
              {mode === "register" ? (
                <label className="grid gap-2 text-sm">
                  <span className="font-medium">显示名称</span>
                  <input
                    autoComplete="name"
                    className="rounded-md border border-slate-300 px-3 py-2 outline-none focus:border-teal-600"
                    onChange={(event) => setDisplayName(event.target.value)}
                    required
                    value={displayName}
                  />
                </label>
              ) : null}
              <label className="grid gap-2 text-sm">
                <span className="font-medium">密码</span>
                <input
                  autoComplete={
                    mode === "login" ? "current-password" : "new-password"
                  }
                  className="rounded-md border border-slate-300 px-3 py-2 outline-none focus:border-teal-600"
                  onChange={(event) => setPassword(event.target.value)}
                  required
                  type={showPassword ? "text" : "password"}
                  value={password}
                />
              </label>
              <button type="button" className="w-fit text-sm text-slate-600 underline" aria-pressed={showPassword} onClick={() => setShowPassword((current) => !current)}>{showPassword ? "隐藏密码" : "显示密码"}</button>
              {error ? (
                <div role="alert" className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
                  {error}
                </div>
              ) : null}
              <button
                className="inline-flex w-fit items-center gap-2 rounded-md bg-neutral-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-60"
                disabled={busy}
                type="submit"
              >
                {mode === "login" ? <LogIn size={16} /> : <UserPlus size={16} />}
                {busy ? (mode === "login" ? "正在登录…" : "正在注册…") : mode === "login" ? "登录" : "注册"}
              </button>
            </form>
          </>
        )}
      </section>
    </main>
  );
}
