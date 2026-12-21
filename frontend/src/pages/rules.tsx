import { Plus } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, apiPath, fWeekday, labelName, LABELS, type Camera, type CameraFull, type Ev, type Sched, type UserRow } from "../api";
import { useApp, useMessages } from "../app";
import { Hit } from "./events";
import { ask, Chips, Dialog, Empty, NumberUnit, Row, SaveBar, ScheduleEdit, Section, toast, useBusy, useDraft, useLoad } from "../ui";
import { Select } from "../fields";
import { locale, plural, t } from "../i18n";

interface Rule { id: number; name: string; enabled: boolean; camera_ids: number[]; labels: string[]; zone: string; schedule: Sched[]; only_armed: boolean; cooldown: number; user_ids: number[]; actions: Record<string, any>; people?: "" | "known" | "unknown" }
const blank: Rule = { id: 0, name: "", enabled: true, camera_ids: [], labels: ["person"], zone: "", schedule: [], only_armed: true, cooldown: 60, user_ids: [], actions: { push: true }, people: "" };
/** Der Filter nach Personen gilt nur, wenn die Regel auf Personen reagiert. */
const forPeople = (labels: string[]) => !labels.length || labels.includes("person");
const PEOPLE = { "": t("All people"), known: t("Only known people"), unknown: t("Only unknown people") } as const;
function trigger(r: Rule) {
  const p = forPeople(r.labels) ? r.people || "" : "";
  if (!r.labels.length) return p ? (p === "known" ? t("Any event, known people only") : t("Any event, unknown people only")) : t("Any event");
  return r.labels.map((l) => (l === "person" && p ? (p === "known" ? t("Person (known only)") : t("Person (unknown only)")) : labelName(l))).join(", ");
}
const ACTIONS: [string, string][] = [["push", t("Push")], ["email", t("Email")], ["webhook", t("Webhook")], ["siren", t("Siren")], ["spotlight", t("Spotlight")], ["lock", t("Keep event")], ["preset", t("Position")]];
// Was jede Kamera melden kann: Personen, Fahrzeuge und Tiere erkennt die Server-KI an jeder Kamera, Bewegung, Ausfall und
// Alarm von Hand gibt es immer. Den Rest nur, wenn die Kamera ihn selbst erkennt (cam.info).
const ALWAYS = ["person", "vehicle", "animal", "motion", "offline", "alarm"];
const CAM_AI: Record<string, string> = { people: "person", person: "person", vehicle: "vehicle", dog_cat: "animal", pet: "animal", animal: "animal", face: "face", package: "package", cry: "cry" };
const camLabels = (c: Camera) => [...(c.info?.ai_types ?? []).map((x) => CAM_AI[x]).filter(Boolean), ...(/doorbell/i.test(c.info?.model ?? "") ? ["visitor"] : [])];

interface Conf { arm_schedule: Sched[]; webhook_url: string }

export default function RulesPage() {
  const { cams } = useApp();
  const { data, reload } = useLoad<Rule[]>("/rules");
  const { data: users } = useLoad<UserRow[]>("/users");
  const { data: conf, reload: reloadConf } = useLoad<Conf>("/settings");
  const [edit, setEdit] = useState<Rule | null>(null);
  return (
    <div className="page-in narrow">
      <div className="page-head"><h1>{t("Alarm rules")}</h1><button className="btn primary" onClick={() => setEdit(blank)}><Plus size={18} />{t("Add rule")}</button></div>
      {conf && <ArmSchedule value={conf.arm_schedule} onSaved={reloadConf} />}
      <Section flush title={t("Rules")}>
      {data && !data.length && <Empty title={t("No rules yet")}><button className="btn primary" onClick={() => setEdit(blank)}><Plus size={18} />{t("Add first rule")}</button></Empty>}
      {!!data?.length && <div className="scroll-x"><table className="list"><thead><tr><th>{t("Rule")}</th><th>{t("Trigger")}</th><th className="opt">{t("Cameras")}</th><th>{t("Actions")}</th></tr></thead><tbody>{data.map((r) => (
        <tr key={r.id} className="click" tabIndex={0} onClick={() => setEdit(r)} onKeyDown={(e) => e.key === "Enter" && setEdit(r)}>
          <td><b>{r.name}</b><div className="row" style={{ gap: 4 }}>{!r.enabled && <span className="tag">{t("Off")}</span>}{r.only_armed && <span className="tag blue">{t("Only when armed")}</span>}</div></td>
          <td>{trigger(r)}</td><td className="opt">{r.camera_ids.map((i) => cams.find((c) => c.id === i)?.name).filter(Boolean).join(", ") || t("Any camera")}</td>
          <td>{ACTIONS.filter(([k]) => r.actions[k]).map(([, l]) => l).join(", ")}</td></tr>))}</tbody></table></div>}
      </Section>
      {edit && <RuleDialog r={edit} users={users ?? []} webhook={conf ? conf.webhook_url : null} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); }} />}
    </div>
  );
}

/** Zeitplan fürs Scharfschalten. Er gehört zu den Regeln, weil er entscheidet, ob „Nur wenn scharf“ auslöst. */
function ArmSchedule({ value, onSaved }: { value: Sched[]; onSaved: () => Promise<void> }) {
  const { f, set, dirty, reset } = useDraft(value);
  const [busy, run] = useBusy();
  const { data: ov, reload } = useLoad<{ armed: boolean }>("/overview", 60000);
  useMessages((m) => { if (m.type === "armed") reload(); });
  return (
    <form onSubmit={(e) => { e.preventDefault(); run(async () => { await api("/settings", "PUT", { arm_schedule: f }); await Promise.all([onSaved(), reload()]); toast(t("Arming schedule saved.")); }); }}>
      <Section title={t("Arm automatically")} about={t("At these times the system is armed. Rules with “Only when armed” trigger only then.")}
        action={ov && <span className="state"><i className={`lamp ${ov.armed ? "ok" : ""}`} />{ov.armed ? t("Armed now") : t("Disarmed now")}</span>}>
        <ScheduleEdit value={f} onChange={set} empty={t("No schedule. Arm manually in the live view.")} />
      </Section>
      <SaveBar dirty={dirty} busy={busy} onReset={reset} label={t("Save schedule")} />
    </form>
  );
}

function RuleDialog({ r, users, webhook, onClose, onSaved }: { r: Rule; users: UserRow[]; webhook: string | null; onClose: () => void; onSaved: () => void }) {
  const { cams } = useApp();
  const [f, set] = useState<Rule>({ ...r, people: r.people ?? "" });
  const [busy, run] = useBusy();
  const personRule = forPeople(f.labels);
  const act = (k: string, v: any) => set({ ...f, actions: { ...f.actions, [k]: v } });
  const people = f.actions.push || f.actions.email;
  const [pre, setPre] = useState<{ count: number; per_day: number[]; recent: Ev[] } | null>(null);
  const key = JSON.stringify([f.labels, f.camera_ids, f.zone, f.schedule, f.cooldown, personRule && f.people]);
  // Ohne Personen in der Regel bleibt kein Filter nach Personen hängen.
  const body = () => { const { id, ...b } = f; return { ...b, people: personRule ? b.people ?? "" : "" }; };
  useEffect(() => {
    const timer = setTimeout(() => { const b = body(); api("/rules/preview", "POST", { ...b, name: b.name || "Vorschau" }).then(setPre).catch(() => setPre(null)); }, 350);
    return () => clearTimeout(timer);
  }, [key]);
  // Zonen stehen an der Kamera selbst, so wie sie die Kameraseite lädt.
  const [full, setFull] = useState<Record<number, CameraFull>>({});
  useEffect(() => {
    Promise.all(cams.map((c) => api<CameraFull>(apiPath`/cameras/${c.id}`).catch(() => null)))
      .then((l) => setFull(Object.fromEntries(l.filter((x): x is CameraFull => !!x).map((x) => [x.id, x]))));
  }, [cams]);
  const chosen = f.camera_ids.length ? cams.filter((c) => f.camera_ids.includes(c.id)) : cams;
  // Positionen gehören zu genau einer Kamera. Dieselbe Nummer bedeutet an einer anderen Kamera etwas anderes.
  const one = f.camera_ids.length === 1 ? cams.find((c) => c.id === f.camera_ids[0]) : undefined;
  const { data: st } = useLoad<{ presets?: { id: number; name: string }[] }>(one?.info?.ptz ? apiPath`/cameras/${one.id}/state` : null);
  const [more, setMore] = useState(false);
  // Nur Arten, die die gewählten Kameras melden können. Was schon in der Regel steht, bleibt immer sichtbar.
  const can = new Set([...ALWAYS, ...chosen.flatMap(camLabels), ...f.labels]);
  const rest = Object.keys(LABELS).filter((l) => !can.has(l)), hidden = rest.length > 0;
  const shown = [...Object.keys(LABELS).filter((l) => can.has(l)), ...(more ? rest : [])];
  const zones = [...new Set(chosen.flatMap((c) => (full[c.id]?.zones ?? []).filter((z) => z.mode === "include").map((z) => z.name)))];
  // Ein gespeicherter Name, den es an keiner der Kameras mehr gibt, bleibt wählbar, ist aber als solcher erkennbar.
  const lost = !!f.zone && !zones.includes(f.zone);
  const zoneOpts = [{ value: "", label: t("All zones") }, ...zones.map((z) => ({ value: z, label: z })), ...(lost ? [{ value: f.zone, label: Object.keys(full).length ? t("{name} (not found)", { name: f.zone }) : f.zone }] : [])];
  const preset: number | undefined = typeof f.actions.preset === "number" ? f.actions.preset : undefined;
  const presets = st?.presets ?? [];
  const presetOpts = [{ value: -1, label: t("Don't move") }, ...presets.map((p) => ({ value: p.id, label: p.name || t("Position {id}", { id: p.id }) })), ...(preset !== undefined && !presets.some((p) => p.id === preset) ? [{ value: preset, label: t("Position {id}", { id: preset }) }] : [])];
  const ptz = cams.some((c) => c.info?.ptz);
  const now = Date.now() / 1000;
  const ACTS = ["push", "email", "webhook", "lock", "siren", "spotlight"] as const;
  const ACT_LABEL: Record<string, string> = { push: t("Push"), email: t("Email with image"), webhook: t("Webhook"), lock: t("Keep event"), siren: t("Siren"), spotlight: t("Spotlight") };
  return (
    <Dialog wide title={r.id ? t("Edit rule") : t("Add rule")} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); run(async () => { await api(f.id ? apiPath`/rules/${f.id}` : "/rules", f.id ? "PUT" : "POST", body()); toast(t("Rule saved.")); onSaved(); }); }}>
        <div className="settings">
          <Row label={t("Name")}><input className="input" required maxLength={120} value={f.name} onChange={(e) => set({ ...f, name: e.target.value })} /></Row>
          <Row label={t("Active")}><input type="checkbox" className="switch" role="switch" checked={f.enabled} onChange={(e) => set({ ...f, enabled: e.target.checked })} /></Row>
          <Row label={t("Only when armed")} hint={<><span className="line">{t("Armed by the schedule above or by hand in the live view.")}</span><span className="line">{t("Camera outages and manual alarms always send notifications.")}</span></>}><input type="checkbox" className="switch" role="switch" checked={f.only_armed} onChange={(e) => set({ ...f, only_armed: e.target.checked })} /></Row>
        </div>
        <h3 className="dlg-group">{t("If")}</h3>
        <div className="settings">
          <Row as="div" wide label={t("Cameras")}><Chips label={t("Cameras")} allLabel={t("All")} value={f.camera_ids} options={cams.map((c) => ({ value: c.id, label: c.name }))} onChange={(v) => set({ ...f, camera_ids: v })} /></Row>
          <Row as="div" wide label={t("Event")} hint={more ? t("Not every camera detects all of these.") : undefined}>
            <div className="stack tight">
              <Chips label={t("Event")} value={f.labels} options={shown.map((l) => ({ value: l, label: labelName(l) }))} onChange={(v) => set({ ...f, labels: v })} />
              {(hidden || more) && <button type="button" className="link" aria-expanded={more} onClick={() => setMore(!more)}>{more ? t("Fewer event types") : t("More event types")}</button>}
            </div>
          </Row>
          {personRule && <Row label={t("People")} hint={f.people ? t("Waits for face recognition, a few seconds after the person appears.") : undefined}>
            <Select<NonNullable<Rule["people"]>> id="rule-people" label={t("People")} value={f.people ?? ""} onChange={(v) => set({ ...f, people: v })} options={(Object.keys(PEOPLE) as (keyof typeof PEOPLE)[]).map((k) => ({ value: k, label: PEOPLE[k] }))} />
          </Row>}
          <Row label={t("Zone")} hint={zones.length ? undefined : t("The selected cameras have no zones. Draw them on the camera page.")}>
            <Select<string> id="rule-zone" label={t("Zone")} value={f.zone} onChange={(v) => set({ ...f, zone: v })} options={zoneOpts} />
          </Row>
          <Row label={t("Repeat no sooner than")}><NumberUnit label={t("Wait time")} unit={t("seconds")} min={0} value={f.cooldown} onChange={(v) => set({ ...f, cooldown: v })} /></Row>
          <Row as="div" wide label={t("Schedule")}><ScheduleEdit value={f.schedule} onChange={(v) => set({ ...f, schedule: v })} empty={t("Without a schedule, the rule always applies.")} /></Row>
        </div>
        {pre && <div className="subbox"><div className="row between"><b>{pre.count === 0 ? t("Would not have triggered in the last 7 days") : plural(pre.count, "Would have triggered once in the last 7 days", "Would have triggered {n} times in the last 7 days")}</b>{pre.count > 70 && <span className="tag yellow">{t("very often")}</span>}</div>
          {pre.count > 0 && <div className="barwrap">
            <div className="bars" role="img" aria-label={t("Triggers per day: {list}", { list: pre.per_day.join(", ") })}>{pre.per_day.map((n, i) => <i key={i} title={`${fWeekday(now - (6 - i) * 86400)}: ${n.toLocaleString(locale())}`} style={{ height: `${(n / Math.max(...pre.per_day, 1)) * 100}%` }} />)}</div>
            <div className="bar-days" aria-hidden="true">{pre.per_day.map((_, i) => <span key={i}>{fWeekday(now - (6 - i) * 86400)}</span>)}</div>
          </div>}
          {!!pre.recent.length && <div className="hits rule-hits">{pre.recent.slice(0, 5).map((e) => <Hit key={e.id} e={e} date onClick={() => {}} />)}</div>}</div>}
        <h3 className="dlg-group">{t("Then")}</h3>
        <div className="settings">
          <Row as="div" wide label={t("Actions")} hint={f.actions.webhook && webhook === "" ? <span className="line warn">{t("No webhook address yet.")} <Link to="/admin/system/settings">{t("Add it under System.")}</Link></span> : undefined}><Chips label={t("Actions")} value={ACTS.filter((k) => f.actions[k])} options={ACTS.map((k) => ({ value: k, label: ACT_LABEL[k] }))}
            onChange={(v) => set({ ...f, actions: { ...f.actions, ...Object.fromEntries(ACTS.map((k) => [k, v.includes(k)])) } })} /></Row>
          {f.actions.siren && <Row label={t("Siren")}><NumberUnit label={t("Siren")} unit={t("seconds")} min={5} max={120} value={f.actions.siren_seconds ?? 10} onChange={(v) => act("siren_seconds", v)} /></Row>}
          {f.actions.spotlight && <Row label={t("Spotlight")}><NumberUnit label={t("Spotlight")} unit={t("seconds")} min={5} max={600} value={f.actions.spotlight_seconds ?? 60} onChange={(v) => act("spotlight_seconds", v)} /></Row>}
          {one?.info?.ptz || preset !== undefined ? <Row label={t("Move to position")} hint={!one?.info?.ptz ? (one ? t("This camera cannot pan.") : t("Choose exactly one camera to move to a position.")) : st && !presets.length ? t("No saved positions. Save them in the live view.") : undefined}>
            <Select<number> id="rule-preset" label={t("Move to position")} value={preset ?? -1} onChange={(v) => act("preset", v < 0 ? undefined : v)} options={presetOpts} />
          </Row> : !one && ptz && <Row as="div" label={t("Move to position")} hint={t("Choose exactly one camera to move to a position.")}><span /></Row>}
          {people && <Row as="div" wide label={t("Recipients")} hint={t("Only users who can view the camera live receive the message.")}><Chips label={t("Recipients")} value={f.user_ids} options={users.map((u) => ({ value: u.id, label: u.display_name || u.username }))} onChange={(v) => set({ ...f, user_ids: v })} /></Row>}
        </div>
        <div className="dlg-foot">
          {!!r.id && <button type="button" className="btn danger" style={{ marginRight: "auto" }} onClick={async () => (await ask(t("Delete rule?"), t("“{name}” will no longer trigger.", { name: r.name }), t("Delete rule"))) && run(async () => { await api(apiPath`/rules/${r.id}`, "DELETE"); onSaved(); })}>{t("Delete")}</button>}
          <button type="button" className="btn" onClick={onClose}>{t("Cancel")}</button>
          <button className="btn primary" disabled={busy}>{t("Save rule")}</button>
        </div>
      </form>
    </Dialog>
  );
}
