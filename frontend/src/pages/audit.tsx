import { locale, t, who } from "../i18n";
import { Download, ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api, fDateTime, fromLocalInput } from "../api";
import { Download as DownloadLink } from "../media";
import { Empty, Field, toastError, Section } from "../ui";
import { DateTime, Select } from "../fields";

interface Row { id: number; ts: number; user: string; ip: string; action: string; target: string; detail: string }
const A: Record<string, string> = {
  setup: t("Initial setup"), login: t("Sign-in"), login_failed: t("Sign-in failed"), logout: t("Sign-out"), live_view: t("Live view opened"), playback: t("Recording viewed"), sd_playback: t("SD recording viewed"), sd_import: t("SD recording imported"), talk: t("Talk"),
  user_created: t("User created"), user_updated: t("User changed"), user_deleted: t("User deleted"), password_reset_link: t("Password link created"), invite_accepted: t("Invitation accepted"), password_changed: t("Password changed"), "2fa_reset": t("Second factor reset"), totp_enabled: t("Authenticator app set up"), totp_disabled: t("Authenticator app removed"), passkey_added: t("Passkey added"), passkey_removed: t("Passkey removed"), recovery_codes_new: t("Recovery codes regenerated"), session_revoked: t("Session ended"),
  group_created: t("Group created"), group_updated: t("Group changed"), group_deleted: t("Group deleted"), camera_created: t("Camera added"), camera_updated: t("Camera changed"), camera_deleted: t("Camera deleted"), camera_action: t("Camera controlled"), camera_setting: t("Camera setting changed"), preset_saved: t("Position saved"), preset_deleted: t("Position deleted"), manual_alarm: t("Alarm triggered"),
  rule_created: t("Alarm rule created"), rule_updated: t("Alarm rule changed"), rule_deleted: t("Alarm rule deleted"), alarm: t("Alarm rule triggered"), armed: t("Armed"), disarmed: t("Disarmed"), settings_changed: t("Settings changed"),
  event_updated: t("Event edited"), events_reviewed: t("Events acknowledged"), export_requested: t("Export requested"), export_approved: t("Export approved"), export_rejected: t("Export rejected"), export_done: t("Export finished"), export_failed: t("Export failed"), export_downloaded: t("Export downloaded"), export_deleted: t("Export deleted"), audit_exported: t("Audit log exported"), backup_downloaded: t("Backup downloaded"), disk_pressure: t("Storage low"), bookmark: t("Bookmark added"), plan_created: t("Site plan created"), plan_updated: t("Site plan changed"), plan_deleted: t("Site plan deleted"), mcp_call: t("AI query"), mcp_denied: t("AI access denied"), mcp_token_created: t("AI key created"), mcp_token_deleted: t("AI key deleted"), metrics_key_created: t("Metrics key created"), metrics_disabled: t("Metrics turned off"), update_started: t("Update started"),
};

export default function AuditPage() {
  const [f, set] = useState({ user: "", action: "", from: "", to: "" });
  const [rows, setRows] = useState<Row[] | null>(null);
  const [more, setMore] = useState(false);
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
        <button className="btn" onClick={() => api("/audit/verify").then(setCheck).catch(toastError)}><ShieldCheck size={18} />{t("Check integrity")}</button>
        <DownloadLink className="btn" path={`/audit.csv?${q()}`}><Download size={17} />{t("As CSV")}</DownloadLink></div></div>
      {check && <div className={`note ${check.ok ? "" : "bad"}`}>{check.ok ? t("All {n} entries are unchanged.", { n: check.count.toLocaleString(locale()) }) : check.reason === "truncated" ? t("Entries are missing at the end of the audit log. Someone deleted the newest ones.") : check.reason === "head" ? t("The recorded state of the audit log was changed.") : t("The hash chain breaks at entry {id}. The entry was changed after it was written.", { id: check.broken_at ?? "" })}</div>}
      <Section><div className="cols">
        <Field label={t("User")}><input className="input" value={f.user} onChange={(e) => set({ ...f, user: e.target.value.trim() })} /></Field>
        <Field label={t("Action")}><Select label={t("Action")} value={f.action} onChange={(v) => set({ ...f, action: v })} options={[{ value: "", label: t("All") }, ...Object.entries(A).sort((a, b) => a[1].localeCompare(b[1], locale())).map(([k, v]) => ({ value: k, label: v }))]} /></Field>
        <Field label={t("From")}><DateTime label={t("From")} clearable value={f.from} onChange={(v) => set({ ...f, from: v })} /></Field>
        <Field label={t("To")}><DateTime label={t("To")} clearable emptyTime="23:59:59" value={f.to} onChange={(v) => set({ ...f, to: v })} /></Field>
      </div></Section>
      <Section flush>
      {rows && !rows.length ? <Empty title={t("No entries found")} /> : <div className="scroll-x"><table className="list"><thead><tr><th>{t("Time")}</th><th>{t("User")}</th><th>{t("Action")}</th><th>{t("Target")}</th><th className="opt">{t("Details")}</th></tr></thead><tbody>{rows?.map((r) => (
        <tr key={r.id}><td className="num small" style={{ whiteSpace: "nowrap" }}>{fDateTime(r.ts)}</td><td>{who(r.user)}<div className="muted small">{r.ip}</div></td><td>{A[r.action] ?? r.action}</td><td>{r.target}</td><td className="opt small" style={{ overflowWrap: "anywhere" }}>{r.detail}</td></tr>))}</tbody></table></div>}
      </Section>
      {more && rows && <div className="row" style={{ justifyContent: "center" }}><button className="btn" onClick={() => load(rows.at(-1)!.id)}>{t("Load older")}</button></div>}
    </div>
  );
}
