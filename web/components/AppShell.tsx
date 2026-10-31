"use client";

import {
  BookOpen,
  Bot,
  GitBranch,
  Home,
  LogIn,
  LogOut,
  Menu,
  PenLine,
  Settings,
  UserRound,
  X,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { api, isUnauthorizedError } from "@/lib/api";
import type { AuthUser } from "@/lib/types";

const navigation = [
  { href: "/", label: "总览", icon: Home },
  { href: "/library", label: "论文库", icon: BookOpen },
  { href: "/graph", label: "知识图谱", icon: GitBranch },
  { href: "/chat", label: "研究对话", icon: Bot },
  { href: "/draft", label: "论文草稿", icon: PenLine },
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
  const [menuOpen, setMenuOpen] = useState(false);
  const [logoutError, setLogoutError] = useState<string | null>(null);
  const [loggingOut, setLoggingOut] = useState(false);
  const logoutPending = useRef(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const loginTarget = `/login?next=${encodeURIComponent(pathname)}`;

  useEffect(() => { setMenuOpen(false); }, [pathname]);

  useEffect(() => {
    if (!menuOpen) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") { setMenuOpen(false); menuButton.current?.focus(); }
    };
    document.addEventListener("keydown", closeOnEscape);
    return () => document.removeEventListener("keydown", closeOnEscape);
  }, [menuOpen]);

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
    if (logoutPending.current) return;
    logoutPending.current = true; setLoggingOut(true); setLogoutError(null);
    try {
      await api.logout();
      setUser(null);
      setAuthRequired(true);
      window.dispatchEvent(new Event("paper-assistant:auth-changed"));
      router.push("/login");
    } catch (cause) {
      setLogoutError(`退出登录失败，服务端会话尚未确认注销，请重试。${cause instanceof Error ? cause.message : ""}`);
    } finally { logoutPending.current = false; setLoggingOut(false); }
  }

  return (
    <div className="app-shell">
      <a className="skip-link" href="#workspace-content">跳到主要内容</a>
      <header className="app-header">
        <div className="app-header-inner">
          <Link className="app-wordmark" href="/">
            <span className="app-mark" aria-hidden="true">
              <BookOpen size={24} strokeWidth={1.6} />
            </span>
            论文助手
          </Link>
          <nav id="main-navigation" aria-label="主导航" className={`app-navigation ${menuOpen ? "is-open" : ""}`}>
            {navigation.map((item) => {
              const active =
                mounted && (item.href === "/"
                  ? pathname === "/"
                  : pathname === item.href || pathname.startsWith(`${item.href}/`));
              const Icon = item.icon;
              return (
                <Link
                  className={`app-nav-link ${active ? "is-active" : ""}`}
                  aria-current={active ? "page" : undefined}
                  href={item.href}
                  key={item.href}
                >
                  <Icon size={16} />
                  {item.label}
                </Link>
              );
            })}
          </nav>
          <div className="app-account">
          {user ? (
            <div className="flex shrink-0 items-center gap-2">
              <span className="hidden max-w-36 truncate text-sm text-slate-600 sm:block">
                {user.display_name || user.username}
              </span>
              <button
                aria-label="退出登录"
                disabled={loggingOut}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 px-2.5 py-1.5 text-sm text-slate-600 hover:bg-slate-50"
                onClick={() => void logout()}
                title="退出登录"
                type="button"
              >
                <LogOut size={15} />
                <span className="hidden sm:inline">{loggingOut ? "退出中…" : "退出"}</span>
              </button>
            </div>
          ) : (
            <Link
              className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-slate-300 px-2.5 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
              href={loginTarget}
            >
              <LogIn size={15} />
              {authChecking ? "检查中" : "登录"}
            </Link>
          )}
          <button ref={menuButton} type="button" className="app-menu-button" aria-label={menuOpen ? "关闭导航" : "打开导航"} aria-controls="main-navigation" aria-expanded={menuOpen} onClick={() => setMenuOpen(!menuOpen)}>
            {menuOpen ? <X size={20} /> : <Menu size={20} />}
          </button>
          </div>
        </div>
      </header>
      {logoutError && <div role="alert" className="border-b border-amber-200 bg-amber-50 px-5 py-3 text-sm text-amber-900">{logoutError}<button type="button" disabled={loggingOut} className="ml-3 underline" onClick={() => void logout()}>重试退出</button></div>}
      {!authChecking && authRequired && pathname !== "/login" ? (
        <div className="border-b border-amber-200 bg-amber-50">
          <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-5 py-2.5 text-sm text-amber-900">
            <span>登录状态已失效，请重新登录后继续。</span>
            <Link
              className="font-medium underline underline-offset-2"
              href={loginTarget}
            >
              前往登录
            </Link>
          </div>
        </div>
      ) : null}
      <div id="workspace-content" tabIndex={-1}>{children}</div>
    </div>
  );
}

