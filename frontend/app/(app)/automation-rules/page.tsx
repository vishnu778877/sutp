"use client";
import React, { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { FieldSchemaItem, Rules } from "@/lib/types";
import { useAuth } from "@/lib/auth";
import { Button, Card, ErrorBanner, Field, Input, MultiSelect, PageHeader, Skeleton, TagInput, Toggle, errMsg, useAsync, useToast } from "@/components/ui";

export default function RulesPage() {
  const { isAdmin } = useAuth();
  const toast = useToast();
  const rules = useAsync(() => api.get<Rules>("/rules"), []);
  const schema = useAsync(() => api.get<FieldSchemaItem[]>("/loads/field-schema"), []);
  const [r, setR] = useState<Rules | null>(null);
  const [busy, setBusy] = useState(false);
  const [killBusy, setKillBusy] = useState(false);
  useEffect(() => { if (rules.data) setR(rules.data); }, [rules.data]);

  async function save(next: Rules = r!, silent = false) {
    setBusy(true);
    try {
      const saved = await api.put<Rules>("/rules", next);
      setR(saved ?? next); if (!silent) toast.push("success", "Rules saved");
      return true;
    } catch (e) { toast.push("error", errMsg(e)); return false; } finally { setBusy(false); }
  }
  async function toggleKill(v: boolean) {
    if (!r) return;
    const prev = r;
    const next = { ...r, auto_posting_enabled: v };
    setR(next); setKillBusy(true);
    try {
      const saved = await api.put<Rules>("/rules", next);
      setR(saved ?? next);
      toast.push(v ? "success" : "info", v ? "Automatic posting enabled" : "Automatic posting paused globally");
    } catch (e) { setR(prev); toast.push("error", errMsg(e)); } finally { setKillBusy(false); }
  }

  if (rules.loading && !r) return (<><PageHeader title="Automation Rules" /><Skeleton className="h-96" /></>);
  if (rules.error || !r) return (<><PageHeader title="Automation Rules" /><ErrorBanner message={rules.error ?? "Unavailable"} onRetry={rules.reload} /></>);
  const dis = !isAdmin;
  const set = (p: Partial<Rules>) => setR({ ...r, ...p });
  const fieldOpts = (schema.data ?? []).map((f) => ({ value: f.key, label: `${f.group}: ${f.label}` }));

  return (
    <>
      <PageHeader title="Automation Rules" subtitle="Valid loads are posted automatically. Loads that fail validation are routed to the exception queue." />
      {dis && <ErrorBanner tone="info" message="Only admins and owners can change automation rules." />}

      <div className={`mb-4 rounded-lg border-2 p-4 ${r.auto_posting_enabled ? "border-emerald-300 bg-emerald-50" : "border-red-400 bg-red-50"}`}>
        <Toggle checked={r.auto_posting_enabled} disabled={dis || killBusy} onChange={toggleKill}
          label={<span>Global automatic posting: {r.auto_posting_enabled ? "ON" : "PAUSED"}</span>}
          description={r.auto_posting_enabled
            ? "Valid loads are posted to Truckstop without approval. Turn off for maintenance or incidents (kill switch); changes apply immediately."
            : "Automatic posting is paused. Loads will still be extracted and validated but will not be posted until you turn this back on."} />
      </div>

      <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <Card title="Pipeline">
          <div className="space-y-4">
            <Toggle disabled={dis} checked={r.gmail_monitoring_enabled} onChange={(v) => set({ gmail_monitoring_enabled: v })} label="Gmail monitoring" description="Poll the connected inbox for new load emails." />
            <Toggle disabled={dis} checked={r.auto_extraction_enabled} onChange={(v) => set({ auto_extraction_enabled: v })} label="Automatic extraction" description="Extract load details with the active AI provider as soon as an email arrives." />
            <Toggle disabled={dis} checked={r.ai_review_enabled ?? true} onChange={(v) => set({ ai_review_enabled: v })} label="AI review agent (second check)" description="Before a load is posted automatically, a second AI agent (the backup model when one is set) re-checks every value against the original email. Anything it finds wrong goes to Needs Human Review with its explanation; it never changes data itself." />
          </div>
        </Card>

        <Card title="Email filters">
          <div className="space-y-4">
            <Field label="Sender filters"><TagInput disabled={dis} value={r.sender_filters} onChange={(v) => set({ sender_filters: v })} placeholder="broker@example.com" /></Field>
            <Field label="Subject filters"><TagInput disabled={dis} value={r.subject_filters} onChange={(v) => set({ subject_filters: v })} placeholder="load" /></Field>
            <Field label="Gmail label filters"><TagInput disabled={dis} value={r.label_filters} onChange={(v) => set({ label_filters: v })} placeholder="Label name" /></Field>
            <Field label="Trusted senders" hint="Emails from these addresses are treated as trusted sources."><TagInput disabled={dis} value={r.trusted_senders} onChange={(v) => set({ trusted_senders: v })} placeholder="dispatch@trusted.com" /></Field>
            <Field label="Processing start date" htmlFor="psd" hint="Emails received before this date are ignored.">
              <Input id="psd" type="date" className="max-w-xs" disabled={dis} value={r.processing_start_date ?? ""} onChange={(e) => set({ processing_start_date: e.target.value || null })} />
            </Field>
          </div>
        </Card>

        <Card title="Validation & posting">
          <div className="space-y-4">
            <Field label="Required fields" hint="A load missing any of these goes to Needs Human Review.">
              <MultiSelect disabled={dis} options={fieldOpts} value={r.required_fields} onChange={(v) => set({ required_fields: v })} />
            </Field>
            <Field label={`Minimum confidence: ${Math.round(r.min_confidence * 100)}%`} htmlFor="mc" hint="Fields below this confidence are flagged for review.">
              <input id="mc" type="range" min={0} max={1} step={0.05} disabled={dis} value={r.min_confidence} onChange={(e) => set({ min_confidence: Number(e.target.value) })} className="w-full max-w-md" />
            </Field>
            <Field label="Max posting retries" htmlFor="mr">
              <Input id="mr" type="number" min={0} max={20} className="max-w-[8rem]" disabled={dis} value={r.max_post_retries} onChange={(e) => set({ max_post_retries: Number(e.target.value) })} />
            </Field>
          </div>
        </Card>

        <Card title="End-of-day clear">
          {(() => {
            const dc = { include_manual: true, ...(r.daily_clear ?? { enabled: false, time: "15:30", timezone: "America/Phoenix" }) };
            const setDc = (p: Partial<typeof dc>) => set({ daily_clear: { ...dc, ...p } });
            const zones: [string, string][] = [["America/Phoenix", "Arizona (no daylight saving)"], ["America/Los_Angeles", "Pacific"],
              ["America/Denver", "Mountain"], ["America/Chicago", "Central"], ["America/New_York", "Eastern"]];
            const zoneName = zones.find(([z]) => z === dc.timezone)?.[1] ?? dc.timezone;
            const [h, m] = dc.time.split(":").map(Number);
            const timeLabel = `${((h + 11) % 12) + 1}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
            const last = r.daily_clear_last_cutoff
              ? new Date(r.daily_clear_last_cutoff).toLocaleString("en-US", { timeZone: dc.timezone, dateStyle: "medium", timeStyle: "short" })
              : null;
            return (
              <div className="space-y-4">
                <Toggle disabled={dis} checked={dc.enabled} onChange={(v) => setDc({ enabled: v })}
                  label={`Remove all loads from Truckstop every day at ${timeLabel} (${zoneName})`}
                  description={`Every load still live on Truckstop that was posted before ${timeLabel} is deleted from Truckstop (reason: Expired). The loads stay in this app, marked deleted, so they can still be searched. Loads posted after ${timeLabel} stay up until the next day's clear. If a customer sends a cleared load again, it posts fresh.`} />
                <div className="flex flex-wrap gap-4">
                  <Field label="Time" htmlFor="dct">
                    <Input id="dct" type="time" className="max-w-[10rem]" disabled={dis || !dc.enabled} value={dc.time}
                      onChange={(e) => e.target.value && setDc({ time: e.target.value })} />
                  </Field>
                  <Field label="Time zone" htmlFor="dcz">
                    <select id="dcz" className="rounded-md border border-slate-300 px-3 py-2 text-sm" disabled={dis || !dc.enabled}
                      value={dc.timezone} onChange={(e) => setDc({ timezone: e.target.value })}>
                      {zones.map(([z, label]) => <option key={z} value={z}>{label}</option>)}
                    </select>
                  </Field>
                </div>
                <Toggle disabled={dis || !dc.enabled} checked={dc.include_manual !== false} onChange={(v) => setDc({ include_manual: v })}
                  label="Also remove loads posted by hand on Truckstop"
                  description={`Loads your team posted directly on Truckstop (not through this app) under the same account are removed too, if they were posted before ${timeLabel}.`} />
                {dc.enabled && <p className="text-xs text-slate-500">{last ? `Last clear: ${last}. ` : ""}Each clear is listed in Activity.</p>}
              </div>
            );
          })()}
        </Card>

        <Card title="Duplicate detection">
          <div className="space-y-4">
            <Toggle disabled={dis} checked={r.duplicate_detection.enabled} onChange={(v) => set({ duplicate_detection: { ...r.duplicate_detection, enabled: v } })} label="Detect duplicate loads" description="Prevents the same load from being posted twice." />
            <Field label="Strict match fields" hint="Loads matching on all of these fields are considered duplicates.">
              <MultiSelect disabled={dis || !r.duplicate_detection.enabled} options={fieldOpts} value={r.duplicate_detection.strict_match_fields} onChange={(v) => set({ duplicate_detection: { ...r.duplicate_detection, strict_match_fields: v } })} />
            </Field>
          </div>
        </Card>

        <Card title="Notifications">
          <div className="space-y-4">
            {([["posted", "Load posted successfully"], ["review", "Load needs human review"], ["failed", "Posting failed"], ["integration", "Integration problems (Gmail / Truckstop)"], ["duplicate", "Duplicate detected"]] as const).map(([k, label]) => (
              <Toggle key={k} disabled={dis} checked={r.notify_in_app[k]} onChange={(v) => set({ notify_in_app: { ...r.notify_in_app, [k]: v } })} label={`In-app: ${label}`} />
            ))}
            <hr className="border-slate-100" />
            <Toggle disabled={dis} checked={r.notify_email.enabled} onChange={(v) => set({ notify_email: { ...r.notify_email, enabled: v } })} label="Email notifications for exceptions" />
            <Field label="Email recipients"><TagInput disabled={dis || !r.notify_email.enabled} value={r.notify_email.recipients} onChange={(v) => set({ notify_email: { ...r.notify_email, recipients: v } })} placeholder="ops@example.com" /></Field>
          </div>
        </Card>

        <div className="sticky bottom-0 -mx-3 border-t border-slate-200 bg-white/95 px-3 py-3 sm:-mx-6 sm:px-6">
          <Button type="submit" disabled={dis} loading={busy}>Save rules</Button>
        </div>
      </form>
    </>
  );
}
