"use client";
import React, { useState } from "react";
import Link from "next/link";
import { Plus, PlayCircle, Power, Trash2 } from "lucide-react";
import { api } from "@/lib/api";
import type { LlmConfig, LlmProviderInfo, Rules, UserRow, Role } from "@/lib/types";
import { EmailProcessingCard } from "@/components/EmailProcessing";
import { fmtDate, seriesMask } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import {
  Badge, Button, Card, Column, ConfirmDialog, DataTable, EmptyState, ErrorBanner, Field, Input, Modal, PageHeader, Select, Skeleton, Tabs, Toggle,
  errMsg, useAsync, useToast,
} from "@/components/ui";

/* ---------------- AI providers ---------------- */
function Providers() {
  const { isAdmin } = useAuth();
  const toast = useToast();
  const providers = useAsync(() => api.get<LlmProviderInfo[]>("/llm/providers"), []);
  const configs = useAsync(() => api.get<LlmConfig[]>("/llm/configs"), []);
  const [open, setOpen] = useState(false);
  const [edit, setEdit] = useState<LlmConfig | null>(null);
  const [del, setDel] = useState<LlmConfig | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [results, setResults] = useState<Record<string, { ok: boolean; message: string }>>({});

  const list = configs.data ?? [];
  const noneActive = !configs.loading && !list.some((c) => c.is_active);
  const label = (k: string) => providers.data?.find((p) => p.key === k)?.label ?? k;

  async function activate(c: LlmConfig) {
    setBusy(`a${c.id}`);
    try { await api.post(`/llm/configs/${c.id}/activate`); toast.push("success", `${c.label} is now active`); configs.reload(); }
    catch (e) { toast.push("error", errMsg(e)); } finally { setBusy(null); }
  }
  async function setBackup(c: LlmConfig, on: boolean) {
    setBusy(`b${c.id}`);
    try {
      if (on) await api.post(`/llm/configs/${c.id}/fallback`); else await api.del(`/llm/configs/${c.id}/fallback`);
      toast.push("success", on ? `${c.label} is now the backup` : `${c.label} is no longer the backup`); configs.reload();
    } catch (e) { toast.push("error", errMsg(e)); } finally { setBusy(null); }
  }
  async function test(c: LlmConfig) {
    setBusy(`t${c.id}`);
    try { const r = await api.post<{ ok: boolean; message: string }>(`/llm/configs/${c.id}/test`); setResults((x) => ({ ...x, [c.id]: r })); }
    catch (e) { setResults((x) => ({ ...x, [c.id]: { ok: false, message: errMsg(e) } })); } finally { setBusy(null); }
  }
  async function remove() {
    if (!del) return;
    setBusy(`d${del.id}`);
    try { await api.del(`/llm/configs/${del.id}`); toast.push("success", "Provider deleted"); setDel(null); configs.reload(); }
    catch (e) { toast.push("error", errMsg(e)); } finally { setBusy(null); }
  }

  return (
    <>
      {noneActive && (
        <ErrorBanner tone="warning">
          <strong>No active AI provider.</strong> Automatic extraction is disabled until you add an API key and activate a provider. There is no default provider.
        </ErrorBanner>
      )}
      {configs.error && <ErrorBanner message={configs.error} onRetry={configs.reload} />}
      <Card title="AI providers" padded={false}
        actions={<Button size="sm" disabled={!isAdmin} icon={<Plus className="h-4 w-4" />} onClick={() => { setEdit(null); setOpen(true); }}>Add provider</Button>}>
        {configs.loading && !configs.data ? <Skeleton className="m-4 h-24" /> : list.length === 0 ? (
          <EmptyState title="No AI providers configured" message="Add your own OpenAI, Anthropic, Gemini or OpenAI-compatible API key to enable extraction. Add a second provider and mark it as the backup to keep working if the first one hits a limit or goes down." />
        ) : (
          <ul className="divide-y divide-slate-100">
            {list.map((c) => (
              <li key={c.id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
                <div className="min-w-0">
                  <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-slate-900">{c.label}{c.is_active ? <Badge tone="green">Active</Badge> : c.is_fallback ? <Badge tone="blue">Backup</Badge> : <Badge>Inactive</Badge>}</p>
                  <p className="text-xs text-slate-600">{label(c.provider)} · {c.model} · key {c.api_key_masked}{c.base_url && ` · ${c.base_url}`}</p>
                  {results[c.id] && <p className={`mt-1 text-xs ${results[c.id].ok ? "text-emerald-800" : "text-red-700"}`}>{results[c.id].ok ? "Test passed: " : "Test failed: "}{results[c.id].message}</p>}
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button size="sm" variant="secondary" icon={<PlayCircle className="h-4 w-4" />} loading={busy === `t${c.id}`} onClick={() => test(c)}>Test</Button>
                  {!c.is_active && <Button size="sm" disabled={!isAdmin} icon={<Power className="h-4 w-4" />} loading={busy === `a${c.id}`} onClick={() => activate(c)}>Activate</Button>}
                  {!c.is_active && <Button size="sm" variant="secondary" disabled={!isAdmin} loading={busy === `b${c.id}`} onClick={() => setBackup(c, !c.is_fallback)}>{c.is_fallback ? "Remove backup" : "Use as backup"}</Button>}
                  <Button size="sm" variant="secondary" disabled={!isAdmin} onClick={() => { setEdit(c); setOpen(true); }}>Edit</Button>
                  <Button size="sm" variant="danger" disabled={!isAdmin} icon={<Trash2 className="h-4 w-4" />} onClick={() => setDel(c)}>Delete</Button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
      {open && providers.data && <ProviderModal providers={providers.data} edit={edit} onClose={() => setOpen(false)} onSaved={() => { setOpen(false); configs.reload(); }} />}
      <ConfirmDialog open={!!del} danger title="Delete AI provider?" confirmLabel="Delete" loading={!!del && busy === `d${del.id}`}
        message={del?.is_active ? "This provider is currently active. Deleting it will disable automatic extraction until another provider is activated." : `Delete "${del?.label}" and its stored API key?`}
        onCancel={() => setDel(null)} onConfirm={remove} />
    </>
  );
}

function ProviderModal({ providers, edit, onClose, onSaved }: { providers: LlmProviderInfo[]; edit: LlmConfig | null; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const [provider, setProvider] = useState<string>(edit?.provider ?? providers[0]?.key ?? "openai");
  const [labelV, setLabel] = useState(edit?.label ?? "");
  const [model, setModel] = useState(edit?.model ?? "");
  const [apiKey, setApiKey] = useState("");
  const [baseUrl, setBaseUrl] = useState(edit?.base_url ?? "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const needsBase = providers.find((p) => p.key === provider)?.needs_base_url ?? false;
  const hints: Record<string, string> = { openai: "e.g. gpt-4o", anthropic: "e.g. claude-sonnet-4-5", gemini: "e.g. gemini-2.0-flash", openai_compatible: "Model name exposed by your endpoint" };

  async function submit(e: React.FormEvent) {
    e.preventDefault(); setBusy(true); setErr(null);
    try {
      const body: Record<string, unknown> = { label: labelV, provider, model, ...(needsBase ? { base_url: baseUrl } : {}) };
      if (apiKey) body.api_key = apiKey;
      if (edit) await api.put(`/llm/configs/${edit.id}`, body); else await api.post("/llm/configs", body);
      toast.push("success", edit ? "Provider updated" : "Provider added");
      onSaved();
    } catch (e2) { setErr(errMsg(e2)); setBusy(false); }
  }
  return (
    <Modal open onClose={onClose} title={edit ? "Edit AI provider" : "Add AI provider"}>
      <form onSubmit={submit} className="space-y-4">
        <ErrorBanner message={err} />
        <Field label="Provider" htmlFor="pv"><Select id="pv" disabled={!!edit} value={provider} onChange={(e) => setProvider(e.target.value)}>{providers.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}</Select></Field>
        <Field label="Label" htmlFor="pl"><Input id="pl" required value={labelV} onChange={(e) => setLabel(e.target.value)} placeholder="e.g. Production OpenAI" /></Field>
        <Field label="Model" htmlFor="pm" hint={hints[provider]}><Input id="pm" required value={model} onChange={(e) => setModel(e.target.value)} /></Field>
        {needsBase && <Field label="Base URL" htmlFor="pb"><Input id="pb" type="url" required value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://api.example.com/v1" /></Field>}
        <Field label="API key" htmlFor="pk" hint={edit ? `Leave blank to keep the current key (${edit.api_key_masked}).` : "Stored encrypted and never shown again."}>
          <Input id="pk" type="password" required={!edit} autoComplete="new-password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} />
        </Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button type="submit" loading={busy}>Save</Button></div>
      </form>
    </Modal>
  );
}

/* ---------------- Users ---------------- */
const ROLE_LABEL: Record<string, string> = { owner: "Platform owner", admin: "Admin (lead)", member: "User", viewer: "Viewer" };

function Users() {
  const { isAdmin, isOwner, user: me, loginAs } = useAuth();
  const toast = useToast();
  const { data, loading, error, reload } = useAsync(() => api.get<UserRow[]>("/users"), []);
  const [open, setOpen] = useState(false);
  const [del, setDel] = useState<UserRow | null>(null);
  const [form, setForm] = useState({ email: "", full_name: "", role: "member" as Role, auto_post: false });
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  async function add(e: React.FormEvent) {
    e.preventDefault(); setBusy("add"); setErr(null);
    try {
      await api.post("/users", form); toast.push("success", "User added. They sign in with Google using this email.");
      setOpen(false); setForm({ email: "", full_name: "", role: "member", auto_post: false }); reload();
    } catch (e2) { setErr(errMsg(e2)); } finally { setBusy(null); }
  }
  async function patch(u: UserRow, body: Record<string, unknown>, ok: string) {
    setBusy(`p${u.id}`);
    try { await api.patch(`/users/${u.id}`, body); toast.push("success", ok); reload(); }
    catch (e2) { toast.push("error", errMsg(e2)); } finally { setBusy(null); }
  }
  async function remove() {
    if (!del) return; setBusy("del");
    try { await api.del(`/users/${del.id}`); toast.push("success", "User removed"); setDel(null); reload(); }
    catch (e2) { toast.push("error", errMsg(e2)); } finally { setBusy(null); }
  }
  async function viewAs(u: UserRow) {
    setBusy(`l${u.id}`);
    try { await loginAs(u.id); } catch (e2) { toast.push("error", errMsg(e2)); setBusy(null); }
  }
  const editable = (u: UserRow) => isAdmin && u.id !== me?.id && u.role !== "owner";
  const cols: Column<UserRow>[] = [
    { key: "n", header: "Name", render: (u) => <span className="font-medium">{u.full_name || "—"}</span> },
    { key: "e", header: "Email", render: (u) => u.email },
    { key: "r", header: "Role", render: (u) => editable(u) ? (
      <Select aria-label={`Role of ${u.email}`} className="w-36" value={u.role} disabled={busy === `p${u.id}`}
        onChange={(e) => patch(u, { role: e.target.value }, `${u.email} is now ${ROLE_LABEL[e.target.value]}`)}>
        <option value="admin">Admin (lead)</option><option value="member">User</option><option value="viewer">Viewer</option>
      </Select>
    ) : <Badge tone={u.role === "owner" ? "purple" : u.role === "admin" ? "blue" : "gray"}>{ROLE_LABEL[u.role] ?? u.role}</Badge> },
    { key: "s", header: "Code", render: (u) => editable(u) && u.role !== "owner" && u.role !== "viewer" ? (
      <span className="inline-flex items-center gap-1.5" title="Agent code: the first digits of their Truckstop and load board numbers">
        <Input aria-label={`Agent code of ${u.email}`} key={`${u.id}-${u.series}`} className="w-16 font-mono" type="number" min={1} max={99}
          defaultValue={u.series ?? ""} disabled={busy === `p${u.id}`}
          onBlur={(e) => { const v = Number(e.target.value); if (v && v !== u.series) patch(u, { series: v }, `${u.email}: numbers now start with ${v}`); }} />
        <span className="font-mono text-xs text-slate-500">{u.series ? seriesMask(u.series) : ""}</span>
      </span>
    ) : u.series ? <span className="font-mono text-xs">{seriesMask(u.series)}</span> : "—" },
    { key: "m", header: "Mailbox", render: (u) => u.mailbox
      ? <span className="inline-flex items-center gap-1.5 text-xs">{u.mailbox.email}<Badge tone={u.mailbox.status === "CONNECTED" ? "green" : "amber"}>{u.mailbox.status === "CONNECTED" ? "read" : u.mailbox.status.toLowerCase()}</Badge></span>
      : <span className="text-xs text-slate-500">not connected</span> },
    { key: "p", header: "Posting", render: (u) => u.role === "owner" || u.role === "viewer" ? "—" : (
      <Toggle checked={u.auto_post} disabled={!editable(u) || busy === `p${u.id}`}
        label={u.auto_post ? "Posts automatically" : "Held"}
        onChange={(v) => patch(u, { auto_post: v }, v ? `${u.email}: loads now post automatically` : `${u.email}: posting held`)} />
    ) },
    { key: "l", header: "Last sign-in", render: (u) => u.last_sign_in ? fmtDate(u.last_sign_in) : "never" },
    { key: "a", header: "", render: (u) => u.id === me?.id ? <span className="text-xs text-slate-500">You</span> : (
      <div className="flex gap-2">
        {isOwner && <Button size="sm" variant="secondary" loading={busy === `l${u.id}`} onClick={() => viewAs(u)}>Log in as</Button>}
        {editable(u) && <Button size="sm" variant="danger" onClick={() => setDel(u)}>Remove</Button>}
      </div>
    ) },
  ];
  return (
    <>
      {!isAdmin && <ErrorBanner tone="info" message="Only admins (leads) and the platform owner can manage users." />}
      {error && <ErrorBanner message={error} onRetry={reload} />}
      <Card title="People" padded={false} actions={<Button size="sm" disabled={!isAdmin} icon={<Plus className="h-4 w-4" />} onClick={() => setOpen(true)}>Add user</Button>}>
        <p className="border-b border-slate-100 px-4 py-3 text-xs text-slate-600">
          Everyone signs in with their @glgllcusa.com Google account. Their own mailbox is read, their loads get their own
          Truckstop number series, and everything posts under the company&apos;s Truckstop user. A new person&apos;s posting is
          held until an admin turns it on here.
        </p>
        <DataTable columns={cols} rows={data ?? []} rowKey={(u) => u.id} loading={loading && !data} empty={<EmptyState title="No users" />} />
      </Card>
      <Modal open={open} onClose={() => setOpen(false)} title="Add user">
        <form onSubmit={add} className="space-y-4">
          <ErrorBanner message={err} />
          <Field label="Full name" htmlFor="uf"><Input id="uf" required value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} /></Field>
          <Field label="Google email" htmlFor="ue" hint="They sign in with Continue with Google using this address."><Input id="ue" type="email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></Field>
          <Field label="Role" htmlFor="ur"><Select id="ur" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as Role })}>
            <option value="member">User (works their own loads)</option><option value="admin">Admin (lead: customers, rules, policy, users)</option><option value="viewer">Viewer (read-only)</option>
          </Select></Field>
          <Toggle checked={form.auto_post} onChange={(v) => setForm({ ...form, auto_post: v })} label="Post their loads automatically"
            description="Off: their loads are read and checked, then wait until you turn posting on." />
          <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={() => setOpen(false)}>Cancel</Button><Button type="submit" loading={busy === "add"}>Add user</Button></div>
        </form>
      </Modal>
      <ConfirmDialog open={!!del} danger title="Remove user?" confirmLabel="Remove" loading={busy === "del"} message={`${del?.full_name || del?.email} will lose access immediately and their mailbox stops being read. Their loads stay.`} onCancel={() => setDel(null)} onConfirm={remove} />
    </>
  );
}

/* ---------------- Notifications ---------------- */
function Notifications() {
  const { isAdmin } = useAuth();
  const toast = useToast();
  const { data, loading, error, reload, setData } = useAsync(() => api.get<Rules>("/rules"), []);
  const [busy, setBusy] = useState(false);
  async function save(next: Rules) {
    const prev = data; setData(next); setBusy(true);
    try { await api.put("/rules", next); toast.push("success", "Notification settings saved"); }
    catch (e) { setData(prev); toast.push("error", errMsg(e)); } finally { setBusy(false); }
  }
  if (loading && !data) return <Skeleton className="h-48" />;
  if (error || !data) return <ErrorBanner message={error ?? "Unavailable"} onRetry={reload} />;
  const items = [["posted", "Load posted successfully"], ["review", "Load needs human review"], ["failed", "Posting failed"], ["integration", "Gmail / Truckstop integration problems"], ["duplicate", "Duplicate detected"]] as const;
  return (
    <Card title="In-app notifications">
      <div className="space-y-4">
        {!isAdmin && <p className="text-xs text-slate-500">Only admins and owners can change these settings.</p>}
        {items.map(([k, l]) => <Toggle key={k} disabled={!isAdmin || busy} checked={data.notify_in_app[k]} label={l} onChange={(v) => save({ ...data, notify_in_app: { ...data.notify_in_app, [k]: v } })} />)}
        <hr className="border-slate-100" />
        <Toggle disabled={!isAdmin || busy} checked={data.notify_email.enabled} label="Email notifications for important exceptions"
          description={data.notify_email.recipients.length ? `Recipients: ${data.notify_email.recipients.join(", ")}` : "No recipients configured."}
          onChange={(v) => save({ ...data, notify_email: { ...data.notify_email, enabled: v } })} />
        <p className="text-xs text-slate-500">Recipients and the full set of rules are managed in <Link className="text-brand-700 underline" href="/automation-rules">Automation Rules</Link>.</p>
      </div>
    </Card>
  );
}

/* ---------------- Data: erase all load data ---------------- */
function DataTab() {
  const { isAdmin } = useAuth();
  const toast = useToast();
  const info = useAsync(() => api.get<{ loads: number; live_on_truckstop: number; erasing: boolean }>("/data/loads"), []);
  const [open, setOpen] = useState(false);
  const [removeLive, setRemoveLive] = useState(true);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const d = info.data;
  React.useEffect(() => {
    if (!d?.erasing) return;
    const t = setInterval(info.reload, 3000);
    return () => clearInterval(t);
  }, [d?.erasing, info.reload]);

  async function erase() {
    setBusy(true);
    try {
      await api.post("/data/loads/erase", { confirm: typed, remove_live: removeLive });
      toast.push("success", "Erasing load data. This takes a minute; you'll get a notification when it's done.");
      setOpen(false); setTyped(""); info.reload();
    } catch (e) { toast.push("error", errMsg(e)); } finally { setBusy(false); }
  }

  if (info.loading && !d) return <Skeleton className="h-40" />;
  if (info.error || !d) return <ErrorBanner message={info.error ?? "Unavailable"} onRetry={info.reload} />;
  return (
    <Card title="Erase all load data">
      <div className="space-y-3 text-sm text-slate-700">
        <p>Removes every load from this platform: load details, posting history, load activity and load notifications.
          The dashboard load numbers go back to zero.</p>
        <p><b>Kept:</b> emails (so they are not read and posted again), customers, posting policy, rules, the Gmail and
          Truckstop connections and settings. New loads continue from the next load number.</p>
        <p className="font-medium">{d.erasing ? "Erasing now…" : `${d.loads} load(s) on the platform, ${d.live_on_truckstop} of them live on Truckstop.`}</p>
        <Button variant="danger" icon={<Trash2 className="h-4 w-4" />} disabled={!isAdmin || d.erasing || d.loads === 0}
          onClick={() => setOpen(true)}>Erase all load data</Button>
        {!isAdmin && <p className="text-xs text-slate-500">Only admins and owners can erase data.</p>}
      </div>
      <ConfirmDialog open={open} title="Erase all load data?" danger confirmLabel="Erase" loading={busy}
        onCancel={() => { setOpen(false); setTyped(""); }}
        onConfirm={() => { if (typed.trim().toUpperCase() === "ERASE") erase(); else toast.push("error", "Type ERASE to confirm"); }}
        message={`This erases ${d.loads} load(s) and their history from the platform. It cannot be undone.`}>
        <div className="mt-4 space-y-4">
          {d.live_on_truckstop > 0 && (
            <Toggle checked={removeLive} onChange={setRemoveLive}
              label={`Also remove the ${d.live_on_truckstop} live load(s) from Truckstop`}
              description={removeLive
                ? "They are deleted from Truckstop first (reason: Expired), then erased here."
                : "They stay live on Truckstop, so they are kept here too (the app must keep them to be able to delete them later). Everything else is erased."} />
          )}
          <Field label='Type ERASE to confirm' htmlFor="erase-confirm">
            <Input id="erase-confirm" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
          </Field>
        </div>
      </ConfirmDialog>
    </Card>
  );
}

export default function SettingsPage() {
  const { isOwner, isAdmin } = useAuth();
  const [tab, setTab] = useState(() => {
    const t = typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("tab") : null;
    return t || (isOwner ? "providers" : "users");
  });
  const tabs = [
    ...(isOwner ? [{ key: "providers", label: "AI Providers" }] : []),
    { key: "users", label: "Users" },
    ...(isAdmin ? [{ key: "notifications", label: "Notifications" }, { key: "data", label: "Data" }] : []),
  ];
  const current = tabs.some((t) => t.key === tab) ? tab : "users";
  return (
    <>
      <PageHeader title="Settings" />
      {isAdmin && <div className="mb-4"><EmailProcessingCard /></div>}
      <Tabs value={current} onChange={setTab} tabs={tabs} />
      {current === "providers" && <Providers />}
      {current === "users" && <Users />}
      {current === "notifications" && <Notifications />}
      {current === "data" && <DataTab />}
    </>
  );
}
