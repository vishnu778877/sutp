"use client";
import React, { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { TruckstopError, TruckstopReference, TruckstopStatus } from "@/lib/types";
import { fmtDateTime } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import Link from "next/link";
import {
  Button, Card, Column, DataTable, EmptyState, ErrorBanner, Field, Input, PageHeader, Pagination, Select, Skeleton, StatusBadge, Tabs, Textarea,
  errMsg, useAsync, useToast,
} from "@/components/ui";

function Credentials({ status, reload }: { status: TruckstopStatus; reload: () => void }) {
  const { isAdmin } = useAuth();
  const toast = useToast();
  const [env, setEnv] = useState<string>(status.environment);
  const [clientId, setClientId] = useState("");
  const [secret, setSecret] = useState("");
  const [username, setUsername] = useState(status.username ?? "");
  const [password, setPassword] = useState("");
  const [postAs, setPostAs] = useState(status.post_as_user_id ?? "");
  const [busy, setBusy] = useState<string | null>(null);
  const [testMsg, setTestMsg] = useState<{ ok: boolean; message: string } | null>(null);

  async function save(e: React.FormEvent) {
    e.preventDefault(); setBusy("save");
    try {
      await api.put("/truckstop/credentials", {
        environment: env, client_id: clientId, client_secret: secret, username, password,
        ...(postAs ? { post_as_user_id: postAs } : {}),
      });
      toast.push("success", "Credentials saved");
      setSecret(""); setPassword(""); setClientId(""); reload();
    } catch (err) { toast.push("error", errMsg(err)); } finally { setBusy(null); }
  }
  async function test() {
    setBusy("test"); setTestMsg(null);
    try { setTestMsg(await api.post<{ ok: boolean; message: string }>("/truckstop/test")); reload(); }
    catch (err) { setTestMsg({ ok: false, message: errMsg(err) }); } finally { setBusy(null); }
  }
  return (
    <Card title="Credentials">
      <form onSubmit={save} className="space-y-4">
        <p className="text-xs text-slate-500">Secrets are write-only. They are never shown again after saving; re-enter all secret fields when updating.</p>
        <Field label="Environment" htmlFor="env">
          <Select id="env" disabled={!isAdmin} value={env} onChange={(e) => setEnv(e.target.value)}>
            <option value="mock">Mock (no real postings)</option><option value="integration">Integration (sandbox)</option><option value="production">Production</option>
          </Select>
        </Field>
        <Field label="Client ID" htmlFor="cid" hint={status.client_id_masked ? `Current: ${status.client_id_masked}` : undefined}>
          <Input id="cid" required disabled={!isAdmin} autoComplete="off" value={clientId} onChange={(e) => setClientId(e.target.value)} placeholder={status.client_id_masked ?? ""} />
        </Field>
        <Field label="Client secret" htmlFor="cs"><Input id="cs" type="password" required disabled={!isAdmin} autoComplete="new-password" value={secret} onChange={(e) => setSecret(e.target.value)} /></Field>
        <Field label="Username" htmlFor="un"><Input id="un" required disabled={!isAdmin} autoComplete="off" value={username} onChange={(e) => setUsername(e.target.value)} /></Field>
        <Field label="Password" htmlFor="pw"><Input id="pw" type="password" required disabled={!isAdmin} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
        <Field label="Post-as user ID (optional)" htmlFor="pa"><Input id="pa" disabled={!isAdmin} value={postAs} onChange={(e) => setPostAs(e.target.value)} /></Field>
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={!isAdmin} loading={busy === "save"}>Save credentials</Button>
          <Button type="button" variant="secondary" disabled={!isAdmin || !status.configured} loading={busy === "test"} onClick={test}>Test connection</Button>
        </div>
        {testMsg && <ErrorBanner tone={testMsg.ok ? "success" : "error"} message={testMsg.message} />}
      </form>
    </Card>
  );
}

function Health({ status, reload }: { status: TruckstopStatus; reload: () => void }) {
  const { isAdmin } = useAuth();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const row = (l: string, v: React.ReactNode) => <div className="flex items-center justify-between gap-2 text-sm"><span className="text-slate-600">{l}</span><span>{v}</span></div>;
  const tok = status.token;
  const exp = tok?.access_token_expires_at ? new Date(tok.access_token_expires_at) : null;
  const mins = exp ? Math.round((exp.getTime() - Date.now()) / 60000) : null;
  async function renew() {
    setBusy(true);
    try {
      const r = await api.post<{ ok: boolean; message: string }>("/truckstop/token/renew");
      toast.push(r.ok ? "success" : "error", r.message); reload();
    } catch (e) { toast.push("error", errMsg(e)); } finally { setBusy(false); }
  }
  return (
    <Card title="Status & health">
      <div className="space-y-2.5">
        {row("Configured", status.configured ? "Yes" : "No")}
        {row("Environment", <span className="capitalize">{status.environment}</span>)}
        {row("Authentication", <StatusBadge status={status.auth_status} />)}
        {row("Health", <StatusBadge status={status.health} />)}
        {row("Username", status.username ?? "—")}
        {row("Last success", fmtDateTime(status.last_success_at))}
        {row("Last failure", fmtDateTime(status.last_failure_at))}
      </div>
      <div className="mt-4 space-y-2.5 border-t border-slate-100 pt-3">
        <p className="text-sm font-semibold text-slate-900">Access token</p>
        {row("Access token", tok?.has_access_token ? "Held (encrypted)" : "None yet")}
        {row("Expires", exp ? <>{fmtDateTime(tok!.access_token_expires_at)} <span className={mins !== null && mins < 0 ? "text-amber-700" : "text-slate-500"}>({mins !== null && mins < 0 ? "expired; renewed on next call" : `in ${mins} min`})</span></> : "—")}
        {row("Refresh token", tok?.has_refresh_token ? "Held (encrypted)" : "None")}
        <p className="text-xs text-slate-500">Tokens are renewed automatically about 90 seconds before they expire, and again if Truckstop answers 401. The refresh token is used first; the saved username and password are the fallback.</p>
        <Button size="sm" variant="secondary" disabled={!isAdmin || !status.configured} loading={busy} onClick={renew}>Renew token now</Button>
      </div>
    </Card>
  );
}

function Errors() {
  const [page, setPage] = useState(1);
  const { data, loading, error, reload } = useAsync(() => api.get<{ items: TruckstopError[]; total: number }>("/truckstop/errors", { page }), [page]);
  const cols: Column<TruckstopError>[] = [
    { key: "t", header: "Time", render: (e) => <span className="whitespace-nowrap">{fmtDateTime(e.created_at)}</span> },
    { key: "op", header: "Operation", render: (e) => e.operation },
    { key: "h", header: "HTTP", render: (e) => e.http_status ?? "—" },
    { key: "m", header: "Error", render: (e) => e.error_message },
    { key: "l", header: "Load", render: (e) => e.load_id ? <Link className="text-brand-700 hover:underline" href={`/loads/${e.load_id}`}>View</Link> : "—" },
  ];
  return (
    <Card title="Error history" padded={false}>
      {error && <div className="p-4"><ErrorBanner message={error} onRetry={reload} /></div>}
      <DataTable columns={cols} rows={data?.items ?? []} rowKey={(e) => e.id} loading={loading && !data} empty={<EmptyState title="No errors recorded" />} />
      {data && data.total > 0 && <Pagination page={page} pageSize={25} total={data.total} onPage={setPage} />}
    </Card>
  );
}

function Mapping() {
  const { isAdmin } = useAuth();
  const toast = useToast();
  const { data, loading, error, reload } = useAsync(() => api.get<Record<string, unknown>>("/truckstop/mapping"), []);
  const [text, setText] = useState("");
  const [parseErr, setParseErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (data) setText(JSON.stringify(data, null, 2)); }, [data]);
  async function save() {
    let parsed: unknown;
    try { parsed = JSON.parse(text); } catch (e) { setParseErr(`Invalid JSON: ${errMsg(e)}`); return; }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) { setParseErr("Mapping must be a JSON object."); return; }
    setParseErr(null); setBusy(true);
    try { await api.put("/truckstop/mapping", parsed); toast.push("success", "Mapping saved"); reload(); }
    catch (e) { toast.push("error", errMsg(e)); } finally { setBusy(false); }
  }
  return (
    <Card title="Reference-value mapping" actions={<Button size="sm" disabled={!isAdmin} loading={busy} onClick={save}>Save mapping</Button>}>
      <p className="mb-2 text-sm text-slate-600">Maps extracted values (for example equipment names) to Truckstop reference values. Edit as JSON.</p>
      {error && <ErrorBanner message={error} onRetry={reload} />}
      {parseErr && <ErrorBanner message={parseErr} />}
      {loading && !data ? <Skeleton className="h-64" /> : (
        <Textarea aria-label="Mapping JSON" rows={18} spellCheck={false} disabled={!isAdmin} className="font-mono text-xs" value={text} onChange={(e) => setText(e.target.value)} />
      )}
    </Card>
  );
}

function Reference() {
  const { data, loading, error, reload } = useAsync(() => api.get<TruckstopReference>("/truckstop/reference"), []);
  const [tab, setTab] = useState("equipment_types");
  const [q, setQ] = useState("");
  if (loading && !data) return <Skeleton className="h-64" />;
  if (error || !data) return <ErrorBanner message={error ?? "Unavailable"} onRetry={reload} />;
  const lq = q.toLowerCase();
  const match = (...v: (string | number)[]) => !lq || v.some((x) => String(x).toLowerCase().includes(lq));
  return (
    <Card title="Reference tables" padded={false}>
      <div className="p-4 pb-0">
        <Tabs value={tab} onChange={setTab} tabs={[
          { key: "equipment_types", label: `Equipment types (${data.equipment_types.length})` },
          { key: "commodities", label: `Commodities (${data.commodities.length})` },
          { key: "equipment_options", label: `Equipment options (${data.equipment_options.length})` },
        ]} />
        <Input aria-label="Filter reference values" className="mb-3 max-w-xs" placeholder="Filter…" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      <div className="max-h-96 overflow-auto">
        {tab === "equipment_types" && <DataTable rowKey={(r) => String(r.id)} rows={data.equipment_types.filter((r) => match(r.id, r.code, r.description))}
          columns={[{ key: "id", header: "ID", render: (r) => r.id }, { key: "c", header: "Code", render: (r) => r.code }, { key: "d", header: "Description", render: (r) => r.description }]} />}
        {tab === "commodities" && <DataTable rowKey={(r) => String(r.id)} rows={data.commodities.filter((r) => match(r.id, r.name))}
          columns={[{ key: "id", header: "ID", render: (r) => r.id }, { key: "n", header: "Name", render: (r) => r.name }]} />}
        {tab === "equipment_options" && <DataTable rowKey={(r) => String(r.id)} rows={data.equipment_options.filter((r) => match(r.id, r.code, r.definition))}
          columns={[{ key: "id", header: "ID", render: (r) => r.id }, { key: "c", header: "Code", render: (r) => r.code }, { key: "d", header: "Definition", render: (r) => r.definition }]} />}
      </div>
    </Card>
  );
}

export default function TruckstopPage() {
  const { isAdmin } = useAuth();
  const { data, loading, error, reload } = useAsync(() => api.get<TruckstopStatus>("/truckstop/status"), []);
  return (
    <>
      <PageHeader title="Truckstop Integration" subtitle="Credentials, connection health and posting configuration for Truckstop." />
      {!isAdmin && <ErrorBanner tone="info" message="Only admins and owners can change integration settings." />}
      {error && <ErrorBanner message={error} onRetry={reload} />}
      {data && data.health !== "healthy" && data.configured && <ErrorBanner tone="warning" message={`Truckstop health is ${data.health}. Automatic posting may be affected.`} />}
      {data && !data.configured && <ErrorBanner tone="warning" message="Truckstop is not configured. Valid loads cannot be posted until credentials are saved." />}
      {loading && !data ? <Skeleton className="h-64" /> : data && (
        <div className="space-y-4">
          <div className="grid gap-4 lg:grid-cols-2">
            <Credentials status={data} reload={reload} />
            <Health status={data} reload={reload} />
          </div>
          <Errors />
          <Mapping />
          <Reference />
        </div>
      )}
    </>
  );
}
