"use client";
import React, { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import {
  Badge, Button, Card, Column, DataTable, EmptyState, ErrorBanner, Input, PageHeader, Select, Skeleton, errMsg, useAsync, useToast,
} from "@/components/ui";

interface Person {
  user_id: string | null; name: string; today: number; week: number; period: number; calls: number;
  input: number; output: number; thinking: number; by_purpose: Record<string, number>;
}
interface Day { date: string; user_id: string | null; name: string; calls: number; input: number; output: number; thinking: number; cost: number }
interface Price { input: number; output: number }
interface Usage {
  days: number; people: Person[]; daily: Day[]; total: { today: number; week: number; period: number };
  models: string[]; unpriced_models: string[]; prices: Record<string, Price>;
}

const usd = (v: number) => v < 0.01 && v > 0 ? "< $0.01" : `$${v.toFixed(2)}`;
const tok = (n: number) => n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : String(n);

function Prices({ u, onSaved }: { u: Usage; onSaved: () => void }) {
  const toast = useToast();
  const models = Array.from(new Set([...u.models, ...Object.keys(u.prices)])).sort();
  const [draft, setDraft] = useState<Record<string, { input: string; output: string }>>({});
  useEffect(() => {
    setDraft(Object.fromEntries(models.map((m) => [m, { input: u.prices[m]?.input?.toString() ?? "", output: u.prices[m]?.output?.toString() ?? "" }])));
  }, [u]); // eslint-disable-line react-hooks/exhaustive-deps
  const [busy, setBusy] = useState(false);
  async function save() {
    const body: Record<string, Price> = {};
    for (const [m, p] of Object.entries(draft)) {
      if (p.input === "" && p.output === "") continue;
      body[m] = { input: Number(p.input), output: Number(p.output) };
    }
    setBusy(true);
    try { await api.put("/admin/ai-prices", body); toast.push("success", "Prices saved; costs are recalculated"); onSaved(); }
    catch (e) { toast.push("error", errMsg(e)); } finally { setBusy(false); }
  }
  return (
    <Card title="Model prices (USD per 1 million tokens)" actions={<Button size="sm" loading={busy} onClick={save}>Save prices</Button>}>
      <p className="mb-3 text-xs text-slate-600">Enter the prices from your Google AI pricing page. Thinking tokens are billed as output.
        Changing a price recalculates past days too.</p>
      <div className="space-y-2">
        {models.map((m) => (
          <div key={m} className="flex flex-wrap items-center gap-3">
            <span className="w-56 truncate font-mono text-xs">{m}</span>
            {u.unpriced_models.includes(m) && <Badge tone="amber">no price yet</Badge>}
            <label className="flex items-center gap-1 text-xs text-slate-600">Input $
              <Input className="w-24" inputMode="decimal" value={draft[m]?.input ?? ""} onChange={(e) => setDraft({ ...draft, [m]: { ...draft[m], input: e.target.value } })} />
            </label>
            <label className="flex items-center gap-1 text-xs text-slate-600">Output $
              <Input className="w-24" inputMode="decimal" value={draft[m]?.output ?? ""} onChange={(e) => setDraft({ ...draft, [m]: { ...draft[m], output: e.target.value } })} />
            </label>
          </div>
        ))}
      </div>
    </Card>
  );
}

export default function AiUsagePage() {
  const { isOwner } = useAuth();
  const [days, setDays] = useState(30);
  const { data, loading, error, reload } = useAsync(() => api.get<Usage>("/admin/ai-usage", { days }), [days]);
  if (!isOwner) return <ErrorBanner tone="info" message="Only the platform owner can see AI costs." />;
  const u = data;
  const people: Column<Person>[] = [
    { key: "n", header: "Person", render: (p) => <span className="font-medium">{p.name}</span> },
    { key: "t", header: "Today", render: (p) => usd(p.today) },
    { key: "w", header: "Last 7 days", render: (p) => usd(p.week) },
    { key: "p", header: `Last ${days} days`, render: (p) => <strong>{usd(p.period)}</strong> },
    { key: "c", header: "AI calls", render: (p) => p.calls.toLocaleString() },
    { key: "k", header: "Tokens in / out / thinking", render: (p) => <span className="whitespace-nowrap text-xs">{tok(p.input)} / {tok(p.output)} / {tok(p.thinking)}</span> },
    { key: "b", header: "Spent on", render: (p) => <span className="text-xs text-slate-600">{Object.entries(p.by_purpose).sort((a, b) => b[1] - a[1]).map(([k, v]) => `${k} ${usd(v)}`).join(" · ")}</span> },
  ];
  const daily: Column<Day>[] = [
    { key: "d", header: "Day (Arizona)", render: (d) => d.date },
    { key: "n", header: "Person", render: (d) => d.name },
    { key: "c", header: "AI calls", render: (d) => d.calls.toLocaleString() },
    { key: "k", header: "Tokens in / out / thinking", render: (d) => <span className="whitespace-nowrap text-xs">{tok(d.input)} / {tok(d.output)} / {tok(d.thinking)}</span> },
    { key: "$", header: "Cost", render: (d) => <strong>{usd(d.cost)}</strong> },
  ];
  return (
    <>
      <PageHeader title="AI Usage" subtitle="What the AI costs per person: every AI call is charged to the person whose email or load it was for." />
      <div className="mb-4 flex items-center gap-3">
        <Select aria-label="Period" className="w-40" value={days} onChange={(e) => setDays(Number(e.target.value))}>
          <option value={7}>Last 7 days</option><option value={30}>Last 30 days</option><option value={90}>Last 90 days</option>
        </Select>
      </div>
      {error && <ErrorBanner message={error} onRetry={reload} />}
      {loading && !u ? <Skeleton className="h-64" /> : u && (
        <div className="space-y-4">
          {u.unpriced_models.length > 0 && (
            <ErrorBanner tone="warning" message={`No price set for ${u.unpriced_models.join(", ")}: those calls count as $0 until you enter the price below.`} />
          )}
          <div className="grid gap-3 sm:grid-cols-3">
            {([["Today", u.total.today], ["Last 7 days", u.total.week], [`Last ${days} days`, u.total.period]] as const).map(([l, v]) => (
              <Card key={l}><p className="text-xs text-slate-500">{l}</p><p className="mt-1 text-2xl font-semibold text-slate-900">{usd(v)}</p></Card>
            ))}
          </div>
          <Card title="By person" padded={false}>
            <DataTable columns={people} rows={u.people} rowKey={(p) => p.user_id ?? "shared"} empty={<EmptyState title="No AI calls yet" message="Costs appear here as emails are read and loads are checked." />} />
          </Card>
          <Card title="By day" padded={false}>
            <DataTable columns={daily} rows={u.daily} rowKey={(d) => `${d.date}:${d.user_id ?? ""}`} empty={<EmptyState title="No AI calls yet" />} />
          </Card>
          <Prices u={u} onSaved={reload} />
        </div>
      )}
    </>
  );
}
