"use client";

import {
  BookOpen,
  Bot,
  GitBranch,
  Home,
  LogIn,
  LogOut,
  Settings,
  UserRound,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { api, isUnauthorizedError } from "@/lib/api";
import type { AuthUser } from "@/lib/types";

const navigation = [
  { href: "/", label: "总览", icon: Home },
  { href: "/library", label: "论文库", icon: BookOpen },
  { href: "/graph", label: "知识图谱", icon: GitBranch },
  { href: "/chat", label: "研究对话", icon: Bot },
  { href: "/draft", label: "论文草稿", icon: BookOpen },
  { href: "/profile", label: "研究画像", icon: UserRound },
  { href: "/settings", label: "设置", icon: Settings },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [mounted, setMounted] = useState(false);
  const [user, setUser] = useState<AuthUser | null>(null);
  const [authChecking, setAuthChecking] = useState(true);
  const [authRequired, setAuthRequired] = useState(false);

  // Pathnames may differ during SSR and hydration after redirects or rewrites.
  useEffect(() => {
    setMounted(true);
  }, []);

  const loadCurrentUser = useCallback(async () => {
    setAuthChecking(true);
    try {
      setUser(await api.getCurrentUser());
      setAuthRequired(false);
    } catch (error) {
      setUser(null);
      setAuthRequired(isUnauthorizedError(error));
    } finally {
      setAuthChecking(false);
    }
  }, []);

  useEffect(() => {
    void loadCurrentUser();

    const handleAuthRequired = () => {
      setUser(null);
      setAuthRequired(true);
    };
    const handleAuthChanged = (event: Event) => {
      const nextUser = (event as CustomEvent<AuthUser | null>).detail;
      setUser(nextUser ?? null);
      setAuthRequired(!nextUser);
    };

    window.addEventListener("paper-assistant:auth-required", handleAuthRequired);
    window.addEventListener("paper-assistant:auth-changed", handleAuthChanged);
    return () => {
      window.removeEventListener(
        "paper-assistant:auth-required",
        handleAuthRequired,
      );
      window.removeEventListener(
        "paper-assistant:auth-changed",
        handleAuthChanged,
      );
    };
  }, [loadCurrentUser, pathname]);

  async function logout() {
    try {
      await api.logout();
    } finally {
      setUser(null);
      setAuthRequired(true);
      window.dispatchEvent(new Event("paper-assistant:auth-changed"));
      router.push("/login");
    }
  }

  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-20 border-b border-slate-200 bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl items-center gap-5 px-5 py-3">
          <Link className="flex shrink-0 items-center gap-2 font-semibold" href="/">
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-teal-700 text-white">
              <BookOpen size={17} />
            </span>
            论文助手
          </Link>
          <nav className="flex min-w-0 flex-1 gap-1 overflow-x-auto">
            {navigation.map((item) => {
              const active =
                mounted && (item.href === "/"
                  ? pathname === "/"
                  : pathname === item.href || pathname.startsWith(`${item.href}/`));
              const Icon = item.icon;
              return (
                <Link
                  className={`inline-flex shrink-0 items-center gap-2 rounded-md px-3 py-2 text-sm font-medium transition ${
                    active
                      ? "bg-teal-50 text-teal-800"
                      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                  }`}
                  href={item.href}
                  key={item.href}
                >
                  <Icon size={16} />
                  {item.label}
                </Link>
              );
            })}
          </nav>
          {user ? (
            <div className="flex shrink-0 items-center gap-2">
              <span className="hidden max-w-36 truncate text-sm text-slate-600 sm:block">
                {user.display_name || user.username}
              </span>
              <button
                aria-label="退出登录"
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 px-2.5 py-1.5 text-sm text-slate-600 hover:bg-slate-50"
                onClick={() => void logout()}
                title="退出登录"
                type="button"
              >
                <LogOut size={15} />
                <span className="hidden sm:inline">退出</span>
              </button>
            </div>
          ) : (
            <Link
              className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-slate-300 px-2.5 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
              href="/login"
            >
              <LogIn size={15} />
              {authChecking ? "检查中" : "登录"}
            </Link>
          )}
        </div>
      </header>
      {!authChecking && authRequired && pathname !== "/login" ? (
        <div className="border-b border-amber-200 bg-amber-50">
          <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-5 py-2.5 text-sm text-amber-900">
            <span>登录状态已失效，请重新登录后继续。</span>
            <Link
              className="font-medium underline underline-offset-2"
              href="/login"
            >
              前往登录
            </Link>
          </div>
        </div>
      ) : null}
      {children}
    </div>
  );
}

