import { ChevronLeft, Plus, Trash2, VideoOff } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, Navigate, Route, Routes, useLocation, useNavigate, useParams } from "react-router-dom";
import { api, apiPath, fBytes, isId, fDuration, fTime, fromLocalInput, labelName, toLocalInput, type CamStatus, type CameraFull, type Group, type PeopleData, type Zone } from "../api";
import { useApp } from "../app";
import { t } from "../i18n";
import { Img } from "../media";
import { ask, Chips, Dialog, Empty, Field, NumberUnit, Range, Row, SaveBar, ScheduleEdit, Section, Seg, toast, toastError, useBusy, useDraft, useLoad } from "../ui";
import { DateTime, NumInput, Select } from "../fields";

export default function CamerasPage() {
  return <Routes><Route path="/" element={<List />} /><Route path="new" element={<Create />} /><Route path=":id/:tab?" element={<Detail />} /></Routes>;
}

const stateText = (c: { enabled: boolean; record_mode: string; status: CameraFull["status"] }) =>
  !c.enabled ? t("Turned off") : c.status.online ? (c.record_mode === "off" ? t("Connected, not recording") : t("Connected, recording")) : t("No connection");
const lamp = (c: { enabled: boolean; status: CameraFull["status"] }) => (!c.enabled ? "" : c.status.online ? "ok" : "bad");

// ---------------------------------------------------------------- Liste

function List() {
  const { me, cams } = useApp();
  const admin = me.role === "admin";
  const { data: groups, reload } = useLoad<Group[]>("/groups");
  const [edit, setEdit] = useState<Group | null>(null);
  const mine = cams.filter((c) => c.permissions.includes("configure"));
  return (
    <div className="page-in">
      <div className="page-head"><h1>{t("Cameras")}</h1>{admin && <Link className="btn primary" to="new"><Plus size={18} />{t("Add camera")}</Link>}</div>
      {!mine.length && <Empty title={t("No cameras yet")}><p>{t("You need the camera's IP address and password.")}</p>{admin && <Link className="btn primary" to="/admin/cameras/new"><Plus size={18} />{t("Add camera")}</Link>}</Empty>}
      <div className="cards">
        {mine.map((c) => (
          <Link key={c.id} className="card" to={`${c.id}`}>
            <div className="pic">{c.status.online ? <Img path={apiPath`/cameras/${c.id}/snapshot.jpg`} alt="" /> : <span className="noimg"><VideoOff size={28} strokeWidth={1.7} aria-hidden />{t("No image")}</span>}</div>
            <div className="txt">
              {/* Der Normalfall braucht keinen Text, die Lampe reicht. Nur eine Abweichung wird ausgeschrieben, damit sie auffällt. */}
              <b className="card-name"><span className={`lamp ${lamp(c)}`} role="img" aria-label={stateText(c)} />{c.name}</b>
              <span className="muted small">{c.info.model || t("RTSP camera")}{c.location && `, ${c.location}`}</span>
              {!(c.enabled && c.status.online && c.record_mode !== "off") && <span className={`small card-state ${lamp(c) || "off"}`}>{stateText(c)}</span>}
            </div>
          </Link>
        ))}
      </div>
      {admin && (
        <Section flush title={t("Camera groups")} action={<button className="btn" onClick={() => setEdit({ id: 0, name: "", description: "", camera_ids: [] })}><Plus size={17} />{t("Create group")}</button>}>
          {!groups?.length ? <Empty title={t("No groups yet")}><p>{t("Permissions apply per group.")}</p></Empty> : (
            <div className="scroll-x"><table className="list"><thead><tr><th>{t("Group")}</th><th>{t("Cameras")}</th></tr></thead><tbody>{groups.map((g) => (
              <tr key={g.id} className="click" tabIndex={0} onClick={() => setEdit(g)} onKeyDown={(e) => e.key === "Enter" && setEdit(g)}><td><b>{g.name}</b>{g.description && <div className="muted small">{g.description}</div>}</td><td>{g.camera_ids.map((id) => cams.find((c) => c.id === id)?.name).filter(Boolean).join(", ") || t("none")}</td></tr>))}</tbody></table></div>
          )}
        </Section>
      )}
      {edit && <GroupDialog g={edit} onClose={() => { setEdit(null); reload(); }} />}
    </div>
  );
}

function GroupDialog({ g, onClose }: { g: Group; onClose: () => void }) {
  const { cams, reloadCams } = useApp();
  const [f, set] = useState(g);
  const [busy, run] = useBusy();
  return (
    <Dialog title={g.id ? t("Edit group") : t("Create group")} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); run(async () => { await api(g.id ? apiPath`/groups/${g.id}` : "/groups", g.id ? "PUT" : "POST", f); await reloadCams(); toast(t("Group saved.")); onClose(); }); }}>
        <Field label={t("Name")}><input className="input" required maxLength={120} value={f.name} onChange={(e) => set({ ...f, name: e.target.value })} /></Field>
        <Field label={t("Description")}><input className="input" maxLength={300} value={f.description} onChange={(e) => set({ ...f, description: e.target.value })} /></Field>
        <div className="field"><span>{t("Cameras")}</span><Chips label={t("Cameras")} value={f.camera_ids} options={cams.map((c) => ({ value: c.id, label: c.name }))} onChange={(v) => set({ ...f, camera_ids: v })} /></div>
        <div className="dlg-foot">
          {!!g.id && <button type="button" className="btn danger" style={{ marginRight: "auto" }} onClick={async () => (await ask(t("Delete group?"), t("All access to “{name}” is removed. The cameras are not affected.", { name: g.name }), t("Delete group"))) && run(async () => { await api(apiPath`/groups/${g.id}`, "DELETE"); await reloadCams(); onClose(); })}>{t("Delete")}</button>}
          <button type="button" className="btn" onClick={onClose}>{t("Cancel")}</button>
          <button className="btn primary" disabled={busy}>{t("Save group")}</button>
        </div>
      </form>
    </Dialog>
  );
}

// ---------------------------------------------------------------- Verbindung

type Conn = { kind: "reolink" | "rtsp"; host: string; username: string; password: string; channel: number; transport: "rtsp" | "flv"; main_url: string; sub_url: string };

function ConnRows({ c, set, existing }: { c: Conn; set: (c: Conn) => void; existing?: boolean }) {
  const keep = existing ? t("Leave unchanged") : "";
  return c.kind === "reolink" ? (
    <div className="settings">
      <Row label={t("IP address")} hint={t("Assign a fixed address in the router.")}><input className="input" required value={c.host} placeholder="192.168.1.50" onChange={(e) => set({ ...c, host: e.target.value.trim() })} /></Row>
      <Row label={t("User")}><input className="input" required autoComplete="off" value={c.username} onChange={(e) => set({ ...c, username: e.target.value })} /></Row>
      <Row label={t("Password")}><input className="input" type="password" autoComplete="new-password" required={!existing} placeholder={keep} value={c.password} onChange={(e) => set({ ...c, password: e.target.value })} /></Row>
      <Row label={t("Protocol")} hint={t("Try FLV if the image is distorted.")}><Select label={t("Protocol")} value={c.transport} onChange={(v) => set({ ...c, transport: v as Conn["transport"] })} options={[{ value: "rtsp", label: "RTSP" }, { value: "flv", label: "HTTP-FLV" }]} /></Row>
    </div>
  ) : (
    <div className="settings">
      <Row wide label={t("Main stream")}><input className="input" required={!existing} autoComplete="off" placeholder={keep || t("rtsp://user:password@192.168.1.60:554/stream1")} value={c.main_url} onChange={(e) => set({ ...c, main_url: e.target.value.trim() })} /></Row>
      <Row wide label={t("Sub stream (low resolution)")} hint={t("Recommended.")}><input className="input" autoComplete="off" placeholder={keep} value={c.sub_url} onChange={(e) => set({ ...c, sub_url: e.target.value.trim() })} /></Row>
    </div>
  );
}

/** Ergebnis der Verbindungsprüfung als Satz. */
function connectedText(info: any) {
  const details = [info.firmware && t("firmware {version}", { version: info.firmware }), info.width && `${info.width}×${info.height}, ${info.codec}`].filter(Boolean).map((s) => `, ${s}`).join("");
  const head = info.model ? t("Connected to {model}{details}.", { model: info.model, details }) : t("Connected{details}.", { details });
  const labels = (info.ai_types ?? []).map((x: string) => labelName({ people: "person", dog_cat: "animal", pet: "animal" }[x] ?? x)).join(", ");
  return labels ? `${head} ${t("Built-in detection: {labels}.", { labels })}` : head;
}

function Create() {
  const nav = useNavigate();
  const { reloadCams, reloadMe } = useApp();
  const { data: groups } = useLoad<Group[]>("/groups");
  const [c, set] = useState<Conn>({ kind: "reolink", host: "", username: "admin", password: "", channel: 0, transport: "rtsp", main_url: "", sub_url: "" });
  const [info, setInfo] = useState<any>(null);
  const [fail, setFail] = useState("");
  const [name, setName] = useState(""), [location, setLocation] = useState(""), [gids, setGids] = useState<number[]>([]);
  const [busy, run] = useBusy();
  return (
    <div className="page-in narrow">
      <div className="page-head"><div><BackLink /><h1>{t("Add camera")}</h1></div></div>
      <form onSubmit={(e) => { e.preventDefault(); run(async () => {
        setInfo(null); setFail("");
        // Ein Fehlschlag steht wie der Erfolg unter den Feldern, nicht nur kurz als Meldung.
        try { const r = await api("/cameras/test", "POST", c); setInfo(r); if (!name && r.name) setName(r.name); } catch (err) { setFail(err instanceof Error ? err.message : String(err)); }
      }); }}>
        <Section title={t("Connection")} action={<Seg<Conn["kind"]> label={t("Camera type")} value={c.kind} options={[{ value: "reolink", label: "Reolink" }, { value: "rtsp", label: t("Other (RTSP)") }]} onChange={(k) => { set({ ...c, kind: k }); setInfo(null); setFail(""); }} />}>
          <ConnRows c={c} set={(v) => { set(v); setInfo(null); setFail(""); }} />
          {info && <div className="note">{connectedText(info)}</div>}
          {fail && <div className="note bad" role="alert">{fail}</div>}
          <div className="row end"><button className={`btn ${info ? "" : "primary"}`} disabled={busy}>{busy && !info ? t("Connecting") : t("Test connection")}</button></div>
        </Section>
      </form>
      {info && (
        <form onSubmit={(e) => { e.preventDefault(); run(async () => {
          const r = await api("/cameras", "POST", { ...c, name, location, group_ids: gids });
          await Promise.all([reloadCams(), reloadMe()]);
          toast(t("Camera added."));
          nav(`/admin/cameras/${r.id}`);
        }); }}>
          <Section title={t("Camera")}>
            <div className="settings">
              <Row label={t("Name")}><input className="input" required maxLength={120} value={name} onChange={(e) => setName(e.target.value)} /></Row>
              <Row label={t("Location")}><input className="input" maxLength={200} value={location} onChange={(e) => setLocation(e.target.value)} /></Row>
              {!!groups?.length && <Row as="div" wide label={t("Groups")}><Chips label={t("Groups")} value={gids} options={groups.map((g) => ({ value: g.id, label: g.name }))} onChange={setGids} /></Row>}
            </div>
            <div className="row end"><button className="btn primary" disabled={busy}>{t("Add camera")}</button></div>
          </Section>
        </form>
      )}
    </div>
  );
}

/** Leiser Weg zurück zur Kameraliste, über dem Seitentitel. */
function BackLink() {
  return <Link className="backlink" to="/admin/cameras"><ChevronLeft size={16} aria-hidden />{t("Cameras")}</Link>;
}

// ---------------------------------------------------------------- Einzelne Kamera

const TABS = [["general", t("General")], ["record", t("Recording")], ["detect", t("Detection")], ["device", t("Camera settings")], ["sd", t("SD card")]] as const;
// Jeder Reiter hat eine eigene Adresse, etwa /admin/cameras/1/settings#privacy-and-sharing.
const TAB_PATH: Record<string, string> = { general: "", record: "recording", detect: "detection", device: "settings", sd: "sd-card" };

function Detail() {
  const { id, tab: part } = useParams();
  const nav = useNavigate();
  // Die Kennung kommt aus der Adresse und landet im API-Pfad: nur Ziffern, sonst zurück zur Liste.
  const ok = isId(id);
  const { data: cam, error, reload } = useLoad<CameraFull>(ok ? apiPath`/cameras/${id}` : null);
  const tab = Object.keys(TAB_PATH).find((k) => TAB_PATH[k] === (part ?? "")) ?? "general";
  const setTab = (k: string) => nav(`/admin/cameras/${id}${TAB_PATH[k] ? `/${TAB_PATH[k]}` : ""}`, { replace: true });
  if (!ok) return <Navigate to="/admin/cameras" replace />;
  if (error) return <div className="page-in narrow"><Empty title={error}><Link className="btn" to="/admin/cameras">{t("Go to cameras")}</Link></Empty></div>;
  if (!cam) return null;
  const tabs = TABS.filter(([k]) => cam.kind === "reolink" || (k !== "device" && k !== "sd"));
  return (
    <div className="page-in narrow">
      <div className="page-head">
        <div><BackLink /><h1>{cam.name}</h1><div className="page-sub"><span className={`lamp ${lamp(cam)}`} />{stateText(cam)}{(cam.info.model || cam.host) && <span className="muted">{[cam.info.model, cam.host].filter(Boolean).join(", ")}</span>}</div></div>
        <Link className="btn" to={`/live?k=${cam.id}`}>{t("Open live view")}</Link>
      </div>
      {cam.enabled && !cam.status.online && (cam.status.link?.error || cam.status.recorders[0]?.error) && <div className="note bad">{cam.status.link?.error || cam.status.recorders[0]?.error}</div>}
      <div className="tabs" role="tablist">{tabs.map(([k, l]) => <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}>{l}</button>)}</div>
      {tab === "general" && <General cam={cam} reload={reload} />}
      {tab === "record" && <Recording cam={cam} reload={reload} />}
      {tab === "detect" && <Detection cam={cam} reload={reload} />}
      {tab === "device" && <Device cam={cam} />}
      {tab === "sd" && <SdCard cam={cam} />}
    </div>
  );
}

/** Alle schreibbaren Felder der Kamera. Zugangsdaten bleiben weg und damit unverändert. */
function payload(cam: CameraFull, patch: Partial<CameraFull> & Record<string, unknown>) {
  const { id, status, info, permissions, has_audio, has_password, has_main_url, has_sub_url, ...rest } = cam;
  return { ...rest, ...patch };
}
function useSave(cam: CameraFull, reload: () => Promise<void>) {
  const { reloadCams } = useApp();
  const [busy, run] = useBusy();
  return [busy, (patch: Record<string, unknown>) => run(async () => { await api(apiPath`/cameras/${cam.id}`, "PUT", payload(cam, patch)); await Promise.all([reload(), reloadCams()]); toast(t("Camera saved.")); }), run] as const;
}

function General({ cam, reload }: { cam: CameraFull; reload: () => Promise<void> }) {
  const { me, reloadCams } = useApp();
  const nav = useNavigate();
  const admin = me.role === "admin";
  const { data: groups } = useLoad<Group[]>("/groups");
  const { f, set, dirty, reset } = useDraft({
    name: cam.name, location: cam.location, enabled: cam.enabled, position: cam.position, group_ids: cam.group_ids,
    conn: { kind: cam.kind, host: cam.host, username: cam.username, password: "", channel: cam.channel, transport: cam.transport, main_url: "", sub_url: "" } as Conn,
  });
  const [busy, save, run] = useSave(cam, reload);
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const { conn, ...p } = f as typeof f & Record<string, unknown>;
    if (admin) Object.assign(p, { host: conn.host, username: conn.username, transport: conn.transport }, conn.password && { password: conn.password }, conn.main_url && { main_url: conn.main_url }, conn.sub_url && { sub_url: conn.sub_url });
    save(p);
  };
  return (
    <form className="stack" style={{ gap: 16 }} onSubmit={submit}>
      <Section title={t("Camera")}>
        <div className="settings">
          <Row label={t("Name")}><input className="input" required maxLength={120} value={f.name} onChange={(e) => set({ ...f, name: e.target.value })} /></Row>
          <Row label={t("Location")}><input className="input" maxLength={200} value={f.location} onChange={(e) => set({ ...f, location: e.target.value })} /></Row>
          <Row label={t("Order")} hint={t("Lower numbers come first.")}><NumberUnit label={t("Order")} unit="" min={0} value={f.position} onChange={(v) => set({ ...f, position: v })} /></Row>
          {admin && <Row label={t("Turned on")} hint={t("When off, there is no live view and no recording.")}><input type="checkbox" className="switch" role="switch" checked={f.enabled} onChange={(e) => set({ ...f, enabled: e.target.checked })} /></Row>}
          {admin && !!groups?.length && <Row as="div" wide label={t("Groups")}><Chips label={t("Groups")} value={f.group_ids} options={groups.map((g) => ({ value: g.id, label: g.name }))} onChange={(v) => set({ ...f, group_ids: v })} /></Row>}
        </div>
      </Section>
      {admin && <Section title={t("Connection")}><ConnRows c={f.conn} set={(conn) => set({ ...f, conn })} existing /></Section>}
      {(cam.kind === "reolink" || admin) && (
        <Section title={t("Maintenance")} tone={admin ? "danger" : undefined}>
          <div className="settings">
            {cam.kind === "reolink" && <Row as="div" label={t("Restart camera")} hint={t("No image or recording for about a minute.")}><button type="button" className="btn" onClick={async () => (await ask(t("Restart camera?"), t("No image or recording for about a minute."), t("Restart"), "primary")) && run(async () => { await api(apiPath`/cameras/${cam.id}/action`, "POST", { action: "reboot" }); toast(t("The camera is restarting.")); })}>{t("Restart")}</button></Row>}
            {admin && <Row as="div" label={t("Remove camera")} hint={t("Also deletes all recordings and events from this camera.")}><button type="button" className="btn danger" onClick={async () => (await ask(t("Remove camera?"), t("“{name}” and all its recordings and events will be permanently deleted, including kept events.", { name: cam.name }), t("Delete camera and recordings"))) && run(async () => { await api(apiPath`/cameras/${cam.id}`, "DELETE"); await reloadCams(); nav("/admin/cameras"); })}>{t("Delete…")}</button></Row>}
          </div>
        </Section>
      )}
      <SaveBar dirty={dirty} busy={busy} onReset={reset} />
    </form>
  );
}

/** Dauer in Stunden, wahlweise in Tagen eingegeben. */
function Hours({ value, onChange, label }: { value: number; onChange: (v: number) => void; label: string }) {
  const [unit, setUnit] = useState(value % 24 === 0 && value >= 24 ? 24 : 1);
  return (
    <span className="unit two">
      <NumInput label={label} min={1} decimals={unit > 1} value={value / unit} onChange={(v) => v !== null && onChange(Math.max(1, Math.round(v * unit)))} />
      <Select label={t("{label}, unit", { label })} value={unit} onChange={(u) => { onChange(Math.max(1, Math.round(value / unit)) * u); setUnit(u); }} options={[{ value: 1, label: t("hours") }, { value: 24, label: t("days") }]} />
    </span>
  );
}

/** Im Ereignismodus wird nur aufgenommen, was ein Ereignis auslöst. Ohne KI oder ohne Auslöser also gar nichts. */
type Triggers = Pick<CameraFull, "kind" | "detect_camera" | "detect_server" | "detect_labels" | "detect_motion_events">;
const nothingTriggers = (c: Triggers) => (!(c.kind === "reolink" && c.detect_camera) && !c.detect_server) || (!c.detect_labels.length && !c.detect_motion_events);

function Recording({ cam, reload }: { cam: CameraFull; reload: () => Promise<void> }) {
  const { f, set, dirty, reset } = useDraft({ record_mode: cam.record_mode, record_sub: cam.record_sub, record_audio: cam.record_audio, record_schedule: cam.record_schedule, retention_hours: cam.retention_hours, event_retention_hours: cam.event_retention_hours, pre_seconds: cam.pre_seconds, post_seconds: cam.post_seconds });
  const [busy, save] = useSave(cam, reload);
  const admin = useApp().me.role === "admin";
  const ctl = useControls(cam);
  const sound = ctl.data?.filter((c) => c.group === "sound") ?? [];
  const mic = sound.find((c) => c.key === "audio");
  const on = f.record_mode !== "off";
  const events = f.record_mode === "events";
  const toDetect = `/admin/cameras/${cam.id}/${TAB_PATH.detect}`;
  const longest = Math.max(f.record_mode === "continuous" ? f.retention_hours : 0, f.event_retention_hours);
  return (
    <form className="stack" style={{ gap: 16 }} onSubmit={(e) => { e.preventDefault(); save(f); }}>
      {!admin && <div className="note">{t("Only an administrator can change recording and retention.")}</div>}
      {/* Nur Administratoren ändern Art, Zeitplan und Aufbewahrung. Gesperrt statt scheinbar bearbeitbar, der Server lehnt es sonst ab. */}
      <fieldset className="lock" disabled={!admin}>
      <Section title={t("Recording")}>
        <div className="settings">
          <Row as="div" label={t("Mode")} hint={events ? <span className="line">{t("Records whatever triggers an event under Detection.")} <Link to={toDetect}>{t("Open Detection")}</Link></span> : undefined}><Seg<CameraFull["record_mode"]> label={t("Recording mode")} value={f.record_mode} options={[{ value: "continuous", label: t("Continuous") }, { value: "events", label: t("Events") }, { value: "off", label: t("Off") }]} onChange={(v) => set({ ...f, record_mode: v })} /></Row>
          {on && <Row as="div" wide label={t("Schedule")} hint={f.record_schedule.length ? undefined : t("Without a schedule, the camera always records.")}><ScheduleEdit value={f.record_schedule} onChange={(v) => set({ ...f, record_schedule: v })} /></Row>}
        </div>
        {events && nothingTriggers(cam) && <div className="note warn"><span>{t("Nothing triggers an event here, so nothing is recorded. Turn on an AI and a trigger under Detection.")} <Link to={toDetect}>{t("Open Detection")}</Link></span></div>}
      </Section>
      {on && (
        <Section title={t("Retention")}>
          <div className="settings">
            {f.record_mode === "continuous" && <Row label={t("Continuous recording")}><Hours label={t("Continuous recording")} value={f.retention_hours} onChange={(v) => set({ ...f, retention_hours: v })} /></Row>}
            <Row label={t("Events")} hint={t("Kept events are not deleted.")}><Hours label={t("Events")} value={f.event_retention_hours} onChange={(v) => set({ ...f, event_retention_hours: v })} /></Row>
            <Row label={t("Pre-roll")}><NumberUnit label={t("Pre-roll")} unit={t("seconds")} min={0} max={120} value={f.pre_seconds} onChange={(v) => set({ ...f, pre_seconds: v })} /></Row>
            <Row label={t("Post-roll")}><NumberUnit label={t("Post-roll")} unit={t("seconds")} min={0} max={300} value={f.post_seconds} onChange={(v) => set({ ...f, post_seconds: v })} /></Row>
          </div>
          {longest > 72 && <div className="note warn">{t("Data protection authorities usually allow no more than 72 hours.")}</div>}
        </Section>
      )}
      {on && (
        <Section title={t("Content")}>
          <div className="settings">
            <Row label={t("Also record the low-resolution sub stream")}><input type="checkbox" className="switch" role="switch" checked={f.record_sub} disabled={!admin} onChange={(e) => set({ ...f, record_sub: e.target.checked })} /></Row>
          </div>
        </Section>
      )}
      </fieldset>
      {/* Mikrofon der Kamera (gilt sofort) und Tonaufnahme (mit Speichern) stehen zusammen, mit einem gemeinsamen Rechtshinweis. */}
      {(on || !!sound.length) && (
        <Section title={t("Sound")}>
          <div className="settings">
            <CtlRows ctl={ctl} items={sound} />
            {on && <Row label={t("Record sound")}><input type="checkbox" className="switch" role="switch" checked={f.record_audio} disabled={!admin} onChange={(e) => set({ ...f, record_audio: e.target.checked })} /></Row>}
          </div>
          {on && f.record_audio && mic && !mic.value && <div className="note warn">{t("The camera microphone is off, so no sound is recorded.")}</div>}
          {((on && f.record_audio) || !!mic?.value) && <div className="note bad">{t("Recording sound is usually not allowed in Germany (§ 201 StGB). Check the legal situation first.")}</div>}
        </Section>
      )}
      <SaveBar dirty={dirty} busy={busy} onReset={reset} />
    </form>
  );
}

const TRIGGERS = ["person", "vehicle", "animal", "motion"] as const;

function Detection({ cam, reload }: { cam: CameraFull; reload: () => Promise<void> }) {
  const admin = useApp().me.role === "admin";
  // Hat die Kamera geschwenkt, liegen die Privatzonen jetzt woanders im Bild. Der Editor zeigt sie dort, wo sie gerade sind,
  // und gespeichert wird diese Lage. Das Bild von jetzt wird damit zum neuen Bezugsbild.
  const view = cam.status?.privacy_view;
  const zonesNow = useMemo(() => {
    if (!view?.tracking || !view.zones) return cam.zones;
    let i = 0;
    return cam.zones.map((z) => (z.mode === "privacy" && z.points.length >= 3 && view.zones![i] ? { ...z, points: view.zones![i++].map(([x, y]) => [Math.round(x * 1e4) / 1e4, Math.round(y * 1e4) / 1e4] as [number, number]) } : z));
    // Nur neu, wenn sich die gespeicherten Zonen ändern. Sonst würde eine Kamerafahrt mitten ins Bearbeiten springen.
  }, [JSON.stringify(cam.zones)]); // eslint-disable-line react-hooks/exhaustive-deps
  const { f, set, dirty, reset } = useDraft({ detect_camera: cam.detect_camera, detect_server: cam.detect_server, detect_labels: cam.detect_labels, detect_motion_events: cam.detect_motion_events, detect_threshold: cam.detect_threshold, motion_sensitivity: cam.motion_sensitivity, zones: zonesNow, face_recognition: !!cam.face_recognition, privacy_full_res: !!cam.privacy_full_res });
  const [busy, save] = useSave(cam, reload);
  const ctl = useControls(cam);
  const camAi = ctl.data?.filter((c) => c.group === "camera-ai") ?? [];
  // Gesichtserkennung braucht den globalen Schalter und mindestens eine bekannte Person. Nur Administratoren sehen beides.
  const { data: faces } = useLoad<PeopleData>(admin ? "/people" : null);
  const faceReady = !!faces?.enabled && !!faces.people.length;
  const triggers = [...f.detect_labels, ...(f.detect_motion_events ? ["motion"] : [])];
  const faceHint = !faces ? undefined
    : !faces.enabled ? <span className="line">{t("Face recognition is off for the whole system.")} <Link to="/admin/people">{t("Turn it on under Known people")}</Link></span>
    : !faces.people.length ? <span className="line">{t("No known people yet.")} <Link to="/admin/people">{t("Add people")}</Link></span>
    : f.face_recognition ? <>
      <span className="line">{t("Uses a full-resolution frame when a person is detected.")}</span>
      {!f.detect_labels.includes("person") && <span className="line warn">{t("People do not trigger an event here, so nobody is recognised.")}</span>}
    </> : undefined;
  return (
    <form className="stack" style={{ gap: 16 }} onSubmit={(e) => { e.preventDefault(); save(f); }}>
      {!admin && <div className="note">{t("Only an administrator can change what triggers an event and the zones.")}</div>}
      <fieldset className="lock" disabled={!admin}>
      <Section title={t("Detection")}>
        <div className="settings">
          {cam.kind === "reolink" && <Row label={t("Use camera AI")} hint={t("The camera reports people, vehicles and animals itself. Saves server power.")}><input type="checkbox" className="switch" role="switch" checked={f.detect_camera} disabled={!admin} onChange={(e) => set({ ...f, detect_camera: e.target.checked })} /></Row>}
          {cam.kind === "reolink" && f.detect_camera && <CtlRows ctl={ctl} items={camAi} label={(c) => t("Camera AI: {label}", { label: c.label })} />}
          <Row label={t("Use server AI")} hint={t("Ophanim checks the image itself. More accurate, with zones and image-area search.")}><input type="checkbox" className="switch" role="switch" checked={f.detect_server} disabled={!admin} onChange={(e) => set({ ...f, detect_server: e.target.checked })} /></Row>
          {f.detect_server && <Row as="div" label={t("Server AI: minimum confidence")} hint={t("Higher means fewer false alarms.")}><Range label={t("Server AI: minimum confidence")} value={Math.round(f.detect_threshold * 100)} min={20} max={95} unit=" %" disabled={!admin} onCommit={(v) => set({ ...f, detect_threshold: v / 100 })} /></Row>}
          {f.detect_server && <Row as="div" label={t("Server AI: motion sensitivity")}><Range label={t("Server AI: motion sensitivity")} value={f.motion_sensitivity} min={1} max={100} disabled={!admin} onCommit={(v) => set({ ...f, motion_sensitivity: v })} /></Row>}
          <Row as="div" wide label={t("Triggers an event")}>
            <Chips label={t("Triggers")} value={triggers} options={TRIGGERS.map((l) => ({ value: l, label: l === "motion" ? t("Any motion") : labelName(l), color: `var(--ev-${l})` }))}
              onChange={(v) => set({ ...f, detect_labels: v.filter((x) => x !== "motion"), detect_motion_events: v.includes("motion") })} />
          </Row>
          {admin && faces && <Row label={t("Recognise known people")} hint={faceHint}><input id="cam-faces" type="checkbox" className="switch" role="switch" checked={f.face_recognition} disabled={!faceReady && !f.face_recognition} onChange={(e) => set({ ...f, face_recognition: e.target.checked })} /></Row>}
        </div>
        {cam.record_mode === "events" && nothingTriggers({ ...f, kind: cam.kind }) && <div className="note warn">{t("Nothing triggers an event here, so nothing is recorded. Turn on an AI and a trigger.")}</div>}
      </Section>
      {/* Privatzonen wirken auch ohne Server-KI, deshalb steht der Abschnitt immer da. */}
      <Section title={t("Zones")} about={`${f.detect_server ? t("Watch: events only trigger here. Ignore: never here.") : t("Without server AI, only privacy zones apply.")} ${t("Privacy zone: blurred before anything is stored or shown.")} ${cam.info?.ptz || cam.info?.zoom ? t("Watch and ignore zones apply only in the home position, privacy zones move with the camera.") : ""}`}>
        <ZoneEditor cam={cam} zones={f.zones} server={f.detect_server} onChange={(zones) => set({ ...f, zones })} />
        {f.zones.some((z) => z.mode === "privacy") && <>
          <div className="settings" style={{ marginTop: 12 }}>
            <Row label={t("Privacy zone in full resolution")} hint={fullResHint(cam)}>
              <input type="checkbox" className="switch" role="switch" checked={f.privacy_full_res} disabled={!admin} onChange={(e) => set({ ...f, privacy_full_res: e.target.checked })} />
            </Row>
          </div>
          <PrivacyNotes cam={cam} server={f.detect_server} camAi={cam.kind === "reolink" && f.detect_camera} view={view} />
        </>}
      </Section>
      </fieldset>
      <SaveBar dirty={dirty} busy={busy} onReset={reset} />
    </form>
  );
}

/** Mit Privatzone wird der Hauptstream neu kodiert, ab Werk höchstens in 2560×1440. Die volle Auflösung kostet gut doppelt so viel. */
const fullResHint = (cam: CameraFull) => {
  const src = cam.status?.privacy?.find((r) => r.stream === "main")?.source;
  const res = src && src[0] ? t("The camera sends {w}×{h}.", { w: src[0], h: src[1] }) : "";
  return `${t("Blurs and records in the camera's full resolution, for example 4K, instead of at most 2560×1440. Needs about twice the CPU time and storage.")} ${res}`.trim();
};

/** Was eine Privatzone kostet und wo das Original trotzdem noch liegt. Knapp, weil es neben dem Editor steht. */
function PrivacyNotes({ cam, server, camAi, view }: { cam: CameraFull; server: boolean; camAi: boolean; view?: CamStatus["privacy_view"] }) {
  return (
    <div className="stack" style={{ gap: 8, marginTop: 12 }}>
      {view?.tracking && view.state === "searching" && <div className="note warn">{t("Ophanim is looking for the zone in the current image. Until it finds it, the whole image is blurred.")}</div>}
      <div className="note">
        {view?.tracking && <span className="line">{t("The zone moves with the camera when it pans or zooms. If Ophanim loses it, the whole image is blurred until it finds it again.")}</span>}
        <span className="line">{t("People in the room in front of the zone become sharp once they reach below its lower edge. Whoever lies entirely inside the zone counts as outside: no event, no face recognition.")}</span>
        <span className="line">{t("Ophanim re-encodes this camera for it. That takes about one to two CPU cores, and the live view is about half a second behind.")}</span>
      </div>
      {!server && <div className="note warn">{t("Without server AI, nobody becomes sharp. Recording still works.")}</div>}
      {camAi && <div className="note warn">{t("The camera AI also sees through the window and can report events from outside. Use only the server AI for this camera.")}</div>}
      {cam.kind === "reolink" && <div className="note warn">{t("The camera's SD card records without the blur. Ophanim does not show it for this camera.")} <Link to={`/admin/cameras/${cam.id}/sd`}>{t("Turn off SD recording")}</Link></div>}
    </div>
  );
}

function ZoneEditor({ cam, zones, server, onChange }: { cam: CameraFull; zones: Zone[]; server: boolean; onChange: (z: Zone[]) => void }) {
  const [draft, setDraft] = useState<[number, number][] | null>(null);
  const [drag, setDrag] = useState<[number, number] | null>(null);
  const pos = (e: React.PointerEvent): [number, number] => { const r = e.currentTarget.getBoundingClientRect(); return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))]; };
  const patch = (i: number, p: Partial<Zone>) => onChange(zones.map((z, j) => (i === j ? { ...z, ...p } : z)));
  // Ignorieren ist grau und schraffiert, nicht rot: Rot steht nur für Löschen. Privatzonen sind mattiert wie Milchglas.
  const col = (z: Zone) => (z.mode === "ignore" ? "var(--ink-3)" : z.mode === "privacy" ? "#fff" : "#57c2ad");
  const privacy = zones.filter((z) => z.mode === "privacy");
  const P = (pts: [number, number][]) => pts.map(([x, y]) => `${x * 1600},${y * 900}`).join(" ");
  const finish = () => { if (draft && draft.length >= 3) onChange([...zones, { name: server ? t("Zone {n}", { n: zones.length + 1 }) : t("Privacy zone {n}", { n: zones.length + 1 }), mode: server ? "include" : "privacy", points: draft, labels: [], dwell: 0 }]); setDraft(null); };
  return (
    <div className="stack">
      <div className="zone-edit">
        <Img path={apiPath`/cameras/${cam.id}/snapshot.jpg`} alt={t("Current camera image")} draggable={false} />
        {/* Vorschau der Weichzeichnung: dasselbe Bild unscharf, auf die Privatzonen beschnitten. */}
        {!!privacy.length && <Img path={apiPath`/cameras/${cam.id}/snapshot.jpg`} alt="" className="zone-frost" draggable={false} style={{ clipPath: `url(#zone-frost-${cam.id})` }} />}
        <svg viewBox="0 0 1600 900" preserveAspectRatio="none"
          onPointerDown={(e) => { if (draft) setDraft([...draft, pos(e)]); }}
          onPointerMove={(e) => { if (drag) { const [i, k] = drag, p = pos(e); patch(i, { points: zones[i].points.map((q, j) => (j === k ? p : q)) }); } }}
          onPointerUp={() => setDrag(null)} onPointerLeave={() => setDrag(null)}>
          <defs><clipPath id={`zone-frost-${cam.id}`} clipPathUnits="objectBoundingBox">{privacy.map((z, i) => <polygon key={i} points={z.points.map(([x, y]) => `${x},${y}`).join(" ")} />)}</clipPath>
            <pattern id="zone-hatch" width="28" height="28" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="28" height="28" style={{ fill: "var(--ink-3)", fillOpacity: 0.25 }} /><rect width="9" height="28" style={{ fill: "var(--ink-3)", fillOpacity: 0.8 }} /></pattern></defs>
          {zones.map((z, i) => <g key={i}><polygon points={P(z.points)} strokeWidth={4} style={z.mode === "ignore" ? { fill: "url(#zone-hatch)", stroke: col(z), strokeWidth: 5, strokeDasharray: "18 10" } : z.mode === "privacy" ? { fill: "#fff", fillOpacity: 0.12, stroke: col(z), strokeWidth: 4 } : { fill: col(z), fillOpacity: 0.24, stroke: col(z) }} />
            {!draft && z.points.map(([x, y], k) => <circle key={k} cx={x * 1600} cy={y * 900} r={13} fill="#fff" strokeWidth={4} style={{ stroke: col(z), cursor: "grab" }} onPointerDown={(e) => { e.stopPropagation(); setDrag([i, k]); }} />)}</g>)}
          {draft && <g><polyline points={P(draft)} fill="none" stroke="#fff" strokeWidth={5} />{draft.map(([x, y], k) => <circle key={k} cx={x * 1600} cy={y * 900} r={12} fill="#0e7766" stroke="#fff" strokeWidth={4} />)}</g>}
        </svg>
      </div>
      {draft ? <div className="row"><span className="grow muted">{t("Click the image to set corners ({n} set).", { n: draft.length })}</span><button type="button" className="btn" onClick={() => setDraft(null)}>{t("Discard")}</button><button type="button" className="btn primary" disabled={draft.length < 3} onClick={finish}>{t("Finish zone")}</button></div>
        : <div><button type="button" className="btn" onClick={() => setDraft([])}><Plus size={17} />{t("Draw zone")}</button></div>}
      {!!zones.length && <div className="settings">{zones.map((z, i) => (
        <div className="zone-row" key={i} style={{ "--c": z.mode === "privacy" ? "var(--ink-2)" : col(z) } as React.CSSProperties}>
          <input className="input" aria-label={t("Zone name")} value={z.name} onChange={(e) => patch(i, { name: e.target.value })} />
          <Select label={t("Zone type")} value={z.mode} onChange={(v) => patch(i, { mode: v as Zone["mode"] })} options={[...(server || z.mode !== "privacy" ? [{ value: "include", label: t("Watch") }, { value: "ignore", label: t("Ignore") }] : []), { value: "privacy", label: t("Privacy zone") }]} />
          {/* Zweite Zeile: was die Zone erkennt und wie lange jemand verweilen muss. So bleibt die erste Zeile auch auf Deutsch und bei 1100 px heil. */}
          {z.mode === "include" && <div className="zone-more">
            <Chips label={t("Detects")} value={z.labels.length ? z.labels : ["person", "vehicle", "animal"]} options={["person", "vehicle", "animal"].map((l) => ({ value: l, label: labelName(l) }))} onChange={(v) => patch(i, { labels: v.length === 3 ? [] : v })} />
            <span className="unit zone-dwell"><span aria-hidden>{t("Dwell time")}</span><NumInput label={t("Dwell time")} min={0} max={600} value={z.dwell} onChange={(v) => v !== null && patch(i, { dwell: v })} /><span>{t("seconds")}</span></span>
          </div>}
          <button type="button" className="btn quiet icon zone-del" aria-label={t("Remove {name}", { name: z.name })} title={t("Remove {name}", { name: z.name })} onClick={() => onChange(zones.filter((_, j) => j !== i))}><Trash2 size={17} aria-hidden /></button>
        </div>
      ))}</div>}
    </div>
  );
}

// admin: Einstellung, mit der sich Aufnahmen verhindern ließen (Privatmodus, SD-Aufnahme, Stream, Erkennung der Kamera).
interface Ctl { key: string; section: string; group?: string; label: string; kind: "switch" | "range" | "select"; value: any; hint: string; min?: number; max?: number; unit?: string; options?: { value: any; label: string }[]; admin?: boolean }

// Diese Gruppen stehen neben ihrem Partner statt im Reiter Kameraeinstellungen: Kamera-KI unter "Kamera-KI nutzen",
// SD-Aufnahme im Reiter SD-Karte, das Mikrofon neben "Ton aufnehmen". Die Gruppe ist die feste Sprungmarke aus reolink.py.
const PLACED = new Set(["camera-ai", "sd-card", "sound"]);

/** Einstellungen, die in der Kamera liegen. Jede Änderung geht sofort an die Kamera, ohne Speichern. */
function useControls(cam: CameraFull) {
  const { data, error, set, reload } = useLoad<Ctl[]>(cam.kind === "reolink" ? apiPath`/cameras/${cam.id}/controls` : null);
  const [busy, setBusy] = useState("");
  const change = async (key: string, value: any) => {
    setBusy(key);
    try { set(await api<Ctl[]>(apiPath`/cameras/${cam.id}/controls`, "PUT", { key, value })); toast(t("Saved.")); } catch (e) { toastError(e); } finally { setBusy(""); }
  };
  return { data, error, reload, busy, change };
}

/**
 * Zeilen für Kameraeinstellungen. Außerhalb des Reiters Kameraeinstellungen (lead) sagt die erste Zeile, dass sie sofort gilt,
 * und eine gesperrte Zeile, warum sie gesperrt ist.
 */
function CtlRows({ ctl, items, label = (c) => c.label, lead = true }: { ctl: ReturnType<typeof useControls>; items: Ctl[]; label?: (c: Ctl) => string; lead?: boolean }) {
  const isAdmin = useApp().me.role === "admin";
  return <>{items.map((c, i) => {
    const locked = !!c.admin && !isAdmin, off = ctl.busy === c.key || locked, l = label(c);
    const extra = lead ? [i === 0 && t("Stored in the camera, applies immediately."), locked && t("Only an administrator can change this.")].filter(Boolean).join(" ") : "";
    const hint = [c.hint, extra].filter(Boolean).join(" ");
    return (
      <Row as="div" key={c.key} label={l} hint={hint || undefined}>
        {c.kind === "switch" ? <input type="checkbox" className="switch" role="switch" aria-label={l} checked={!!c.value} disabled={off} onChange={(e) => ctl.change(c.key, e.target.checked)} />
          : c.kind === "range" ? <Range label={l} value={c.value ?? c.min!} min={c.min!} max={c.max!} unit={c.unit} disabled={locked} onCommit={(v) => ctl.change(c.key, v)} />
          : <Select label={l} disabled={off} value={String(c.value)} onChange={(v) => { const o = c.options!.find((x) => String(x.value) === v); o && ctl.change(c.key, o.value); }} options={[...(c.options!.some((o) => o.value === c.value) ? [] : [{ value: String(c.value), label: String(c.value) }]), ...c.options!.map((o) => ({ value: String(o.value), label: String(o.label) }))]} />}
      </Row>
    );
  })}</>;
}

function Device({ cam }: { cam: CameraFull }) {
  const isAdmin = useApp().me.role === "admin";
  const ctl = useControls(cam);
  const { error, reload } = ctl;
  const data = ctl.data?.filter((c) => !PLACED.has(c.group ?? ""));
  const loc = useLocation();
  // Mit #privacy-and-sharing in der Adresse springt die Seite gleich zum Abschnitt.
  useEffect(() => {
    const target = data && loc.hash.length > 1 ? document.getElementById(decodeURIComponent(loc.hash.slice(1))) : null;
    target?.scrollIntoView({ block: "start" });
  }, [!!data, loc.hash]);
  if (error) return <Empty title={error}><button className="btn" onClick={reload}>{t("Try again")}</button></Empty>;
  if (!data) return <p className="muted">{t("Loading settings.")}</p>;
  const sections = [...new Set(data.map((c) => c.section))];
  const anchor = (s: string) => data.find((c) => c.section === s)?.group || `ctl-${s}`;
  const go = (s: string) => {
    history.replaceState(history.state, "", `#${anchor(s)}`);
    document.getElementById(anchor(s))?.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  };
  return (
    <div className="stack" style={{ gap: 16 }}>
      <div className="note">{t("Changes are sent to the camera immediately.")}{!isAdmin && data.some((c) => c.admin) && ` ${t("Some settings, such as privacy mode, the image and the stream, can only be changed by an administrator.")}`}</div>
      {sections.length > 3 && <nav className="jumpbar" aria-label={t("Sections")}>{sections.map((s) => <button key={s} type="button" className="chip" onClick={() => go(s)}>{s}</button>)}</nav>}
      {sections.map((s) => (
        <div key={s} id={anchor(s)} className="jump-target"><Section title={s}>
          <div className="settings"><CtlRows ctl={ctl} items={data.filter((c) => c.section === s)} lead={false} /></div>
        </Section></div>
      ))}
    </div>
  );
}

function SdCard({ cam }: { cam: CameraFull }) {
  const [day, setDay] = useState(() => toLocalInput(Date.now() / 1000).slice(0, 10));
  const [list, setList] = useState<{ start: number; end: number; size: number; triggers: string[] }[] | null>(null);
  const [err, setErr] = useState("");
  const [play, setPlay] = useState<string | null>(null);
  const [busy, run] = useBusy();
  // Was in dieser Sitzung schon kopiert wurde, bekommt keinen Knopf mehr.
  const [copied, setCopied] = useState<Set<number>>(() => new Set());
  const ctl = useControls(cam);
  const sd = ctl.data?.filter((c) => c.group === "sd-card") ?? [];
  // Die Karte nimmt das Original auf. Mit Privatzone zeigt Ophanim sie nicht, nur der Schalter zum Abschalten bleibt.
  const shielded = cam.zones.some((z) => z.mode === "privacy");
  useEffect(() => {
    if (shielded) return;
    let off = false;
    setList(null); setErr("");
    const a = fromLocalInput(`${day}T00:00`);
    api(apiPath`/cameras/${cam.id}/sd?start=${a}&end=${a + 86399}`).then((r) => !off && setList(r)).catch((e) => !off && setErr(e.message));
    return () => { off = true; };
  }, [day, cam.id, shielded]);
  const trig = (x: string) => ({ person: t("Person"), vehicle: t("Vehicle"), animal: t("Animal"), motion: t("Motion"), visitor: t("Doorbell"), package: t("Package"), face: t("Face") } as Record<string, string>)[x] ?? x;
  return (
    <div className="stack" style={{ gap: 16 }}>
      {!!sd.length && <Section title={t("Settings")}><div className="settings"><CtlRows ctl={ctl} items={sd} /></div></Section>}
      {shielded ? <Section title={t("Recordings on the card")}><div className="note">{t("This camera has a privacy zone. The SD card records it without the blur, so Ophanim does not show or import it.")}</div></Section>
      : <Section flush title={t("Recordings on the card")} about={t("Recordings that exist only on the camera's SD card, for example from a time without connection.")} action={<span style={{ width: 170 }}><DateTime date label={t("Day")} value={day} max={toLocalInput(Date.now() / 1000).slice(0, 10)} onChange={(v) => v && setDay(v)} /></span>}>
        {err && <div className="note bad" style={{ margin: "0 20px 12px" }}>{err}</div>}
        {!list && !err && <p className="muted" style={{ padding: "0 20px 12px" }}>{t("Reading the SD card.")}</p>}
        {list && !list.length && <Empty title={t("No recordings on this day")}><p>{t("No card inserted or SD recording is off.")}</p></Empty>}
        {!!list?.length && <div className="scroll-x"><table className="list"><thead><tr><th>{t("Start")}</th><th>{t("Length")}</th><th className="opt">{t("Triggers")}</th><th className="opt">{t("Size")}</th><th /></tr></thead><tbody>{list.map((f) => (
          <tr key={f.start}><td className="num">{fTime(f.start)}</td><td className="num">{fDuration(f.end - f.start)}</td><td className="opt">{f.triggers.map(trig).join(", ") || t("Schedule")}</td><td className="opt num">{fBytes(f.size)}</td>
            <td><div className="row" style={{ justifyContent: "flex-end" }}><button className="btn quiet" onClick={() => setPlay(`/api${apiPath`/cameras/${cam.id}/sd/stream?start=${f.start}&end=${f.end}`}`)}>{t("View")}</button>{copied.has(f.start) ? <span className="muted small">{t("Copied")}</span> : <button className="btn" disabled={busy} onClick={() => run(async () => { await api(apiPath`/cameras/${cam.id}/sd/import`, "POST", { start: f.start, end: f.end }); setCopied((s) => new Set(s).add(f.start)); toast(t("Recording copied to Ophanim.")); })}>{t("Copy to Ophanim")}</button>}</div></td></tr>))}</tbody></table></div>}
        {play && <Dialog wide title={t("Recording from the SD card")} onClose={() => setPlay(null)}><video src={play} controls autoPlay style={{ width: "100%", background: "var(--well)", aspectRatio: "16/9" }} /></Dialog>}
      </Section>}
    </div>
  );
}
