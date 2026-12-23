"use client";
import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity, AlertOctagon, Bell, CheckCircle2, ChevronDown, Eye, LayoutDashboard, LogOut, Loader,
  DollarSign, Mail, Menu, Package, Search, Settings, ShieldCheck, SlidersHorizontal, Truck, Users, X,
} from "lucide-react";
import { useAuth } from "@/lib/auth";
import { api } from "@/lib/api";
import type { NotificationItem } from "@/lib/types";
import { cx, Spinner } from "@/components/ui";
import { seriesMask, timeAgo } from "@/lib/format";
import { PausedBanner } from "@/components/EmailProcessing";

const nav = [
  { href: "/dashboard", label: "Dashboard", icon: LayoutDashboard },
  { href: "/loads", label: "All Loads", icon: Package },
  { href: "/find", label: "Find a Load", icon: Search },
  { href: "/posted", label: "Successfully Posted", icon: CheckCircle2 },
  { href: "/review", label: "Needs Human Review", icon: Eye },
  { href: "/processing", label: "Processing", icon: Loader },
  { href: "/failed", label: "Posting Failed", icon: AlertOctagon },
  { href: "/email-integration", label: "My Mailbox", icon: Mail },
  { href: "/truckstop-integration", label: "Truckstop Integration", icon: Truck, min: "owner" },
  { href: "/ai-usage", label: "AI Usage", icon: DollarSign, min: "owner" },
  { href: "/customers", label: "Customers", icon: Users, min: "admin" },
  { href: "/posting-policy", label: "Posting Policy", icon: ShieldCheck, min: "admin" },
  { href: "/automation-rules", label: "Automation Rules", icon: SlidersHorizontal, min: "admin" },
  { href: "/activity", label: "Activity Logs", icon: Activity },
  { href: "/settings", label: "Settings", icon: Settings },
];

function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const { isAdmin, isOwner } = useAuth();
  const allowed = (n: { min?: string }) => !n.min || (n.min === "owner" ? isOwner : isAdmin);
  const path = usePathname();
  return (
    <nav aria-label="Main" className="flex h-full flex-col bg-navy-900 text-slate-200">
      <div className="flex items-center gap-2 px-5 py-5">
        <span className="flex h-8 w-8 items-center justify-center rounded-md bg-brand-600 text-white"><Truck className="h-4 w-4" aria-hidden /></span>
        <span className="text-sm font-semibold text-white">Load Automation</span>
      </div>
      <ul className="flex-1 space-y-0.5 overflow-y-auto px-3 pb-4">
        {nav.filter(allowed).map((n) => {
          const active = path === n.href || (n.href !== "/dashboard" && path.startsWith(n.href + "/")) ;
          const Icon = n.icon;
          return (
            <li key={n.href}>
              <Link href={n.href} onClick={onNavigate} aria-current={active ? "page" : undefined}
                className={cx("flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium",
                  active ? "bg-navy-700 text-white" : "text-slate-300 hover:bg-navy-800 hover:text-white")}>
                <Icon className="h-4 w-4 shrink-0" aria-hidden />{n.label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

function useOutside(ref: React.RefObject<HTMLElement | null>, close: () => void) {
  useEffect(() => {
    const h = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) close(); };
    document.addEventListener("mousedown", h);
    return () => document.removeEventListener("mousedown", h);
  }, [ref, close]);
}

function NotificationBell() {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<NotificationItem[]>([]);
  const [unread, setUnread] = useState(0);
  const [loading, setLoading] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useOutside(ref, () => setOpen(false));

  const load = React.useCallback(async () => {
    try {
      const r = await api.get<{ items: NotificationItem[]; unread_count: number }>("/notifications");
      setItems(r.items); setUnread(r.unread_count);
    } catch { /* non-fatal */ }
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [load]);

  async function markRead(n: NotificationItem) {
    if (n.read) return;
    try { await api.post(`/notifications/${n.id}/read`); } catch { /* ignore */ }
    load();
  }
  async function markAll() {
    setLoading(true);
    try { await api.post("/notifications/read-all"); } catch { /* ignore */ }
    await load(); setLoading(false);
  }

  return (
    <div className="relative" ref={ref}>
      <button onClick={() => { setOpen(!open); if (!open) load(); }} aria-label={`Notifications, ${unread} unread`} aria-expanded={open}
        className="relative rounded-md p-2 text-slate-700 hover:bg-slate-100">
        <Bell className="h-5 w-5" />
        {unread > 0 && (
          <span className="absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-red-600 px-1 text-[10px] font-bold text-white">
            {unread > 99 ? "99+" : unread}
          </span>
        )}
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-2 w-96 max-w-[calc(100vw-1.5rem)] rounded-lg border border-slate-200 bg-white shadow-xl">
          <div className="flex items-center justify-between border-b border-slate-100 px-4 py-2.5">
            <span className="text-sm font-semibold">Notifications</span>
            <button onClick={markAll} disabled={!unread || loading} className="text-xs font-medium text-brand-700 hover:underline disabled:text-slate-400 disabled:no-underline">Mark all read</button>
          </div>
          <ul className="max-h-96 divide-y divide-slate-100 overflow-auto">
            {items.length === 0 && <li className="px-4 py-6 text-center text-sm text-slate-500">No notifications</li>}
            {items.map((n) => {
              const body = (
                <>
                  <div className="flex items-start gap-2">
                    {!n.read && <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-brand-600" aria-label="Unread" />}
                    <div className="min-w-0 flex-1">
                      <p className="text-sm font-medium text-slate-900">{n.title}</p>
                      <p className="text-xs text-slate-600">{n.message}</p>
                      <p className="mt-0.5 text-[11px] text-slate-500">{timeAgo(n.created_at)}</p>
                    </div>
                  </div>
                </>
              );
              return (
                <li key={n.id} className={n.read ? "" : "bg-brand-50/50"}>
                  {n.load_id ? (
                    <Link href={`/loads/${n.load_id}`} onClick={() => { markRead(n); setOpen(false); }} className="block px-4 py-3 hover:bg-slate-50">{body}</Link>
                  ) : (
                    <button onClick={() => markRead(n)} className="block w-full px-4 py-3 text-left hover:bg-slate-50">{body}</button>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}

function UserMenu() {
  const { user, org, logout } = useAuth();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useOutside(ref, () => setOpen(false));
  return (
    <div className="relative" ref={ref}>
      <button onClick={() => setOpen(!open)} aria-expanded={open} className="flex items-center gap-2 rounded-md px-2 py-1.5 hover:bg-slate-100">
        <span className="flex h-8 w-8 items-center justify-center rounded-full bg-navy-700 text-xs font-semibold text-white">
          {(user?.full_name || user?.email || "?").slice(0, 1).toUpperCase()}
        </span>
        <span className="hidden text-left sm:block">
          <span className="block text-sm font-medium leading-tight text-slate-900">{user?.full_name}</span>
          <span className="block text-xs leading-tight text-slate-500">{org?.name}</span>
        </span>
        <ChevronDown className="h-4 w-4 text-slate-500" aria-hidden />
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-2 w-60 rounded-lg border border-slate-200 bg-white py-1 shadow-xl">
          <div className="border-b border-slate-100 px-4 py-2">
            <p className="truncate text-sm font-medium">{user?.email}</p>
            <p className="text-xs text-slate-500">{user?.role === "owner" ? "Platform owner" : user?.role === "admin" ? "Admin (lead)" : user?.role === "member" ? "User" : "Viewer"}{user?.series ? ` · numbers ${seriesMask(user.series)}` : ""}</p>
          </div>
          <button onClick={logout} className="flex w-full items-center gap-2 px-4 py-2 text-sm text-slate-800 hover:bg-slate-50">
            <LogOut className="h-4 w-4" aria-hidden /> Sign out
          </button>
        </div>
      )}
    </div>
  );
}

function ViewingAsBanner() {
  const { impersonator, user, returnToOwner } = useAuth();
  if (!impersonator) return null;
  return (
    <div role="status" className="flex flex-wrap items-center justify-between gap-2 border-b border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 sm:px-6">
      <span>Viewing as <b>{user?.full_name || user?.email}</b> ({user?.email}). Everything you do is recorded as {impersonator.email} (as {user?.email}).</span>
      <button onClick={returnToOwner} className="rounded-md border border-amber-400 bg-white px-3 py-1 font-medium hover:bg-amber-100">Return to my account</button>
    </div>
  );
}

export function Shell({ children }: { children: React.ReactNode }) {
  const { ready } = useAuth();
  const [mobile, setMobile] = useState(false);
  const path = usePathname();
  useEffect(() => setMobile(false), [path]);

  if (!ready) {
    return <div className="flex min-h-screen items-center justify-center"><Spinner label="Loading workspace…" /></div>;
  }
  return (
    <div className="min-h-screen">
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-60 lg:block"><Sidebar /></aside>
      {mobile && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-slate-900/50" onClick={() => setMobile(false)} aria-hidden />
          <div className="absolute inset-y-0 left-0 w-64"><Sidebar onNavigate={() => setMobile(false)} /></div>
        </div>
      )}
      <div className="lg:pl-60">
        <header className="sticky top-0 z-20 flex h-14 items-center justify-between border-b border-slate-200 bg-white px-3 sm:px-6">
          <button className="rounded-md p-2 text-slate-700 hover:bg-slate-100 lg:hidden" aria-label={mobile ? "Close menu" : "Open menu"} onClick={() => setMobile(!mobile)}>
            {mobile ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
          </button>
          <div className="hidden lg:block" />
          <div className="flex items-center gap-1"><NotificationBell /><UserMenu /></div>
        </header>
        <ViewingAsBanner />
        <PausedBanner />
        <main className="mx-auto max-w-[1400px] px-3 py-5 sm:px-6">{children}</main>
      </div>
    </div>
  );
}

