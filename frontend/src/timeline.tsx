import { locale, t as tr } from "./i18n";
import { useEffect, useRef, useState } from "react";
import { apiPath, fTime, labelName, tzOffset, type TimelineData } from "./api";
import { Img } from "./media";

const RULER = 24;
/** Breite der Namensspalte links. Die Spuren beginnen dahinter, damit kein Name ein Ereignis verdeckt. */
const NAMES = 110;
/** Wo die Marke steht: in der Wiedergabe in der Mitte, live weit rechts, denn rechts von jetzt gibt es nichts zu sehen. */
const anchor = (live: boolean) => (live ? 0.85 : 0.5);
const STEPS = [10, 30, 60, 300, 600, 1800, 3600, 7200, 21600, 43200, 86400];

interface Props {
  cams: { id: number; name: string }[];
  data: TimelineData;
  time: () => number; // aktuelle Position, steht immer in der Mitte
  span: number; // sichtbare Sekunden
  live: boolean;
  selection: [number, number] | null;
  onSeek: (t: number, done: boolean) => void;
  onZoom: (span: number) => void;
}

/** Das Zeitband: Die Marke steht fest in der Mitte, das Band wird darunter gezogen. */
export function Timeline({ cams, data, time, span, live, selection, onSeek, onZoom }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const cv = useRef<HTMLCanvasElement>(null);
  const drag = useRef<{ x: number; t: number; moved: boolean } | null>(null);
  const [peek, setPeek] = useState<{ x: number; t: number; cam: number; label: string } | null>(null);
  const [img, setImg] = useState("");
  const props = useRef({ cams, data, time, span, live, selection });
  props.current = { cams, data, time, span, live, selection };
  // Spuren hoch genug, dass man Ereignisse auf einen Blick sieht. Erst ab vielen Kameras wird es enger.
  const rowH = cams.length > 10 ? 14 : cams.length > 6 ? 17 : cams.length > 3 ? 20 : 24;
  const height = RULER + Math.max(1, cams.length) * (rowH + 3) + 5;

  useEffect(() => {
    let raf = 0;
    const colors = () => {
      const s = getComputedStyle(document.documentElement);
      return (n: string) => s.getPropertyValue(n).trim();
    };
    let c = colors(), themeAt = 0;
    const draw = () => {
      raf = requestAnimationFrame(draw);
      const el = cv.current, host = box.current;
      if (!el || !host || document.hidden) return;
      if (performance.now() - themeAt > 1000) { c = colors(); themeAt = performance.now(); }
      const p = props.current, dpr = devicePixelRatio || 1, full = host.clientWidth;
      if (el.width !== Math.round(full * dpr) || el.height !== Math.round(height * dpr)) { el.width = Math.round(full * dpr); el.height = Math.round(height * dpr); el.style.height = `${height}px`; }
      const g = el.getContext("2d")!;
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, full, height);
      // Alles Weitere zeichnet nur rechts der Namensspalte.
      const w = Math.max(1, full - NAMES);
      g.save(); g.beginPath(); g.rect(NAMES, 0, w, height); g.clip(); g.translate(NAMES, 0);
      const mid = p.time(), t0 = mid - p.span * anchor(p.live), x = (t: number) => ((t - t0) / p.span) * w, now = Date.now() / 1000;

      // Teilung
      const step = STEPS.find((s) => (s / p.span) * w > 74) ?? 86400;
      const off = tzOffset(mid);
      g.font = `500 13px ${c("--sans") || "sans-serif"}`;
      g.textBaseline = "middle";
      for (let t = Math.ceil((t0 + off) / step) * step - off; t < t0 + p.span; t += step) {
        const px = x(t), midnight = (t + off) % 86400 === 0;
        g.fillStyle = midnight ? c("--ink-2") : c("--line");
        g.fillRect(px, midnight ? 0 : RULER - 5, 1, height);
        g.fillStyle = c("--ink-2");
        g.fillText(midnight ? new Date((t + off) * 1000).toLocaleDateString(locale(), { timeZone: "UTC", weekday: "short", day: "2-digit", month: "2-digit" }) : fTime(t, step < 60), px + 4, RULER / 2 - 1);
      }

      // Spuren
      p.cams.forEach((cam, i) => {
        const y = RULER + i * (rowH + 3);
        g.fillStyle = c("--track");
        g.beginPath(); g.roundRect(0, y, Math.max(0, Math.min(w, x(now))), rowH, 3); g.fill();
        const d = p.data[cam.id];
        if (!d) return;
        g.fillStyle = c("--rec-ring");
        for (const [a, b] of d.ranges) {
          const xa = Math.max(0, x(a)), xb = Math.min(w, x(b));
          if (xb > xa) g.fillRect(xa, y, Math.max(1, xb - xa), rowH);
        }
        for (const e of d.events) {
          const xa = x(e.start), xb = x(e.end ?? now);
          if (xb < 0 || xa > w) continue;
          g.fillStyle = e.label === "person" || e.label === "vehicle" || e.label === "animal" || e.label === "motion" ? c(`--ev-${e.label}`) : e.label === "offline" || e.label === "alarm" ? c("--ev-alarm") : c("--ev-other");
          const ey = e.label === "motion" ? y + rowH * 0.6 : y, eh = e.label === "motion" ? rowH * 0.4 : rowH, ew = Math.max(5, xb - xa);
          g.beginPath(); g.roundRect(xa, ey, ew, eh, Math.min(3, ew / 2)); g.fill();
          if (e.locked) { g.fillStyle = c("--ink"); g.fillRect(xa, y + rowH - 2, Math.max(3, xb - xa), 2); }
        }
      });
      if (p.selection) {
        const [a, b] = p.selection;
        g.fillStyle = c("--beryl");
        g.globalAlpha = 0.22;
        g.fillRect(x(a), 0, x(b) - x(a), height);
        g.globalAlpha = 1;
        g.fillRect(x(a) - 1, 0, 2, height);
        g.fillRect(x(b) - 1, 0, 2, height);
      }
      // Jetzt und feste Marke
      g.fillStyle = c("--ink-2");
      if (!p.live) g.fillRect(x(now), RULER - 4, 1.5, height);
      g.fillStyle = p.live ? c("--red") : c("--beryl");
      const m = w * anchor(p.live);
      g.fillRect(m - 1, 0, 2, height);
      g.beginPath(); g.moveTo(m - 7, 0); g.lineTo(m + 7, 0); g.lineTo(m, 9); g.fill();
      g.restore();
    };
    draw();
    return () => cancelAnimationFrame(raf);
  }, [height, rowH]);

  // Vorschaubild erst laden, wenn der Zeiger kurz ruht.
  useEffect(() => {
    setImg("");
    if (!peek) return;
    const t = setTimeout(() => setImg(apiPath`/playback/${peek.cam}/frame.jpg?t=${peek.t.toFixed(0)}&w=240`), 220);
    return () => clearTimeout(t);
  }, [peek && Math.round(peek.t / Math.max(2, span / 600)), peek?.cam]);

  const at = (clientX: number) => {
    const r = box.current!.getBoundingClientRect();
    return time() - span * anchor(live) + (Math.max(0, clientX - r.left - NAMES) / Math.max(1, r.width - NAMES)) * span;
  };
  const nowT = () => Date.now() / 1000;

  return (
    <div
      className="strip" ref={box} role="slider" tabIndex={0} aria-label={tr("Timeline")} aria-valuetext={fTime(time())} aria-valuenow={Math.round(time())}
      onPointerDown={(e) => { drag.current = { x: e.clientX, t: time() - span * (anchor(live) - 0.5), moved: false }; e.currentTarget.setPointerCapture(e.pointerId); setPeek(null); }}
      onPointerMove={(e) => {
        const d = drag.current;
        const w = Math.max(1, box.current!.clientWidth - NAMES);
        if (d) {
          if (Math.abs(e.clientX - d.x) > 3) d.moved = true;
          if (d.moved) onSeek(Math.min(nowT(), d.t - ((e.clientX - d.x) / w) * span), false);
          return;
        }
        if (e.pointerType !== "mouse") return;
        const r = box.current!.getBoundingClientRect(), y = e.clientY - r.top - RULER, i = Math.max(0, Math.min(cams.length - 1, Math.floor(y / (rowH + 3)))), t = at(e.clientX);
        if (!cams[i] || t > nowT() || e.clientX - r.left < NAMES) { setPeek(null); return; }
        const tol = (4 / w) * span;
        const ev = data[cams[i].id]?.events.filter((v) => t >= v.start - tol && t <= (v.end ?? nowT()) + tol).map((v) => labelName(v.label));
        setPeek({ x: Math.max(110, Math.min(r.width - 110, e.clientX - r.left)), t, cam: cams[i].id, label: [...new Set(ev)].join(", ") });
      }}
      onPointerUp={(e) => {
        const d = drag.current;
        drag.current = null;
        if (!d) return;
        if (d.moved) onSeek(time(), true);
        else onSeek(Math.min(nowT(), at(e.clientX)), true);
      }}
      onPointerLeave={() => setPeek(null)}
      onWheel={(e) => onZoom(Math.max(60, Math.min(7 * 86400, span * (e.deltaY > 0 ? 1.25 : 0.8))))}
    >
      {peek && (
        <div className="peek" style={{ left: peek.x }}>
          {img && <Img path={img} alt="" onError={() => setImg("")} />}
          <div>{fTime(peek.t)}{peek.label && ` ${peek.label}`}</div>
        </div>
      )}
      <canvas ref={cv} />
      <div className="strip-names" aria-hidden>
        {cams.map((c) => <span key={c.id} style={{ height: rowH, lineHeight: `${rowH}px`, marginBottom: 3, fontSize: rowH < 20 ? 13 : 14 }}>{c.name}</span>)}
      </div>
    </div>
  );
}
