import { Camera, Check as Tick, ScanFace } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError, apiPath, DEMO, upload, type EnrollFrame, type EnrollState, type Pose } from "../api";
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
// So viele nächtliche Sicherungen hebt der Server auf (BACKUP_KEEP in services/ops.py). Darin steht ein Widerruf noch.
const BACKUP_DAYS = 14;
const MAX_W = 1280;
const EXPIRED = () => t("The link has expired or has already been used. Ask an administrator for a new one.");

type Phase = "load" | "fail" | "expired" | "consent" | "capture" | "done";
type Cam = "off" | "starting" | "on" | "fallback";

// Unterschrift: Strichstärke in CSS-Pixeln, fast schwarz, damit der Server genug dunkle Punkte zählt. Höchstens 900 px breit.
const PAD_H = 160;
const PEN = 2.75;
const INK = "#15191c";
const SIG_W = 900;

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
  const [ink, setInk] = useState(false);
  const pad = useRef<(() => string) | null>(null);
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
      const s = await api<EnrollState>(apiPath`/enroll/${token}`);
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
      const r = await upload<EnrollFrame>(apiPath`/enroll/${token}/frame`, new File([blob], "frame.jpg", { type: "image/jpeg" }));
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
    const signature = pad.current?.();
    if (!signature) return;
    setBusy(true); setMsg("");
    try {
      setSt(await api<EnrollState>(apiPath`/enroll/${token}/consent`, "POST", { consent: true, signature }));
      setHint("");
      setPhase("capture");
    } catch (e) { if (!fail(e)) setMsg((e as Error).message); } finally { setBusy(false); }
  };
  const finish = async () => {
    setBusy(true);
    try { await api(apiPath`/enroll/${token}/finish`, "POST"); finished(); } catch (e) { if (!fail(e)) setHint((e as Error).message); } finally { setBusy(false); }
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
    <form className="enroll-copy" onSubmit={(e) => { e.preventDefault(); if (agree && ink) consent(); }}>
      <div className="enroll-title">
        <h1>{st.name}</h1>
        <p>{t("{org} wants to recognise you on its cameras by your face.", { org })}</p>
      </div>
      <dl className="enroll-facts">
        <div><dt>{t("What is stored")}</dt><dd>{t("Face features and small face pictures.")}</dd></div>
        <div><dt>{t("Who sees it")}</dt><dd>{t("Administrators only.")}</dd></div>
        <div><dt>{t("How to withdraw")}</dt><dd>{t("Tell an administrator. Your face data and signature are deleted right away, backups keep them for up to {n} days.", { n: BACKUP_DAYS })}</dd></div>
      </dl>
      <div className="consent-box"><Check checked={agree} onChange={setAgree} label={t("I agree that my face is stored and recognised.")} /></div>
      <SignPad name={st.name} pad={pad} onInk={(v) => { setInk(v); setMsg(""); }} />
      {msg && <div className="note bad sign-error" role="alert">{msg}</div>}
      <button className="btn primary wide" disabled={!agree || !ink || busy}><Camera size={19} aria-hidden />{t("Start camera")}</button>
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
        <h1>{t("Done.")}</h1>
        <p>{t("An administrator checks the photos, then {org} can recognise you.", { org })} {t("You can close this page.")}</p>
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

// Unterschriftenfeld. Weiß in beiden Themen, weil der Server dunkle Tinte auf weißem Grund erwartet. Linie und Name liegen
// unter der Zeichenfläche und gehen nicht ins Bild: Nur die Striche sind die Unterschrift.
type Pt = { x: number; y: number };
const mid = (a: Pt, b: Pt) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });
/** Stück i eines Strichs: quadratische Kurve von Mitte zu Mitte, der Punkt dazwischen zieht. */
function piece(c: CanvasRenderingContext2D, s: Pt[], i: number) {
  const a = i === 1 ? s[0] : mid(s[i - 2], s[i - 1]), b = mid(s[i - 1], s[i]);
  c.beginPath(); c.moveTo(a.x, a.y); c.quadraticCurveTo(s[i - 1].x, s[i - 1].y, b.x, b.y); c.stroke();
}
/** Ende eines Strichs: das letzte halbe Stück, bei einem Tippen ein Punkt. */
function tail(c: CanvasRenderingContext2D, s: Pt[]) {
  const n = s.length, z = s[n - 1];
  c.beginPath();
  if (n === 1) { c.arc(z.x, z.y, PEN / 2, 0, Math.PI * 2); c.fill(); return; }
  const a = mid(s[n - 2], z);
  c.moveTo(a.x, a.y); c.lineTo(z.x, z.y); c.stroke();
}

function SignPad({ name, pad, onInk }: { name: string; pad: React.MutableRefObject<(() => string) | null>; onInk: (v: boolean) => void }) {
  const box = useRef<HTMLDivElement>(null);
  const cv = useRef<HTMLCanvasElement>(null);
  const strokes = useRef<Pt[][]>([]);
  const cur = useRef<Pt[] | null>(null);
  const [ink, setInk] = useState(false);

  const pen = (el: HTMLCanvasElement) => {
    const c = el.getContext("2d")!;
    c.lineWidth = PEN; c.lineCap = "round"; c.lineJoin = "round"; c.strokeStyle = INK; c.fillStyle = INK;
    return c;
  };
  // Größe folgt der Breite, scharf auf jedem Bildschirm. Nach dem Drehen des Handys werden die Striche neu gezeichnet.
  useEffect(() => {
    const el = box.current!, c = cv.current!;
    const fit = () => {
      const r = window.devicePixelRatio || 1, w = Math.round(el.clientWidth * r), h = Math.round(PAD_H * r);
      if (c.width === w && c.height === h) return;
      c.width = w; c.height = h;
      const x = pen(c);
      x.setTransform(r, 0, 0, r, 0, 0);
      for (const s of strokes.current) { for (let i = 1; i < s.length; i++) piece(x, s, i); tail(x, s); }
    };
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // Ausgeschnitten auf die Striche mit etwas Rand, auf Weiß, höchstens 900 px breit.
  pad.current = () => {
    const all = strokes.current.flat(), c = cv.current;
    if (!all.length || !c) return "";
    const r = c.width / box.current!.clientWidth, m = PEN + 10;
    const x0 = Math.max(0, Math.min(...all.map((p) => p.x)) - m), y0 = Math.max(0, Math.min(...all.map((p) => p.y)) - m);
    const x1 = Math.min(c.width / r, Math.max(...all.map((p) => p.x)) + m), y1 = Math.min(PAD_H, Math.max(...all.map((p) => p.y)) + m);
    const sw = (x1 - x0) * r, sh = (y1 - y0) * r, k = Math.min(1, SIG_W / sw), o = document.createElement("canvas");
    o.width = Math.max(1, Math.round(sw * k)); o.height = Math.max(1, Math.round(sh * k));
    const x = o.getContext("2d")!;
    x.fillStyle = "#fff"; x.fillRect(0, 0, o.width, o.height);
    x.drawImage(c, x0 * r, y0 * r, sw, sh, 0, 0, o.width, o.height);
    return o.toDataURL("image/png");
  };

  const at = (e: { clientX: number; clientY: number }): Pt => { const b = cv.current!.getBoundingClientRect(); return { x: e.clientX - b.left, y: e.clientY - b.top }; };
  const down = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    cur.current = [at(e)];
    strokes.current.push(cur.current);
    setInk(true); onInk(true);
  };
  const move = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const s = cur.current;
    if (!s) return;
    const x = pen(e.currentTarget);
    // Alle Zwischenpunkte, die der Browser zwischen zwei Bildern gesammelt hat: Sonst wird eine schnelle Schleife eckig.
    for (const ev of e.nativeEvent.getCoalescedEvents?.() ?? [e.nativeEvent]) {
      const p = at(ev), l = s[s.length - 1];
      if (Math.hypot(p.x - l.x, p.y - l.y) < 1.2) continue;
      s.push(p);
      piece(x, s, s.length - 1);
    }
  };
  const up = (e: React.PointerEvent<HTMLCanvasElement>) => { if (cur.current) { tail(pen(e.currentTarget), cur.current); cur.current = null; } };
  const clear = () => {
    strokes.current = []; cur.current = null;
    const c = cv.current!;
    c.getContext("2d")!.clearRect(0, 0, c.width, c.height);
    setInk(false); onInk(false);
  };

  return (
    <div className="sign">
      <div className="sign-head">
        <span className="legend">{t("Signature")}</span>
        <button type="button" className="link" disabled={!ink} onClick={clear}>{t("Clear")}</button>
      </div>
      <div ref={box} className="sign-pad">
        <i className="sign-line" aria-hidden />
        <span className="sign-name" aria-hidden>{name}</span>
        <canvas ref={cv} role="img" aria-label={ink ? t("Signature field, signed") : t("Signature field, empty. Sign with your finger.")}
          onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} onLostPointerCapture={up} />
      </div>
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
