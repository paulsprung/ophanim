import { Camera, Check as Tick, ScanFace } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError, DEMO, upload, type EnrollFrame, type EnrollState, type Pose } from "../api";
import { applyLang, t } from "../i18n";
import { Check } from "../ui";
import { Mark } from "../wheels";

// Einlernen mit dem Handy, ohne Anmeldung: Der Link ist die Berechtigung. Die Person willigt selbst ein, dann nimmt die
// Frontkamera alle 600 ms ein Bild auf, bis der Server geradeaus, links, rechts, oben und unten gesehen hat.

const ORDER: Pose[] = ["center", "left", "right", "up", "down"];
const SAY: Record<Pose, string> = {
  center: t("Look straight at the camera"), left: t("Slowly turn your head to the left"), right: t("Slowly turn your head to the right"),
  up: t("Slowly tilt your head up"), down: t("Slowly tilt your head down"),
};
const EVERY = 600;
const MAX_W = 1280;
const EXPIRED = () => t("The link has expired or has already been used. Ask an administrator for a new one.");

type Phase = "load" | "fail" | "expired" | "consent" | "capture" | "done";
type Cam = "off" | "starting" | "on" | "fallback";

/** Bild als JPEG, höchstens 1280 px breit. Ungespiegelt: Die Blickrichtung schätzt der Server am Rohbild. */
function toJpeg(src: CanvasImageSource, w: number, h: number): Promise<Blob | null> {
  const s = Math.min(1, MAX_W / w), c = document.createElement("canvas");
  c.width = Math.round(w * s); c.height = Math.round(h * s);
  c.getContext("2d")!.drawImage(src, 0, 0, c.width, c.height);
  return new Promise((res) => c.toBlob(res, "image/jpeg", 0.85));
}

export default function EnrollPage({ token }: { token: string }) {
  const [phase, setPhase] = useState<Phase>("load");
  const [st, setSt] = useState<EnrollState | null>(null);
  const [msg, setMsg] = useState("");
  const [agree, setAgree] = useState(false);
  const [busy, setBusy] = useState(false);
  const [cam, setCam] = useState<Cam>("off");
  const [why, setWhy] = useState<{ text: string; retry: boolean } | null>(null);
  const [hint, setHint] = useState("");
  const [sending, setSending] = useState(false);
  const video = useRef<HTMLVideoElement>(null);
  const file = useRef<HTMLInputElement>(null);
  const stream = useRef<MediaStream | null>(null);
  const live = useRef({ phase, cam, have: [] as Pose[] });
  live.current = { phase, cam, have: st?.poses ?? [] };

  const stopCam = useCallback(() => {
    stream.current?.getTracks().forEach((x) => x.stop());
    stream.current = null;
    if (video.current) video.current.srcObject = null;
  }, []);

  const fail = useCallback((e: unknown) => {
    if (e instanceof ApiError && e.status === 404) { stopCam(); setMsg(e.message || EXPIRED()); setPhase("expired"); return true; }
    if (e instanceof ApiError && e.status === 403) { stopCam(); setCam("off"); setPhase("consent"); return true; }
    return false;
  }, [stopCam]);

  const load = useCallback(async () => {
    setPhase("load");
    try {
      const s = await api<EnrollState>(`/enroll/${token}`);
      setSt(s);
      setPhase(s.consented ? "capture" : "consent");
    } catch (e) {
      if (!fail(e)) { setMsg((e as Error).message); setPhase("fail"); }
    }
  }, [token, fail]);

  useEffect(() => {
    // Wie die Anmeldung: Die Seite spricht die Sprache des Servers, auch auf einem Handy, das Ophanim nie gesehen hat.
    if (!DEMO) api<{ language?: string }>("/auth/state").then((s) => applyLang(s.language)).catch(() => {});
    load();
    return stopCam;
  }, [load, stopCam]);

  const startCam = useCallback(async () => {
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      setWhy({ text: t("The camera cannot be opened in this browser."), retry: false }); setCam("fallback"); return;
    }
    setCam("starting"); setWhy(null);
    try {
      const s = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "user", width: { ideal: MAX_W } }, audio: false });
      if (live.current.phase !== "capture" || document.visibilityState === "hidden") { s.getTracks().forEach((x) => x.stop()); setCam("off"); return; }
      const v = video.current;
      if (!v) { s.getTracks().forEach((x) => x.stop()); setCam("off"); return; }
      stream.current = s;
      v.srcObject = s;
      await v.play().catch(() => {});
      setCam("on");
    } catch (e) {
      const denied = (e as Error).name === "NotAllowedError" || (e as Error).name === "SecurityError";
      setWhy({ text: denied ? t("Camera access was denied.") : t("The camera cannot be opened in this browser."), retry: true });
      setCam("fallback");
    }
  }, []);

  // Wer die Einwilligung schon gegeben hat und den Link erneut öffnet, landet direkt bei der Kamera.
  useEffect(() => { if (phase === "capture" && live.current.cam === "off") startCam(); }, [phase, startCam]);

  // Im Hintergrund bleibt die Kamera aus. Zurück auf der Seite startet sie wieder.
  useEffect(() => {
    const f = () => {
      const { phase: p, cam: c } = live.current;
      if (document.visibilityState === "hidden") { if (c === "on" || c === "starting") { stopCam(); setCam("off"); } }
      else if (p === "capture" && c === "off") startCam();
    };
    document.addEventListener("visibilitychange", f);
    return () => document.removeEventListener("visibilitychange", f);
  }, [startCam, stopCam]);

  const finished = useCallback(() => { stopCam(); setCam("off"); setHint(""); setPhase("done"); }, [stopCam]);

  const send = useCallback(async (blob: Blob) => {
    try {
      const r = await upload<EnrollFrame>(`/enroll/${token}/frame`, new File([blob], "frame.jpg", { type: "image/jpeg" }));
      // Kurzes Zucken, wenn sich ein Bogen füllt. Nicht jedes Gerät kann das.
      if (r.accepted && r.pose && !live.current.have.includes(r.pose)) try { navigator.vibrate?.(20); } catch { /* egal */ }
      setSt(r);
      setHint(r.hint);
      if (r.done) finished();
    } catch (e) {
      if (!fail(e)) setHint((e as Error).message);
    }
  }, [token, fail, finished]);

  // Ein Bild nach dem anderen: Das nächste geht erst los, wenn die Antwort auf das vorige da ist.
  useEffect(() => {
    if (cam !== "on" || phase !== "capture") return;
    let off = false, timer = 0;
    const tick = async () => {
      const t0 = performance.now(), v = video.current;
      if (v && v.videoWidth) {
        const blob = await toJpeg(v, v.videoWidth, v.videoHeight);
        if (blob && !off) await send(blob);
      }
      if (!off) timer = window.setTimeout(tick, Math.max(0, EVERY - (performance.now() - t0)));
    };
    timer = window.setTimeout(tick, EVERY);
    return () => { off = true; clearTimeout(timer); };
  }, [cam, phase, send]);

  const photo = async (f: File) => {
    setSending(true);
    try {
      let blob: Blob = f;
      try { const b = await createImageBitmap(f); blob = (await toJpeg(b, b.width, b.height)) ?? f; b.close(); } catch { /* schickt die Datei, wie sie ist */ }
      await send(blob);
    } finally { setSending(false); }
  };

  const consent = async () => {
    setBusy(true);
    try {
      setSt(await api<EnrollState>(`/enroll/${token}/consent`, "POST", { consent: true }));
      setHint("");
      setPhase("capture");
    } catch (e) { if (!fail(e)) setMsg((e as Error).message); } finally { setBusy(false); }
  };
  const finish = async () => {
    setBusy(true);
    try { await api(`/enroll/${token}/finish`, "POST"); finished(); } catch (e) { if (!fail(e)) setHint((e as Error).message); } finally { setBusy(false); }
  };

  const org = st?.org || "Ophanim";
  const have = st?.poses ?? [];
  const next = (st?.needed ?? ORDER).find((p) => !have.includes(p));
  const canFinish = ["center", "left", "right"].every((p) => have.includes(p as Pose));

  let body: ReactNode = null;
  if (phase === "fail") body = (
    <div className="enroll-copy">
      <h1>{t("The page cannot be loaded")}</h1>
      <p className="muted">{msg}</p>
      <button className="btn wide" onClick={load}>{t("Try again")}</button>
    </div>
  );
  else if (phase === "expired") body = (
    <div className="enroll-copy">
      <h1>{t("Link expired")}</h1>
      <p className="muted">{msg}</p>
    </div>
  );
  else if (phase === "consent" && st) body = (
    <form className="enroll-copy" onSubmit={(e) => { e.preventDefault(); if (agree) consent(); }}>
      <div className="enroll-title">
        <h1>{st.name}</h1>
        <p>{t("{org} wants to recognise you on its cameras by your face.", { org })}</p>
      </div>
      <dl className="enroll-facts">
        <div><dt>{t("What is stored")}</dt><dd>{t("Face features and small face pictures.")}</dd></div>
        <div><dt>{t("Who sees it")}</dt><dd>{t("Administrators only.")}</dd></div>
        <div><dt>{t("How to withdraw")}</dt><dd>{t("Ask an administrator. Everything is deleted.")}</dd></div>
      </dl>
      {msg && <div className="note bad" role="alert">{msg}</div>}
      <div className="consent-box"><Check checked={agree} onChange={setAgree} label={t("I agree that my face is stored and recognised.")} /></div>
      <button className="btn primary wide" disabled={!agree || busy}><Camera size={19} aria-hidden />{t("Start camera")}</button>
    </form>
  );
  else if (phase === "capture" && st) body = (
    <div className={`enroll-capture ${cam === "fallback" ? "fallback" : ""}`}>
      <FaceRing have={have} next={next}>
        {cam === "fallback" ? <ScanFace size={52} strokeWidth={1.4} aria-hidden /> : <video ref={video} className={cam === "on" ? "on" : ""} playsInline muted autoPlay aria-hidden />}
      </FaceRing>
      <div className="enroll-say" aria-live="polite">
        <h1>{next ? SAY[next] : t("All directions captured")}</h1>
        <p>{hint || (cam === "starting" ? t("Starting camera…") : sending ? t("Checking photo…") : "")}</p>
      </div>
      {cam === "fallback" && (
        <div className="enroll-actions">
          {why && <div className="note warn"><span>{why.text}</span></div>}
          <button type="button" className="btn primary wide" disabled={sending} onClick={() => file.current?.click()}><Camera size={19} aria-hidden />{sending ? t("Checking photo…") : t("Take photo")}</button>
          <input ref={file} type="file" accept="image/*" capture="user" hidden onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) photo(f); }} />
          {why?.retry && <button type="button" className="link" onClick={startCam}>{t("Try the camera again")}</button>}
        </div>
      )}
      {canFinish && <div className="enroll-actions"><button type="button" className="btn wide" disabled={busy} onClick={finish}>{t("Finish")}</button></div>}
    </div>
  );
  else if (phase === "done") body = (
    <div className="enroll-capture">
      <FaceRing have={ORDER} done><Tick size={64} strokeWidth={1.6} aria-hidden /></FaceRing>
      <div className="enroll-say" role="status">
        <h1>{t("Done. {org} can now recognise you.", { org })}</h1>
        <p>{t("You can close this page.")}</p>
      </div>
    </div>
  );

  return (
    <div className="enroll">
      <header className="enroll-head"><Mark size={26} /><span>{st?.org || "Ophanim"}</span></header>
      <main className={`enroll-main ${phase}`}>{body}</main>
      <footer className="enroll-foot">{DEMO ? t("Demo with made-up data") : location.host}</footer>
    </div>
  );
}

// Ring aus Strichen um das Gesicht. Die vier Bögen stehen dort, wohin die Person sich dreht (die Vorschau ist gespiegelt,
// "links" liegt also links), der innere Kreis steht für geradeaus. Jeder Bogen füllt sich von seiner Mitte aus.
const ARC: Record<Exclude<Pose, "center">, number> = { up: 0, right: 90, down: 180, left: 270 };
const SPREAD = 36, STEP = 6;
const TICKS = (Object.entries(ARC) as [Exclude<Pose, "center">, number][]).flatMap(([pose, mid]) =>
  Array.from({ length: (2 * SPREAD) / STEP + 1 }, (_, i) => { const k = i - SPREAD / STEP; return { pose, a: mid + k * STEP, d: Math.abs(k) }; }));

function FaceRing({ have, next, done, children }: { have: Pose[]; next?: Pose; done?: boolean; children: ReactNode }) {
  const cls = (p: Pose) => (have.includes(p) ? "on" : p === next ? "next" : "");
  return (
    <div className={`face-ring ${done ? "done" : ""}`} role="img" aria-label={t("{n} of {total} directions captured", { n: have.length, total: ORDER.length })}>
      <svg viewBox="-160 -160 320 320" aria-hidden>
        <circle className="mid-track" r="121" />
        <circle className={`mid ${cls("center")}`} r="121" pathLength={1} transform="rotate(-90)" />
        {TICKS.map(({ pose, a, d }) => (
          <g key={`${pose}${a}`} transform={`rotate(${a})`}><line className={`tick ${cls(pose)}`} style={{ "--d": d } as React.CSSProperties} x1="0" y1="-131" x2="0" y2="-153" /></g>
        ))}
      </svg>
      <div className="face-ring-in">{children}</div>
    </div>
  );
}
