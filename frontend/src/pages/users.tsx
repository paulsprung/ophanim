import { Link } from "react-router-dom";
import { ChevronDown, Copy, Plus, X } from "lucide-react";
import { useState } from "react";
import { api, apiPath, fDateTime, fromLocalInput, toLocalInput, type Grant, type Group, type Perm, type UserRow } from "../api";
import { useApp } from "../app";
import { ask, Chips, Dialog, Empty, NumberUnit, Row, Section, toast, useBusy, useLoad } from "../ui";
import { DateTime, Select } from "../fields";
import { plural, t } from "../i18n";

const ROLE = { admin: t("Administrator"), auditor: t("Privacy / audit"), user: t("User") } as const;
const ROLE_HINT = { admin: t("Sees and changes everything."), auditor: t("Sees only the audit log. Camera images require separate access."), user: t("Sees only camera groups they have access to.") } as const;
// Schlüssel, Anzeigename, Rechte. Der Schlüssel dient zum Wiederfinden der gewählten Vorlage.
const PRESETS: [string, string, Perm[]][] = [
  ["live", t("Live only"), ["live"]],
  ["reception", t("Reception"), ["live", "playback"]],
  ["guard", t("Security guard"), ["live", "playback", "ptz", "control", "arm", "talk", "review"]],
  ["management", t("Management"), ["live", "playback", "export", "approve", "ptz", "control", "arm", "review"]],
  ["technician", t("Technician"), ["live", "ptz", "control", "configure"]],
];
const blank: Omit<UserRow, "id"> = { username: "", display_name: "", email: "", role: "user", enabled: true, expires_at: null, last_login: null, totp: false, passkeys: 0, pending: true, locked: false, grants: [] };

export default function UsersPage() {
  const { cams } = useApp();
  const { data, reload } = useLoad<UserRow[]>("/users");
  const { data: groups } = useLoad<Group[]>("/groups");
  const [edit, setEdit] = useState<UserRow | null>(null);
  const [link, setLink] = useState("");
  return (
    <div className="page-in narrow">
      <div className="page-head"><h1>{t("Users")}</h1><button className="btn primary" onClick={() => setEdit({ id: 0, ...blank })}><Plus size={18} />{t("Add user")}</button></div>
      <Section flush><div className="scroll-x"><table className="list">
        <thead><tr><th>{t("Name")}</th><th>{t("Role")}</th><th className="opt">{t("Camera access")}</th><th className="opt">{t("Second factor")}</th><th className="opt">{t("Last sign-in")}</th></tr></thead>
        <tbody>{data?.map((u) => (
          <tr key={u.id} className="click" tabIndex={0} onClick={() => setEdit(u)} onKeyDown={(e) => e.key === "Enter" && setEdit(u)}>
            <td><b>{u.display_name || u.username}</b><div className="muted small">{u.username}</div></td>
            <td>{ROLE[u.role]}<div className="row" style={{ gap: 4 }}>{!u.enabled && <span className="tag red">{t("Disabled")}</span>}{u.locked && <span className="tag red">{t("Too many failed attempts")}</span>}{u.pending && <span className="tag yellow">{t("Invited")}</span>}{u.expires_at && u.expires_at < Date.now() / 1000 && <span className="tag red">{t("Expired")}</span>}</div></td>
            <td className="opt">{u.role === "admin" ? t("All cameras") : u.grants.map((g) => groups?.find((x) => x.id === g.group_id)?.name).filter(Boolean).join(", ") || t("None")}</td>
            <td className="opt">{[u.totp && t("App"), u.passkeys && plural(u.passkeys, "{n} passkey", "{n} passkeys")].filter(Boolean).join(", ") || <span className="tag yellow">{t("Missing")}</span>}</td>
            <td className="opt num nowrap">{u.last_login ? fDateTime(u.last_login, { seconds: false }) : t("Never")}</td>
          </tr>))}</tbody>
      </table></div></Section>
      {/* Die Gegenrichtung zur Spalte „Kamerazugriff“: wer welche Gruppe sieht. Angelegt werden Gruppen unter Kameras. */}
      {!!groups?.length && data && <Section flush title={t("Camera groups")} about={<>{t("Cameras and groups are set up under Cameras.")} <Link to="/admin/cameras">{t("Go to cameras")}</Link></>}>
        <div className="scroll-x"><table className="list">
          <thead><tr><th>{t("Group")}</th><th className="opt">{t("Cameras")}</th><th>{t("Who has access")}</th></tr></thead>
          <tbody>{groups.map((g) => {
            const who = data.filter((u) => u.role !== "admin" && u.grants.some((x) => x.group_id === g.id));
            return <tr key={g.id}><td><b>{g.name}</b></td><td className="opt">{g.camera_ids.map((i) => cams.find((c) => c.id === i)?.name).filter(Boolean).join(", ") || t("None")}</td>
              <td>{who.length ? who.map((u, i) => <span key={u.id}>{i > 0 && ", "}<button type="button" className="link" onClick={() => setEdit(u)}>{u.display_name || u.username}</button></span>) : <span className="muted">{t("Administrators only")}</span>}</td></tr>;
          })}</tbody>
        </table></div>
      </Section>}
      {edit && <UserDialog u={edit} groups={groups ?? []} onClose={() => setEdit(null)} onSaved={(l) => { setEdit(null); reload(); if (l) setLink(l); }} />}
      {link && <Dialog title={t("One-time link")} onClose={() => setLink("")}>
        <p>{t("Hand it over in person. It works once and expires after 72 hours.")}</p>
        <input className="input" readOnly value={link} onFocus={(e) => e.target.select()} />
        <div className="dlg-foot"><button className="btn" onClick={() => navigator.clipboard.writeText(link).then(() => toast(t("Link copied."))).catch(() => toast(t("Copying is not allowed here. Select the text by hand.")))}><Copy size={16} />{t("Copy link")}</button><button className="btn primary" onClick={() => setLink("")}>{t("Done")}</button></div>
      </Dialog>}
    </div>
  );
}

function UserDialog({ u, groups, onClose, onSaved }: { u: UserRow; groups: Group[]; onClose: () => void; onSaved: (link?: string) => void }) {
  const { me, reloadMe, cams } = useApp();
  const [f, set] = useState(u);
  const [open, setOpen] = useState<Set<number>>(new Set());
  const flipOpen = (id: number) => setOpen((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });
  const [busy, run] = useBusy();
  const self = me.id === u.id;
  const save = () => run(async () => {
    const body = { username: f.username, display_name: f.display_name, email: f.email, role: f.role, enabled: f.enabled, expires_at: f.expires_at, grants: f.grants };
    const r = u.id ? await api(apiPath`/users/${u.id}`, "PUT", body) : await api("/users", "POST", body);
    toast(t("User saved."));
    if (self) await reloadMe();
    onSaved(r.invite);
  });
  const free = groups.filter((g) => !f.grants.some((x) => x.group_id === g.id));
  const patch = (i: number, p: Partial<Grant>) => set({ ...f, grants: f.grants.map((g, j) => (i === j ? { ...g, ...p } : g)) });
  const perms = Object.entries(me.permissions) as [Perm, string][];
  const preset = (p: Perm[]) => PRESETS.find(([, , l]) => l.length === p.length && l.every((x) => p.includes(x)))?.[0] ?? "";
  return (
    <Dialog wide title={u.id ? u.display_name || u.username : t("Add user")} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <div className="settings">
          <Row label={t("Name")}><input className="input" maxLength={120} value={f.display_name} onChange={(e) => set({ ...f, display_name: e.target.value })} /></Row>
          <Row label={t("Username")}><input className="input" required pattern="[A-Za-z0-9._@\-]{2,64}" autoCapitalize="none" title={t("Letters without accents, digits and . _ @ -")} value={f.username} onChange={(e) => set({ ...f, username: e.target.value })} /></Row>
          <Row label={t("Email for alarms")}><input className="input" type="email" value={f.email} onChange={(e) => set({ ...f, email: e.target.value })} /></Row>
          <Row label={t("Role")} hint={ROLE_HINT[f.role]}><Select label={t("Role")} value={f.role} onChange={(v) => set({ ...f, role: v as UserRow["role"] })} options={Object.entries(ROLE).map(([k, v]) => ({ value: k, label: v }))} /></Row>
          <Row label={t("Account expires")}><DateTime label={t("Account expires")} clearable emptyTime="23:59:59" value={f.expires_at ? toLocalInput(f.expires_at).slice(0, 16) : ""} onChange={(v) => set({ ...f, expires_at: v ? fromLocalInput(v) : null })} /></Row>
          <Row label={t("Active")} hint={t("Disabling ends all sessions immediately.")}><input type="checkbox" className="switch" role="switch" checked={f.enabled} disabled={self} onChange={(e) => set({ ...f, enabled: e.target.checked })} /></Row>
        </div>
        {f.role !== "admin" && <>
          <h3 className="dlg-group">{t("Camera access")}</h3>
          {!groups.length && <Empty title={t("No camera groups yet")}><p>{t("Access is granted per group. Create one first.")}</p><Link className="btn" to="/admin/cameras">{t("Go to cameras")}</Link></Empty>}
          {!!f.grants.length && <div className="grants">{f.grants.map((g, i) => {
            // Eine Zeile je Gruppe: Name, Vorlage, fertig. Die einzelnen Rechte klappen nur auf, wenn man sie braucht.
            const name = preset(g.permissions), shown = open.has(g.group_id);
            return (
              <div className="grant" key={g.group_id}>
                <div className="grant-head">
                  <span className="grant-name"><b>{groups.find((x) => x.id === g.group_id)?.name}</b><span className="muted small">{groups.find((x) => x.id === g.group_id)?.camera_ids.map((id) => cams.find((c) => c.id === id)?.name).filter(Boolean).join(", ")}</span></span>
                  <Select label={t("Preset")} value={name} onChange={(v) => v ? patch(i, { permissions: PRESETS.find(([k]) => k === v)![2] }) : setOpen((s) => new Set(s).add(g.group_id))}
                    options={[...PRESETS.map(([k, l]) => ({ value: k, label: l })), { value: "", label: name ? t("Custom") : plural(g.permissions.length, "Custom ({n} permission)", "Custom ({n} permissions)") }]} />
                  <button type="button" className={`btn more ${shown ? "open" : ""}`} aria-expanded={shown} onClick={() => flipOpen(g.group_id)}>{t("Permissions")}<ChevronDown size={16} /></button>
                  <button type="button" className="btn quiet icon" aria-label={t("Remove access")} onClick={() => set({ ...f, grants: f.grants.filter((_, j) => j !== i) })}><X size={18} /></button>
                </div>
                {shown && <div className="grant-body">
                  <Chips label={t("Permissions")} value={g.permissions} options={perms.map(([p, l]) => ({ value: p, label: l }))} onChange={(v) => patch(i, { permissions: v })} />
                  {g.permissions.includes("playback") && <div className="settings"><Row label={t("Look back at most")} hint={t("0 means unlimited.")}><NumberUnit label={t("Look back")} unit={t("hours")} min={0} max={8760} value={g.history_hours} onChange={(v) => patch(i, { history_hours: v })} /></Row></div>}
                </div>}
              </div>
            );
          })}</div>}
          {!!groups.length && <div className="row">
            {!!free.length && <Select label={t("Grant access to a group")} style={{ width: 260 }} value={null} placeholder={t("Grant access to a group")} onChange={(v) => set({ ...f, grants: [...f.grants, { group_id: v, permissions: ["live"], history_hours: 0 }] })} options={free.map((g) => ({ value: g.id, label: g.name }))} />}
            <span className="muted small">{t("Cameras and groups are set up under Cameras.")} <Link to="/admin/cameras">{t("Go to cameras")}</Link></span>
          </div>}
        </>}
        {!!u.id && !self && <>
          <h3 className="dlg-group">{t("Reset sign-in")}</h3>
          <div className="settings">
            <Row as="div" label={t("New password")}><button type="button" className="btn" onClick={() => run(async () => { const r = await api(apiPath`/users/${u.id}/reset`, "POST"); onSaved(r.invite); })}>{t("Create link")}</button></Row>
            <Row as="div" label={t("Second factor")} hint={t("Removes the authenticator app, passkeys and password. Verify the person's identity first.")}><button type="button" className="btn" disabled={!u.totp && !u.passkeys} onClick={async () => (await ask(t("Reset second factor?"), t("This removes the authenticator app, all passkeys and the password and ends all sessions. The person sets a new password with a one-time link. Verify the person's identity first."), t("Reset"))) && run(async () => { const r = await api(apiPath`/users/${u.id}/reset-2fa`, "POST"); toast(t("Second factor reset.")); onSaved(r.invite); })}>{t("Reset")}</button></Row>
            {u.locked && <Row as="div" label={t("Sign-in blocked")} hint={t("Too many failed attempts. Unblock only if you know where they came from.")}><button type="button" className="btn" onClick={() => run(async () => { await api(apiPath`/users/${u.id}/unlock`, "POST"); toast(t("Sign-in unblocked.")); onSaved(); })}>{t("Unblock")}</button></Row>}
          </div>
        </>}
        <div className="dlg-foot">
          {!!u.id && !self && <button type="button" className="btn danger" style={{ marginRight: "auto" }} onClick={async () => (await ask(t("Delete user?"), t("{name} loses access immediately. The audit log is kept.", { name: u.display_name || u.username }), t("Delete user"))) && run(async () => { await api(apiPath`/users/${u.id}`, "DELETE"); onSaved(); })}>{t("Delete")}</button>}
          <button type="button" className="btn" onClick={onClose}>{t("Cancel")}</button>
          <button className="btn primary" disabled={busy}>{t("Save user")}</button>
        </div>
      </form>
    </Dialog>
  );
}
