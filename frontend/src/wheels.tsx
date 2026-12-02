import { useEffect, useRef, useState } from "react";
import { apiPath, evColor, fDateTime, fTime, labelName, tzOffset, type TimelineData } from "./api";
import { plural, t } from "./i18n";
import { Img } from "./media";

/** Zeichen: zwei verschränkte Räder mit einem Auge in der Mitte. */
export function Mark({ size = 34 }: { size?: number }) {
  return (
    <svg className="mark" width={size} height={size} viewBox="-20 -20 40 40" fill="none" stroke="currentColor" strokeWidth="2.1" aria-hidden>
      <ellipse rx="17.5" ry="7.2" transform="rotate(38)" />
      <ellipse rx="17.5" ry="7.2" transform="rotate(-38)" />
      <circle r="5" fill="currentColor" stroke="none" />
      <circle r="1.9" fill="var(--bg)" stroke="none" />
      {[[38, 1], [38, -1], [-38, 1], [-38, -1]].map(([a, s]) => <circle key={`${a}${s}`} r="2.1" fill="currentColor" stroke="none" cx={17.5 * s * Math.cos((a * Math.PI) / 180)} cy={17.5 * s * Math.sin((a * Math.PI) / 180)} />)}
    </svg>
  );
}

const RINGS = [{ r: 160, n: 12, axis: 38, dir: 1 }, { r: 122, n: 9, axis: -38, dir: -1 }];
const TILT = (63 * Math.PI) / 180;

/** Das Zeichen als Instrument. Zwei Räder voller Augen kreisen um die Linse.
 *  Mit jedem bestandenen Faktor rastet ein Rad flach ein, bei einem Fehler zucken sie, beim Passwort schließt sich das Auge. */
export function Gyro({ locked = 0, busy = false, shut = false, jolt = 0 }: { locked?: number; busy?: boolean; shut?: boolean; jolt?: number }) {
  const ref = useRef<SVGSVGElement>(null);
  const want = useRef({ locked, busy, shut, jolt });
  want.current = { locked, busy, shut, jolt };
  const step = useRef<(now: number) => void>(() => {});
  useEffect(() => {
    const svg = ref.current!, still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const rings = RINGS.map((d, i) => ({
      ...d, g: svg.querySelector<SVGGElement>(`.g-r${i}`)!, el: svg.querySelector<SVGEllipseElement>(`.g-r${i} ellipse`)!, eyes: [...svg.querySelectorAll<SVGGElement>(`.g-r${i} .g-eye`)],
      tilt: still ? TILT : Math.PI / 2, vel: 0, spin: i * 0.7, speed: 0, a: (d.axis * Math.PI) / 180,
    }));
    const lid = svg.querySelector<SVGGElement>(".g-lid")!, pupil = svg.querySelector<SVGCircleElement>(".g-pupil")!;
    let lidY = 1, pup = 11, seen = want.current.jolt, raf = 0, last = performance.now();
    step.current = (now) => {
      const dt = Math.min(0.05, (now - last) / 1000), w = want.current;
      last = now;
      if (w.jolt !== seen) { seen = w.jolt; rings.forEach((r) => { r.vel += r.dir * 6; }); }
      rings.forEach((r, i) => {
        const on = i < w.locked, target = on ? 0 : TILT;
        if (still) r.tilt = target;
        else {
          r.vel += ((target - r.tilt) * 170 - r.vel * 17) * dt; // Feder: rastet mit einem kleinen Nachschwingen ein
          r.tilt += r.vel * dt;
          r.speed += (((w.busy && !on ? 2.8 : on ? 0.1 : 0.2) * r.dir) - r.speed) * Math.min(1, dt * 4);
          r.spin += r.speed * dt;
          if (!on) r.a += r.dir * 0.03 * dt;
        }
        const ct = Math.cos(r.tilt), st = Math.abs(Math.sin(r.tilt)), ca = Math.cos(r.a), sa = Math.sin(r.a);
        r.g.classList.toggle("on", on);
        r.el.setAttribute("ry", (r.r * Math.abs(ct)).toFixed(2));
        r.el.setAttribute("transform", `rotate(${((r.a * 180) / Math.PI).toFixed(2)})`);
        r.eyes.forEach((e, j) => {
          const s = r.spin + (j / r.n) * Math.PI * 2, x = r.r * Math.cos(s), y = r.r * Math.sin(s) * ct, far = ((1 - Math.sin(s)) / 2) * st;
          e.setAttribute("transform", `translate(${(x * ca - y * sa).toFixed(2)} ${(x * sa + y * ca).toFixed(2)}) scale(${(1 - 0.3 * far).toFixed(3)})`);
          e.setAttribute("opacity", (1 - 0.62 * far).toFixed(3));
        });
      });
      const lidTo = w.shut && w.locked < 2 ? 0.07 : 1, pupTo = w.locked >= 2 ? 21 : w.busy ? 8 : 11;
      lidY = still ? lidTo : lidY + (lidTo - lidY) * Math.min(1, dt * 16);
      pup = still ? pupTo : pup + (pupTo - pup) * Math.min(1, dt * 9);
      lid.setAttribute("transform", `scale(1 ${lidY.toFixed(3)})`);
      pupil.setAttribute("r", pup.toFixed(2));
      svg.classList.toggle("open", w.locked >= 2);
      if (!still) raf = requestAnimationFrame(step.current);
    };
    step.current(last);
    return () => cancelAnimationFrame(raf);
  }, []);
  // Ohne Bewegung zeichnet nur ein Zustandswechsel neu.
  useEffect(() => { if (matchMedia("(prefers-reduced-motion: reduce)").matches) step.current(performance.now()); }, [locked, busy, shut, jolt]);
  return (
    <svg ref={ref} className="gyro" viewBox="-200 -200 400 400" aria-hidden>
      <g className="g-dial">
        <circle r="192" />
        {Array.from({ length: 24 }, (_, h) => { const a = (h / 24) * Math.PI * 2, r1 = h % 6 === 0 ? 178 : 185; return <line key={h} x1={r1 * Math.sin(a)} y1={-r1 * Math.cos(a)} x2={192 * Math.sin(a)} y2={-192 * Math.cos(a)} />; })}
      </g>
      {RINGS.map((d, i) => (
        <g key={i} className={`g-r${i}`}>
          <ellipse rx={d.r} ry={0} />
          {Array.from({ length: d.n }, (_, j) => <g key={j} className="g-eye" opacity={0}><circle r="6.6" /><circle className="p" r="2.5" /></g>)}
        </g>
      ))}
      <g className="g-lid"><circle className="iris" r="34" /><circle className="g-pupil" r="10" /></g>
    </svg>
  );
}

type Ev0 = { id: number; label: string; start: number };
// Was zählt, wenn mehrere Ereignisse auf denselben Fleck fallen: Alarm vor Person vor ... vor Lesezeichen.
const RANK = ["alarm", "offline", "person", "vehicle", "visitor", "animal", "package", "face", "intrusion", "line", "loitering", "motion", "bookmark"];
const rank = (l: string) => { const i = RANK.indexOf(l); return i < 0 ? 11 : i; };
const COUNT: Record<string, [string, string]> = {
  person: ["{n} person", "{n} people"], vehicle: ["{n} vehicle", "{n} vehicles"], animal: ["{n} animal", "{n} animals"], motion: ["{n} motion event", "{n} motion events"],
  bookmark: ["{n} bookmark", "{n} bookmarks"], alarm: ["{n} manual alarm", "{n} manual alarms"], offline: ["{n} camera outage", "{n} camera outages"], visitor: ["{n} doorbell ring", "{n} doorbell rings"],
  package: ["{n} package", "{n} packages"], face: ["{n} face", "{n} faces"],
};
function summary(list: Ev0[]) {
  if (list.length === 1) return labelName(list[0].label);
  const n = new Map<string, number>();
  for (const e of [...list].sort((a, b) => rank(a.label) - rank(b.label))) n.set(e.label, (n.get(e.label) ?? 0) + 1);
  return [...n].map(([l, k]) => (COUNT[l] ? plural(k, ...COUNT[l]) : `${k} ${labelName(l)}`)).join(", ");
}

interface DayWheelProps { cams: { id: number; name: string }[]; data: TimelineData; dayStart: number; now: number; onPick: (cam: number, t: number) => void; children: React.ReactNode }

/** Tagesrad: ein Ring je Kamera, einmal rundum sind 24 Stunden. Jedes Auge ist ein Ereignis. */
export function DayWheel({ cams, data, dayStart, now, onPick, children }: DayWheelProps) {
  const [tip, setTip] = useState<{ x: number; y: number; cam: string; list: Ev0[]; top: Ev0 } | null>(null);
  const shown = cams.slice(0, 8);
  // Die Ringe beginnen außen an der Stundenskala. Bei wenigen Kameras bleibt die Mitte groß, statt dass ein einzelner Ring verloren in der Mitte hängt.
  const R = 290, inner = 148, gap = Math.min(56, (R - inner) / Math.max(1, shown.length)), r = (i: number) => R - gap * (i + 0.5);
  const off = tzOffset(dayStart), ang = (t: number) => (((t - dayStart) / 86400) * 2 - 0.5) * Math.PI;
  const pt = (rad: number, a: number) => [rad * Math.cos(a), rad * Math.sin(a)] as const;
  const arc = (rad: number, a: number, b: number) => {
    const [x1, y1] = pt(rad, a), [x2, y2] = pt(rad, Math.min(b, a + Math.PI * 2 - 0.001));
    return `M${x1.toFixed(2)} ${y1.toFixed(2)} A${rad} ${rad} 0 ${b - a > Math.PI ? 1 : 0} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`;
  };
  const end = Math.min(now, dayStart + 86400), dotR = Math.max(3.2, Math.min(gap > 60 ? 10 : 6, gap * 0.24)), track = Math.min(14, Math.max(3, gap * 0.16));
  void off;
  const clusters = (evs: Ev0[], rad: number) => {
    const span = ((dotR * 2 + 3) / rad) / (Math.PI * 2) * 86400; // so viele Sekunden deckt ein Punkt auf diesem Ring ab
    const out: Ev0[][] = [];
    for (const e of [...evs].sort((a, b) => a.start - b.start)) {
      const g = out[out.length - 1];
      if (g && e.start - g[0].start < span) g.push(e); else out.push([e]);
    }
    return out;
  };
  return (
    <div className="wheelbox">
      <svg viewBox="-345 -345 690 690" role="img" aria-label={t("Events of the day per camera. {list}", { list: shown.map((c) => `${c.name}: ${data[c.id]?.events.length ?? 0}`).join(", ") })}>
        {Array.from({ length: 24 }, (_, h) => {
          const a = ((h / 24) * 2 - 0.5) * Math.PI, major = h % 6 === 0, [x1, y1] = pt(R + 6, a), [x2, y2] = pt(R + (major ? 16 : 11), a), [tx, ty] = pt(R + 33, a);
          return <g key={h}><line x1={x1} y1={y1} x2={x2} y2={y2} stroke="var(--ink-3)" strokeWidth={major ? 2 : 1} />{h % 3 === 0 && <text x={tx} y={ty} fontSize="17" textAnchor="middle" dominantBaseline="central" fontWeight={major ? 600 : 450}>{h}</text>}</g>;
        })}
        {shown.map((c, i) => {
          const rad = r(i), d = data[c.id];
          return (
            <g key={c.id}>
              <circle r={rad} fill="none" stroke="var(--track)" strokeWidth={track} />
              {d?.ranges.map(([a, b], k) => { const s = Math.max(a, dayStart), e = Math.min(b, end); return e > s ? <path key={k} d={arc(rad, ang(s), ang(e))} fill="none" stroke="var(--rec-ring)" strokeWidth={track} /> : null; })}
              {clusters(d?.events.filter((e) => e.start >= dayStart && e.start <= end) ?? [], rad).map((list) => {
                // Was auf dem Ring zusammenfällt, wird ein Punkt: Farbe des wichtigsten Ereignisses, dazu die Anzahl.
                const top = list.reduce((a, b) => (rank(b.label) < rank(a.label) ? b : a));
                const [x, y] = pt(rad, ang(list[0].start));
                const many = list.length > 1 && dotR >= 7;
                const show = () => setTip({ x: ((x + 345) / 690) * 100, y: ((y + 345) / 690) * 100, cam: c.name, list, top });
                return (
                  <g key={list[0].id} className="eye" transform={`translate(${x.toFixed(1)} ${y.toFixed(1)})`} onClick={() => onPick(c.id, list[0].start)} onPointerLeave={() => setTip(null)} onPointerEnter={show}
                    tabIndex={0} role="button" aria-label={`${c.name}, ${summary(list)}, ${fTime(list[0].start)}`} onFocus={show} onBlur={() => setTip(null)}
                    onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onPick(c.id, list[0].start); } }}>
                    <circle r={Math.max(11, dotR + 5)} fill="transparent" />
                    <circle className="ring" r={dotR + 4.5} />
                    <circle r={dotR + 2} fill="var(--panel)" /><circle r={dotR} fill={evColor(top.label)} />
                    {many ? <text fontSize={dotR * 1.15} fontWeight="700" textAnchor="middle" dominantBaseline="central" fill="var(--panel)" style={{ fill: "var(--panel)" }}>{list.length > 9 ? "9+" : list.length}</text> : <circle r={dotR * 0.38} fill="var(--panel)" />}
                  </g>
                );
              })}
            </g>
          );
        })}
        {now < dayStart + 86400 && (() => { const a = ang(now), [x1, y1] = pt(Math.max(inner, R - gap * shown.length) - 12, a), [x2, y2] = pt(R + 8, a); return <g><line x1={x1} y1={y1} x2={x2} y2={y2} stroke="var(--beryl)" strokeWidth="2.5" strokeLinecap="round" /><circle cx={x2} cy={y2} r="5" fill="var(--beryl)" /></g>; })()}
      </svg>
      <div className="wheel-mid">{children}</div>
      {tip && (() => {
        // Der Hinweis zeigt vom Kreis weg nach außen, damit er die Mitte nicht verdeckt.
        const dx = tip.x - 50, dy = tip.y - 50, side = Math.abs(dx) > Math.abs(dy) * 1.2;
        const style: React.CSSProperties = side
          ? { left: `${tip.x}%`, top: `${Math.min(80, Math.max(20, tip.y))}%`, transform: dx < 0 ? "translate(calc(-100% - 14px), -50%)" : "translate(14px, -50%)" }
          : { left: `${Math.min(84, Math.max(16, tip.x))}%`, top: `${tip.y}%`, transform: dy < 0 ? "translate(-50%, calc(-100% - 14px))" : "translate(-50%, 14px)" };
        return (
          <div className="tip" style={style}>
            {tip.top.label !== "bookmark" && tip.top.label !== "offline" && <Img path={apiPath`/events/${tip.top.id}/snapshot.jpg`} alt="" />}
            <div><b>{tip.cam}</b><span>{summary(tip.list)}</span><span className="muted num">{tip.list.length > 1 && fTime(tip.list[tip.list.length - 1].start) !== fTime(tip.list[0].start) ? t("{from} to {to}", { from: fTime(tip.list[0].start), to: fTime(tip.list[tip.list.length - 1].start) }) : fTime(tip.list[0].start)}</span></div>
          </div>
        );
      })()}
    </div>
  );
}

export const dayStartOf = (t: number) => { const o = tzOffset(t); return Math.floor((t + o) / 86400) * 86400 - o; };
export const fullTime = fDateTime;
