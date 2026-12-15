"use client";
import React, { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowDown, ArrowUp, FlaskConical, Plus, Sparkles, Trash2, X } from "lucide-react";
import { api } from "@/lib/api";
import type { CustomerProfile, PolicyAction, PolicyCatalog, PolicyCondition, PolicyRule, PostingPolicy, RuleBuild, RuleTest } from "@/lib/types";
import { useAuth } from "@/lib/auth";
import {
  Badge, Button, Card, ErrorBanner, Field, Input, Modal, MultiSelect, PageHeader, Select, Skeleton, Textarea, Toggle, errMsg, useAsync, useToast,
} from "@/components/ui";

const newId = () => Math.random().toString(16).slice(2, 14);
const blankRule = (): PolicyRule => ({ id: newId(), name: "", enabled: true, customer_ids: [], conditions: [], ai_condition: null, actions: [{ type: "rate", op: "minus_pct", value: 5 }], stop: false });
const money = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `$${Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 })}`);
const strip = (rules: PolicyRule[]) => rules.map(({ summary: _s, ...r }) => r);

function defaultAction(type: PolicyAction["type"]): PolicyAction {
  switch (type) {
    case "rate": return { type, op: "minus_pct", value: 5 };
    case "rate_round": return { type, mode: "down", to: 1 };
    case "fill": return { type, field: "pickup_date", value: "same_day" };
    case "public": return { type, item: "delivery_date", show: true };
    case "note": return { type, text: "" };
    default: return { type, text: "" };
  }
}

export default function PostingPolicyPage() {
  const { isAdmin, canWrite } = useAuth();
  const toast = useToast();
  const pol = useAsync(() => api.get<PostingPolicy>("/policy"), []);
  const cat = useAsync(() => api.get<PolicyCatalog>("/policy/catalog"), []);
  const customers = useAsync(() => api.get<CustomerProfile[]>("/customers"), []);
  const [p, setP] = useState<PostingPolicy | null>(null);
  const [busy, setBusy] = useState(false);
  const [instruction, setInstruction] = useState("");
  const [building, setBuilding] = useState(false);
  const [edit, setEdit] = useState<{ rule: PolicyRule; isNew: boolean; build?: RuleBuild } | null>(null);
  const [changeText, setChangeText] = useState("");
  const [test, setTest] = useState<{ key: string; data: RuleTest } | null>(null);
  const [testing, setTesting] = useState<string | null>(null);
  useEffect(() => { if (pol.data) setP(pol.data); }, [pol.data]);

  if ((pol.loading && !p) || (cat.loading && !cat.data)) return (<><PageHeader title="Posting Policy" /><Skeleton className="h-96" /></>);
  if (pol.error || !p || !cat.data) return (<><PageHeader title="Posting Policy" /><ErrorBanner message={pol.error ?? cat.error ?? "Unavailable"} onRetry={() => { pol.reload(); cat.reload(); }} /></>);
  const c = cat.data;
  const custOpts = (customers.data ?? []).map((x) => ({ value: x.id, label: x.name }));

  async function setEnabled(v: boolean) {
    setBusy(true);
    try { setP(await api.put<PostingPolicy>("/policy/enabled", { enabled: v })); toast.push(v ? "success" : "info", `Posting policy ${v ? "ON" : "OFF"}`); }
    catch (e) { toast.push("error", errMsg(e)); } finally { setBusy(false); }
  }
  async function saveList(rules: PolicyRule[], msg: string) {
    setBusy(true);
    try { setP(await api.put<PostingPolicy>("/policy/rules", strip(rules))); toast.push("success", msg); return true; }
    catch (e) { toast.push("error", errMsg(e)); return false; } finally { setBusy(false); }
  }
  async function build(text: string, current?: PolicyRule, isNew = true) {
    setBuilding(true);
    try {
      const b = await api.post<RuleBuild>("/policy/rules/build", { instruction: text, current: current ? strip([current])[0] : undefined });
      setEdit({ rule: { ...b.rule, ai_condition: b.rule.ai_condition ?? null }, isNew, build: b }); setChangeText(""); setTest(null);
    } catch (e) { toast.push("error", errMsg(e)); } finally { setBuilding(false); }
  }
  async function runTest(key: string, rule: PolicyRule) {
    setTesting(key);
    try { setTest({ key, data: await api.post<RuleTest>("/policy/rules/test", { rule: strip([rule])[0] }) }); }
    catch (e) { toast.push("error", errMsg(e)); } finally { setTesting(null); }
  }
  async function saveEdit() {
    if (!edit) return;
    const rules = edit.isNew ? [...p!.rules, edit.rule] : p!.rules.map((r) => (r.id === edit.rule.id ? edit.rule : r));
    if (await saveList(rules, edit.isNew ? "Rule added" : "Rule saved")) { setEdit(null); setInstruction(""); setTest(null); }
  }
  const move = (i: number, d: number) => {
    const rules = [...p!.rules]; const [r] = rules.splice(i, 1); rules.splice(i + d, 0, r); saveList(rules, "Order saved");
  };

  const TestView = ({ k }: { k: string }) => !test || test.key !== k ? null : (
    <div className="mt-2 overflow-x-auto rounded-md border border-slate-200">
      <table className="w-full text-xs">
        <thead className="bg-slate-50 text-left text-slate-600"><tr><th className="p-2">Load</th><th className="p-2">Matches?</th><th className="p-2">Carrier rate</th><th className="p-2">Effect</th></tr></thead>
        <tbody className="divide-y divide-slate-100">
          {test.data.results.map((r) => (
            <tr key={r.load_id} className="align-top">
              <td className="p-2"><Link href={`/loads/${r.load_id}`} className="font-mono text-blue-700 hover:underline">{r.internal_load_id}</Link></td>
              <td className="p-2">{r.matches ? <Badge tone="green">yes</Badge> : <Badge tone="gray">no</Badge>}{r.ai && <div className="mt-1 text-slate-500">AI: {r.ai.explanation}</div>}</td>
              <td className="p-2 whitespace-nowrap">{money(r.rate_before)}{r.rate_after !== r.rate_before && <> → <b>{money(r.rate_after)}</b></>}</td>
              <td className="p-2 text-slate-600">
                {r.would_fill.map((f) => <div key={f.field}>fills {f.field.replace(/_/g, " ")} = {String(f.value)}</div>)}
                {r.controls.map((m) => <div key={m} className="text-amber-800">{m}</div>)}
                {r.matches && r.changes_after.filter((x) => !x.startsWith("Rate:")).map((m) => <div key={m}>{m}</div>)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );

  return (
    <>
      <PageHeader title="Posting Policy"
        subtitle={<>Rules for what carriers see and when a load needs a person. Rules run <b>top to bottom</b>; every matching rule applies (rate changes add up) unless a rule says <i>stop</i>. Customer data lives on the <Link className="text-blue-700 hover:underline" href="/customers">Customers</Link> page.</>} />

      <div className={`mb-4 rounded-lg border-2 p-4 ${p.enabled ? "border-emerald-300 bg-emerald-50" : "border-slate-300 bg-slate-50"}`}>
        <Toggle checked={p.enabled} disabled={!isAdmin || busy} onChange={setEnabled} label={<span>Posting Policy: {p.enabled ? "ON" : "OFF"}</span>}
          description={p.enabled ? "Every new posting, update and repost follows these rules. With the policy on, contacts, references, company names, street addresses, the delivery date and email notes are withheld unless a rule shows them."
            : "Off: loads are posted exactly as extracted. Nothing on this page is applied." + (isAdmin ? "" : " Only admins can switch it.")} />
      </div>

      {canWrite && (
        <Card className="mb-4" title={<span className="flex items-center gap-2"><Sparkles className="h-4 w-4 text-violet-600" /> Build a rule with AI</span>}>
          <Textarea rows={2} value={instruction} onChange={(e) => setInstruction(e.target.value)}
            placeholder={'e.g. "Northwind Steel: take 3% instead of 5% and never below $800"  ·  "add $75 for reefer loads"  ·  "loads over 45,000 lbs going to TX need review"  ·  "show the delivery date for Pinecrest"'} />
          <div className="mt-2 flex flex-wrap gap-2">
            <Button icon={<Sparkles className="h-4 w-4" />} loading={building} disabled={instruction.trim().length < 3} onClick={() => build(instruction)}>Build with AI</Button>
            <Button variant="secondary" icon={<Plus className="h-4 w-4" />} onClick={() => { setEdit({ rule: blankRule(), isNew: true }); setTest(null); }}>Write a rule myself</Button>
          </div>
          <p className="mt-2 text-xs text-slate-500">The AI fills in the rule form for you to check, test and save. Saved rules run exactly as written.</p>
        </Card>
      )}

      <Card title={`Rules (${p.rules.length})`} padded={false}>
        {p.rules.length === 0 ? <p className="p-4 text-sm text-slate-500">No rules: with the policy on, carriers see the customer rate and only the safe baseline.</p> : (
          <ol className="divide-y divide-slate-100">
            {p.rules.map((r, i) => (
              <li key={r.id} className="p-4">
                <div className="flex flex-wrap items-start gap-3">
                  <span className="mt-0.5 w-6 shrink-0 text-right font-mono text-sm text-slate-400">{i + 1}</span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className={`font-medium ${r.enabled ? "text-slate-900" : "text-slate-400"}`}>{r.name}</span>
                      {!r.enabled && <Badge tone="gray">off</Badge>}
                      {r.stop && <Badge tone="purple">stop here</Badge>}
                      {r.ai_condition && <Badge tone="blue">AI condition</Badge>}
                    </div>
                    <p className={`mt-1 text-sm ${r.enabled ? "text-slate-600" : "text-slate-400"}`}>{r.summary}</p>
                  </div>
                  {canWrite && (
                    <div className="flex flex-wrap items-center gap-1">
                      <Toggle checked={r.enabled} disabled={busy} label="" onChange={(v) => saveList(p.rules.map((x) => (x.id === r.id ? { ...x, enabled: v } : x)), v ? "Rule on" : "Rule off")} />
                      <Button size="sm" variant="ghost" aria-label="Move up" disabled={i === 0 || busy} icon={<ArrowUp className="h-4 w-4" />} onClick={() => move(i, -1)} />
                      <Button size="sm" variant="ghost" aria-label="Move down" disabled={i === p.rules.length - 1 || busy} icon={<ArrowDown className="h-4 w-4" />} onClick={() => move(i, 1)} />
                      <Button size="sm" variant="secondary" loading={testing === r.id} icon={<FlaskConical className="h-4 w-4" />} onClick={() => runTest(r.id, r)}>Test</Button>
                      <Button size="sm" variant="secondary" onClick={() => { setEdit({ rule: JSON.parse(JSON.stringify(r)), isNew: false }); setTest(null); }}>Edit</Button>
                      <Button size="sm" variant="ghost" aria-label="Delete rule" icon={<Trash2 className="h-4 w-4" />} onClick={() => confirm(`Delete rule "${r.name}"?`) && saveList(p.rules.filter((x) => x.id !== r.id), "Rule deleted")} />
                    </div>
                  )}
                </div>
                <div className="pl-9"><TestView k={r.id} /></div>
              </li>
            ))}
          </ol>
        )}
      </Card>

      <Modal open={!!edit} onClose={() => setEdit(null)} wide title={edit?.isNew ? "New rule" : `Edit: ${edit?.rule.name}`}
        footer={<>
          <Button variant="secondary" icon={<FlaskConical className="h-4 w-4" />} loading={testing === "edit"} onClick={() => edit && runTest("edit", edit.rule)}>Test on recent loads</Button>
          <Button variant="secondary" onClick={() => setEdit(null)}>Cancel</Button>
          <Button loading={busy} disabled={!edit?.rule.name.trim() || !edit?.rule.actions.length} onClick={saveEdit}>Save rule</Button>
        </>}>
        {edit && <RuleEditor c={c} custOpts={custOpts} value={edit.rule} onChange={(rule) => setEdit({ ...edit, rule })}
          header={<>
            {edit.build && (
              <div className="rounded-md bg-violet-50 p-3 text-sm text-violet-900">
                <div><b>What it will do:</b> {edit.build.explanation || edit.build.summary}</div>
                {edit.build.ambiguities.length > 0 && <div className="mt-1"><b>Please decide:</b> {edit.build.ambiguities.join(" · ")}</div>}
              </div>
            )}
            <div className="flex flex-wrap items-end gap-2">
              <div className="min-w-[16rem] flex-1"><Field label="Change this rule with AI" htmlFor="chg"><Input id="chg" value={changeText} onChange={(e) => setChangeText(e.target.value)} placeholder='e.g. "make it 3% and only for Pinecrest"' /></Field></div>
              <Button variant="secondary" icon={<Sparkles className="h-4 w-4" />} loading={building} disabled={changeText.trim().length < 3} onClick={() => build(changeText, edit.rule, edit.isNew)}>Apply with AI</Button>
            </div>
            <TestView k="edit" />
          </>} />}
      </Modal>
    </>
  );
}

function RuleEditor({ c, custOpts, value: r, onChange, header }: {
  c: PolicyCatalog; custOpts: { value: string; label: string }[]; value: PolicyRule; onChange: (r: PolicyRule) => void; header: React.ReactNode;
}) {
  const set = (p: Partial<PolicyRule>) => onChange({ ...r, ...p });
  const setCond = (i: number, p: Partial<PolicyCondition>) => set({ conditions: r.conditions.map((x, j) => (j === i ? { ...x, ...p } : x)) });
  const setAct = (i: number, a: PolicyAction) => set({ actions: r.actions.map((x, j) => (j === i ? a : x)) });
  const aiTypes = ["review", "warning"];
  const actionTypes = Object.entries(c.action_types).filter(([k]) => !r.ai_condition || aiTypes.includes(k));
  return (
    <div className="space-y-4">
      {header}
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Rule name" htmlFor="rn"><Input id="rn" value={r.name} onChange={(e) => set({ name: e.target.value })} placeholder="NWS: 3% with $800 minimum" /></Field>
        <Field label="Applies to" hint="Leave empty for all customers."><MultiSelect options={custOpts} value={r.customer_ids} onChange={(v) => set({ customer_ids: v })} /></Field>
      </div>

      <fieldset className="rounded-md border border-slate-200 p-3">
        <legend className="px-1 text-sm font-medium text-slate-700">When (all must match)</legend>
        <div className="space-y-2">
          {r.conditions.length === 0 && <p className="text-xs text-slate-500">No conditions: every load of the chosen customers.</p>}
          {r.conditions.map((cd, i) => (
            <div key={i} className="flex flex-wrap items-center gap-2">
              <Select aria-label="Field" className="w-56" value={cd.field} onChange={(e) => setCond(i, { field: e.target.value })}>
                {Object.entries(c.condition_fields).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </Select>
              <Select aria-label="Operator" className="w-48" value={cd.op} onChange={(e) => setCond(i, { op: e.target.value })}>
                {Object.entries(c.ops).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </Select>
              {!c.no_value_ops.includes(cd.op) && (
                <Input aria-label="Value" className="w-48" value={Array.isArray(cd.value) ? cd.value.join(", ") : String(cd.value ?? "")}
                  placeholder={cd.field === "email_received_time" ? "14:00" : cd.field === "email_received_day" ? "weekday" : "value"}
                  onChange={(e) => setCond(i, { value: e.target.value })} />
              )}
              <Button size="sm" variant="ghost" aria-label="Remove condition" icon={<X className="h-4 w-4" />} onClick={() => set({ conditions: r.conditions.filter((_, j) => j !== i) })} />
            </div>
          ))}
          <Button size="sm" variant="secondary" icon={<Plus className="h-4 w-4" />} onClick={() => set({ conditions: [...r.conditions, { field: "equipment_type", op: "equals", value: "" }] })}>Add condition</Button>
        </div>
        <div className="mt-3">
          <Field label="AI condition (optional)" htmlFor="aic" hint="A plain-English question the AI answers for each load, for things the fields above cannot express. Such a rule can only send to review or warn.">
            <Textarea id="aic" rows={2} value={r.ai_condition ?? ""} placeholder='e.g. "the email mentions hazardous materials in any wording"'
              onChange={(e) => {
                const v = e.target.value || null;
                set({ ai_condition: v, ...(v ? { stop: false, actions: r.actions.filter((a) => aiTypes.includes(a.type)).length ? r.actions.filter((a) => aiTypes.includes(a.type)) : [defaultAction("review")] } : {}) });
              }} />
          </Field>
        </div>
      </fieldset>

      <fieldset className="rounded-md border border-slate-200 p-3">
        <legend className="px-1 text-sm font-medium text-slate-700">Then (in order)</legend>
        <div className="space-y-2">
          {r.actions.map((a, i) => (
            <div key={i} className="flex flex-wrap items-center gap-2">
              <Select aria-label="Action" className="w-60" value={a.type} onChange={(e) => setAct(i, defaultAction(e.target.value as PolicyAction["type"]))}>
                {actionTypes.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </Select>
              {a.type === "rate" && <>
                <Select aria-label="Adjustment" className="w-36" value={a.op ?? ""} onChange={(e) => setAct(i, { ...a, op: e.target.value })}>
                  {Object.entries(c.rate_ops).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                </Select>
                <Input aria-label="Amount" type="number" step="0.01" className="w-28" value={a.value ?? ""} onChange={(e) => setAct(i, { ...a, value: e.target.value === "" ? null : Number(e.target.value) })} />
              </>}
              {a.type === "rate_round" && <>
                <Select aria-label="Rounding" className="w-44" value={a.mode ?? "down"} onChange={(e) => setAct(i, { ...a, mode: e.target.value })}>
                  {Object.entries(c.round_modes).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                </Select>
                <span className="text-sm text-slate-600">to $</span>
                <Input aria-label="Round to" type="number" min={0.01} step="any" className="w-24" value={a.to ?? ""} onChange={(e) => setAct(i, { ...a, to: e.target.value === "" ? null : Number(e.target.value) })} />
              </>}
              {a.type === "fill" && <>
                <Select aria-label="Field to fill" className="w-52" value={a.field ?? ""} onChange={(e) => setAct(i, { ...a, field: e.target.value, value: /_date$/.test(e.target.value) ? "same_day" : "" })}>
                  {Object.entries(c.fill_fields).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                </Select>
                <span className="text-sm text-slate-600">=</span>
                {/_date$/.test(a.field ?? "") ? (
                  <Select aria-label="Date" className="w-56" value={Object.keys(c.date_tokens).includes(String(a.value)) ? String(a.value) : "same_day"} onChange={(e) => setAct(i, { ...a, value: e.target.value })}>
                    {Object.entries(c.date_tokens).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                  </Select>
                ) : <Input aria-label="Value" className="w-48" value={String(a.value ?? "")} onChange={(e) => setAct(i, { ...a, value: e.target.value })} />}
              </>}
              {a.type === "public" && <>
                <Select aria-label="Show or hide" className="w-24" value={a.show ? "show" : "hide"} onChange={(e) => setAct(i, { ...a, show: e.target.value === "show" })}>
                  <option value="show">show</option><option value="hide">hide</option>
                </Select>
                <Select aria-label="Item" className="w-64" value={a.item ?? ""} onChange={(e) => setAct(i, { ...a, item: e.target.value })}>
                  {Object.entries(c.public_items).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                </Select>
              </>}
              {["note", "review", "warning", "block"].includes(a.type) && (
                <Input aria-label="Text" className="min-w-[16rem] flex-1" value={a.text ?? ""} onChange={(e) => setAct(i, { ...a, text: e.target.value })}
                  placeholder={a.type === "note" ? "Text carriers will see" : "Message staff will see"} />
              )}
              <Button size="sm" variant="ghost" aria-label="Remove action" disabled={r.actions.length === 1} icon={<X className="h-4 w-4" />} onClick={() => set({ actions: r.actions.filter((_, j) => j !== i) })} />
            </div>
          ))}
          <Button size="sm" variant="secondary" icon={<Plus className="h-4 w-4" />} onClick={() => set({ actions: [...r.actions, defaultAction(r.ai_condition ? "review" : "rate")] })}>Add action</Button>
        </div>
      </fieldset>

      <div className="flex flex-wrap gap-6">
        <Toggle checked={r.enabled} onChange={(v) => set({ enabled: v })} label="Rule is on" />
        <Toggle checked={r.stop} disabled={!!r.ai_condition} onChange={(v) => set({ stop: v })} label="Stop here" description="When this rule matches, later rules are not applied to the load." />
      </div>
    </div>
  );
}
