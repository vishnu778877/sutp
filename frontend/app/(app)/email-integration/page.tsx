"use client";
import React, { Suspense, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Copy, KeyRound, Mail, RefreshCw, Unplug } from "lucide-react";
import { api } from "@/lib/api";
import type { GmailConfig, GmailStatus, OAuthConfig } from "@/lib/types";
import { fmtDateTime } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import {
  Button, Card, ConfirmDialog, ErrorBanner, Field, Input, MultiSelect, PageHeader, Select, Skeleton, StatusBadge, TagInput,
  errMsg, useAsync, useToast,
} from "@/components/ui";

const FREQS = [
  { v: 5, l: "Every 5 seconds (near real-time)" }, { v: 10, l: "Every 10 seconds" }, { v: 30, l: "Every 30 seconds" },
  { v: 60, l: "Every minute" }, { v: 120, l: "Every 2 minutes" }, { v: 300, l: "Every 5 minutes" },
  { v: 600, l: "Every 10 minutes" }, { v: 900, l: "Every 15 minutes" }, { v: 1800, l: "Every 30 minutes" }, { v: 3600, l: "Every hour" },
];

function GoogleOAuthSettings({ onSaved }: { onSaved: () => void }) {
  const toast = useToast();
  const cfg = useAsync(() => api.get<OAuthConfig>("/gmail/oauth-config"), []);
  const [editing, setEditing] = useState(false);
  const [clientId, setClientId] = useState("");
  const [secret, setSecret] = useState("");
  const [redirect, setRedirect] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const c = cfg.data;
  const showForm = editing || (c && !c.configured);

  function startEdit() {
    setClientId(c?.client_id ?? ""); setSecret(""); setRedirect(c?.custom_redirect_uri ? c.redirect_uri : ""); setEditing(true);
  }
  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy("save");
    try {
      const r = await api.put<OAuthConfig>("/gmail/oauth-config", {
        client_id: clientId.trim(), client_secret: secret || undefined, redirect_uri: redirect.trim() || undefined,
      });
      setSecret(""); setEditing(false); cfg.reload(); onSaved();
      toast.push(r.reconnect_required ? "info" : "success", r.reconnect_required ? "Saved. Reconnect Gmail to use the new client." : "Google OAuth client saved");
    } catch (err) { toast.push("error", errMsg(err)); }
    finally { setBusy(null); }
  }
  async function remove() {
    setBusy("rm");
    try { await api.del("/gmail/oauth-config"); cfg.reload(); onSaved(); toast.push("success", "Saved client removed"); }
    catch (err) { toast.push("error", errMsg(err)); }
    finally { setBusy(null); }
  }
  const copy = (t: string) => { try { void navigator.clipboard.writeText(t); toast.push("success", "Copied"); } catch { /* ignore */ } };

  return (
    <Card title="Google OAuth client (for Google sign-in)" className="lg:col-span-3">
      {cfg.error && <ErrorBanner message={cfg.error} onRetry={cfg.reload} />}
      {!c ? <Skeleton className="h-16" /> : (
        <div className="space-y-3 text-sm">
          <p className="text-slate-600">
            Google sign-in needs an OAuth client from Google Cloud Console (APIs &amp; Services, Credentials, <b>Web application</b>). Enter its details here
            so you don&apos;t have to edit server files. Not needed if you connect with an IMAP app password.
          </p>
          {!showForm && c.configured && (
            <div className="space-y-2 rounded-lg border border-slate-200 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2"><span className="text-slate-600">Client ID</span><span className="break-all font-mono text-xs">{c.client_id}</span></div>
              <div className="flex items-center justify-between gap-2"><span className="text-slate-600">Client secret</span><span className="font-mono text-xs">{c.client_secret_masked}</span></div>
              <div className="flex items-center justify-between gap-2"><span className="text-slate-600">Saved</span><span>{c.source === "ui" ? "In this app" : "In the server settings (.env)"}</span></div>
            </div>
          )}
          <div className="rounded-lg bg-slate-50 p-3">
            <p className="mb-1 font-medium text-slate-800">Authorized redirect URI to register in Google Cloud for this client</p>
            <div className="flex items-center gap-2">
              <code className="break-all text-xs">{c.redirect_uri}</code>
              <button type="button" aria-label="Copy redirect URI" onClick={() => copy(c.redirect_uri)} className="rounded p-1 text-slate-600 hover:bg-slate-200"><Copy className="h-4 w-4" /></button>
            </div>
            <p className="mt-1 text-xs text-slate-500">Must match exactly. Google can take a few minutes to apply a change.</p>
          </div>
          {showForm ? (
            <form onSubmit={save} className="space-y-3" autoComplete="off">
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Client ID" htmlFor="g-cid"><Input id="g-cid" required value={clientId} onChange={(e) => setClientId(e.target.value)} autoComplete="off" placeholder="1234567890-abc.apps.googleusercontent.com" /></Field>
                <Field label="Client secret" htmlFor="g-sec" hint={c.configured ? "Leave blank to keep the saved secret. Write-only." : "Write-only. Never shown again."}>
                  <Input id="g-sec" type="password" required={!c.configured} value={secret} onChange={(e) => setSecret(e.target.value)} autoComplete="new-password" placeholder={c.configured ? "unchanged" : "GOCSPX-..."} />
                </Field>
              </div>
              <Field label="Redirect URI (optional)" htmlFor="g-red" hint="Leave blank to use the address shown above. Change it only if the app is served from another URL.">
                <Input id="g-red" value={redirect} onChange={(e) => setRedirect(e.target.value)} autoComplete="off" placeholder={c.suggested_redirect_uri} />
              </Field>
              <div className="flex gap-2">
                <Button type="submit" loading={busy === "save"}>Save</Button>
                {editing && <Button type="button" variant="secondary" onClick={() => setEditing(false)}>Cancel</Button>}
              </div>
            </form>
          ) : (
            <div className="flex gap-2">
              <Button variant="secondary" onClick={startEdit}>Edit</Button>
              {c.source === "ui" && <Button variant="danger" loading={busy === "rm"} onClick={remove}>Remove saved client</Button>}
            </div>
          )}
        </div>
      )}
    </Card>
  );
}

function Inner() {
  const params = useSearchParams();
  const router = useRouter();
  const { isAdmin, isOwner, canWrite } = useAuth();
  const toast = useToast();
  const status = useAsync(() => api.get<GmailStatus>("/gmail/status"), []);
  const labels = useAsync(
    () => (status.data?.connected ? api.get<{ id: string; name: string }[]>("/gmail/labels") : Promise.resolve([])),
    [status.data?.connected],
  );
  const [cfg, setCfg] = useState<GmailConfig | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [banner, setBanner] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const [confirmDisc, setConfirmDisc] = useState(false);
  const [method, setMethod] = useState<"oauth" | "imap">("oauth");
  const [imapEmail, setImapEmail] = useState("");
  const [imapPw, setImapPw] = useState("");

  useEffect(() => {
    const err = params.get("error");
    if (params.get("connected") === "1") setBanner({ tone: "success", text: "Gmail connected successfully." });
    else if (err) setBanner({ tone: "error", text: `Gmail connection failed: ${err}` });
    if (params.get("connected") || err) router.replace("/email-integration");
  }, [params, router]);

  useEffect(() => { if (status.data) setCfg(status.data.config); }, [status.data]);

  async function act(name: string, fn: () => Promise<unknown>, ok: string, then?: () => void) {
    setBusy(name);
    try { await fn(); toast.push("success", ok); status.reload(); then?.(); }
    catch (e) { toast.push("error", errMsg(e)); }
    finally { setBusy(null); }
  }
  async function connect() {
    setBusy("connect");
    try {
      const r = await api.post<{ authorization_url: string }>("/gmail/connect");
      window.location.href = r.authorization_url;
    } catch (e) { toast.push("error", errMsg(e)); setBusy(null); }
  }

  async function connectImap(e: React.FormEvent) {
    e.preventDefault();
    setBusy("imap");
    try {
      await api.post("/gmail/connect-imap", { email: imapEmail.trim(), app_password: imapPw });
      setImapPw("");
      setBanner({ tone: "success", text: "Mailbox connected over IMAP. Syncing has started." });
      status.reload();
    } catch (err) { toast.push("error", errMsg(err)); }
    finally { setBusy(null); }
  }

  const s = status.data;
  const isImap = s?.auth_type === "imap";
  const labelOptions = (() => {
    const opts = (labels.data ?? []).map((l) => ({ value: l.name, label: l.name }));
    (cfg?.labels ?? []).forEach((n) => { if (!opts.some((o) => o.value === n)) opts.push({ value: n, label: n }); });
    return opts;
  })();

  return (
    <>
      <PageHeader title="My Mailbox" subtitle="Connect your own Gmail inbox that receives load requests, with Google sign-in or an IMAP app password. New emails matching your filters are processed automatically." />
      {banner && <ErrorBanner tone={banner.tone} message={banner.text} />}
      {status.error && <ErrorBanner message={status.error} onRetry={status.reload} />}
      {!isAdmin && <ErrorBanner tone="info" message="This is your own mailbox: loads from it are yours. Filters and sync settings are managed by admins." />}
      {status.loading && !s ? <Skeleton className="h-48" /> : s && (
        <div className="grid gap-4 lg:grid-cols-3">
          <Card title="Connection" className="lg:col-span-1">
            <div className="space-y-3 text-sm">
              <div className="flex items-center justify-between"><span className="text-slate-600">Status</span><StatusBadge status={s.status} /></div>
              <div className="flex items-center justify-between gap-2"><span className="text-slate-600">Account</span><span className="truncate">{s.account_email ?? "—"}</span></div>
              {s.auth_type && <div className="flex items-center justify-between"><span className="text-slate-600">Method</span><span>{isImap ? "IMAP (app password)" : "Google sign-in"}</span></div>}
              <div className="flex items-center justify-between"><span className="text-slate-600">Last sync</span><span>{fmtDateTime(s.last_sync_at)}</span></div>
              {s.last_error && <ErrorBanner message={s.last_error} />}
              {(s.status === "REVOKED" || s.status === "ERROR") && <ErrorBanner tone="warning" message={isImap ? "Sign-in problem. Reconnect with a valid app password to resume processing emails." : "Authorization problem. Reconnect Gmail to resume processing emails."} />}
              <div className="flex flex-wrap gap-2 pt-1">
                {s.connected && !isImap && (
                  <Button disabled={!canWrite} icon={<Mail className="h-4 w-4" />} loading={busy === "connect"} onClick={connect}>Reconnect</Button>
                )}
                {s.connected && <Button variant="secondary" disabled={!canWrite} icon={<RefreshCw className="h-4 w-4" />} loading={busy === "sync"}
                  onClick={() => act("sync", () => api.post("/gmail/sync-now"), "Sync started")}>Sync now</Button>}
                {s.connected && <Button variant="danger" disabled={!canWrite} icon={<Unplug className="h-4 w-4" />} onClick={() => setConfirmDisc(true)}>Disconnect</Button>}
              </div>
            </div>
          </Card>

          {isOwner && <GoogleOAuthSettings onSaved={status.reload} />}

          {(!s.connected || s.status === "ERROR") && (
            <Card title={s.status === "DISCONNECTED" ? "Connect a mailbox" : "Reconnect the mailbox"} className="lg:col-span-3">
              <div className="space-y-4 text-sm">
                <div role="radiogroup" aria-label="Connection method" className="grid gap-3 sm:grid-cols-2">
                  {([
                    ["oauth", "Sign in with Google", "The mailbox owner approves read-only access once. No password is shared.", Mail],
                    ["imap", "IMAP with an app password", "Use a Google app password instead of the sign-in screen. Read-only; stored encrypted.", KeyRound],
                  ] as const).map(([v, title, desc, Icon]) => (
                    <button key={v} type="button" role="radio" aria-checked={method === v} disabled={!canWrite} onClick={() => setMethod(v)}
                      className={"flex items-start gap-3 rounded-lg border p-3 text-left transition " + (method === v ? "border-brand-600 bg-brand-50 ring-1 ring-brand-600" : "border-slate-200 hover:bg-slate-50")}>
                      <Icon className="mt-0.5 h-5 w-5 text-brand-700" aria-hidden />
                      <span><span className="block font-medium text-slate-900">{title}</span><span className="block text-slate-600">{desc}</span></span>
                    </button>
                  ))}
                </div>
                {method === "oauth" ? (
                  <div className="space-y-2">
                    <p className="text-slate-600">You will be sent to Google to choose the mailbox and approve <b>read-only</b> access.</p>
                    <Button disabled={!canWrite || !s.oauth_configured} icon={<Mail className="h-4 w-4" />} loading={busy === "connect"} onClick={connect}>Connect with Google</Button>
                    {!s.oauth_configured && <p className="text-xs text-amber-700">Add the Google OAuth client above first.</p>}
                  </div>
                ) : (
                  <form onSubmit={connectImap} className="space-y-3" autoComplete="off">
                    <ol className="list-decimal space-y-1 pl-5 text-slate-600">
                      <li>On the mailbox&apos;s Google account, turn on <b>2-Step Verification</b>.</li>
                      <li>Create an <b>app password</b> (Google Account, Security, App passwords).</li>
                      <li>Make sure IMAP is allowed (Google Workspace admins can block it), then paste the 16-character password below.</li>
                    </ol>
                    <div className="grid gap-3 sm:grid-cols-2">
                      <Field label="Gmail address" htmlFor="imap-em"><Input id="imap-em" type="email" required disabled={!canWrite} value={imapEmail} onChange={(e) => setImapEmail(e.target.value)} autoComplete="off" placeholder="orders@yourcompany.com" /></Field>
                      <Field label="App password" htmlFor="imap-pw" hint="Write-only. Never shown again.">
                        <Input id="imap-pw" type="password" required minLength={8} disabled={!canWrite} value={imapPw} onChange={(e) => setImapPw(e.target.value)} autoComplete="new-password" placeholder="abcd efgh ijkl mnop" />
                      </Field>
                    </div>
                    <p className="text-xs text-slate-500">The app only reads mail: nothing is marked read, moved or deleted. An app password gives broader access than Google sign-in, so revoke it in your Google account if you stop using this.</p>
                    <Button type="submit" disabled={!canWrite} icon={<KeyRound className="h-4 w-4" />} loading={busy === "imap"}>Connect with app password</Button>
                  </form>
                )}
              </div>
            </Card>
          )}

          <Card title="Processing settings" className="lg:col-span-2">
            {cfg && (
              <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); act("save", () => api.put("/gmail/config", cfg), "Settings saved"); }}>
                <div className="grid gap-4 sm:grid-cols-2">
                  <Field label="Sync frequency" htmlFor="freq">
                    <Select id="freq" disabled={!isAdmin} value={cfg.sync_frequency_seconds} onChange={(e) => setCfg({ ...cfg, sync_frequency_seconds: Number(e.target.value) })}>
                      {FREQS.map((f) => <option key={f.v} value={f.v}>{f.l}</option>)}
                      {!FREQS.some((f) => f.v === cfg.sync_frequency_seconds) && <option value={cfg.sync_frequency_seconds}>{cfg.sync_frequency_seconds}s</option>}
                    </Select>
                  </Field>
                  <Field label="Processing start date" htmlFor="psd" hint="Emails received before this date are ignored.">
                    <Input id="psd" type="date" disabled={!isAdmin} value={cfg.processing_start_date ?? ""} onChange={(e) => setCfg({ ...cfg, processing_start_date: e.target.value || null })} />
                  </Field>
                </div>
                <Field label={isImap ? "Folders / labels to monitor" : "Gmail labels to monitor"} hint={s.connected ? "Leave empty to monitor the whole inbox." : "Connect a mailbox to load available labels."}>
                  <MultiSelect disabled={!isAdmin} options={labelOptions} value={cfg.labels} onChange={(v) => setCfg({ ...cfg, labels: v })} />
                </Field>
                <Field label="Sender filters" hint="Press Enter to add. Email addresses or domains.">
                  <TagInput disabled={!isAdmin} value={cfg.sender_filters} onChange={(v) => setCfg({ ...cfg, sender_filters: v })} placeholder="broker@example.com" />
                </Field>
                <Field label="Subject filters" hint="Only emails whose subject contains one of these terms are processed.">
                  <TagInput disabled={!isAdmin} value={cfg.subject_filters} onChange={(v) => setCfg({ ...cfg, subject_filters: v })} placeholder="load, rate confirmation" />
                </Field>
                <Button type="submit" disabled={!isAdmin} loading={busy === "save"}>Save settings</Button>
              </form>
            )}
          </Card>
        </div>
      )}
      <ConfirmDialog open={confirmDisc} danger title="Disconnect Gmail?" confirmLabel="Disconnect" loading={busy === "disc"}
        message="Email processing will stop until you reconnect. Existing loads are kept."
        onCancel={() => setConfirmDisc(false)}
        onConfirm={() => act("disc", () => api.post("/gmail/disconnect"), "Gmail disconnected", () => setConfirmDisc(false))} />
    </>
  );
}

export default function EmailIntegrationPage() {
  return <Suspense fallback={<Skeleton className="h-48" />}><Inner /></Suspense>;
}
