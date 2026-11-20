"use client";
import { useState } from "react";
import Link from "next/link";
import { api } from "@/lib/api";
import type { ActivityLog } from "@/lib/types";
import { fmtDateTime } from "@/lib/format";
import { Card, Column, DataTable, EmptyState, ErrorBanner, Input, Pagination, PageHeader, Select, useAsync } from "@/components/ui";
import { useDebounced } from "@/components/LoadsTable";

export default function ActivityPage() {
  const [q, setQ] = useState("");
  const [entity, setEntity] = useState("");
  const [page, setPage] = useState(1);
  const pageSize = 50;
  const dq = useDebounced(q);
  const { data, loading, error, reload } = useAsync(
    () => api.get<{ items: ActivityLog[]; total: number }>("/activity", { page, page_size: pageSize, entity_type: entity, q: dq }),
    [page, entity, dq],
  );
  const cols: Column<ActivityLog>[] = [
    { key: "t", header: "Time", render: (a) => <span className="whitespace-nowrap">{fmtDateTime(a.created_at)}</span> },
    { key: "actor", header: "Actor", render: (a) => a.actor ?? "system" },
    { key: "action", header: "Action", render: (a) => <code className="rounded bg-slate-100 px-1.5 py-0.5 text-xs">{a.action}</code> },
    { key: "msg", header: "Message", render: (a) => a.message },
    { key: "ent", header: "Entity", render: (a) => a.entity_type === "load" && a.entity_id
      ? <Link href={`/loads/${a.entity_id}`} className="text-brand-700 hover:underline">load</Link> : (a.entity_type ?? "—") },
  ];
  return (
    <>
      <PageHeader title="Activity Logs" subtitle="Audit trail of system and user actions." />
      <Card padded={false}>
        <div className="flex flex-wrap gap-3 border-b border-slate-100 p-4">
          <Input aria-label="Search activity" className="max-w-xs" placeholder="Search…" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} />
          <Select aria-label="Entity type" className="w-44" value={entity} onChange={(e) => { setEntity(e.target.value); setPage(1); }}>
            <option value="">All entities</option>
            {["load", "email", "integration", "rules", "user"].map((e) => <option key={e} value={e}>{e}</option>)}
          </Select>
        </div>
        {error && <div className="p-4"><ErrorBanner message={error} onRetry={reload} /></div>}
        <DataTable columns={cols} rows={data?.items ?? []} rowKey={(a) => a.id} loading={loading && !data} empty={<EmptyState title="No activity found" />} />
        {data && data.total > 0 && <Pagination page={page} pageSize={pageSize} total={data.total} onPage={setPage} />}
      </Card>
    </>
  );
}
