import Hls, { type Fragment } from "hls.js";
import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { api, apiPath, DEMO, type Camera } from "./api";
import { t } from "./i18n";

// Der Vergleich steht hier ausgeschrieben, damit der normale Bau die Demo ganz weglässt.
const DemoPlayer = import.meta.env.VITE_DEMO === "1" ? lazy(() => import("./demo/player")) : (_: { cam: number; clock?: PlayClock }) => null;


// ---------------------------------------------------------------- Fähigkeiten des Browsers

const MS: typeof MediaSource | undefined = (window as any).ManagedMediaSource ?? (window as any).MediaSource;
const CODECS = ["avc1.640029", "avc1.64002A", "avc1.640033", "hvc1.1.6.L153.B0", "mp4a.40.2", "mp4a.40.5", "flac", "opus"];
const supported = (c: string) => !!MS?.isTypeSupported(`video/mp4; codecs="${c}"`);
export const canHevc = supported("hvc1.1.6.L153.B0");
/** Hauptstream ist H.264 und läuft in jedem Browser. So bei Kameras mit Privatzone: Ophanim kodiert das Bild neu. */
export const mainIsH264 = (c: Camera) => !!c.status?.privacy_view || !!c.status?.recorders?.some((r) => r.stream === "main" && r.probe?.codec === "h264");

export type Quality = "sub" | "main" | "h264";

// ---------------------------------------------------------------- Live

/** Livebild über MSE. Der Server prüft die Rechte und reicht die Daten von go2rtc durch. */
export function LivePlayer(p: { cam: number; quality: Quality; muted?: boolean }) {
  return DEMO ? <Suspense><DemoPlayer cam={p.cam} /></Suspense> : <RealLivePlayer {...p} />;
}

function RealLivePlayer({ cam, quality, muted = true }: { cam: number; quality: Quality; muted?: boolean }) {
  const ref = useRef<HTMLVideoElement>(null);
  const [state, setState] = useState(() => t("Connecting"));

  useEffect(() => {
    const video = ref.current!;
    let closed = false, ws: WebSocket | null = null, timer = 0, retry = 0, url = "", lastData = 0, stalled = "";
    let q = quality;

    const connect = () => {
      if (closed) return;
      if (!MS) { setState(t("This browser cannot show live video")); return; }
      const ms = new MS();
      let sb: SourceBuffer | null = null, ready = false;
      const queue: ArrayBuffer[] = [];
      if (url) URL.revokeObjectURL(url);
      if ("ManagedMediaSource" in window) { (video as any).disableRemotePlayback = true; video.srcObject = ms as any; }
      else { url = URL.createObjectURL(ms); video.src = url; }

      const sock = new WebSocket(`${location.origin.replace(/^http/, "ws")}/api${apiPath`/live/${cam}?q=${q}`}`);
      sock.binaryType = "arraybuffer";
      ws = sock;
      const hello = () => {
        if (ms.readyState === "open" && sock.readyState === WebSocket.OPEN && !ready) {
          ready = true;
          sock.send(JSON.stringify({ type: "mse", value: CODECS.filter(supported).join(",") }));
        }
      };
      ms.addEventListener("sourceopen", hello);
      sock.onopen = hello;

      const pump = () => {
        if (!sb || sb.updating || ms.readyState !== "open") return;
        try {
          if (queue.length) { sb.appendBuffer(queue.shift()!); return; }
          if (sb.buffered.length) {
            const end = sb.buffered.end(sb.buffered.length - 1), start = sb.buffered.start(0);
            if (end - start > 30) sb.remove(start, end - 12);
          }
        } catch { sock.close(); }
      };
      sock.onmessage = (e) => {
        if (typeof e.data === "string") {
          const m = JSON.parse(e.data);
          if (m.type === "mse") {
            try {
              sb = ms.addSourceBuffer(m.value);
              sb.mode = "segments";
              sb.addEventListener("updateend", pump);
            } catch { stalled = t("This browser cannot play this video format"); fallback(); sock.close(); }
          } else if (m.type === "error") { stalled = t("The camera is not sending video right now"); fallback(); sock.close(); }
          return;
        }
        lastData = Date.now();
        queue.push(e.data);
        pump();
        if (video.buffered.length) {
          const end = video.buffered.end(video.buffered.length - 1);
          if (video.currentTime < video.buffered.start(0) || end - video.currentTime > 3) video.currentTime = Math.max(0, end - 0.4);
          else if (end - video.currentTime > 1.2) video.playbackRate = 1.1;
          else video.playbackRate = 1;
          if (video.paused) video.play().catch(() => {});
        }
      };
      const fallback = () => { q = q === "main" ? "h264" : "sub"; };
      sock.onclose = (e) => {
        if (closed || ws !== sock) return;
        // Jeder Abbruch nennt seinen Grund. Nur eine falsche Adresse ist endgültig, alles andere kann sich von selbst lösen.
        if (e.code === 4400) { setState(t("Open Ophanim at its configured address")); return; }
        if (e.code === 4415 && q !== "sub") { fallback(); timer = window.setTimeout(connect, 300); return; }
        const why: Record<number, [string, number]> = {
          4401: [t("Signed out"), 15000], 4403: [t("No access to this camera"), 15000], 4415: [t("This browser cannot play this video format"), 30000],
          4429: [t("Too many live views open at once"), 8000],
        };
        if (why[e.code]) {
          setState(why[e.code][0]);
          if (e.code === 4401) api("/cameras").catch(() => {}); // führt bei abgelaufener Sitzung zur Anmeldung
          timer = window.setTimeout(connect, why[e.code][1]);
          return;
        }
        setState(stalled || (e.code === 1006 ? t("Connection to the server lost") : t("No signal")));
        stalled = "";
        retry = Math.min(retry + 1, 5);
        timer = window.setTimeout(connect, retry * 1500);
      };
      lastData = Date.now();
    };

    const onPlaying = () => { retry = 0; setState(""); };
    video.addEventListener("playing", onPlaying);
    const watch = window.setInterval(() => { if (ws?.readyState === WebSocket.OPEN && Date.now() - lastData > 12000) { stalled = t("No video data from the server"); ws.close(); } }, 3000);
    connect();
    return () => {
      closed = true;
      clearTimeout(timer);
      clearInterval(watch);
      ws?.close();
      video.removeEventListener("playing", onPlaying);
      video.removeAttribute("src");
      video.srcObject = null;
      video.load();
      if (url) URL.revokeObjectURL(url);
    };
  }, [cam, quality]);

  useEffect(() => { if (ref.current) ref.current.muted = muted; }, [muted]);
  return (
    <>
      <video ref={ref} autoPlay playsInline muted={muted} />
      {state && <div className="tile-msg">{state}</div>}
    </>
  );
}

// ---------------------------------------------------------------- Durchsage über WebRTC

export class Talk {
  private pc?: RTCPeerConnection;
  private ws?: WebSocket;
  private mic?: MediaStream;
  constructor(private cam: number) {}

  async start(onEnd: (reason: string) => void) {
    this.mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    const pc = (this.pc = new RTCPeerConnection({ iceServers: [] }));
    pc.addTransceiver(this.mic.getAudioTracks()[0], { direction: "sendonly" });
    const ws = (this.ws = new WebSocket(`${location.origin.replace(/^http/, "ws")}/api${apiPath`/live/${this.cam}`}?q=talk`));
    const send = (type: string, value: string) => ws.readyState === WebSocket.OPEN && ws.send(JSON.stringify({ type, value }));
    pc.onicecandidate = (e) => e.candidate && send("webrtc/candidate", e.candidate.candidate);
    pc.onconnectionstatechange = () => { if (["failed", "disconnected"].includes(pc.connectionState)) { this.stop(); onEnd(t("The connection to the camera dropped.")); } };
    ws.onopen = async () => { await pc.setLocalDescription(await pc.createOffer()); send("webrtc/offer", pc.localDescription!.sdp); };
    ws.onmessage = (e) => {
      if (typeof e.data !== "string") return;
      const m = JSON.parse(e.data);
      if (m.type === "webrtc/answer") pc.setRemoteDescription({ type: "answer", sdp: m.value }).catch(() => {});
      else if (m.type === "webrtc/candidate" && m.value) pc.addIceCandidate({ candidate: m.value, sdpMid: "0" }).catch(() => {});
      else if (m.type === "error") { this.stop(); onEnd(t("The camera does not support talk.")); }
    };
    ws.onclose = (e) => { if (e.code === 4403) { this.stop(); onEnd(t("You do not have permission to talk.")); } };
  }

  stop() {
    this.mic?.getTracks().forEach((tr) => tr.stop());
    this.pc?.close();
    if (this.ws) { this.ws.onclose = null; this.ws.close(); }
  }
}

// ---------------------------------------------------------------- Wiedergabe

/** Gemeinsame Uhr aller Kacheln. Hält an, solange eine Kachel noch lädt. */
export class PlayClock {
  private base = 0;
  private at = performance.now();
  private holds = new Map<object, number>();
  rate = 1;
  playing = true;

  get holding() {
    const t = performance.now();
    for (const since of this.holds.values()) if (t - since < 8000) return true;
    return false;
  }
  now() {
    const t = performance.now();
    if (this.playing && !this.holding) this.base += ((t - this.at) / 1000) * this.rate;
    this.at = t;
    return this.base;
  }
  seek(t: number) { this.now(); this.base = t; this.holds.clear(); }
  setRate(r: number) { this.now(); this.rate = r; }
  setPlaying(p: boolean) { this.now(); this.playing = p; }
  hold(k: object, on: boolean) {
    this.now();
    if (!on) this.holds.delete(k);
    else if (!this.holds.has(k)) this.holds.set(k, performance.now());
  }
}

type Span = { pos: number; start: number; end: number };

export function PlaybackPlayer(p: { cam: number; clock: PlayClock; quality: "sub" | "main"; muted?: boolean }) {
  return DEMO ? <Suspense><DemoPlayer cam={p.cam} clock={p.clock} /></Suspense> : <RealPlaybackPlayer {...p} />;
}

function RealPlaybackPlayer({ cam, clock, quality, muted = true }: { cam: number; clock: PlayClock; quality: "sub" | "main"; muted?: boolean }) {
  const ref = useRef<HTMLVideoElement>(null);
  const [msg, setMsg] = useState(() => t("Loading"));

  useEffect(() => {
    const video = ref.current!;
    const key = {};
    let hls: Hls | null = null, spans: Span[] = [], from = 0, to = 0, busy = false, dead = false, native = false, retryAt = 0;

    const url = (a: number, b: number) => `/api${apiPath`/playback/${cam}/playlist.m3u8?start=${Math.floor(a)}&end=${Math.ceil(b)}&q=${quality}`}`;

    // Wiedergabeliste selbst lesen: so ist die Zuordnung Uhrzeit zu Position in jedem Browser gleich.
    const parse = (text: string) => {
      const out: Span[] = [];
      let pos = 0, pdt = 0;
      for (const line of text.split("\n")) {
        if (line.startsWith("#EXT-X-PROGRAM-DATE-TIME:")) pdt = Date.parse(line.slice(25)) / 1000;
        else if (line.startsWith("#EXTINF:")) { const d = parseFloat(line.slice(8)); out.push({ pos, start: pdt, end: pdt + d }); pos += d; }
      }
      return out;
    };

    const load = async (at: number) => {
      busy = true;
      const a = at - 60, b = at + 1800 * Math.max(1, clock.rate / 2);
      try {
        const r = await fetch(url(a, b), { credentials: "same-origin" });
        if (dead) return;
        [from, to] = [a, Math.min(b, Date.now() / 1000 - 5)];
        if (!r.ok) {
          spans = [];
          setMsg(r.status === 404 ? t("No recording") : t("No access to the recording"));
          retryAt = performance.now() + 4000;
          clock.hold(key, false);
          return;
        }
        spans = parse(await r.text());
        hls?.destroy();
        if (Hls.isSupported()) {
          hls = new Hls({ startPosition: posFor(at)?.pos ?? 0, maxBufferLength: 20, backBufferLength: 10, enableWorker: true });
          hls.on(Hls.Events.ERROR, (_e, d) => { if (d.fatal) { setMsg(d.details.includes("ncompatible") || d.details.includes("AddCodec") ? t("The browser cannot play H.265. Choose SD.") : t("Playback interrupted")); retryAt = performance.now() + 5000; spans = []; to = 0; clock.hold(key, false); } });
          // Laufzeiten der echten Fragmente übernehmen, falls sie leicht von der Liste abweichen.
          hls.on(Hls.Events.LEVEL_UPDATED, (_e, d) => {
            spans = d.details.fragments.filter((f: Fragment) => f.programDateTime).map((f: Fragment) => ({ pos: f.start, start: f.programDateTime! / 1000, end: f.programDateTime! / 1000 + f.duration }));
          });
          hls.loadSource(url(a, b));
          hls.attachMedia(video);
        } else { native = true; video.src = url(a, b); }
      } catch { retryAt = performance.now() + 4000; } finally { busy = false; }
    };
    const posFor = (at: number) => {
      const s = spans.find((x) => at >= x.start - 0.05 && at < x.end);
      return s && { pos: s.pos + (at - s.start) };
    };

    const tick = () => {
      if (dead) return;
      const now = clock.now();
      if (!busy && performance.now() > retryAt && (now < from || now > to - 15)) load(now);
      const p = posFor(now);
      if (!p) {
        clock.hold(key, busy);
        video.style.visibility = "hidden";
        if (!video.paused) video.pause();
        if (!busy && spans.length) setMsg(t("No recording"));
        return;
      }
      video.style.visibility = "";
      const drift = Math.abs(video.currentTime - p.pos);
      if (drift > (clock.playing ? 0.8 * Math.max(1, clock.rate) : 0.12) && !video.seeking) video.currentTime = p.pos;
      const loading = video.readyState < 3 || video.seeking;
      clock.hold(key, loading && !native ? true : loading);
      setMsg(loading && video.readyState < 2 ? t("Loading") : "");
      video.playbackRate = Math.min(clock.rate, 16);
      if (clock.playing && video.paused) video.play().catch(() => {});
      if (!clock.playing && !video.paused) video.pause();
    };
    const iv = window.setInterval(tick, 200);
    tick();
    return () => { dead = true; clearInterval(iv); clock.hold(key, false); hls?.destroy(); video.removeAttribute("src"); video.load(); };
  }, [cam, quality, clock]);

  return (
    <>
      <video ref={ref} playsInline muted={muted} />
      {msg && <div className="tile-msg">{msg}</div>}
    </>
  );
}
