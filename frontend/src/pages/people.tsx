import { Check as Tick, Copy, EyeOff, ImagePlus, Plus, Power, ShieldCheck, Smartphone, Trash2, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiError, apiPath, fDateTime, fDay, upload, type EnrollLink, type PeopleData, type Person, type Pose } from "../api";
import { useApp } from "../app";
import { plural, t } from "../i18n";
import { Img } from "../media";
import { ask, Check, Dialog, Empty, Field, Row, Section, toast, toastError, useBusy, useLoad } from "../ui";

// Bekannte Personen für die Gesichtserkennung. Ohne Einwilligung gibt es keinen Eintrag, Gesichter Fremder speichert der Server nie.

const MAX_BYTES = 12 * 1024 * 1024;
const LINK_SECONDS = 15 * 60;
// Wer selbst am Handy unterschrieben hat, ohne dass ein Administrator die Einwilligung erfasst hat, hat kein consent_by.
const consentLine = (p: Person) => !p.consent_by ? t("Signed on the phone {date}", { date: fDay(p.consent_at) })
  : t(p.signed ? "Consent {date} by {user}, signed by the person" : p.self_consent_at ? "Consent {date} by {user}, confirmed by the person" : "Consent {date} by {user}", { date: fDay(p.consent_at), user: p.consent_by_display || p.consent_by });
const facePath = (p: Person, sid: number) => apiPath`/people/${p.id}/samples/${sid}.jpg`;
// Der Zeitpunkt im Pfad lädt das Bild neu, wenn die Person erneut unterschreibt. Der Server beachtet ihn nicht.
const sigPath = (p: Person) => apiPath`/people/${p.id}/signature.png?v=${Math.round(p.self_consent_at ?? 0)}`;
const Pending = () => <span className="state"><i className="lamp warn" aria-hidden />{t("Waiting for signature")}</span>;
// Fotos vom Handy-Link erkennen erst nach der Freigabe durch einen Administrator. Ältere Server kennen das Feld nicht: dann gilt alles als freigegeben.
type Sample = Person["samples"][number] & { approved?: boolean };
const approvedOf = (p: Person) => (p.samples as Sample[]).filter((s) => s.approved !== false);
const waitingOf = (p: Person) => (p.samples as Sample[]).filter((s) => s.approved === false);

export default function PeoplePage() {
  const { cams } = useApp();
  const { data, reload } = useLoad<PeopleData>("/people");
  const [adding, setAdding] = useState(false);
  const [openId, setOpenId] = useState<number | null>(null);
  // Link, den das Anlegen mit Unterschrift am Handy gleich erzeugt hat: Der Dialog zeigt dann sofort den QR-Code.
  const [first, setFirst] = useState<EnrollLink | null>(null);
  const [busy, run] = useBusy();
  if (!data) return null;
  const open = data.people.find((p) => p.id === openId);
  const on = data.cameras.length > 0;
  const toggle = (v: boolean) => run(async () => { await api("/settings", "PUT", { faces_enabled: v }); await reload(); toast(v ? t("Face recognition is on.") : t("Face recognition is off.")); });
  const remove = async (p: Person) => {
    if (!(await ask(t("Delete {name}?", { name: p.name }), t("Deletes all face photos and removes the name from every event. Use this when consent is withdrawn."), t("Delete person")))) return false;
    return run(async () => { await api(apiPath`/people/${p.id}`, "DELETE"); await reload(); toast(t("{name} deleted.", { name: p.name })); });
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
            <tbody>{data.people.map((p) => {
              const ok = approvedOf(p), wait = waitingOf(p);
              return (
              <tr key={p.id} className="click" tabIndex={0} onClick={() => setOpenId(p.id)} onKeyDown={(e) => e.key === "Enter" && e.target === e.currentTarget && setOpenId(p.id)}>
                <td><b>{p.name}</b><div className="muted small">{p.consent_pending ? <Pending /> : consentLine(p)}</div></td>
                <td>{p.consent_pending ? <span className="muted small">{t("No photos yet")}</span> : ok.length || wait.length ? (
                  <span className="thumbs">
                    {ok.slice(0, 5).map((s) => <Img key={s.id} path={facePath(p, s.id)} alt="" />)}
                    {!!ok.length && <span className="muted small num">{plural(ok.length, "{n} photo", "{n} photos")}</span>}
                    {!!wait.length && <span className="tag yellow num">{plural(wait.length, "{n} photo waiting for approval", "{n} photos waiting for approval")}</span>}
                  </span>
                ) : <span className="tag yellow">{t("No photos yet")}</span>}</td>
                <td className="opt num">{p.last_seen ? <><span className="nowrap">{fDateTime(p.last_seen, { seconds: false })}</span>{p.last_camera && <div className="muted small">{p.last_camera}</div>}</> : <span className="muted">{t("Never")}</span>}</td>
                <td><div className="row end"><button className="btn quiet icon" aria-label={t("Delete {name}", { name: p.name })} title={t("Delete person")} onClick={(e) => { e.stopPropagation(); remove(p); }}><Trash2 size={17} /></button></div></td>
              </tr>
              );
            })}</tbody>
          </table></div>
        )}
      </Section>

      {adding && <AddDialog phone={data.engine.available} onClose={() => setAdding(false)} onDone={async (p, l) => { setAdding(false); await reload(); setFirst(l); setOpenId(p.id); }} />}
      {open && <PersonDialog key={open.id} p={open} first={first} phone={data.engine.available}
        onClose={() => { setOpenId(null); setFirst(null); }} onChanged={reload} onDelete={async () => { if (await remove(open)) { setOpenId(null); setFirst(null); } }} />}
    </div>
  );
}

/** Neue Person. Entweder unterschreibt sie selbst am Handy (dann gleich mit QR-Code), oder die Einwilligung liegt schon vor. */
function AddDialog({ phone, onClose, onDone }: { phone: boolean; onClose: () => void; onDone: (p: Person, l: EnrollLink | null) => Promise<void> }) {
  const [f, set] = useState({ name: "", how: phone ? "phone" : "record", consent: false, consent_note: "" });
  const [busy, run] = useBusy();
  const sign = f.how === "phone";
  const save = () => run(async () => {
    if (!sign) {
      const p = await api<Person>("/people", "POST", { name: f.name.trim(), consent: true, consent_note: f.consent_note.trim() });
      toast(t("{name} added. Now add photos.", { name: p.name }));
      return onDone(p, null);
    }
    const p = await api<Person>("/people", "POST", { name: f.name.trim(), sign_on_phone: true });
    // Die Person gibt es jetzt. Scheitert der Link, öffnet sich der Dialog trotzdem, mit "Neuer Link" darin.
    let l: EnrollLink | null = null;
    try { l = await api<EnrollLink>(apiPath`/people/${p.id}/enroll-link`, "POST"); } catch (e) { toastError(e); }
    await onDone(p, l);
  });
  const opt = (value: string, label: string, hint?: string, disabled?: boolean) => (
    <label className="check">
      <input type="radio" name="consent-how" value={value} checked={f.how === value} disabled={disabled} onChange={() => set({ ...f, how: value })} />
      <span>{label}{hint && <small>{hint}</small>}</span>
    </label>
  );
  return (
    <Dialog title={t("Add person")} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <div className="field consent-how" role="radiogroup" aria-labelledby="consent-how-label">
          <span id="consent-how-label">{t("Consent")}</span>
          {opt("phone", t("The person signs on their phone"), phone ? t("No photos and no recognition until they sign.") : t("Face recognition is not available on this server."), !phone)}
          {opt("record", t("Consent is already on record"))}
        </div>
        <Field label={t("Name")}><input id="person-name" className="input" required autoFocus maxLength={120} autoComplete="off" value={f.name} onChange={(e) => set({ ...f, name: e.target.value })} /></Field>
        {!sign && <>
          <div className="consent-box"><Check checked={f.consent} onChange={(v) => set({ ...f, consent: v })} label={t("This person has explicitly agreed that their face is stored and recognised.")} /></div>
          <Field label={t("How is the consent on record?")} hint={t("Kept with the person and in the audit log.")}>
            <input id="person-consent" className="input" maxLength={300} placeholder={t("e.g. signed form, privacy folder")} value={f.consent_note} onChange={(e) => set({ ...f, consent_note: e.target.value })} />
          </Field>
        </>}
        <div className="dlg-foot">
          <button type="button" className="btn" onClick={onClose}>{t("Cancel")}</button>
          {sign ? <button className="btn primary" disabled={busy || !f.name.trim()}>{t("Create and show QR code")}</button>
            : <button className="btn primary" disabled={busy || !f.name.trim() || !f.consent}>{t("Add person")}</button>}
        </div>
      </form>
    </Dialog>
  );
}

function PersonDialog({ p, first, phone, onClose, onChanged, onDelete }: { p: Person; first: EnrollLink | null; phone: boolean; onClose: () => void; onChanged: () => Promise<void>; onDelete: () => void }) {
  const [f, set] = useState({ name: p.name, consent_note: p.consent_note });
  const [busy, run] = useBusy();
  const [up, setUp] = useState<[number, number] | null>(null);
  // Ein offener Link zeigt sich beim Öffnen des Dialogs gleich mit seinem Fortschritt, ein eben erzeugter mit QR-Code.
  const [link, setLink] = useState<EnrollLink | null>(first);
  const [linkOpen, setLinkOpen] = useState(!!p.enroll || !!first);
  const [since, setSince] = useState(() => (first ? first.expires_at - LINK_SECONDS : p.enroll ? p.enroll.expires_at - LINK_SECONDS : Infinity));
  // Ohne Unterschrift nimmt der Server keine Fotos an. Statt der Fotos steht dann immer der Handy-Link da.
  const pending = p.consent_pending;
  const showLink = linkOpen || pending;
  // Unterschreibt die Person, während der Dialog offen ist, kommt ihr Vermerk vom Server ins Feld.
  const [wasPending, setWasPending] = useState(pending);
  if (wasPending && !pending) { setWasPending(false); set({ ...f, consent_note: p.consent_note }); }
  const newLink = () => run(async () => {
    const l = await api<EnrollLink>(apiPath`/people/${p.id}/enroll-link`, "POST");
    await onChanged();
    setLink(l); setSince(l.expires_at - LINK_SECONDS); setLinkOpen(true);
  });
  const file = useRef<HTMLInputElement>(null);
  const dirty = f.name.trim() !== p.name || f.consent_note.trim() !== p.consent_note;

  const save = () => run(async () => {
    await api(apiPath`/people/${p.id}`, "PUT", { name: f.name.trim(), consent_note: f.consent_note.trim() });
    await onChanged();
    toast(t("Person saved."));
  });
  // Ein Foto nach dem anderen, damit jede Ablehnung des Servers bei ihrer Datei steht.
  const add = async (files: File[]) => {
    let ok = 0;
    for (const [i, x] of files.entries()) {
      setUp([i + 1, files.length]);
      if (!["image/jpeg", "image/png"].includes(x.type) || x.size > MAX_BYTES) { toastError(new Error(t("{file}: Only JPEG or PNG up to 12 MB.", { file: x.name }))); continue; }
      try { await upload(apiPath`/people/${p.id}/samples`, x); ok++; await onChanged(); } catch (e) {
        if (e instanceof ApiError && e.code === "cancelled") break;
        toastError(new Error(t("{file}: {error}", { file: x.name, error: (e as Error).message })));
      }
    }
    setUp(null);
    if (ok) toast(plural(ok, "{n} photo added.", "{n} photos added."));
  };
  const drop = (sid: number) => run(async () => { await api(apiPath`/people/${p.id}/samples/${sid}`, "DELETE"); await onChanged(); toast(t("Photo removed.")); });
  const ok = approvedOf(p), wait = waitingOf(p);
  const approve = () => run(async () => {
    // Nur die Fotos, die hier zu sehen sind. Was danach vom Handy kommt, wartet weiter.
    await api(apiPath`/people/${p.id}/samples/approve`, "POST", { ids: wait.map((s) => s.id) });
    await onChanged();
    toast(plural(wait.length, "{n} photo approved.", "{n} photos approved."));
  });

  return (
    <Dialog wide title={p.name} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <div className="settings">
          <Row label={t("Name")}><input id="person-edit-name" className="input" required maxLength={120} autoComplete="off" value={f.name} onChange={(e) => set({ ...f, name: e.target.value })} /></Row>
          {pending ? <Row as="div" label={t("Consent")} hint={t("No photos and no recognition until they sign.")}><Pending /></Row>
            : <Row label={t("How is the consent on record?")} hint={consentLine(p)}><input id="person-edit-consent" className="input" maxLength={300} placeholder={t("e.g. signed form, privacy folder")} value={f.consent_note} onChange={(e) => set({ ...f, consent_note: e.target.value })} /></Row>}
          {p.signed && <Row as="div" label={t("Signature")}><span className="sig-box"><Img path={sigPath(p)} alt={t("Signature of {name}", { name: p.name })} /></span></Row>}
        </div>

        <div className="dlg-group photos-head">
          <h3>{t("Photos")}{!!ok.length && <span className="muted num"> {ok.length}</span>}</h3>
          {phone && !showLink && <button type="button" className="btn" disabled={busy} onClick={newLink}><Smartphone size={18} aria-hidden />{t("Teach with phone")}</button>}
        </div>
        {showLink && <PhoneLink p={p} link={link} since={since} busy={busy} onNew={newLink} onChanged={onChanged}
          onClose={() => { setLinkOpen(false); setLink(null); }}
          onRevoke={() => run(async () => { await api(apiPath`/people/${p.id}/enroll-link`, "DELETE"); await onChanged(); setLinkOpen(false); setLink(null); toast(t("Link revoked.")); })} />}
        {!pending && <>
        {!!wait.length && (
          // Fotos vom Handy warten, bis du sie angesehen hast. Erst die Freigabe macht sie zum Maßstab für die Erkennung.
          <section className="phone-link" aria-labelledby="waiting-head">
            <header>
              <h4 id="waiting-head">{t("Photos from the phone")}</h4>
              <span className="state"><i className="lamp warn" aria-hidden />{t("Waiting for approval")}</span>
            </header>
            <div className="phone-link-end">
              <div className="face-grid grow">
                {wait.map((s, i) => (
                  <figure key={s.id} className={`face ${s.created_at >= since ? "fresh" : ""}`}>
                    <Img path={facePath(p, s.id)} alt={t("Photo from the phone {n}", { n: i + 1 })} />
                    <button type="button" className="face-x" disabled={busy} aria-label={t("Reject photo {n}", { n: i + 1 })} title={t("Reject photo")} onClick={() => drop(s.id)}><X size={14} /></button>
                  </figure>
                ))}
              </div>
            </div>
            <div className="phone-link-end">
              <span className="grow muted small">{t("Recognition uses them only after you approve. Remove any photo that does not show {name}.", { name: p.name })}</span>
              <button type="button" className="btn" disabled={busy} onClick={approve}><Tick size={18} aria-hidden />{plural(wait.length, "Approve photo", "Approve photos")}</button>
            </div>
          </section>
        )}
        <div className="face-grid">
          {ok.map((s, i) => (
            <figure key={s.id} className={`face ${s.source === "phone" && s.created_at >= since ? "fresh" : ""}`}>
              <Img path={facePath(p, s.id)} alt={t("Face photo {n}", { n: i + 1 })} />
              {s.source !== "upload" && <span className="src">{s.source === "phone" ? t("Phone") : t("From event")}</span>}
              <button type="button" className="face-x" disabled={busy} aria-label={t("Remove photo {n}", { n: i + 1 })} title={t("Remove photo")} onClick={() => drop(s.id)}><X size={14} /></button>
            </figure>
          ))}
          <button type="button" className="face add" disabled={!!up} onClick={() => file.current?.click()}>
            <ImagePlus size={20} aria-hidden /><span>{up ? t("{i} of {n}", { i: up[0], n: up[1] }) : t("Add photos")}</span>
          </button>
          <input ref={file} id="person-photos" type="file" hidden multiple accept="image/jpeg,image/png" onChange={(e) => { const l = [...(e.target.files ?? [])]; e.target.value = ""; if (l.length) add(l); }} />
        </div>
        <p className="muted small face-hint">{t("3–5 photos from different angles work best. At least 64 pixels face width.")}</p>
        </>}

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

const DIRS: [Pose, string][] = [["center", t("Straight")], ["left", t("Left")], ["right", t("Right")], ["up", t("Up")], ["down", t("Down")]];
const mmss = (s: number) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;

/** Einmal-Link fürs Handy der Person: QR-Code, Restzeit und welche Blickrichtungen schon da sind. Fragt alle 2 s nach. */
function PhoneLink({ p, link, since, busy, onNew, onChanged, onClose, onRevoke }: {
  p: Person; link: EnrollLink | null; since: number; busy: boolean; onNew: () => void; onChanged: () => Promise<void>; onClose: () => void; onRevoke: () => void;
}) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  const url = useRef<HTMLInputElement>(null);
  const expires = p.enroll?.expires_at ?? link?.expires_at ?? since + LINK_SECONDS;
  const left = Math.max(0, Math.ceil(expires - now));
  const added = p.samples.filter((s) => s.source === "phone" && s.created_at >= since).length;
  const waiting = waitingOf(p).filter((s) => s.created_at >= since).length;
  const state = p.enroll && left > 0 ? "open" : added && left > 0 ? "done" : "closed";
  // Hat inzwischen jemand anderes einen neuen Link erzeugt, gilt der eigene QR-Code nicht mehr.
  const qr = link && (!p.enroll || p.enroll.expires_at === link.expires_at) ? link : null;
  const consented = !!p.self_consent_at && p.self_consent_at >= since;
  const poses = p.enroll?.poses ?? [];

  useEffect(() => {
    if (state !== "open") return;
    const clock = setInterval(() => setNow(Date.now() / 1000), 1000);
    const poll = setInterval(() => { if (document.visibilityState === "visible") onChanged(); }, 2000);
    return () => { clearInterval(clock); clearInterval(poll); };
  }, [state, onChanged]);

  const copy = async () => {
    try { await navigator.clipboard.writeText(qr!.url); } catch { url.current?.select(); document.execCommand("copy"); }
    toast(t("Link copied."));
  };
  const status = state === "open" ? (consented ? t("Signed") : t("Waiting for signature")) : state === "done" ? t("Finished")
    : !isFinite(since) ? t("No open link") : left > 0 ? t("Link no longer valid") : t("Link expired");

  return (
    <section className={`phone-link ${state}`} aria-label={t("Phone link")}>
      <header>
        <h4>{t("Phone link")}</h4>
        {state === "open" ? <span className="num" role="timer">{t("Valid for {time}", { time: mmss(left) })}</span> : <span className={`tag ${state === "done" ? "green" : "yellow"}`}>{status}</span>}
      </header>
      {state === "open" ? (
        <div className="phone-link-body">
          <div className="qr-box">
            {qr ? <img src={qr.qr} alt={t("QR code of the phone link")} />
              : <><p>{t("The code is only shown when the link is created.")}</p><button type="button" className="btn" disabled={busy} onClick={onNew}>{t("New link")}</button></>}
          </div>
          <div className="phone-info">
            <p className="muted small">{t("Open on the person's phone. They sign the consent there. You approve the photos afterwards.")}</p>
            {qr && (
              <div className="copy-row">
                <input ref={url} className="input" readOnly value={qr.url} aria-label={t("Link")} onFocus={(e) => e.target.select()} />
                <button type="button" className="btn icon" onClick={copy} aria-label={t("Copy link")} title={t("Copy link")}><Copy size={17} /></button>
              </div>
            )}
            <div className="sign-state">
              <span className="state"><i className={`lamp ${consented ? "ok" : "warn"}`} aria-hidden />{status}</span>
              {consented && p.signed && <span className="sig-thumb"><Img path={sigPath(p)} alt={t("Signature of {name}", { name: p.name })} /></span>}
            </div>
            <ul className="dirs" aria-label={t("Directions")}>
              {DIRS.map(([k, l]) => <li key={k} className={poses.includes(k) ? "on" : ""} aria-label={`${l}: ${poses.includes(k) ? t("captured") : t("missing")}`}><i aria-hidden />{l}</li>)}
            </ul>
            <div className="row phone-acts"><button type="button" className="btn quiet" disabled={busy} onClick={onRevoke}>{t("Revoke link")}</button></div>
          </div>
        </div>
      ) : (
        // Abgeschlossen oder abgelaufen: eine Zeile mit dem Ergebnis, kein leerer Platz für den Code.
        <div className="phone-link-end">
          {state === "done" && <Tick size={20} aria-hidden />}
          <span className="grow">{p.consent_pending ? t("Not signed yet.") : waiting ? plural(waiting, "{n} photo from the phone, approve it below.", "{n} photos from the phone, approve them below.")
            : added ? plural(added, "{n} photo from the phone added.", "{n} photos from the phone added.") : t("No photos came from the phone.")}</span>
          {!p.consent_pending && <button type="button" className="btn quiet" onClick={onClose}>{t("Close")}</button>}
          <button type="button" className="btn" disabled={busy} onClick={onNew}>{t("New link")}</button>
        </div>
      )}
    </section>
  );
}
