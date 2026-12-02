import { EyeOff, ImagePlus, Plus, Power, ShieldCheck, X } from "lucide-react";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiError, fDateTime, fDay, upload, type PeopleData, type Person } from "../api";
import { useApp } from "../app";
import { plural, t } from "../i18n";
import { Img } from "../media";
import { ask, Check, Dialog, Empty, Field, Row, Section, toast, toastError, useBusy, useLoad } from "../ui";

// Bekannte Personen für die Gesichtserkennung. Ohne Einwilligung gibt es keinen Eintrag, Gesichter Fremder speichert der Server nie.

const MAX_BYTES = 12 * 1024 * 1024;
const consentLine = (p: Person) => t("Consent {date} by {user}", { date: fDay(p.consent_at), user: p.consent_by });
const facePath = (p: Person, sid: number) => `/people/${p.id}/samples/${sid}.jpg`;

export default function PeoplePage() {
  const { cams } = useApp();
  const { data, reload } = useLoad<PeopleData>("/people");
  const [adding, setAdding] = useState(false);
  const [openId, setOpenId] = useState<number | null>(null);
  const [busy, run] = useBusy();
  if (!data) return null;
  const open = data.people.find((p) => p.id === openId);
  const on = data.cameras.length > 0;
  const toggle = (v: boolean) => run(async () => { await api("/settings", "PUT", { faces_enabled: v }); await reload(); toast(v ? t("Face recognition is on.") : t("Face recognition is off.")); });
  const remove = async (p: Person) => {
    if (!(await ask(t("Delete {name}?", { name: p.name }), t("Deletes all face photos and removes the name from every event. Use this when consent is withdrawn."), t("Delete person")))) return false;
    return run(async () => { await api(`/people/${p.id}`, "DELETE"); await reload(); toast(t("{name} deleted.", { name: p.name })); });
  };
  const addButton = <button className="btn primary" onClick={() => setAdding(true)}><Plus size={18} />{t("Add person")}</button>;
  return (
    <div className="page-in narrow">
      <div className="page-head">
        <div className="head-main">
          <h1>{t("Known people")}</h1>
          {/* Datenschutz in drei Zeilen statt eines Absatzes: Das ist das Versprechen der Funktion. */}
          <ul className="privacy-facts" aria-label={t("Privacy")}>
            <li><ShieldCheck size={15} aria-hidden />{t("Only with recorded consent")}</li>
            <li><EyeOff size={15} aria-hidden />{t("Faces of strangers are never stored")}</li>
            <li><Power size={15} aria-hidden />{t("Off until turned on here and per camera")}</li>
          </ul>
        </div>
        {addButton}
      </div>

      <Section title={t("Face recognition")}>
        <div className="settings">
          <Row label={t("Recognise known people")} hint={t("Recognises people below on cameras where you turn it on. Faces of everyone else are compared and discarded.")}>
            <input id="faces-on" type="checkbox" role="switch" className="switch" checked={data.enabled} disabled={busy} onChange={(e) => toggle(e.target.checked)} />
          </Row>
          <Row as="div" label={t("Cameras")} hint={on ? (data.enabled ? plural(data.cameras.length, "On at {n} camera.", "On at {n} cameras.") : plural(data.cameras.length, "Set at {n} camera, waits for the switch above.", "Set at {n} cameras, waits for the switch above.")) :t("No camera yet. Turn it on in the camera's Detection tab.")}>
            <span className="cam-links">{(on ? data.cameras : cams).map((c) => (
              <Link key={c.id} to={`/admin/cameras/${c.id}/detection`}>{on && <i className={`lamp ${data.enabled && data.engine.available ? "ok" : ""}`} aria-hidden />}{c.name}</Link>
            ))}</span>
          </Row>
        </div>
        {!data.engine.available && <div className="note warn"><span><b>{data.engine.error || t("Face recognition is not available on this server.")}</b> {t("Recognition stays off until the models are installed.")}</span></div>}      </Section>

      <Section flush title={t("People")}>
        {!data.people.length ? (
          <Empty title={t("No people yet")}>
            <p>{t("Add only people who have agreed, for example staff at reception. Then add 3–5 photos of each face.")}</p>
            {addButton}
          </Empty>
        ) : (
          <div className="scroll-x"><table className="list people">
            <thead><tr><th>{t("Name")}</th><th>{t("Photos")}</th><th className="opt">{t("Last recognised")}</th><th /></tr></thead>
            <tbody>{data.people.map((p) => (
              <tr key={p.id} className="click" tabIndex={0} onClick={() => setOpenId(p.id)} onKeyDown={(e) => e.key === "Enter" && e.target === e.currentTarget && setOpenId(p.id)}>
                <td><b>{p.name}</b><div className="muted small">{consentLine(p)}</div></td>
                <td>{p.samples.length ? (
                  <span className="thumbs">
                    {p.samples.slice(0, 5).map((s) => <Img key={s.id} path={facePath(p, s.id)} alt="" />)}
                    <span className="muted small num">{plural(p.samples.length, "{n} photo", "{n} photos")}</span>
                  </span>
                ) : <span className="tag yellow">{t("No photos yet")}</span>}</td>
                <td className="opt num">{p.last_seen ? <><span className="nowrap">{fDateTime(p.last_seen, { seconds: false })}</span>{p.last_camera && <div className="muted small">{p.last_camera}</div>}</> : <span className="muted">{t("Never")}</span>}</td>
                <td><div className="row end"><button className="btn quiet danger" onClick={(e) => { e.stopPropagation(); remove(p); }}>{t("Delete")}</button></div></td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </Section>

      {adding && <AddDialog onClose={() => setAdding(false)} onDone={async (p) => { setAdding(false); await reload(); setOpenId(p.id); }} />}
      {open && <PersonDialog key={open.id} p={open} onClose={() => setOpenId(null)} onChanged={reload} onDelete={async () => { if (await remove(open)) setOpenId(null); }} />}
    </div>
  );
}

function AddDialog({ onClose, onDone }: { onClose: () => void; onDone: (p: Person) => Promise<void> }) {
  const [f, set] = useState({ name: "", consent: false, consent_note: "" });
  const [busy, run] = useBusy();
  const save = () => run(async () => {
    const p = await api<Person>("/people", "POST", { name: f.name.trim(), consent: true, consent_note: f.consent_note.trim() });
    toast(t("{name} added. Now add photos.", { name: p.name }));
    await onDone(p);
  });
  return (
    <Dialog title={t("Add person")} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <Field label={t("Name")}><input id="person-name" className="input" required autoFocus maxLength={120} autoComplete="off" value={f.name} onChange={(e) => set({ ...f, name: e.target.value })} /></Field>
        <div className="consent-box"><Check checked={f.consent} onChange={(v) => set({ ...f, consent: v })} label={t("This person has explicitly agreed that their face is stored and recognised.")} /></div>
        <Field label={t("How is the consent on record?")} hint={t("Kept with the person and in the audit log.")}>
          <input id="person-consent" className="input" maxLength={300} placeholder={t("e.g. signed form, privacy folder")} value={f.consent_note} onChange={(e) => set({ ...f, consent_note: e.target.value })} />
        </Field>
        <div className="dlg-foot">
          <button type="button" className="btn" onClick={onClose}>{t("Cancel")}</button>
          <button className="btn primary" disabled={busy || !f.name.trim() || !f.consent}>{t("Add person")}</button>
        </div>
      </form>
    </Dialog>
  );
}

function PersonDialog({ p, onClose, onChanged, onDelete }: { p: Person; onClose: () => void; onChanged: () => Promise<void>; onDelete: () => void }) {
  const [f, set] = useState({ name: p.name, consent_note: p.consent_note });
  const [busy, run] = useBusy();
  const [up, setUp] = useState<[number, number] | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const dirty = f.name.trim() !== p.name || f.consent_note.trim() !== p.consent_note;

  const save = () => run(async () => {
    await api(`/people/${p.id}`, "PUT", { name: f.name.trim(), consent_note: f.consent_note.trim() });
    await onChanged();
    toast(t("Person saved."));
  });
  // Ein Foto nach dem anderen, damit jede Ablehnung des Servers bei ihrer Datei steht.
  const add = async (files: File[]) => {
    let ok = 0;
    for (const [i, x] of files.entries()) {
      setUp([i + 1, files.length]);
      if (!["image/jpeg", "image/png"].includes(x.type) || x.size > MAX_BYTES) { toastError(new Error(t("{file}: Only JPEG or PNG up to 12 MB.", { file: x.name }))); continue; }
      try { await upload(`/people/${p.id}/samples`, x); ok++; await onChanged(); } catch (e) {
        if (e instanceof ApiError && e.code === "cancelled") break;
        toastError(new Error(t("{file}: {error}", { file: x.name, error: (e as Error).message })));
      }
    }
    setUp(null);
    if (ok) toast(plural(ok, "{n} photo added.", "{n} photos added."));
  };
  const drop = (sid: number) => run(async () => { await api(`/people/${p.id}/samples/${sid}`, "DELETE"); await onChanged(); toast(t("Photo removed.")); });

  return (
    <Dialog wide title={p.name} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <div className="settings">
          <Row label={t("Name")}><input id="person-edit-name" className="input" required maxLength={120} autoComplete="off" value={f.name} onChange={(e) => set({ ...f, name: e.target.value })} /></Row>
          <Row label={t("How is the consent on record?")} hint={consentLine(p)}><input id="person-edit-consent" className="input" maxLength={300} placeholder={t("e.g. signed form, privacy folder")} value={f.consent_note} onChange={(e) => set({ ...f, consent_note: e.target.value })} /></Row>
        </div>

        <h3 className="dlg-group">{t("Photos")}{!!p.samples.length && <span className="muted num"> {p.samples.length}</span>}</h3>
        <div className="face-grid">
          {p.samples.map((s, i) => (
            <figure key={s.id} className="face">
              <Img path={facePath(p, s.id)} alt={t("Face photo {n}", { n: i + 1 })} />
              {s.source === "event" && <span className="src">{t("From event")}</span>}
              <button type="button" className="face-x" disabled={busy} aria-label={t("Remove photo {n}", { n: i + 1 })} title={t("Remove photo")} onClick={() => drop(s.id)}><X size={14} /></button>
            </figure>
          ))}
          <button type="button" className="face add" disabled={!!up} onClick={() => file.current?.click()}>
            <ImagePlus size={20} aria-hidden /><span>{up ? t("{i} of {n}", { i: up[0], n: up[1] }) : t("Add photos")}</span>
          </button>
          <input ref={file} id="person-photos" type="file" hidden multiple accept="image/jpeg,image/png" onChange={(e) => { const l = [...(e.target.files ?? [])]; e.target.value = ""; if (l.length) add(l); }} />
        </div>
        <p className="muted small face-hint">{t("3–5 photos from different angles work best. At least 64 pixels face width.")}</p>

        <h3 className="dlg-group">{t("Danger zone")}</h3>
        <div className="settings">
          <Row as="div" label={t("Delete person")} hint={t("Use this when consent is withdrawn.")}><button type="button" className="btn danger" disabled={busy} onClick={onDelete}>{t("Delete…")}</button></Row>
        </div>

        <div className="dlg-foot">
          <button type="button" className="btn" onClick={onClose}>{t("Close")}</button>
          <button className="btn primary" disabled={busy || !dirty || !f.name.trim()}>{t("Save")}</button>
        </div>
      </form>
    </Dialog>
  );
}
