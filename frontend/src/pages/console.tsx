import { locale, t } from "../i18n";
import { ArrowDown, ArrowDownLeft, ArrowDownRight, ArrowLeft, ArrowRight, ArrowUp, ArrowUpLeft, ArrowUpRight, Crosshair, Minus, Plus, Save, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, apiPath, type Camera } from "../api";
import { useApp } from "../app";
import { ask, Range, toast, toastError, useLoad } from "../ui";

interface State {
  online: boolean; error?: string; presets?: { id: number; name: string }[]; spotlight_on?: boolean | null; auto_track?: boolean | null;
  wifi_signal?: number | null; siren_on?: boolean | null;
}
const fps = (n: number) => (Math.round(n * 10) / 10).toLocaleString(locale());
const PAD: [string, typeof ArrowUp, string][] = [
  ["leftup", ArrowUpLeft, t("Up left")], ["up", ArrowUp, t("Up")], ["rightup", ArrowUpRight, t("Up right")],
  ["left", ArrowLeft, t("Left")], ["guard", Crosshair, t("Home position")], ["right", ArrowRight, t("Right")],
  ["leftdown", ArrowDownLeft, t("Down left")], ["down", ArrowDown, t("Down")], ["rightdown", ArrowDownRight, t("Down right")],
];

/** Bedienpult einer einzelnen Kamera. Zeigt nur, was Kamera und Rechte hergeben. */
export function Console({ cam }: { cam: Camera }) {
  const { can } = useApp();
  const { data: st, reload } = useLoad<State>(apiPath`/cameras/${cam.id}/state`, 5000);
  const [speed, setSpeed] = useState(25);
  const moving = useRef(false);
  const [name, setName] = useState("");
  // Schalter springen sofort um. Die Kamera bestätigt beim nächsten Abruf, dann gilt wieder ihr Zustand.
  const [want, setWant] = useState<{ track?: boolean; light?: boolean }>({});
  useEffect(() => setWant({}), [st]);
  // Ob der Rundgang läuft, meldet die Kamera nicht. Wir merken uns, was hier geschaltet wurde; Schwenken von Hand beendet ihn.
  const [patrol, setPatrol] = useState(false);
  useEffect(() => setPatrol(false), [cam.id]);
  const i = cam.info;
  const post = async (path: string, body: object, done?: string) => { try { await api(apiPath`/cameras/${cam.id}` + path, "POST", body); if (done) toast(done); setTimeout(reload, 900); } catch (e) { toastError(e); } };
  const move = (m: string) => { moving.current = true; setPatrol(false); post("/ptz", { move: m, speed }); };
  const stop = () => { if (!moving.current) return; moving.current = false; post("/ptz", { move: "stop" }); };
  useEffect(() => { addEventListener("pointerup", stop); addEventListener("blur", stop); return () => { stop(); removeEventListener("pointerup", stop); removeEventListener("blur", stop); }; }, [cam.id]);
  const hold = (m: string) => ({
    onPointerDown: (e: React.PointerEvent) => { e.preventDefault(); move(m); },
    onKeyDown: (e: React.KeyboardEvent) => { if ((e.key === "Enter" || e.key === " ") && !e.repeat) { e.preventDefault(); move(m); } },
    onKeyUp: stop,
  });
  const act = (action: string, done?: string) => post("/action", { action }, done);
  const freeId = () => { const used = new Set(st?.presets?.map((p) => p.id)); for (let n = 1; n < 64; n++) if (!used.has(n)) return n; return 63; };
  const off = cam.kind === "reolink" && st && !st.online;

  return (
    <aside className="pult" aria-label={t("Control panel")}>
      {off && <div className="note bad">{t("The camera control is not responding. Check that the camera is on and reachable.")}</div>}
      {i.ptz && can(cam.id, "ptz") && (
        <div className="box">
          <h3>{t("Pan and zoom")}</h3>
          <div className="dial">
            {PAD.map(([m, Icon, label], n) => m === "guard"
              ? <button key={m} className="hub" disabled={!i.guard || !!off} aria-label={label} title={label} onClick={() => { setPatrol(false); act("guard_goto"); }}><Icon size={22} /></button>
              : <button key={m} className={`spoke s${n}`} disabled={!!off} aria-label={label} title={label} {...hold(m)}><Icon size={18} /></button>)}
          </div>
          {i.zoom && <div className="zoom"><button className="btn icon" aria-label={t("Zoom out")} {...hold("zoomout")} disabled={!!off}><Minus size={18} /></button><span>{t("Zoom")}</span><button className="btn icon" aria-label={t("Zoom in")} {...hold("zoomin")} disabled={!!off}><Plus size={18} /></button></div>}
          <label className="field"><span>{t("Speed")}</span><Range value={speed} min={1} max={64} onCommit={setSpeed} /></label>
          <div className="keys">
            {i.auto_track && <label className="swrow"><span>{t("Auto-tracking")}</span><input type="checkbox" className="switch" role="switch" checked={want.track ?? !!st?.auto_track} disabled={!!off} onChange={(e) => { setWant({ ...want, track: e.target.checked }); act(e.target.checked ? "track_on" : "track_off"); }} /></label>}
            {i.patrol && <label className="swrow"><span>{t("Patrol")}</span><input type="checkbox" className="switch" role="switch" checked={patrol} disabled={!!off} onChange={(e) => { setPatrol(e.target.checked); act(e.target.checked ? "patrol_on" : "patrol_off", e.target.checked ? t("Patrol started.") : t("Patrol stopped.")); }} /></label>}
          </div>
        </div>
      )}
      {i.ptz && can(cam.id, "ptz") && (
        <div className="box">
          <h3>{t("Positions")}</h3>
          {st?.presets?.length ? <div className="stack tight">{st.presets.map((p) => (
            <div className="row" key={p.id} style={{ flexWrap: "nowrap" }}><button className="btn grow" onClick={() => { setPatrol(false); post("/preset/goto", { id: p.id }); }}>{p.name}</button>
              {can(cam.id, "configure") && <button className="btn quiet icon" aria-label={t("Delete {name}", { name: p.name })} onClick={async () => (await ask(t("Delete position?"), t("“{name}” will be deleted from the camera.", { name: p.name }), t("Delete position"))) && post("/preset/delete", { id: p.id })}><Trash2 size={16} /></button>}
            </div>))}</div> : <p className="muted small">{t("No positions saved yet.")}</p>}
          {can(cam.id, "configure") && (
            <form className="row" style={{ flexWrap: "nowrap" }} onSubmit={(e) => { e.preventDefault(); post("/preset/save", { id: freeId(), name }, t("Position saved.")); setName(""); }}>
              <input className="input" required maxLength={30} placeholder={t("Name")} aria-label={t("Position name")} value={name} onChange={(e) => setName(e.target.value)} /><button className="btn icon" aria-label={t("Save current position")} title={t("Save current position")}><Save size={17} /></button>
            </form>
          )}
          {i.guard && can(cam.id, "configure") && <button className="btn" onClick={() => act("guard_set", t("Home position saved."))}>{t("Set home position here")}</button>}
        </div>
      )}
      {can(cam.id, "control") && (
        <div className="box">
          <h3>{t("Light and alarm")}</h3>
          <div className="keys">
            {i.spotlight && <label className="swrow"><span>{t("Spotlight")}</span><input type="checkbox" className="switch" role="switch" checked={want.light ?? !!st?.spotlight_on} disabled={!!off} onChange={(e) => { setWant({ ...want, light: e.target.checked }); act(e.target.checked ? "light_on" : "light_off"); }} /></label>}
            {i.siren && <button className="btn" onClick={() => act("siren_on", t("Siren sounds for 30 seconds."))}>{t("Siren on")}</button>}
            {i.siren && <button className="btn" onClick={() => act("siren_off", t("Siren off."))}>{t("Siren off")}</button>}
            <button className="btn" onClick={() => act("alarm", t("Alarm triggered."))}>{t("Trigger alarm")}</button>
          </div>
        </div>
      )}
      <div className="box">
        <h3>{t("Camera")}</h3>
        <dl className="kv small">
          {i.model && <><dt>{t("Model")}</dt><dd>{i.model}</dd></>}
          {cam.location && <><dt>{t("Place")}</dt><dd>{cam.location}</dd></>}
          {st?.wifi_signal != null && <><dt>{t("Wi-Fi")}</dt><dd>{st.wifi_signal < 0 ? `${st.wifi_signal} dBm` : t("{n} of 4", { n: st.wifi_signal })}</dd></>}
          {cam.status.recorders.map((r) => <div key={r.stream} style={{ display: "contents" }}><dt>{r.stream === "main" ? t("Main stream recording") : t("Sub stream recording")}</dt><dd>{r.state === "recording" ? t("running") : r.state === "paused" ? t("paused by schedule") : r.state === "starting" ? t("starting") : r.error}{r.probe && <> (<span className="nowrap">{r.probe.width}×{r.probe.height}</span>, {r.probe.codec.toUpperCase().replace("H", "H.")}{r.probe.fps > 0 && <>, <span className="nowrap">{t("{n} fps", { n: fps(r.probe.fps) })}</span></>})</>}</dd></div>)}
          {/* Die Server-KI prüft absichtlich nur einige Bilder je Sekunde. Ohne Hinweis liest sich die Zahl wie eine langsame Kamera. */}
          {cam.status.detector && <><dt>{t("Analysis")}</dt><dd className="num" title={t("Server AI deliberately checks only a few frames per second. Recording keeps the full frame rate.")}>{t("checks {n} frames/s", { n: fps(cam.status.detector.fps) })}</dd></>}
        </dl>
        {can(cam.id, "configure") && <Link className="btn" to={`/admin/cameras/${cam.id}`}>{t("Open settings")}</Link>}
      </div>
    </aside>
  );
}
