"use client";
import React, { useEffect, useState } from "react";
import Link from "next/link";
import { Search, X } from "lucide-react";
import { api } from "@/lib/api";
import type { LoadOwner, LoadsPage, LoadListItem } from "@/lib/types";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtDateTime, fmtMoney, fmtNum, seriesMask, titleCase } from "@/lib/format";
import { Button, Card, Column, DataTable, EmptyState, ErrorBanner, Input, Pagination, Select, StatusBadge, useAsync, Badge } from "@/components/ui";

const ALL_STATUSES = [
  "EMAIL_RECEIVED", "PROCESSING", "EXTRACTION_COMPLETED", "VALIDATION_IN_PROGRESS", "NEEDS_HUMAN_REVIEW", "READY_TO_POST",
  "POSTING_IN_PROGRESS", "POSTED_SUCCESSFULLY", "POSTING_FAILED", "RETRY_PENDING", "DUPLICATE_DETECTED", "IGNORED",
];

export function useDebounced<T>(v: T, ms = 350): T {
  const [d, setD] = useState(v);
  useEffect(() => { const t = setTimeout(() => setD(v), ms); return () => clearTimeout(t); }, [v, ms]);
  return d;
}

export function LoadsTable({ presetStatuses, emptyTitle, emptyMessage, refreshMs }: {
  presetStatuses?: string[]; emptyTitle?: string; emptyMessage?: string; refreshMs?: number;
}) {
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [archived, setArchived] = useState("");
  const [owner, setOwner] = useState("");
  const { isAdmin } = useAuth();
  const [equipment, setEquipment] = useState("");
  const [origin, setOrigin] = useState("");
  const [destination, setDestination] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [sort, setSort] = useState("received_at");
  const [order, setOrder] = useState<"asc" | "desc">("desc");
  const [page, setPage] = useState(1);
  const pageSize = 25;

  const dq = useDebounced(q), dorigin = useDebounced(origin), ddest = useDebounced(destination);
  const statusOptions = presetStatuses ?? ALL_STATUSES;
  const statuses = status || (presetStatuses ? presetStatuses.join(",") : "");

  const filters = useAsync(() => api.get<{ equipment: string[]; owners?: LoadOwner[] }>("/loads/filters"), []);
  const { data, loading, error, reload } = useAsync(
    () => api.get<LoadsPage>("/loads", {
      statuses, q: dq, sort, order, page, page_size: pageSize, date_from: dateFrom, date_to: dateTo,
      equipment, origin: dorigin, destination: ddest, archived, owner,
    }),
    [statuses, dq, sort, order, page, dateFrom, dateTo, equipment, dorigin, ddest, archived, owner],
  );
  useEffect(() => {
    if (!refreshMs) return;
    const t = setInterval(reload, refreshMs);
    return () => clearInterval(t);
  }, [refreshMs, reload]);

  const reset = (fn: () => void) => { fn(); setPage(1); };
  const onSort = (k: string) => {
    if (sort === k) setOrder(order === "asc" ? "desc" : "asc"); else { setSort(k); setOrder("asc"); }
    setPage(1);
  };
  const hasFilters = !!(q || status || equipment || origin || destination || dateFrom || dateTo || archived || owner);
  const clear = () => { setQ(""); setStatus(""); setArchived(""); setOwner(""); setEquipment(""); setOrigin(""); setDestination(""); setDateFrom(""); setDateTo(""); setPage(1); };

  const columns: Column<LoadListItem>[] = [
    { key: "id", header: "Internal Load ID", sortKey: "internal_load_id", render: (r) => <Link href={`/loads/${r.id}`} className="font-medium text-brand-700 hover:underline">{r.internal_load_id}</Link> },
    { key: "tsnum", header: "Truckstop #", render: (r) => r.truckstop_load_id
      ? <span className="whitespace-nowrap font-mono text-xs" title="The load number carriers see on Truckstop">{r.truckstop_number}</span> : "—" },
    ...(isAdmin ? [{ key: "owner", header: "Owner", render: (r: LoadListItem) => <span className="whitespace-nowrap">{r.owner || "—"}</span> }] : []),
    { key: "ref", header: "Customer Ref", render: (r) => <span className="block max-w-[9rem] truncate" title={r.customer_reference ?? ""}>{r.customer_reference || "—"}</span> },
    { key: "subject", header: "Email Subject", render: (r) => <span className="block max-w-[16rem] truncate" title={r.email_subject ?? ""}>{r.email_subject || "—"}</span> },
    { key: "sender", header: "Sender", render: (r) => <span className="block max-w-[12rem] truncate" title={r.sender ?? ""}>{r.sender || "—"}</span> },
    { key: "origin", header: "Origin", render: (r) => r.origin || "—" },
    { key: "dest", header: "Destination", render: (r) => r.destination || "—" },
    { key: "pickup", header: "Pickup Date", sortKey: "pickup_date", render: (r) => fmtDate(r.pickup_date) },
    { key: "equip", header: "Equipment", render: (r) => r.equipment || "—" },
    { key: "weight", header: "Weight", render: (r) => fmtNum(r.weight) },
    { key: "rate", header: "Customer Rate", render: (r) => fmtMoney(r.customer_rate ?? r.rate) },
    { key: "prate", header: "Posted Rate", render: (r) => r.posted_rate != null
      ? <span className="font-medium text-emerald-700" title="The rate carriers see on Truckstop">{fmtMoney(r.posted_rate)}</span> : "—" },
    { key: "ext", header: "Extraction", render: (r) => <StatusBadge status={r.extraction_status} /> },
    { key: "status", header: "Posting Status", sortKey: "status", render: (r) => (
      <span className="inline-flex items-center gap-1.5"><StatusBadge status={r.status} />
        {r.archived && <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-500" title="Removed by the end-of-day clear; hidden from the list, still found by search">Archived</span>}
        {r.issue_count > 0 && <Badge tone="amber" title={`${r.issue_count} issue(s)`}>{r.issue_count}</Badge>}</span>
    ) },
    { key: "recv", header: "Received", sortKey: "received_at", render: (r) => <span className="whitespace-nowrap">{fmtDateTime(r.received_at)}</span> },
    { key: "act", header: "Actions", render: (r) => <Link href={`/loads/${r.id}`}><Button size="sm" variant="secondary" tabIndex={-1}>View</Button></Link> },
  ];

  return (
    <Card padded={false}>
      <div className="space-y-3 border-b border-slate-100 p-4">
        <div className="flex flex-wrap gap-3">
          <div className="relative min-w-[14rem] flex-1">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" aria-hidden />
            <Input aria-label="Search loads" className="pl-9" placeholder="Search load #, Truckstop #, customer ref, city, sender…" value={q} onChange={(e) => reset(() => setQ(e.target.value))} />
          </div>
          <Select aria-label="Status" className="w-52" value={status} onChange={(e) => reset(() => setStatus(e.target.value))}>
            <option value="">{presetStatuses ? "All in this view" : "All statuses"}</option>
            {statusOptions.map((s) => <option key={s} value={s}>{titleCase(s)}</option>)}
          </Select>
          <Select aria-label="Archived loads" className="w-48" value={archived} onChange={(e) => reset(() => setArchived(e.target.value))}
            title="Loads removed by the end-of-day clear are archived: hidden here, but search always finds them">
            <option value="">Current loads</option>
            <option value="only">Archived loads</option>
            <option value="all">Current + archived</option>
          </Select>
          {isAdmin && (filters.data?.owners?.length ?? 0) > 0 && (
            <Select aria-label="Owner" className="w-48" value={owner} onChange={(e) => reset(() => setOwner(e.target.value))}>
              <option value="">Everyone&apos;s loads</option>
              {(filters.data?.owners ?? []).map((o) => <option key={o.id} value={o.id}>{o.name}{o.series ? ` (${seriesMask(o.series)})` : ""}</option>)}
            </Select>
          )}
          <Select aria-label="Equipment" className="w-44" value={equipment} onChange={(e) => reset(() => setEquipment(e.target.value))}>
            <option value="">All equipment</option>
            {(filters.data?.equipment ?? []).map((e) => <option key={e} value={e}>{e}</option>)}
          </Select>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Input aria-label="Origin" className="w-44" placeholder="Origin" value={origin} onChange={(e) => reset(() => setOrigin(e.target.value))} />
          <Input aria-label="Destination" className="w-44" placeholder="Destination" value={destination} onChange={(e) => reset(() => setDestination(e.target.value))} />
          <label className="flex items-center gap-2 text-sm text-slate-600">Received
            <Input type="date" aria-label="From date" className="w-40" value={dateFrom} onChange={(e) => reset(() => setDateFrom(e.target.value))} />
            to
            <Input type="date" aria-label="To date" className="w-40" value={dateTo} onChange={(e) => reset(() => setDateTo(e.target.value))} />
          </label>
          {hasFilters && <Button variant="ghost" size="sm" icon={<X className="h-3.5 w-3.5" />} onClick={clear}>Clear filters</Button>}
        </div>
      </div>
      {error && <div className="p-4"><ErrorBanner message={error} onRetry={reload} /></div>}
      <DataTable columns={columns} rows={data?.items ?? []} rowKey={(r) => r.id} loading={loading && !data}
        sort={sort} order={order} onSort={onSort}
        empty={<EmptyState title={hasFilters ? "No loads match your filters" : emptyTitle ?? "No loads yet"}
          message={hasFilters ? "Try adjusting or clearing the filters." : emptyMessage ?? "Loads appear here as emails are processed."} />} />
      {data && data.total > 0 && <Pagination page={page} pageSize={pageSize} total={data.total} onPage={setPage} />}
    </Card>
  );
}
