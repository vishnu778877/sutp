"use client";
import React, { useState } from "react";
import { Plus } from "lucide-react";
import { api } from "@/lib/api";
import type { CustomerProfile } from "@/lib/types";
import { useAuth } from "@/lib/auth";
import { timeAgo } from "@/lib/format";
import {
  Badge, Button, Card, ConfirmDialog, EmptyState, ErrorBanner, Field, Input, Modal, PageHeader, SkeletonRows,
  TagInput, Textarea, Toggle, errMsg, useAsync, useToast,
} from "@/components/ui";

type Draft = Omit<CustomerProfile, "id" | "updated_by" | "updated_at" | "created_at" | "load_count" | "rules"> & { id?: string };

const EMPTY: Draft = {
  name: "", is_active: true, sender_emails: [], email_domains: [], aliases: [], default_equipment_type: "",
  default_equipment_requirements: "", default_commodity: "", default_weight_lbs: null, same_day_pickup: false,
  pickup_cutoff: "12:00", operational_instructions: "", carrier_notes: "", margin_pct: null, post_without_rate: false,
};

const fmtCutoff = (t: string | null) => {
  const [h, m] = (t || "12:00").split(":").map(Number);
  return `${h % 12 || 12}${m ? `:${String(m).padStart(2, "0")}` : ""} ${h < 12 ? "AM" : "PM"}`;
};

export default function CustomersPage() {
  const { canWrite } = useAuth();
  const toast = useToast();
  const list = useAsync(() => api.get<CustomerProfile[]>("/customers"), []);
  const [edit, setEdit] = useState<Draft | null>(null);
  const [busy, setBusy] = useState(false);
  const [del, setDel] = useState<CustomerProfile | null>(null);
  const [q, setQ] = useState("");

  async function save() {
    if (!edit) return;
    setBusy(true);
    try {
      const { id, ...body } = edit;
      if (id) await api.put(`/customers/${id}`, body); else await api.post("/customers", body);
      toast.push("success", `Customer ${edit.name} saved`);
      setEdit(null); list.reload();
    } catch (e) { toast.push("error", errMsg(e)); } finally { setBusy(false); }
  }
  async function remove() {
    if (!del) return;
    setBusy(true);
    try { await api.del(`/customers/${del.id}`); toast.push("success", `Customer ${del.name} deleted`); setDel(null); list.reload(); }
    catch (e) { toast.push("error", errMsg(e)); } finally { setBusy(false); }
  }

  const rows = (list.data ?? []).filter((c) => !q || [c.name, ...c.aliases, ...c.email_domains, ...c.sender_emails].join(" ").toLowerCase().includes(q.toLowerCase()));
  const set = (p: Partial<Draft>) => setEdit({ ...edit!, ...p });

  return (
    <>
      <PageHeader title="Customers"
        subtitle="Customer master data: how each customer's emails are recognised and what to fill in when an email leaves it out: equipment, commodity, weight and pickup date (the email always wins). Rates and what carriers see are set with Posting Policy rules."
        actions={canWrite && <Button icon={<Plus className="h-4 w-4" />} onClick={() => setEdit({ ...EMPTY })}>Add customer</Button>} />
      {!canWrite && <ErrorBanner tone="info" message="Viewers can see customers but not change them." />}
      <Card padded={false}>
        <div className="border-b border-slate-100 p-3"><Input placeholder="Search name, alias, domain or email" value={q} onChange={(e) => setQ(e.target.value)} className="max-w-sm" /></div>
        {list.loading && !list.data ? <div className="p-4"><SkeletonRows rows={4} /></div>
          : list.error ? <div className="p-4"><ErrorBanner message={list.error} onRetry={list.reload} /></div>
          : rows.length === 0 ? <EmptyState title="No customers yet" message="Add a customer so its loads get the right equipment, pickup rule and carrier notes." />
          : (
            <ul className="divide-y divide-slate-100">
              {rows.map((c) => (
                <li key={c.id} className="flex flex-wrap items-start justify-between gap-3 p-4">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium text-slate-900">{c.name}</span>
                      {!c.is_active && <Badge tone="gray">inactive</Badge>}
                      {c.default_equipment_type && <Badge tone="purple">{c.default_equipment_type}</Badge>}
                      {c.default_weight_lbs != null && <Badge tone="gray">{c.default_weight_lbs.toLocaleString()} lbs</Badge>}
                      {c.post_without_rate ? <Badge tone="amber">posted without rate</Badge>
                        : c.margin_pct != null && <Badge tone="blue">margin {c.margin_pct}%</Badge>}
                      {c.same_day_pickup && <Badge tone="green">same-day pickup until {fmtCutoff(c.pickup_cutoff)} ET</Badge>}
                      <span className="text-xs text-slate-500">{c.load_count ?? 0} load(s)</span>
                    </div>
                    <div className="mt-1 text-xs text-slate-600">
                      {[...c.sender_emails, ...c.email_domains.map((d) => "@" + d), ...c.aliases.map((a) => `"${a}"`)].join(" · ") || "No recognition rules yet: add an email, domain or name."}
                    </div>
                    {c.operational_instructions && <div className="mt-1 line-clamp-2 text-xs text-slate-500">Ops: {c.operational_instructions}</div>}
                    {!!c.rules?.length && <div className="mt-1 text-xs text-violet-800">Policy rules: {c.rules.join(" · ")}</div>}
                    <div className="mt-1 text-[11px] text-slate-400">Updated {c.updated_at ? timeAgo(c.updated_at) : "-"}{c.updated_by ? ` by ${c.updated_by}` : ""}</div>
                  </div>
                  {canWrite && (
                    <div className="flex gap-2">
                      <Button variant="secondary" size="sm" onClick={() => setEdit({ id: c.id, name: c.name, is_active: c.is_active, sender_emails: c.sender_emails, email_domains: c.email_domains, aliases: c.aliases, default_equipment_type: c.default_equipment_type ?? "", default_equipment_requirements: c.default_equipment_requirements ?? "", default_commodity: c.default_commodity ?? "", default_weight_lbs: c.default_weight_lbs, same_day_pickup: c.same_day_pickup, pickup_cutoff: c.pickup_cutoff ?? "12:00", operational_instructions: c.operational_instructions ?? "", carrier_notes: c.carrier_notes ?? "", margin_pct: c.margin_pct ?? null, post_without_rate: !!c.post_without_rate })}>Edit</Button>
                      <Button variant="ghost" size="sm" onClick={() => setDel(c)}>Delete</Button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
      </Card>

      <Modal open={!!edit} onClose={() => setEdit(null)} title={edit?.id ? `Edit ${edit.name}` : "Add customer"} wide
        footer={<><Button variant="secondary" onClick={() => setEdit(null)}>Cancel</Button><Button loading={busy} disabled={!edit?.name.trim()} onClick={save}>Save customer</Button></>}>
        {edit && (
          <div className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Customer name" htmlFor="c-name"><Input id="c-name" value={edit.name} onChange={(e) => set({ name: e.target.value })} placeholder="Northwind Steel" /></Field>
              <div className="pt-6"><Toggle checked={edit.is_active} onChange={(v) => set({ is_active: v })} label="Active" description="Inactive customers are not matched to new emails." /></div>
            </div>
            <fieldset className="rounded-md border border-slate-200 p-3">
              <legend className="px-1 text-sm font-medium text-slate-700">How we recognise this customer's emails</legend>
              <div className="space-y-3">
                <Field label="Sender email addresses"><TagInput value={edit.sender_emails} onChange={(v) => set({ sender_emails: v })} placeholder="orders@customer.com" /></Field>
                <Field label="Sender domains" hint="Any address at this domain (or its sub-domains)."><TagInput value={edit.email_domains} onChange={(v) => set({ email_domains: v })} placeholder="customer.com" /></Field>
                <Field label="Other names" hint="Names or short forms written in forwarded emails (e.g. NWS). Also removed from public postings."><TagInput value={edit.aliases} onChange={(v) => set({ aliases: v })} placeholder="NWS" /></Field>
              </div>
            </fieldset>
            <fieldset className="rounded-md border border-slate-200 p-3">
              <legend className="px-1 text-sm font-medium text-slate-700">Used only when the email does not say</legend>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Default equipment" htmlFor="c-eq"><Input id="c-eq" value={edit.default_equipment_type ?? ""} onChange={(e) => set({ default_equipment_type: e.target.value })} placeholder="Flatbed" /></Field>
                <Field label="Default commodity" htmlFor="c-com"><Input id="c-com" value={edit.default_commodity ?? ""} onChange={(e) => set({ default_commodity: e.target.value })} placeholder="Steel coils" /></Field>
                <Field label="Default weight (lbs)" htmlFor="c-wt"><Input id="c-wt" type="number" min={1} max={200000} value={edit.default_weight_lbs ?? ""} onChange={(e) => set({ default_weight_lbs: e.target.value === "" ? null : Math.round(Number(e.target.value)) })} placeholder="48000" /></Field>
              </div>
            </fieldset>
            <fieldset className="rounded-md border border-slate-200 p-3">
              <legend className="px-1 text-sm font-medium text-slate-700">Rate on Truckstop</legend>
              <div className="grid items-start gap-3 sm:grid-cols-2">
                <Field label="Margin %" htmlFor="c-margin" hint={edit.margin_pct != null
                  ? `Carrier rate = customer rate minus ${edit.margin_pct}% (e.g. $2,700 → $${(2700 * (1 - edit.margin_pct / 100)).toLocaleString(undefined, { maximumFractionDigits: 0 })})`
                  : "Empty: the general rate rule on the Posting Policy page is used."}>
                  <Input id="c-margin" type="number" min={0} max={99} step={0.5} disabled={edit.post_without_rate} value={edit.margin_pct ?? ""}
                    onChange={(e) => set({ margin_pct: e.target.value === "" ? null : Number(e.target.value) })} placeholder="5" />
                </Field>
                <Toggle checked={edit.post_without_rate} onChange={(v) => set({ post_without_rate: v })} label="Post without a rate"
                  description="For bids and RFQs: loads are posted with no rate. The customer's rate is still kept in the tool." />
              </div>
            </fieldset>
            <fieldset className="rounded-md border border-slate-200 p-3">
              <legend className="px-1 text-sm font-medium text-slate-700">Pickup date when the email gives none</legend>
              <div className="grid items-start gap-3 sm:grid-cols-2">
                <Toggle checked={edit.same_day_pickup} onChange={(v) => set({ same_day_pickup: v })} label="Same-day pickup"
                  description="Email received on a weekday before the cutoff: pickup today. At or after the cutoff, or on a weekend: the next business day." />
                <Field label="Cutoff time (Eastern)" htmlFor="c-cut" hint={`Currently ${fmtCutoff(edit.pickup_cutoff)} ET`}>
                  <Input id="c-cut" type="time" disabled={!edit.same_day_pickup} value={edit.pickup_cutoff ?? "12:00"} onChange={(e) => set({ pickup_cutoff: e.target.value || null })} />
                </Field>
              </div>
            </fieldset>
            <Field label="Operational instructions (internal only)" htmlFor="c-ops" hint="Shown to staff and to the AI rule checker. Never sent to carriers.">
              <Textarea id="c-ops" rows={3} value={edit.operational_instructions ?? ""} onChange={(e) => set({ operational_instructions: e.target.value })} />
            </Field>
            <Field label="Notes for carriers (public)" htmlFor="c-cn" hint="Added to every posting for this customer. Phone numbers, emails, money amounts and the customer's names are removed automatically.">
              <Textarea id="c-cn" rows={2} value={edit.carrier_notes ?? ""} onChange={(e) => set({ carrier_notes: e.target.value })} placeholder="Tarps required. Driver must have steel-toe boots." />
            </Field>
          </div>
        )}
      </Modal>

      <ConfirmDialog open={!!del} title={`Delete ${del?.name}?`} danger loading={busy} confirmLabel="Delete customer"
        message="Loads already linked to this customer keep their data. New emails will no longer be matched to it."
        onConfirm={remove} onCancel={() => setDel(null)} />
    </>
  );
}
