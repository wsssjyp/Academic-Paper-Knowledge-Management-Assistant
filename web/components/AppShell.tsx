"use client";

import {
  BookOpen,
  Bot,
  FlaskConical,
  GitBranch,
  Home,
  Settings,
  UserRound,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

const navigation = [
  { href: "/", label: "总览", icon: Home },
  { href: "/library", label: "论文库", icon: BookOpen },
  { href: "/graph", label: "知识图谱", icon: GitBranch },
  { href: "/recommendations", label: "实验建议", icon: FlaskConical },
  { href: "/agent", label: "Agent", icon: Bot },
  { href: "/profile", label: "研究画像", icon: UserRound },
  { href: "/settings", label: "设置", icon: Settings },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-20 border-b border-slate-200 bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl items-center gap-6 px-5 py-3">
          <Link className="flex shrink-0 items-center gap-2 font-semibold" href="/">
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-teal-700 text-white">
              <BookOpen size={17} />
            </span>
            论文助手
          </Link>
          <nav className="flex min-w-0 flex-1 gap-1 overflow-x-auto">
            {navigation.map((item) => {
              const active =
                item.href === "/"
                  ? pathname === "/"
                  : pathname.startsWith(item.href);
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
        </div>
      </header>
      {children}
    </div>
  );
}

