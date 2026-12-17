"use client";
import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowLeft, Download, Info, Paperclip, RefreshCw, RotateCw, Rocket, Trash2, EyeOff, CheckCircle2, ShieldCheck } from "lucide-react";
import { api, downloadFile } from "@/lib/api";
import type { FieldSchemaItem, Issue, LoadAction, LoadDetail, LoadPolicyView } from "@/lib/types";
import { fmtBytes, fmtDateTime, titleCase } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import {
  Badge, Button, Card, ConfirmDialog, EmptyState, ErrorBanner, Field, Input, Modal, Select, Skeleton, StatusBadge, Textarea, cx,
  errMsg, useAsync, useToast, type Tone,
} from "@/components/ui";

const GROUPS: FieldSchemaItem["group"][] = ["General", "Pickup", "Delivery", "Rate"];

function confTone(c: number | null): Tone { return c === null ? "gray" : c >= 0.85 ? "green" : c >= 0.6 ? "amber" : "red"; }

function Tip({ children }: { children: React.ReactNode }) {
  return (
    <span className="group relative inline-flex">
      <button type="button" aria-label="Field details" className="text-slate-500 hover:text-slate-800"><Info className="h-3.5 w-3.5" /></button>
      <span role="tooltip" className="pointer-events-none absolute left-0 top-5 z-30 hidden w-64 rounded-md bg-slate-900 p-2 text-xs font-normal text-white shadow-lg group-focus-within:block group-hover:block">
        {children}
      </span>
    </span>
  );
}

function JsonViewer({ title, value }: { title: string; value: unknown }) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button className="text-sm font-medium text-brand-700 hover:underline" onClick={() => setOpen(!open)} aria-expanded={open}>
        {open ? "Hide" : "Show"} {title}
      </button>
      {open && (
        <pre className="mt-2 max-h-72 overflow-auto rounded-md bg-slate-900 p-3 text-xs text-slate-100">
          {value ? JSON.stringify(value, null, 2) : "No data"}
        </pre>
      )}
    </div>
  );
}

const POLICY_SOURCE: Record<string, string> = { customer_profile: "customer profile", policy_rule: "policy rule" };
const money = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `$${Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 })}`);

/** Posting Policy module: which rules apply to this load, in order, and exactly what carriers see. */
function PolicyPanel({ loadId, version }: { loadId: string; version: string }) {
  const v = useAsync(() => api.get<LoadPolicyView>(`/loads/${loadId}/policy`), [loadId, version]);
  const d = v.data;
  return (
    <Card title={<span className="flex items-center gap-2"><ShieldCheck className="h-4 w-4" /> Posting Policy</span>}
      actions={d && <Badge tone={d.enabled ? "green" : "gray"}>{d.enabled ? "ON" : "OFF"}</Badge>}>
      {v.loading && !d ? <Skeleton className="h-24" /> : v.error ? <ErrorBanner message={v.error} onRetry={v.reload} /> : !d ? null : (
        <div className="space-y-3 text-sm">
          {!d.enabled && <p className="text-slate-500">The Posting Policy is off: this load is posted as extracted. <Link className="text-blue-700 hover:underline" href="/posting-policy">Posting Policy</Link></p>}
          <div className="flex justify-between gap-2"><span className="text-slate-600">Customer</span>
            <span className="text-right">{d.customer ? <Link className="text-blue-700 hover:underline" href="/customers">{d.customer.name}</Link> : "not recognised"}</span></div>
          {d.customer?.operational_instructions && <p className="rounded bg-amber-50 p-2 text-xs text-amber-900"><b>Ops instructions:</b> {d.customer.operational_instructions}</p>}
          {d.enabled && (
            <div className="rounded-md bg-slate-50 p-2">
              <div className="grid grid-cols-2 gap-2">
                <div><div className="text-xs text-slate-500">Customer rate (internal)</div><div className="font-medium">{money(d.customer_rate)}</div></div>
                <div><div className="text-xs text-slate-500">Carrier rate (posted)</div><div className="font-medium text-emerald-700">{money(d.carrier_rate)}</div></div>
              </div>
              {d.rate_steps.length > 0 && <ol className="mt-1 list-decimal pl-4 text-xs text-slate-500">{d.rate_steps.map((s) => <li key={s}>{s}</li>)}</ol>}
            </div>
          )}
          {d.enabled && (
            <div><div className="text-xs font-medium text-slate-500">Rules applied (in order)</div>
              {d.matched.length === 0 ? <p className="text-xs text-slate-500">None of the rules match this load.</p> : (
                <ol className="mt-1 list-decimal space-y-0.5 pl-4 text-xs">{d.matched.map((m) => <li key={m.id}>{m.name}</li>)}</ol>)}
              {d.ai_rules.length > 0 && <p className="mt-1 text-xs text-slate-500">AI-checked before posting: {d.ai_rules.map((r) => r.name).join(", ")}</p>}
            </div>
          )}
          {d.controls.length > 0 && (
            <ul className="space-y-1">{d.controls.map((c) => (
              <li key={c.message} className={`rounded p-2 text-xs ${c.severity === "error" ? "bg-red-50 text-red-800" : "bg-amber-50 text-amber-900"}`}>{c.message}</li>
            ))}</ul>
          )}
          {d.filled_by_policy.length > 0 && (
            <div><div className="text-xs font-medium text-slate-500">Filled by the policy (the email did not say)</div>
              <ul className="mt-1 space-y-1">{d.filled_by_policy.map((f) => (
                <li key={f.field} className="text-xs"><b>{titleCase(f.field.replace(/_/g, " "))}:</b> {String(f.value ?? "—")} <span className="text-slate-500">({POLICY_SOURCE[f.source] ?? f.source}{f.why ? `: ${f.why}` : ""})</span></li>
              ))}</ul></div>
          )}
          {d.changes.filter((c) => !c.startsWith("Rate:")).length > 0 && (
            <div><div className="text-xs font-medium text-slate-500">Public posting</div>
              <ul className="mt-1 list-disc space-y-1 pl-4 text-xs">{d.changes.filter((c) => !c.startsWith("Rate:")).map((c) => <li key={c}>{c}</li>)}</ul></div>
          )}
          <JsonViewer title="public posting (what carriers see)" value={d.public_payload} />
          {d.enabled && <JsonViewer title="internal data (before the policy)" value={d.internal_payload} />}
        </div>
      )}
    </Card>
  );
}
// Truckstop delete reason codes (Load State Reason Codes). Truckstop has no "booked" code: a booked load is sent as
// 0 (not specified) with "Booked" in the comment.
const DELETE_REASONS = [
  { key: "booked", label: "Booked / covered", code: "0", comment: "Booked" },
  { key: "cancelled", label: "Cancelled by customer", code: "2", comment: "" },
  { key: "shipper_change", label: "Shipper change", code: "3", comment: "" },
  { key: "duplicate", label: "Duplicate / posted in error", code: "7", comment: "" },
  { key: "expired", label: "Expired", code: "1", comment: "" },
  { key: "other", label: "Other", code: "0", comment: "" },
];

export default function LoadDetailPage() {
  const { id } = useParams<{ id: string }>();
  const { canWrite } = useAuth();
  const toast = useToast();
  const { data, setData, loading, error, reload } = useAsync(() => api.get<LoadDetail>(`/loads/${id}`), [id]);
  const schema = useAsync(() => api.get<FieldSchemaItem[]>("/loads/field-schema"), []);

  const [form, setForm] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [result, setResult] = useState<{ tone: "success" | "warning" | "error"; text: string } | null>(null);
  const [confirm, setConfirm] = useState<null | "ignore" | "delete">(null);
  const [delReason, setDelReason] = useState("booked");
  const [delComment, setDelComment] = useState("");

  useEffect(() => {
    if (!data) return;
    const f: Record<string, string> = {};
    for (const [k, v] of Object.entries(data.fields)) f[k] = v === null || v === undefined ? "" : String(v);
    setForm(f);
  }, [data]);

  const issuesByField = useMemo(() => {
    const m: Record<string, Issue[]> = {};
    (data?.issues ?? []).forEach((i) => { if (i.field) (m[i.field] ||= []).push(i); });
    return m;
  }, [data]);

  const allowed = new Set<LoadAction>(data?.allowed_actions ?? []);
  const dirtyKeys = useMemo(() => {
    if (!data) return [];
    return Object.keys(form).filter((k) => form[k] !== (data.fields[k] === null || data.fields[k] === undefined ? "" : String(data.fields[k])));
  }, [form, data]);

  async function run(label: string, fn: () => Promise<LoadDetail>, success?: string) {
    setBusy(label); setResult(null);
    try {
      const d = await fn();
      setData(d);
      if (success) toast.push("success", success);
      return d;
    } catch (e) {
      setResult({ tone: "error", text: errMsg(e) });
      toast.push("error", errMsg(e));
    } finally { setBusy(null); }
  }

  async function save() {
    if (!data || !schema.data) return;
    const fields: Record<string, string | number | null> = {};
    for (const k of dirtyKeys) {
      const t = schema.data.find((s) => s.key === k)?.type;
      const raw = form[k].trim();
      fields[k] = raw === "" ? null : t === "number" && !isNaN(Number(raw)) ? Number(raw) : raw;
    }
    const wasPosted = data.load.status === "POSTED_SUCCESSFULLY";
    const d = await run("save", () => api.patch<LoadDetail>(`/loads/${id}/fields`, { fields }));
    if (d) {
      const s = d.load.status;
      if (wasPosted) setResult({ tone: "success", text: `Updated on Truckstop: the live posting (${d.load.truckstop_load_id}) now shows the new ${dirtyKeys.length === 1 ? "value" : "values"}.` });
      else if (s === "POSTED_SUCCESSFULLY") setResult({ tone: "success", text: "Changes saved. The load passed validation and was posted to Truckstop automatically." });
      else if (s === "NEEDS_HUMAN_REVIEW") setResult({ tone: "warning", text: `Changes saved, but ${d.issues.length} issue(s) remain. The load stays in the exception queue until they are resolved.` });
      else if (s === "POSTING_FAILED" || s === "RETRY_PENDING") setResult({ tone: "error", text: `Changes saved and validated, but posting did not succeed (${titleCase(s)}). See the posting attempts below.` });
      else setResult({ tone: "success", text: `Changes saved. Current status: ${titleCase(s)}.` });
    }
  }

  if (loading && !data) return (<><Skeleton className="mb-4 h-10 w-80" /><Skeleton className="h-96" /></>);
  if (error || !data) return (<><Link href="/loads" className="text-sm text-brand-700 hover:underline">← All loads</Link><div className="mt-3"><ErrorBanner message={error ?? "Load not found"} onRetry={reload} /></div></>);

  const l = data.load;
  const editable = canWrite && allowed.has("edit");
  const ts = data.truckstop;

  function renderField(f: FieldSchemaItem) {
    const meta = data!.field_meta[f.key];
    const iss = issuesByField[f.key] ?? [];
    const missing = iss.some((i) => i.kind === "missing") || (f.required_for_truckstop && !form[f.key]);
    const invalid = iss.some((i) => i.kind === "invalid" || i.kind === "unmapped");
    const conflict = !!meta?.conflict || iss.some((i) => i.kind === "conflict");
    const lowConf = iss.some((i) => i.kind === "low_confidence");
    const aiFlag = iss.some((i) => i.kind === "ai_review" && i.severity === "error");
    const ring = invalid || missing || aiFlag ? "border-red-500 bg-red-50/40" : conflict ? "border-amber-500 bg-amber-50/50" : lowConf ? "border-amber-400" : "";
    const common = {
      id: `f_${f.key}`, value: form[f.key] ?? "", disabled: !editable,
      onChange: (e: React.ChangeEvent<HTMLInputElement & HTMLTextAreaElement>) => setForm({ ...form, [f.key]: e.target.value }),
      className: ring, "aria-invalid": invalid || missing || undefined,
    };
    return (
      <div key={f.key} className={f.type === "textarea" ? "sm:col-span-2" : ""}>
        <div className="mb-1 flex flex-wrap items-center gap-1.5">
          <label htmlFor={common.id} className="text-sm font-medium text-slate-800">
            {f.label}{f.required_for_truckstop && <span className="text-red-600" title="Required for Truckstop"> *</span>}
          </label>
          {meta && meta.confidence !== null && <Badge tone={confTone(meta.confidence)} title="Extraction confidence">{Math.round(meta.confidence * 100)}%</Badge>}
          {(meta?.source || meta?.evidence) && (
            <Tip>
              {meta.source && <p><strong>Source:</strong> {meta.source}</p>}
              {meta.evidence && <p className="mt-1"><strong>Evidence:</strong> {meta.evidence}</p>}
            </Tip>
          )}
          {missing && <Badge tone="red">Missing</Badge>}
          {invalid && <Badge tone="red">Invalid</Badge>}
          {conflict && <Badge tone="amber">Conflict</Badge>}
          {aiFlag && <Badge tone="red">AI reviewer</Badge>}
        </div>
        {f.type === "textarea" ? <Textarea rows={3} {...(common as object)} /> : (
          <Input type={f.type === "number" ? "number" : f.type === "date" ? "date" : f.type === "time" ? "time" : "text"} step={f.type === "number" ? "any" : undefined} {...common} />
        )}
        {iss.map((i, n) => (
          <p key={n} className={cx("mt-1 text-xs", i.severity === "error" ? "text-red-700" : "text-amber-800")}>
            {i.message}
            {i.kind === "ai_review" && i.suggested_value !== null && i.suggested_value !== undefined && i.suggested_value !== "" && editable && (
              <button type="button" className="ml-2 rounded border border-brand-300 px-1.5 py-0.5 text-brand-700 hover:bg-brand-50"
                onClick={() => setForm({ ...form, [f.key]: String(i.suggested_value) })}>Apply suggestion</button>
            )}
          </p>
        ))}
        {conflict && meta && meta.candidates.length > 0 && (
          <div className="mt-1.5 rounded-md border border-amber-300 bg-amber-50 p-2">
            <p className="mb-1 text-xs font-medium text-amber-900">Conflicting values found{editable ? " — click one to apply" : ""}:</p>
            <div className="flex flex-wrap gap-1.5">
              {meta.candidates.map((c, n) => (
                <button key={n} type="button" disabled={!editable} onClick={() => setForm({ ...form, [f.key]: c.value === null ? "" : String(c.value) })}
                  title={[c.source && `Source: ${c.source}`, c.evidence && `Evidence: ${c.evidence}`].filter(Boolean).join("\n")}
                  className="rounded border border-amber-400 bg-white px-2 py-1 text-xs text-slate-900 hover:bg-amber-100 disabled:cursor-default disabled:hover:bg-white">
                  <span className="font-medium">{c.value === null ? "(empty)" : String(c.value)}</span>
                  {c.source && <span className="text-slate-600"> · {c.source}</span>}
                  {c.confidence !== null && <span className="text-slate-600"> · {Math.round(c.confidence * 100)}%</span>}
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <>
      <Link href="/loads" className="mb-3 inline-flex items-center gap-1 text-sm text-brand-700 hover:underline"><ArrowLeft className="h-4 w-4" /> All loads</Link>
      <div className="mb-5 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex flex-wrap items-center gap-3 text-xl font-semibold text-slate-900">{l.internal_load_id} <StatusBadge status={l.status} /></h1>
          <p className="mt-1 text-sm text-slate-600">{l.origin || "?"} → {l.destination || "?"} · Received {fmtDateTime(l.received_at)}{l.truckstop_load_id && <> · Truckstop # <strong className="font-mono">{l.truckstop_number}</strong></>}{l.customer_reference && <> · Customer ref <strong>{l.customer_reference}</strong></>}</p>
          {data.mailbox?.email && <p className="mt-0.5 text-xs text-slate-500">From mailbox <strong>{data.mailbox.email}</strong>{data.mailbox.owner && <> ({data.mailbox.owner})</>}</p>}
        </div>
        {canWrite && (
          <div className="flex flex-wrap gap-2">
            {allowed.has("revalidate") && <Button variant="secondary" icon={<ShieldCheck className="h-4 w-4" />} loading={busy === "revalidate"} onClick={() => run("revalidate", () => api.post<LoadDetail>(`/loads/${id}/revalidate`), "Revalidated")}>Revalidate</Button>}
            {allowed.has("retry_post") && <Button icon={<RotateCw className="h-4 w-4" />} loading={busy === "retry"} onClick={() => run("retry", () => api.post<LoadDetail>(`/loads/${id}/retry-post`), "Retry started")}>Retry posting</Button>}
            {allowed.has("refresh") && <Button variant="secondary" icon={<RefreshCw className="h-4 w-4" />} loading={busy === "refresh"} onClick={() => run("refresh", () => api.post<LoadDetail>(`/loads/${id}/truckstop/refresh`), "Truckstop post refreshed")}>Refresh on Truckstop</Button>}
            {allowed.has("boost") && <Button variant="secondary" icon={<Rocket className="h-4 w-4" />} loading={busy === "boost"} onClick={() => run("boost", () => api.post<LoadDetail>(`/loads/${id}/truckstop/boost`), "Load boosted")}>Boost</Button>}
            {allowed.has("delete_from_truckstop") && <Button variant="danger" icon={<Trash2 className="h-4 w-4" />} onClick={() => setConfirm("delete")}>Delete from Truckstop</Button>}
            {allowed.has("confirm_not_duplicate") && <Button variant="secondary" loading={busy === "dup"} onClick={() => run("dup", () => api.post<LoadDetail>(`/loads/${id}/confirm-not-duplicate`), "Confirmed as not a duplicate; revalidating")}>Not a duplicate</Button>}
            {allowed.has("ignore") && <Button variant="secondary" icon={<EyeOff className="h-4 w-4" />} onClick={() => setConfirm("ignore")}>Ignore</Button>}
          </div>
        )}
      </div>

      {result && <ErrorBanner tone={result.tone} message={result.text} />}

      {l.status === "NEEDS_HUMAN_REVIEW" && (
        <ErrorBanner tone="warning">
          <strong>Why this load needs review:</strong> automatic posting was held because of the issues below. Correct the flagged fields — once valid, the load is posted automatically. No approval is needed.
          {data.issues.some((i) => i.kind === "ai_review" && i.severity === "error") && (
            <> The <strong>AI reviewer</strong> found a problem: fix the value (or use its suggestion), or if the data is actually correct, press <strong>Revalidate</strong> to approve and post it.</>
          )}
        </ErrorBanner>
      )}

      <div className="grid gap-4 xl:grid-cols-3">
        <div className="space-y-4 xl:col-span-2">
          {data.issues.length > 0 && (
            <Card title={`Issues (${data.issues.length})`}>
              <ul className="space-y-2">
                {data.issues.map((i, n) => (
                  <li key={n} className="flex items-start gap-2 text-sm">
                    <Badge tone={i.severity === "error" ? "red" : "amber"}>{titleCase(i.kind)}</Badge>
                    <span className="text-slate-800">{i.message}{i.field && <span className="text-slate-500"> ({i.field})</span>}</span>
                  </li>
                ))}
              </ul>
            </Card>
          )}

          <Card title="Extracted fields" actions={editable && (
            <>
              {dirtyKeys.length > 0 && <Button variant="ghost" size="sm" onClick={() => { const f: Record<string, string> = {}; Object.entries(data.fields).forEach(([k, v]) => (f[k] = v === null || v === undefined ? "" : String(v))); setForm(f); }}>Reset</Button>}
              <Button size="sm" icon={<CheckCircle2 className="h-4 w-4" />} disabled={dirtyKeys.length === 0} loading={busy === "save"} onClick={save}>Save changes{dirtyKeys.length ? ` (${dirtyKeys.length})` : ""}</Button>
            </>
          )}>
            {!schema.data ? <Skeleton className="h-40" /> : (
              <div className="space-y-6">
                {!editable && <p className="text-xs text-slate-500">{canWrite ? "Fields cannot be edited in the current status." : "You have read-only access."}</p>}
                {editable && (l.status === "POSTED_SUCCESSFULLY"
                  ? <p className="text-xs text-slate-700"><strong>This load is live on Truckstop.</strong> Saving sends your changes to Truckstop as an update of the same posting. If Truckstop rejects the change, nothing is saved.</p>
                  : <p className="text-xs text-slate-500">Saving revalidates the load and posts it to Truckstop automatically when everything is valid. Fields marked * are required for Truckstop.</p>)}
                {GROUPS.map((g) => (
                  <fieldset key={g}>
                    <legend className="mb-3 border-b border-slate-100 pb-1 text-sm font-semibold text-slate-900">{g}</legend>
                    <div className="grid gap-4 sm:grid-cols-2">{schema.data!.filter((f) => f.group === g).map(renderField)}</div>
                  </fieldset>
                ))}
              </div>
            )}
          </Card>
        </div>

        <div className="space-y-4">
          <Card title="Original email">
            {data.email ? (
              <div className="space-y-3 text-sm">
                <dl className="space-y-1">
                  <div><dt className="inline text-slate-500">From: </dt><dd className="inline break-all">{data.email.sender}</dd></div>
                  <div><dt className="inline text-slate-500">Subject: </dt><dd className="inline">{data.email.subject}</dd></div>
                  <div><dt className="inline text-slate-500">Received: </dt><dd className="inline">{fmtDateTime(data.email.received_at)}</dd></div>
                  {data.email.classification && <div><dt className="inline text-slate-500">Classification: </dt><dd className="inline"><Badge tone="blue">{titleCase(data.email.classification)}</Badge></dd></div>}
                </dl>
                <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-md bg-slate-50 p-3 text-xs text-slate-800">{data.email.body_text || "(no text body)"}</pre>
                <div>
                  <p className="mb-1 font-medium text-slate-900">Attachments</p>
                  {data.email.attachments.length === 0 ? <p className="text-slate-500">None</p> : (
                    <ul className="space-y-1.5">
                      {data.email.attachments.map((a) => (
                        <li key={a.id} className="flex items-center justify-between gap-2 rounded border border-slate-200 px-2 py-1.5">
                          <span className="flex min-w-0 items-center gap-1.5"><Paperclip className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                            <span className="truncate" title={a.filename}>{a.filename}</span>
                            <span className="shrink-0 text-xs text-slate-500">{fmtBytes(a.size_bytes)}</span></span>
                          <span className="flex shrink-0 items-center gap-2">
                            <StatusBadge status={a.extraction_status} />
                            <button aria-label={`Download ${a.filename}`} className="text-brand-700 hover:text-brand-600"
                              onClick={() => downloadFile(`/attachments/${a.id}/download`, a.filename).catch((e) => toast.push("error", errMsg(e)))}>
                              <Download className="h-4 w-4" /></button>
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
            ) : <EmptyState title="No source email" />}
          </Card>

          <Card title="Posting attempts">
            {data.posting_attempts.length === 0 ? <p className="text-sm text-slate-500">No posting attempts yet.</p> : (
              <ol className="relative space-y-4 border-l border-slate-200 pl-4">
                {data.posting_attempts.map((a) => (
                  <li key={a.id}>
                    <span className={cx("absolute -left-[5px] mt-1.5 h-2.5 w-2.5 rounded-full", a.status === "SUCCESS" || a.status === "POSTED_SUCCESSFULLY" ? "bg-emerald-600" : /FAIL|ERROR/.test(a.status) ? "bg-red-600" : "bg-amber-500")} />
                    <div className="flex flex-wrap items-center gap-2 text-sm">
                      <span className="font-medium">Attempt #{a.attempt_no}</span><StatusBadge status={a.status} />
                      {a.http_status !== null && <Badge>HTTP {a.http_status}</Badge>}
                    </div>
                    <p className="text-xs text-slate-500">{fmtDateTime(a.started_at)}{a.finished_at && ` → ${fmtDateTime(a.finished_at)}`}</p>
                    {a.error_message && <p className="mt-1 text-xs text-red-700">{a.error_message}</p>}
                    {a.retry_at && <p className="mt-1 text-xs text-amber-800">Retry scheduled {fmtDateTime(a.retry_at)}</p>}
                  </li>
                ))}
              </ol>
            )}
          </Card>

          <PolicyPanel loadId={id} version={`${data.load.status}|${data.posting_attempts.length}|${JSON.stringify(data.fields)}`} />

          <Card title="Truckstop">
            <div className="space-y-2 text-sm">
              <div className="flex justify-between"><span className="text-slate-600">Load # (carriers see)</span><span className="font-mono">{l.truckstop_number ?? "—"}</span></div>
              <div className="flex justify-between"><span className="text-slate-600">Load ID</span><span>{ts.truckstop_load_id ?? "—"}</span></div>
              <div className="flex justify-between"><span className="text-slate-600">State</span><span>{ts.state ?? "—"}</span></div>
              <div className="flex justify-between"><span className="text-slate-600">Posted at</span><span>{fmtDateTime(ts.posted_at)}</span></div>
              {ts.environment && <div className="flex justify-between"><span className="text-slate-600">Posted to</span><span>{ts.environment === "production" ? <Badge tone="green">Production (live)</Badge> : ts.environment === "integration" ? <Badge tone="gray">Staging (test only)</Badge> : <Badge tone="gray">{ts.environment}</Badge>}</span></div>}
              <JsonViewer title="request payload" value={ts.payload} />
              <JsonViewer title="response" value={ts.response} />
            </div>
          </Card>

          <Card title="Load activity" padded={false}>
            {data.activity.length === 0 ? <EmptyState title="No activity" /> : (
              <ul className="divide-y divide-slate-100">
                {data.activity.map((a) => (
                  <li key={a.id} className="px-4 py-2"><p className="text-sm">{a.message}</p><p className="text-xs text-slate-500">{a.actor ?? "system"} · {fmtDateTime(a.created_at)}</p></li>
                ))}
              </ul>
            )}
          </Card>
        </div>
      </div>

      <ConfirmDialog open={confirm === "ignore"} title="Ignore this load?" danger confirmLabel="Ignore load" loading={busy === "ignore"}
        message="The load will be marked as ignored and will not be posted to Truckstop."
        onCancel={() => setConfirm(null)}
        onConfirm={async () => { await run("ignore", () => api.post<LoadDetail>(`/loads/${id}/ignore`), "Load ignored"); setConfirm(null); }} />

      <Modal open={confirm === "delete"} onClose={() => setConfirm(null)} title="Delete from Truckstop"
        footer={<>
          <Button variant="secondary" onClick={() => setConfirm(null)}>Cancel</Button>
          <Button variant="danger" loading={busy === "delete"} onClick={async () => {
            const r = DELETE_REASONS.find((x) => x.key === delReason) ?? DELETE_REASONS[0];
            const comment = [r.comment, delComment.trim()].filter(Boolean).join(": ");
            await run("delete", () => api.post<LoadDetail>(`/loads/${id}/truckstop/delete`, { reason: r.code, comment }), `Deleted from Truckstop (${r.label})`);
            setConfirm(null);
          }}>Delete from Truckstop</Button>
        </>}>
        <p className="mb-3 text-sm text-slate-700">This removes the posting from Truckstop. This cannot be undone.</p>
        <div className="space-y-3">
          <Field label="Reason" htmlFor="dr">
            <Select id="dr" value={delReason} onChange={(e) => setDelReason(e.target.value)}>
              {DELETE_REASONS.map((r) => <option key={r.key} value={r.key}>{r.label}</option>)}
            </Select>
          </Field>
          <Field label="Comment" htmlFor="dc"><Textarea id="dc" rows={3} value={delComment} onChange={(e) => setDelComment(e.target.value)} /></Field>
        </div>
      </Modal>
    </>
  );
}
