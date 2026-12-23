"use client";
import React, { useEffect, useState } from "react";
import Link from "next/link";
import { Search } from "lucide-react";
import { api } from "@/lib/api";
import { fmtDate, fmtMoney, fmtNum } from "@/lib/format";
import { Badge, Card, EmptyState, ErrorBanner, Input, PageHeader, SkeletonRows, errMsg } from "@/components/ui";

type Found = {
  truckstop_number: string | null; owner: string | null; mine: boolean; customer_reference: string | null;
  on_truckstop: boolean; status: string; origin: string | null; origin_zip: string | null; destination: string | null;
  destination_zip: string | null; pickup_date: string | null; delivery_date: string | null; equipment: string | null;
  requirements: string | null; weight: number | null; length: number | null; commodity: string | null;
  posted_rate: number | null; id: string | null;
};

const place = (city: string | null, zip: string | null) => (city ? `${city}${zip ? ` ${zip}` : ""}` : "—");

/** Any agent can look up any agent's load (a carrier calls Kent about Roy's load): read only, carrier-facing details. */
export default function FindLoad() {
  const [q, setQ] = useState("");
  const [items, setItems] = useState<Found[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const term = q.trim();
    if (term.length < 2) { setItems(null); setError(null); return; }
    let alive = true;
    setLoading(true);
    const t = setTimeout(() => {
      api.get<{ items: Found[] }>(`/loads/lookup?q=${encodeURIComponent(term)}`)
        .then((r) => { if (alive) { setItems(r.items); setError(null); } })
        .catch((e) => alive && setError(errMsg(e)))
        .finally(() => alive && setLoading(false));
    }, 300);
    return () => { alive = false; clearTimeout(t); };
  }, [q]);

  return (
    <>
      <PageHeader title="Find a load"
        subtitle="Look up anyone's load when a carrier calls: type the load number from Truckstop (e.g. 66483), the reference #, or a city." />
      <div className="relative mb-4 max-w-xl">
        <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" aria-hidden />
        <Input autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder="66483, PTMX 61425671, La Porte…"
          className="pl-9" aria-label="Load number, reference or city" />
      </div>
      {error && <ErrorBanner message={error} />}
      {loading && !items && <SkeletonRows rows={3} />}
      {items && items.length === 0 && !loading && (
        <EmptyState title="No load found" message="Try the Truckstop load number, the customer's reference, or the pickup city." />
      )}
      <div className="grid gap-3 lg:grid-cols-2">
        {(items || []).map((l, i) => (
          <Card key={`${l.truckstop_number}-${i}`}>
            <div className="mb-2 flex flex-wrap items-center gap-2">
              <span className="text-lg font-semibold text-slate-900">#{l.truckstop_number || "—"}</span>
              {l.on_truckstop ? <Badge tone="green">On Truckstop</Badge> : <Badge tone="gray">Not posted</Badge>}
              <span className="text-sm text-slate-600">{l.mine ? "Your load" : <>Agent: <b>{l.owner || "—"}</b></>}</span>
              {l.id && <Link href={`/loads/${l.id}`} className="ml-auto text-sm font-medium text-brand-700 underline">Open</Link>}
            </div>
            <div className="mb-2 text-base text-slate-900">
              {place(l.origin, l.origin_zip)} <span className="text-slate-400">→</span> {place(l.destination, l.destination_zip)}
            </div>
            <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
              <dt className="text-slate-500">Pickup</dt><dd>{l.pickup_date ? fmtDate(l.pickup_date) : "—"}</dd>
              <dt className="text-slate-500">Delivery</dt><dd>{l.delivery_date ? fmtDate(l.delivery_date) : "—"}</dd>
              <dt className="text-slate-500">Truck</dt>
              <dd>{l.equipment || "—"}{l.requirements ? ` · ${l.requirements}` : ""}{l.length ? ` · ${fmtNum(l.length)} ft` : ""}</dd>
              <dt className="text-slate-500">Weight</dt><dd>{l.weight ? `${fmtNum(l.weight)} lbs` : "—"}</dd>
              <dt className="text-slate-500">Commodity</dt><dd>{l.commodity || "—"}</dd>
              <dt className="text-slate-500">Rate on Truckstop</dt><dd className="font-medium">{l.posted_rate != null ? fmtMoney(l.posted_rate) : "—"}</dd>
              <dt className="text-slate-500">Reference #</dt><dd>{l.customer_reference || "—"}</dd>
            </dl>
          </Card>
        ))}
      </div>
    </>
  );
}
