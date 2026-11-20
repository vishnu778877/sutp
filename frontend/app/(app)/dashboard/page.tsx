"use client";
import React from "react";
import Link from "next/link";
import { api } from "@/lib/api";
import type { DashboardSummary, LoadListItem } from "@/lib/types";
import { fmtDateTime, fmtPct, timeAgo } from "@/lib/format";
import { Badge, Button, Card, EmptyState, ErrorBanner, PageHeader, Skeleton, StatusBadge, useAsync } from "@/components/ui";

const KPIS: { key: keyof DashboardSummary["kpis"]; label: string; href?: string }[] = [
  { key: "total_emails_received", label: "Total Emails Received" },
  { key: "emails_processed", label: "Emails Processed" },
  { key: "loads_extracted", label: "Total Loads Extracted", href: "/loads" },
  { key: "successfully_posted", label: "Successfully Posted", href: "/posted" },
  { key: "needs_human_review", label: "Needs Human Review", href: "/review" },
  { key: "posting_failed", label: "Posting Failed", href: "/failed" },
  { key: "duplicate_loads", label: "Duplicate Loads" },
  { key: "currently_processing", label: "Currently Processing", href: "/processing" },
];

const SERIES = [
  { key: "extracted", label: "Extracted", color: "#2563eb" },
  { key: "posted", label: "Posted", color: "#059669" },
  { key: "review", label: "Review", color: "#d97706" },
  { key: "failed", label: "Failed", color: "#dc2626" },
] as const;

function OverviewChart({ data }: { data: DashboardSummary["overview"] }) {
  const max = Math.max(1, ...data.flatMap((d) => SERIES.map((s) => d[s.key])));
  const W = 700, H = 200, padL = 28, padB = 22, padT = 8;
  const innerW = W - padL, innerH = H - padB - padT;
  const groupW = innerW / Math.max(1, data.length);
  const barW = Math.min(10, (groupW - 6) / SERIES.length);
  const ticks = Array.from(new Set([0, 0.5, 1].map((t) => Math.round(max * t))));
  if (data.length === 0) return <EmptyState title="No activity in the last 14 days" />;
  return (
    <div>
      <div className="mb-2 flex flex-wrap gap-4 text-xs text-slate-700">
        {SERIES.map((s) => (
          <span key={s.key} className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-sm" style={{ background: s.color }} />{s.label}</span>
        ))}
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label="Loads per day over the last 14 days">
        {ticks.map((t) => {
          const y = padT + innerH - (t / max) * innerH;
          return (
            <g key={t}>
              <line x1={padL} x2={W} y1={y} y2={y} stroke="#e2e8f0" />
              <text x={padL - 4} y={y + 3} textAnchor="end" fontSize="10" fill="#475569">{t}</text>
            </g>
          );
        })}
        {data.map((d, i) => {
          const gx = padL + i * groupW + (groupW - barW * SERIES.length) / 2;
          return (
            <g key={d.date}>
              <title>{`${d.date}: ${SERIES.map((s) => `${s.label} ${d[s.key]}`).join(", ")}`}</title>
              {SERIES.map((s, j) => {
                const h = (d[s.key] / max) * innerH;
                return <rect key={s.key} x={gx + j * barW} y={padT + innerH - h} width={barW - 1} height={h} rx={1.5} fill={s.color} />;
              })}
              <text x={padL + i * groupW + groupW / 2} y={H - 6} textAnchor="middle" fontSize="9" fill="#475569">{d.date.slice(5)}</text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

function RateCard({ label, value, tone, hint }: { label: string; value: number | null; tone: string; hint: string }) {
  return (
    <Card>
      <p className="text-sm font-medium text-slate-700">{label}</p>
      <p className="mt-1 text-3xl font-semibold text-slate-900">{fmtPct(value)}</p>
      <div className="mt-3 h-2 overflow-hidden rounded-full bg-slate-100" role="progressbar" aria-valuenow={Math.round((value ?? 0) * 100)} aria-valuemin={0} aria-valuemax={100} aria-label={label}>
        <div className="h-full rounded-full" style={{ width: `${Math.round((value ?? 0) * 100)}%`, background: tone }} />
      </div>
      <p className="mt-2 text-xs text-slate-500">{value === null ? "Not enough data yet" : hint}</p>
    </Card>
  );
}

function RecentList({ title, items, href, empty }: { title: string; items: LoadListItem[]; href: string; empty: string }) {
  return (
    <Card title={title} actions={<Link href={href} className="text-xs font-medium text-brand-700 hover:underline">View all</Link>} padded={false}>
      {items.length === 0 ? <EmptyState title={empty} /> : (
        <ul className="divide-y divide-slate-100">
          {items.slice(0, 5).map((l) => (
            <li key={l.id}>
              <Link href={`/loads/${l.id}`} className="block px-4 py-2.5 hover:bg-slate-50">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-medium text-slate-900">{l.internal_load_id}</span>
                  <span className="text-xs text-slate-500">{timeAgo(l.received_at)}</span>
                </div>
                <p className="truncate text-xs text-slate-600">{l.origin || "?"} → {l.destination || "?"}</p>
                <p className="truncate text-xs text-slate-500">{l.email_subject}</p>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

export default function Dashboard() {
  const { data, loading, error, reload } = useAsync(() => api.get<DashboardSummary>("/dashboard/summary"), []);

  if (loading && !data) {
    return (
      <>
        <PageHeader title="Dashboard" />
        <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">{Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-24" />)}</div>
        <Skeleton className="mt-4 h-64" />
      </>
    );
  }
  if (error || !data) {
    return (<><PageHeader title="Dashboard" /><ErrorBanner message={error ?? "Unable to load dashboard"} onRetry={reload} /></>);
  }
  const gmailTone = data.gmail.status === "CONNECTED" ? "green" : "gray";
  return (
    <>
      <PageHeader title="Dashboard" subtitle="Live overview of email intake, extraction and automatic posting."
        actions={<Button variant="secondary" size="sm" onClick={reload}>Refresh</Button>} />
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        {KPIS.map((k) => {
          const inner = (
            <Card className={k.href ? "transition-shadow hover:shadow-md" : ""}>
              <p className="text-xs font-medium uppercase tracking-wide text-slate-600">{k.label}</p>
              <p className="mt-2 text-3xl font-semibold text-slate-900">{data.kpis[k.key].toLocaleString()}</p>
            </Card>
          );
          return k.href ? <Link key={k.key} href={k.href}>{inner}</Link> : <div key={k.key}>{inner}</div>;
        })}
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-3">
        <Card title="Load processing overview (last 14 days)" className="lg:col-span-2"><OverviewChart data={data.overview} /></Card>
        <div className="grid gap-4">
          <RateCard label="Posting success rate" value={data.posting_success_rate} tone="#059669" hint="Of loads that reached posting" />
          <RateCard label="Exception rate" value={data.exception_rate} tone="#d97706" hint="Loads needing human review" />
        </div>
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-3">
        <RecentList title="Recent posted loads" items={data.recent_posted} href="/posted" empty="No posted loads yet" />
        <RecentList title="Recent human review items" items={data.recent_review} href="/review" empty="No exceptions" />
        <RecentList title="Recent posting failures" items={data.recent_failed} href="/failed" empty="No failures" />
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-3">
        <Card title="Gmail" actions={<Link href="/email-integration" className="text-xs font-medium text-brand-700 hover:underline">Manage</Link>}>
          <div className="space-y-2 text-sm">
            <div className="flex items-center justify-between"><span className="text-slate-600">Status</span><StatusBadge status={data.gmail.status} /></div>
            <div className="flex items-center justify-between"><span className="text-slate-600">Account</span><span className="truncate pl-2">{data.gmail.account_email ?? "—"}</span></div>
            <div className="flex items-center justify-between"><span className="text-slate-600">Last sync</span><span>{fmtDateTime(data.gmail.last_sync_at)}</span></div>
            {data.gmail.status !== "CONNECTED" && <Badge tone={gmailTone === "green" ? "green" : "amber"}>Email intake is not running</Badge>}
          </div>
        </Card>
        <Card title="Truckstop" actions={<Link href="/truckstop-integration" className="text-xs font-medium text-brand-700 hover:underline">Manage</Link>}>
          <div className="space-y-2 text-sm">
            <div className="flex items-center justify-between"><span className="text-slate-600">Status</span><StatusBadge status={data.truckstop.status} /></div>
            <div className="flex items-center justify-between"><span className="text-slate-600">Environment</span><span className="capitalize">{data.truckstop.environment ?? "—"}</span></div>
            <div className="flex items-center justify-between"><span className="text-slate-600">Health</span><StatusBadge status={data.truckstop.health} /></div>
          </div>
        </Card>
        <Card title="Recent activity" actions={<Link href="/activity" className="text-xs font-medium text-brand-700 hover:underline">All logs</Link>} padded={false}>
          {data.recent_activity.length === 0 ? <EmptyState title="No activity yet" /> : (
            <ul className="divide-y divide-slate-100">
              {data.recent_activity.slice(0, 6).map((a) => (
                <li key={a.id} className="px-4 py-2">
                  <p className="text-sm text-slate-800">{a.message}</p>
                  <p className="text-xs text-slate-500">{a.actor ?? "system"} · {timeAgo(a.created_at)}</p>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </>
  );
}
