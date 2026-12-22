"use client";
import React, { useEffect, useState } from "react";
import Link from "next/link";
import { PauseCircle, PlayCircle } from "lucide-react";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { ProcessingState } from "@/lib/types";
import { fmtDateTime as fmtDate, timeAgo } from "@/lib/format";
import { Badge, Button, Card, ConfirmDialog, ErrorBanner, Input, Modal, Skeleton, cx, errMsg, useAsync, useToast } from "@/components/ui";

type Mode = "paused" | "now" | "since";

/** datetime-local value (browser time) for a Date */
const localInput = (d: Date) => {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
};

function quickTimes(pausedAt: string | null): { label: string; at: Date }[] {
  const now = Date.now();
  const out = [
    { label: "1 hour ago", at: new Date(now - 3600e3) },
    { label: "3 hours ago", at: new Date(now - 3 * 3600e3) },
  ];
  const eight = new Date(); eight.setHours(8, 0, 0, 0);
  if (eight.getTime() < now) out.push({ label: "8:00 AM today", at: eight });
  return out.filter((q) => !pausedAt || q.at.getTime() > new Date(pausedAt).getTime());
}

/** Settings page card: pause email processing to save AI tokens, and resume from a chosen point. */
export function EmailProcessingCard() {
  const { isAdmin } = useAuth();
  const toast = useToast();
  const st = useAsync(() => api.get<ProcessingState>("/processing"), []);
  const [confirm, setConfirm] = useState(false);
  const [resume, setResume] = useState(false);
  const [mode, setMode] = useState<Mode>("paused");
  const [since, setSince] = useState("");
  const [busy, setBusy] = useState(false);
  const d = st.data;

  async function doPause() {
    setBusy(true);
    try { await api.post("/processing/pause", {}); toast.push("success", "Email processing paused"); setConfirm(false); st.reload(); }
    catch (e) { toast.push("error", errMsg(e)); } finally { setBusy(false); }
  }
  async function doResume() {
    setBusy(true);
    try {
      const body = mode === "since" ? { mode, since: new Date(since).toISOString() } : { mode };
      const r = await api.post<ProcessingState & { skipped: number }>("/processing/resume", body);
      toast.push("success", `Email processing resumed${r.skipped ? ` (${r.skipped} earlier email(s) skipped)` : ""}`);
      setResume(false); st.reload();
    } catch (e) { toast.push("error", errMsg(e)); } finally { setBusy(false); }
  }
  function openResume() {
    setMode("paused"); setSince(localInput(new Date(Date.now() - 3600e3))); setResume(true);
  }

  if (st.loading && !d) return <Skeleton className="h-28" />;
  if (st.error || !d) return <ErrorBanner message={st.error ?? "Unavailable"} onRetry={st.reload} />;
  const option = (m: Mode, title: React.ReactNode, desc: React.ReactNode, extra?: React.ReactNode) => (
    <label className={cx("block cursor-pointer rounded-md border p-3", mode === m ? "border-brand-500 bg-brand-50" : "border-slate-200 hover:bg-slate-50")}>
      <div className="flex items-start gap-2">
        <input type="radio" name="resume-mode" className="mt-1" checked={mode === m} onChange={() => setMode(m)} />
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium text-slate-900">{title}</div>
          <div className="text-xs text-slate-600">{desc}</div>
          {mode === m && extra}
        </div>
      </div>
    </label>
  );

  return (
    <Card title={<span className="flex items-center gap-2">Email processing {d.paused ? <Badge tone="amber">Paused</Badge> : <Badge tone="green">Running</Badge>}</span>}
      actions={isAdmin && (d.paused
        ? <Button size="sm" icon={<PlayCircle className="h-4 w-4" />} onClick={openResume}>Resume</Button>
        : <Button size="sm" variant="secondary" icon={<PauseCircle className="h-4 w-4" />} onClick={() => setConfirm(true)}>Pause</Button>)}>
      {d.paused ? (
        <p className="text-sm text-slate-700">
          Paused {d.paused_at ? `${timeAgo(d.paused_at)} (${fmtDate(d.paused_at)})` : ""}{d.paused_by ? ` by ${d.paused_by}` : ""}.
          Inboxes are not being read and no AI tokens are used. {d.waiting_emails > 0 && <>{d.waiting_emails} email(s) are waiting.</>}
        </p>
      ) : (
        <p className="text-sm text-slate-700">
          New emails are read and turned into loads automatically. Pause it when the application is not needed, to save AI tokens.
          {d.waiting_emails > 0 && <> {d.waiting_emails} email(s) are queued right now.</>}
        </p>
      )}
      {!isAdmin && <p className="mt-1 text-xs text-slate-500">Only admins and owners can pause or resume.</p>}

      <ConfirmDialog open={confirm} title="Pause email processing?" confirmLabel="Pause" loading={busy} onConfirm={doPause} onCancel={() => setConfirm(false)}
        message="Inboxes stop being read and the AI is not used, so no tokens are spent. Nothing is lost: when you resume you choose which emails to process. Loads that are already complete can still be posted, and you can still work on loads by hand." />

      <Modal open={resume} onClose={() => setResume(false)} title="Resume email processing"
        footer={<><Button variant="secondary" onClick={() => setResume(false)}>Cancel</Button>
          <Button loading={busy} disabled={mode === "since" && !since} onClick={doResume}>Resume</Button></>}>
        <div className="space-y-2">
          <p className="text-sm text-slate-600">Which emails should be processed?</p>
          {option("paused", "Everything since it was paused",
            <>All emails that arrived {d.paused_at ? `since ${fmtDate(d.paused_at)}` : "while paused"} are read and processed{d.waiting_emails ? `, plus the ${d.waiting_emails} waiting` : ""}. Uses the most tokens.</>)}
          {option("now", "Only new emails from now",
            <>Emails that arrived while paused are skipped{d.waiting_emails ? ` (and the ${d.waiting_emails} waiting are marked skipped)` : ""}. Uses the fewest tokens.</>)}
          {option("since", "From a specific time",
            "Emails received from this time on are processed; earlier ones are skipped.",
            <div className="mt-2 space-y-2">
              <div className="flex flex-wrap gap-2">
                {quickTimes(d.paused_at).map((q) => (
                  <Button key={q.label} size="sm" variant={since === localInput(q.at) ? "primary" : "secondary"} onClick={() => setSince(localInput(q.at))}>{q.label}</Button>
                ))}
              </div>
              <Input type="datetime-local" aria-label="Start time" value={since} max={localInput(new Date())} onChange={(e) => setSince(e.target.value)} className="max-w-xs" />
              <p className="text-xs text-slate-500">In your computer&apos;s time zone.</p>
            </div>)}
        </div>
      </Modal>
    </Card>
  );
}

/** Thin banner on every page while processing is paused. */
export function PausedBanner() {
  const [st, setSt] = useState<ProcessingState | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => api.get<ProcessingState>("/processing").then((s) => alive && setSt(s)).catch(() => {});
    load();
    const t = setInterval(load, 60000);
    return () => { alive = false; clearInterval(t); };
  }, []);
  if (st?.ai_outage) {
    return (
      <div className="border-b border-red-200 bg-red-50 px-3 py-2 text-sm text-red-900 sm:px-6">
        <span className="font-semibold">The AI account is out of credit</span>
        {st.ai_outage.since ? ` since ${fmtDate(st.ai_outage.since)}` : ""}: emails are waiting and no loads are being
        posted. Top it up in Google AI Studio (Billing) at{" "}
        <a href="https://aistudio.google.com/" target="_blank" rel="noreferrer" className="font-medium underline">aistudio.google.com</a>
        {" "}- waiting emails then process on their own.
      </div>
    );
  }
  if (!st?.paused) return null;
  return (
    <div className="border-b border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900 sm:px-6">
      Email processing is paused{st.paused_at ? ` since ${fmtDate(st.paused_at)}` : ""}: new emails are not being read.{" "}
      <Link href="/settings" className="font-medium underline">Resume in Settings</Link>
    </div>
  );
}
