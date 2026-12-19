import { locale, t, who } from "../i18n";
import { Download, ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api, fDateTime, fromLocalInput, fTime, type PeopleData } from "../api";
import { useApp } from "../app";
import { Download as DownloadLink } from "../media";
import { Empty, Field, toastError, Section, useLoad } from "../ui";
import { DateTime, Select } from "../fields";

interface Row { id: number; ts: number; user: string; user_name?: string; ip: string; action: string; target: string; detail: string }
const A: Record<string, string> = {
  setup: t("Initial setup"), login: t("Sign-in"), login_failed: t("Sign-in failed"), logout: t("Sign-out"), live_view: t("Live view opened"), playback: t("Recording viewed"), sd_playback: t("SD recording viewed"), sd_import: t("SD recording imported"), talk: t("Talk"),
  user_created: t("User created"), user_updated: t("User changed"), user_deleted: t("User deleted"), password_reset_link: t("Password link created"), invite_accepted: t("Invitation accepted"), password_changed: t("Password changed"), "2fa_reset": t("Second factor reset"), totp_enabled: t("Authenticator app set up"), totp_disabled: t("Authenticator app removed"), passkey_added: t("Passkey added"), passkey_removed: t("Passkey removed"), recovery_codes_new: t("Recovery codes regenerated"), session_revoked: t("Session ended"),
  group_created: t("Group created"), group_updated: t("Group changed"), group_deleted: t("Group deleted"), camera_created: t("Camera added"), camera_updated: t("Camera changed"), camera_deleted: t("Camera deleted"), camera_action: t("Camera controlled"), camera_setting: t("Camera setting changed"), preset_saved: t("Position saved"), preset_deleted: t("Position deleted"), manual_alarm: t("Alarm triggered"),
  rule_created: t("Alarm rule created"), rule_updated: t("Alarm rule changed"), rule_deleted: t("Alarm rule deleted"), alarm: t("Alarm rule triggered"), armed: t("Armed"), disarmed: t("Disarmed"), settings_changed: t("Settings changed"),
  event_updated: t("Event edited"), event_deleted: t("Event deleted"), events_reviewed: t("Events acknowledged"), export_requested: t("Export requested"), export_approved: t("Export approved"), export_rejected: t("Export rejected"), export_done: t("Export finished"), export_failed: t("Export failed"), export_downloaded: t("Export downloaded"), export_deleted: t("Export deleted"), audit_exported: t("Audit log exported"), backup_downloaded: t("Backup downloaded"), disk_pressure: t("Storage low"), bookmark: t("Bookmark added"), plan_created: t("Site plan created"), plan_updated: t("Site plan changed"), plan_deleted: t("Site plan deleted"), mcp_call: t("AI query"), mcp_denied: t("AI access denied"), mcp_token_created: t("AI key created"), mcp_token_deleted: t("AI key deleted"), metrics_key_created: t("Metrics key created"), metrics_disabled: t("Metrics turned off"), update_started: t("Update started"),
  person_created: t("Known person added"), person_updated: t("Known person changed"), person_deleted: t("Known person deleted"), face_added: t("Face photo added"), face_removed: t("Face photo removed"), faces_approved: t("Face photos approved"), face_recognized: t("Person recognised"),
  user_unlocked: t("Sign-in unblocked"), push_device_removed: t("Push device removed"), enroll_link_created: t("Phone link created"), enroll_link_revoked: t("Phone link revoked"), face_consent: t("Consent confirmed by the person"),
};

// Werkzeuge der KI: gespeichert ist der technische Name (ophanim_…), angezeigt wird der Titel.
const TOOLS: Record<string, string> = {
  get_overview: t("Overview"), list_cameras: t("List cameras"), diagnose_camera: t("Diagnose camera"), search_events: t("Search events"), event_statistics: t("Event statistics"),
  recording_coverage: t("Recording gaps"), storage_report: t("Storage report"), security_check: t("Security check"), list_alarm_rules: t("Alarm rules"), list_users: t("List users"),
  search_audit_log: t("Search audit log"), verify_audit_log: t("Verify audit log"), camera_snapshot: t("Current snapshot"), event_image: t("Event image"), review_event: t("Acknowledge event"),
  set_armed: t("Arm or disarm"), get_camera_settings: t("Read camera settings"), set_camera_setting: t("Change camera setting"), reboot_camera: t("Restart camera"), move_to_preset: t("Move to preset"),
};
// Einstellungen: gespeichert als schluessel=wert, angezeigt mit der Beschriftung aus System.
const SETTINGS: Record<string, string> = {
  org_name: t("Company"), timezone: t("Time zone"), language: t("Language"), require_2fa: t("Second factor"), session_idle_minutes: t("Sign out after inactivity"),
  session_max_hours: t("Sign in again after at most"), four_eyes_export: t("Two-person approval"), export_days: t("Delete finished exports after"), export_quota_gb: t("Export space per user"),
  max_disk_percent: t("Delete oldest recordings at"), audit_days: t("Keep audit log for"), arm_schedule: t("Arming"), smtp_host: t("Mail server"), smtp_port: t("Port"),
  smtp_security: t("Encryption"), smtp_user: t("User"), smtp_password: t("Password"), smtp_from: t("Sender"), webhook_url: t("Webhook"), key_saved: t("I have backed up secret.key separately"), mcp_enabled: t("MCP access"), faces_enabled: t("Face recognition"),
};
// Bekannte Personen stehen im Protokoll nur mit Nummer ("person #12"). Administratoren sehen den heutigen Namen dazu,
// alle anderen und gelöschte Personen bleiben bei der Nummer. Einträge von vor dem Anlegen gehören zu einer früheren
// Person mit derselben Nummer und bekommen keinen Namen.
type Names = Record<number, { name: string; since: number }>;
// Nur Einträge über Personen. Andere Ziele (Kameras, Gruppen) wählen Benutzer selbst, "Person #2" darf dort keinen Namen zeigen.
const PERSON_ACTION = /^(person_|faces?_|enroll_link_)/;
const REF = /^person #(\d+)/i; // im Detail auch übersetzt: "Person #12"
const people = (r: Row, s: string, names: Names, inDetail = false) => {
  // Das Ziel ist genau "person #12". Bei face_recognized ist das Ziel die Kamera, die Person steht vorn im Detail.
  const m = PERSON_ACTION.test(r.action) && inDetail === (r.action === "face_recognized") ? REF.exec(s) : null;
  if (!m || (!inDetail && m[0] !== s)) return s;
  const p = names[+m[1]];
  return (p && r.ts >= p.since - 1 ? p.name : t("Person #{id}", { id: m[1] })) + s.slice(m[0].length);
};
const target = (r: Row, names: Names) => (r.action.startsWith("mcp_") && r.target.startsWith("ophanim_") ? TOOLS[r.target.slice(8)] ?? r.target : people(r, r.target, names));
/** Ein Wert eines KI-Aufrufs, so wie ein Mensch ihn liest: camera_id 4 wird "Tor Nord", event_id 12 wird "Ereignis 12". */
const arg = (k: string, v: string, cams: Record<number, string>) => {
  if (k === "camera_id") return cams[+v] ?? t("Camera {id}", { id: v });
  if (k === "event_id") return t("Event {id}", { id: v });
  if (k === "preset_id") return t("Position {id}", { id: v });
  if (k === "hours") return t("{n} h", { n: (+v).toLocaleString(locale()) });
  if (k === "armed") return v === "True" || v === "true" ? t("Armed") : t("Disarmed");
  return `${k} ${v}`;
};
/** Werte der KI-Aufrufe: alt als JSON ({"camera_id": 4}), neu als Text (camera_id 4, hours 24). {} entfällt. */
const args = (raw: string, cams: Record<number, string>) => {
  let pairs: [string, string][];
  try {
    const o = JSON.parse(raw);
    if (!o || typeof o !== "object" || Array.isArray(o)) return raw;
    pairs = Object.entries(o).map(([k, v]) => [k, typeof v === "object" ? JSON.stringify(v) : String(v)]);
  } catch {
    pairs = raw.split(/, (?=[a-z_]+ )/).map((p) => { const i = p.indexOf(" "); return [p.slice(0, i), p.slice(i + 1)] as [string, string]; });
    if (pairs.some(([k]) => !/^[a-z_]+$/.test(k))) return raw;
  }
  return pairs.map(([k, v]) => arg(k, v, cams)).join(", ");
};
/** Wer es war: der Name aus dem Benutzerkonto, darunter der Benutzername. Ophanim selbst und der Handy-Link ohne Benutzername. */
const actor = (r: Row) => {
  if (r.user === "system") return { name: "Ophanim", login: "" };
  if (r.user === "enroll-link") return { name: t("Phone link"), login: "" };
  if (r.user.startsWith("KI:")) return { name: who(r.user), login: "" };
  return { name: r.user_name || r.user, login: r.user_name && r.user_name !== r.user ? r.user : "" };
};
// "event 48213" aus Erkennung und Alarm: Die Nummer sagt niemandem etwas, die Uhrzeit schon. Der Eintrag entsteht, wenn es passiert.
const EVENT_REF = /\b(event|Ereignis) (\d+)\b/;
const eventTime = (r: Row, s: string) => (r.action === "face_recognized" || r.action === "alarm"
  ? s.replace(EVENT_REF, () => t("event at {time}", { time: fTime(r.ts, false) }))
  : s);
const detail = (r: Row, cams: Record<number, string>, names: Names) => {
  const d = eventTime(r, r.detail);
  if (r.action === "settings_changed" && /^[a-z0-9_]+=/.test(d)) {
    return d.split(/, (?=[a-z0-9_]+=)/).map((p) => {
      const i = p.indexOf("="), k = p.slice(0, i), v = p.slice(i + 1);
      const name = SETTINGS[k] ?? k;
      if (v === "True" || v === "False") return `${name}: ${v === "True" ? t("On") : t("Off")}`;
      // Zeitpläne und Listen sind als Text nicht lesbar, es reicht, dass sie geändert wurden.
      return /^[[{]/.test(v) ? name : `${name}: ${v}`;
    }).join("; ");
  }
  if (r.action === "mcp_call") {
    const m = d.match(/^(.*\.)\s+(\{.*\}|[a-z_]+ .*)$/s);
    if (m) { const a = args(m[2], cams); return a ? `${m[1]} ${a}` : m[1]; }
  }
  // Ältere Einträge beginnen klein ("second factor").
  return /^(second factor|zweiter Faktor)$/.test(d) ? d[0].toUpperCase() + d.slice(1) : r.action === "face_recognized" ? people(r, d, names, true) : d;
};

export default function AuditPage() {
  // Namen der Kameras für die Angaben der KI-Aufrufe. Ohne Zugriff bleibt es bei "Kamera 4".
  const { data: camList } = useLoad<{ id: number; name: string }[]>("/cameras");
  const cams = Object.fromEntries((camList ?? []).map((c) => [c.id, c.name]));
  // Namen bekannter Personen nur für Administratoren. Prüfer fragen gar nicht erst.
  const { me } = useApp();
  const { data: ppl } = useLoad<PeopleData>(me.role === "admin" ? "/people" : null);
  const names: Names = Object.fromEntries((ppl?.people ?? []).map((p) => [p.id, { name: p.name, since: p.created_at }]));
  const [f, set] = useState({ user: "", action: "", from: "", to: "" });
  const [rows, setRows] = useState<Row[] | null>(null);
  const [more, setMore] = useState(false);
  const filtered = !!(f.user || f.action || f.from || f.to);
  const [check, setCheck] = useState<{ ok: boolean; count: number; broken_at: number | null; reason?: string } | null>(null);
  const q = useCallback((extra = "") => {
    const p = new URLSearchParams();
    if (f.user) p.set("user", f.user);
    if (f.action) p.set("action", f.action);
    if (f.from) p.set("start", String(fromLocalInput(f.from)));
    if (f.to) p.set("end", String(fromLocalInput(f.to)));
    return `${p}${extra}`;
  }, [f]);
  const load = useCallback(async (before = 0) => {
    try { const r = await api<Row[]>(`/audit?${q(before ? `&before=${before}` : "")}`); setRows((l) => (before ? [...(l ?? []), ...r] : r)); setMore(r.length === 100); } catch (e) { toastError(e); }
  }, [q]);
  useEffect(() => { const timer = setTimeout(load, 250); return () => clearTimeout(timer); }, [load]);
  return (
    <div className="page-in">
      <div className="page-head"><h1>{t("Audit log")}</h1><div className="row">
        <button className="btn" title={t("Checks that no entry was changed or deleted after it was written.")} onClick={() => api("/audit/verify").then(setCheck).catch(toastError)}><ShieldCheck size={18} />{t("Check log for tampering")}</button>
        <DownloadLink className="btn" path={`/audit.csv?${q()}`}><Download size={17} />{t("Download CSV")}</DownloadLink></div></div>
      {check && <div className={`note ${check.ok ? "" : "bad"}`}>{check.ok ? t("All {n} entries are unchanged.", { n: check.count.toLocaleString(locale()) }) : check.reason === "truncated" ? t("Entries are missing at the end of the audit log. Someone deleted the newest ones.") : check.reason === "head" ? t("The recorded state of the audit log was changed.") : t("The hash chain breaks at entry {id}. The entry was changed after it was written.", { id: check.broken_at ?? "" })}</div>}
      <Section><div className="cols">
        <Field label={t("Username")}><input className="input" autoCapitalize="none" spellCheck={false} value={f.user} onChange={(e) => set({ ...f, user: e.target.value.trim() })} /></Field>
        <Field label={t("Action")}><Select label={t("Action")} value={f.action} onChange={(v) => set({ ...f, action: v })} options={[{ value: "", label: t("All") }, ...Object.entries(A).sort((a, b) => a[1].localeCompare(b[1], locale())).map(([k, v]) => ({ value: k, label: v }))]} /></Field>
        <Field label={t("From")}><DateTime label={t("From")} clearable placeholder={t("Any time")} value={f.from} onChange={(v) => set({ ...f, from: v })} /></Field>
        <Field label={t("To")}><DateTime label={t("To")} clearable placeholder={t("Until now")} emptyTime="23:59:59" value={f.to} onChange={(v) => set({ ...f, to: v })} /></Field>
      </div></Section>
      <Section flush>
      {rows && !rows.length ? <Empty title={t("No entries found")}>{filtered && <button className="btn" onClick={() => set({ user: "", action: "", from: "", to: "" })}>{t("Clear filters")}</button>}</Empty> : <div className="scroll-x"><table className="list audit"><thead><tr><th>{t("Time")}</th><th>{t("User")}</th><th>{t("Action")}</th><th>{t("Target")}</th><th className="opt">{t("Details")}</th></tr></thead><tbody>{rows?.map((r) => (
        <tr key={r.id}><td className="num nowrap">{fDateTime(r.ts)}</td><td className="nowrap">{(({ name, login }) => <><span title={login || undefined}>{name}</span><div className="muted small">{[login, r.ip].filter(Boolean).join(", ")}</div></>)(actor(r))}</td><td>{A[r.action] ?? r.action}</td><td>{target(r, names)}</td><td className="opt detail">{detail(r, cams, names)}</td></tr>))}</tbody></table></div>}
      </Section>
      {more && rows && <div className="row" style={{ justifyContent: "center" }}><button className="btn" onClick={() => load(rows.at(-1)!.id)}>{t("Load older")}</button></div>}
    </div>
  );
}
