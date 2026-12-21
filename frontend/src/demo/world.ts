// Erfundene Firma mit sechs Kameras. Bilder und Ereignisse hängen nur von der Uhrzeit ab,
// deshalb passen Livebild, Aufnahme, Standbild und Zeitband immer zusammen.
import { getTz, tzOffset, type Ev } from "../api";

export interface Scene { id: number; name: string; location: string; kinds: [string, number][]; indoor?: boolean; path: { x1: number; y1: number; x2: number; y2: number; size: number }[]; box: string }
/** Zweite Vorführung: nur der Serverraum mit einer Kamera. */
export const SITE = import.meta.env.VITE_DEMO_SITE === "serverraum";
const ALL_SCENES: Scene[] = [
  { id: 1, name: "Tor Nord", location: "Einfahrt", kinds: [["vehicle", 0.62], ["person", 0.33], ["animal", 0.05]], path: [{ x1: -0.1, y1: 0.78, x2: 1.1, y2: 0.74, size: 0.3 }, { x1: 0.15, y1: 0.66, x2: 0.85, y2: 0.95, size: 0.34 }], box: "E1 Outdoor Pro" },
  { id: 2, name: "Hof", location: "Ladezone", kinds: [["person", 0.5], ["vehicle", 0.42], ["animal", 0.08]], path: [{ x1: 1.1, y1: 0.82, x2: 0.2, y2: 0.62, size: 0.3 }, { x1: 0.05, y1: 0.7, x2: 0.95, y2: 0.88, size: 0.36 }], box: "E1 Outdoor Pro" },
  { id: 3, name: "Parkplatz", location: "Westseite", kinds: [["vehicle", 0.5], ["person", 0.38], ["animal", 0.12]], path: [{ x1: -0.1, y1: 0.9, x2: 1.1, y2: 0.86, size: 0.28 }, { x1: 0.9, y1: 0.6, x2: 0.3, y2: 0.92, size: 0.26 }], box: "E1 Outdoor Pro" },
  { id: 4, name: "Halle 2", location: "Hochregal", kinds: [["person", 0.7], ["vehicle", 0.3]], indoor: true, path: [{ x1: 0.5, y1: 0.56, x2: 0.42, y2: 0.98, size: 0.42 }, { x1: 0.56, y1: 0.58, x2: 0.66, y2: 0.96, size: 0.4 }], box: "RLC-810A" },
  { id: 5, name: "Empfang", location: "Verwaltung, EG", kinds: [["person", 1]], indoor: true, path: [{ x1: 1.08, y1: 0.94, x2: 0.3, y2: 0.84, size: 0.52 }, { x1: 0.2, y1: 0.86, x2: 1.08, y2: 0.97, size: 0.5 }], box: "E1 Pro" },
  { id: 6, name: "Serverraum", location: "Keller, R 0.12", kinds: [["person", 1]], indoor: true, path: [{ x1: 0.645, y1: 0.63, x2: 0.36, y2: 0.8, size: 0.62 }, { x1: 0.645, y1: 0.63, x2: 0.45, y2: 0.9, size: 0.66 }, { x1: 0.645, y1: 0.63, x2: 0.74, y2: 0.84, size: 0.62 }], box: "E1 Outdoor Pro" },
];
export const SCENES = SITE ? ALL_SCENES.filter((x) => x.id === 6) : ALL_SCENES;
const LOADED = Date.now() / 1000;
export const scene = (id: number) => SCENES.find((s) => s.id === id)!;

const rnd = (a: number, b: number, c = 0) => { let h = (a * 374761393 + b * 668265263 + c * 2147483647) | 0; h = Math.imul(h ^ (h >>> 13), 1274126177); h ^= h >>> 16; return (h >>> 0) / 4294967296; };
export const hourOf = (t: number) => (((t + tzOffset(t)) % 86400) / 3600 + 24) % 24;
void getTz;
const SLOT = 240;
/** Wie viel zu einer Uhrzeit los ist. */
const busy = (cam: number, h: number) => {
  const work = h > 6 && h < 18 ? 1 : h > 5 && h < 21 ? 0.45 : 0.07;
  return [0, 0.5, 0.62, 0.42, 0.5, 0.45, 0.09][cam] * (cam === 6 ? (h > 7.2 && h < 17.5 ? 1.5 : h > 6 && h < 20 ? 0.45 : 0.09) : work);
};

export interface Actor { id: number; cam: number; label: string; start: number; end: number; dir: boolean; lane: number; seed: number; score: number }
const cache = new Map<string, Actor | null>();
function actor(cam: number, slot: number): Actor | null {
  const key = `${cam}:${slot}`;
  const hit = cache.get(key);
  if (hit !== undefined) return hit;
  const s = scene(cam), t0 = slot * SLOT, h = hourOf(t0);
  // Im Hof geht alle paar Minuten jemand vorbei, damit in der Vorführung immer etwas passiert.
  const p = cam === 2 ? Math.max(0.55, busy(cam, h)) : busy(cam, h);
  let a: Actor | null = null;
  const visit = cam === 6 && SITE && slot === Math.floor((LOADED + 14) / SLOT);
  if (visit) a = { id: cam * 100_000_000 + (slot % 100_000_000), cam, label: "person", start: LOADED + 14, end: LOADED + 104, dir: true, lane: 1, seed: 0.3, score: 0.93 };
  else if (rnd(cam, slot, 1) < p) {
    let r = rnd(cam, slot, 2), label = s.kinds[0][0];
    for (const [k, w] of s.kinds) { if (r < w) { label = k; break; } r -= w; }
    const start = t0 + 10 + rnd(cam, slot, 3) * (SLOT - 60), len = cam === 6 ? 55 + rnd(cam, slot, 4) * 120 : (label === "vehicle" ? 11 : label === "animal" ? 13 : 21) + rnd(cam, slot, 4) * 9;
    a = { id: cam * 100_000_000 + (slot % 100_000_000), cam, label, start, end: start + len, dir: rnd(cam, slot, 5) > 0.5, lane: Math.floor(rnd(cam, slot, 6) * s.path.length), seed: rnd(cam, slot, 7), score: 0.72 + rnd(cam, slot, 8) * 0.25 };
  }
  if (cache.size > 20000) cache.clear();
  cache.set(key, a);
  return a;
}
export function actors(cam: number, a: number, b: number): Actor[] {
  const out: Actor[] = [];
  for (let s = Math.floor(a / SLOT) - 1; s <= Math.floor(b / SLOT); s++) { const x = actor(cam, s); if (x && x.end > a && x.start < b) out.push(x); }
  return out;
}
export const actorById = (id: number) => { const cam = Math.floor(id / 100_000_000); return actor(cam, id - cam * 100_000_000); };

/** Lage im Bild zu einem Zeitpunkt, normiert. */
export function place(a: Actor, t: number) {
  const p = scene(a.cam).path[a.lane], f = Math.min(1, Math.max(0, (t - a.start) / (a.end - a.start))), k = a.cam === 6 ? Math.min(1, f / 0.18, (1 - f) / 0.18) : a.dir ? f : 1 - f;
  const x = p.x1 + (p.x2 - p.x1) * k, y = p.y1 + (p.y2 - p.y1) * k;
  const depth = 0.55 + 0.45 * Math.min(1, Math.max(0, (y - 0.5) / 0.45)), h = p.size * depth * (a.label === "animal" ? 0.28 : a.label === "vehicle" ? 0.8 : 1);
  const w = h * (a.label === "vehicle" ? 2.3 : a.label === "animal" ? 1.7 : 0.32) * (9 / 16);
  return { x, y, w, h, left: a.cam === 6 ? (p.x2 < p.x1) === f < 0.82 : (p.x2 < p.x1) === a.dir, still: a.cam === 6 && k >= 1 };
}
const boxOf = (a: Actor, t: number): [number, number, number, number] => { const p = place(a, t); return [Math.max(0, p.x - p.w / 2), Math.max(0, p.y - p.h), Math.min(1, p.x + p.w / 2), Math.min(1, p.y)]; };

/** Privatzonen je Kamera, von demo/api.ts gesetzt. Gezeichnet wird wie auf dem Server: weich, außer Personen im Raum. */
export const privacy: Record<number, [number, number][][]> = {};
const inside = (x: number, y: number, pts: [number, number][]) => { let r = false; for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) { const [xi, yi] = pts[i], [xj, yj] = pts[j]; if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) r = !r; } return r; };
/** Dieselbe Regel wie services/privacy.py: Wer im Raum steht, reicht unter den unteren Rand der Zone. */
export const inRoom = (fx: number, fy: number, zones: [number, number][][]) => !zones.some((z) => inside(fx, Math.min(fy, 0.999), z) || inside(fx, Math.min(fy, 0.999) - 0.03, z));

export const edits = new Map<number, Partial<Ev>>();
export const extra: Ev[] = [];
/** Gesichtserkennung der Vorführung, von demo/api.ts gesetzt: wer bei diesem Ereignis erkannt wurde. */
export const faces: { of: (a: Actor) => Pick<Ev, "person" | "person_score"> } = { of: () => ({ person: null, person_score: null }) };
export function toEvent(a: Actor): Ev {
  const now = Date.now() / 1000, mid = a.start + (a.end - a.start) * 0.5;
  return {
    id: a.id, camera_id: a.cam, label: a.label, sources: a.seed > 0.4 ? ["camera", "server"] : ["server"], start: a.start, end: a.end < now ? a.end : null, score: a.score,
    zone: a.cam === 2 && a.lane === 1 ? "Ladezone" : a.cam === 6 && SITE ? (a.lane === 2 ? "USV" : "Racks") : "", box: boxOf(a, Math.min(mid, now)), has_snapshot: true,
    reviewed_by: now - a.start > 5400 && a.seed > 0.25 ? "wache" : "", locked: a.seed > 0.985, note: "", ...faces.of(a), ...edits.get(a.id),
  };
}

// ---------------------------------------------------------------- Zeichnen

const PTZ: Record<number, { x: number; y: number; z: number; vx: number; vy: number; vz: number; light: boolean; track: boolean }> = {};
export const ptz = (id: number) => (PTZ[id] ??= { x: 0, y: 0, z: 1, vx: 0, vy: 0, vz: 0, light: false, track: false });

const backs = new Map<string, HTMLCanvasElement>();
const W = 960, H = 540;

function background(id: number, night: boolean): HTMLCanvasElement {
  const key = `${id}:${night}`;
  const hit = backs.get(key);
  if (hit) return hit;
  const cv = document.createElement("canvas");
  cv.width = W; cv.height = H;
  const g = cv.getContext("2d")!, s = scene(id);
  const grad = (x1: number, y1: number, x2: number, y2: number, ...c: string[]) => { const l = g.createLinearGradient(x1, y1, x2, y2); c.forEach((v, i) => l.addColorStop(i / (c.length - 1), v)); return l; };
  const poly = (fill: string | CanvasGradient, ...p: number[]) => { g.fillStyle = fill; g.beginPath(); for (let i = 0; i < p.length; i += 2) g.lineTo(p[i], p[i + 1]); g.closePath(); g.fill(); };
  const rect = (fill: string | CanvasGradient, x: number, y: number, w: number, h: number) => { g.fillStyle = fill; g.fillRect(x, y, w, h); };

  if (!s.indoor) {
    rect(grad(0, 0, 0, 260, "#8fa9bd", "#c6d3d8", "#dcdcd2"), 0, 0, W, 270);
    for (let i = 0; i < 26; i++) { g.fillStyle = `rgb(255 255 255 / ${0.05 + rnd(id, i, 40) * 0.07})`; g.beginPath(); g.ellipse(rnd(id, i, 41) * W, rnd(id, i, 42) * 150, 60 + rnd(id, i, 43) * 130, 10 + rnd(id, i, 44) * 18, 0, 0, 7); g.fill(); }
    // Baumreihe
    for (let i = 0; i < 46; i++) { const x = (i / 45) * W, r = 18 + rnd(id, i, 45) * 26; g.fillStyle = `hsl(${88 + rnd(id, i, 46) * 24} ${20 + rnd(id, i, 47) * 12}% ${24 + rnd(id, i, 48) * 12}%)`; g.beginPath(); g.arc(x, 246 - r * 0.45, r, 0, 7); g.fill(); }
    rect(grad(0, 240, 0, H, "#7b7d7a", "#6b6c69", "#5b5c5a"), 0, 250, W, H - 250);
  }
  if (id === 1) {
    poly(grad(0, 250, 0, H, "#66686a", "#525456"), 330, 256, 640, 256, 1180, H, -120, H);
    poly("#dfe0da", 478, 262, 486, 262, 500, 330, 474, 330); poly("#dfe0da", 472, 360, 502, 360, 520, 460, 462, 460);
    rect(grad(0, 120, 0, 300, "#b9b3a4", "#958f82"), 690, 118, 230, 180); rect("#33424b", 720, 150, 56, 70); rect("#33424b", 800, 150, 56, 70); rect("#6b5b48", 872, 176, 40, 122); rect("#54585a", 680, 106, 250, 14);
    // Schranke und Zaun
    for (let x = 0; x < 330; x += 14) { rect("#6f7779", x, 196, 2, 92); } rect("#7f888a", 0, 196, 330, 3); rect("#7f888a", 0, 284, 330, 3);
    rect("#44494c", 318, 262, 20, 62);
    for (let i = 0; i < 10; i++) rect(i % 2 ? "#e8e8e6" : "#c3352b", 336 + i * 30, 275, 30, 9);
  } else if (id === 2) {
    rect(grad(0, 60, 0, 330, "#a9aeb0", "#858b8e"), 0, 56, 620, 272); for (let x = 0; x < 620; x += 11) rect("rgb(0 0 0 / 7%)", x, 56, 2, 272);
    for (let i = 0; i < 4; i++) { rect("#3d4346", 34 + i * 150, 168, 112, 150); rect(i === 2 ? "#1c2022" : "#d9d6ca", 42 + i * 150, 176, 96, i === 2 ? 142 : 134); for (let y = 186; y < 306 && i !== 2; y += 16) rect("rgb(0 0 0 / 12%)", 42 + i * 150, y, 96, 2); rect("#e8b53c", 34 + i * 150, 312, 112, 8); g.fillStyle = "#f4f4ee"; g.font = "700 25px sans-serif"; g.fillText(String(i + 1), 82 + i * 150, 152); }
    poly("#d8d8cf", 640, 330, 646, 330, 770, H, 758, H); poly("#d8d8cf", 420, 330, 425, 330, 400, H, 388, H);
    rect("#4c6f8c", 720, 196, 210, 112); rect("#3c5972", 720, 196, 210, 10); rect("#23292c", 690, 224, 34, 84); for (const x of [704, 770, 880]) { g.fillStyle = "#1b1e1f"; g.beginPath(); g.arc(x, 312, 15, 0, 7); g.fill(); }
    for (let i = 0; i < 5; i++) { rect("#9b7446", 610 + (i % 3) * 30, 352 - Math.floor(i / 3) * 24, 28, 22); rect("#7d5b35", 610 + (i % 3) * 30, 372 - Math.floor(i / 3) * 24, 28, 3); }
  } else if (id === 3) {
    rect(grad(0, 110, 0, 280, "#c4beb1", "#a49e92"), 560, 90, 400, 190); for (let r = 0; r < 3; r++) for (let c = 0; c < 8; c++) rect("#42525b", 582 + c * 47, 108 + r * 56, 30, 34);
    for (let i = 0; i < 9; i++) poly("#e3e3da", 40 + i * 104, 330, 45 + i * 104, 330, 10 + i * 118, 420, 4 + i * 118, 420);
    const cars = ["#7c8a93", "#8e2f2a", "#e0e1de", "#2f3d52", "#1f2425", "#b9bcb9"];
    [0, 1, 3, 4, 6, 7].forEach((slot, i) => { const x = 66 + slot * 108, y = 366; rect("rgb(0 0 0 / 26%)", x - 2, y + 24, 82, 9); g.fillStyle = cars[i]; g.beginPath(); g.roundRect(x, y - 2, 78, 30, 9); g.fill(); g.beginPath(); g.roundRect(x + 13, y - 22, 50, 25, 9); g.fill(); g.fillStyle = "#27323a"; g.beginPath(); g.roundRect(x + 18, y - 17, 40, 15, 4); g.fill(); g.fillStyle = "#161819"; for (const wx of [15, 62]) { g.beginPath(); g.arc(x + wx, y + 28, 8, 0, 7); g.fill(); } });
    rect("#50575a", 470, 60, 6, 270); rect("#50575a", 446, 58, 54, 7);
  } else if (id === 4) {
    rect(grad(0, 0, 0, H, "#4c5254", "#6f7474", "#7d817f"), 0, 0, W, H);
    poly(grad(0, 290, 0, H, "#8d918f", "#b0b3ae"), 430, 286, 530, 286, 900, H, 60, H);
    poly("#d9b23a", 470, 290, 474, 290, 430, H, 412, H); poly("#d9b23a", 520, 290, 524, 290, 640, H, 622, H);
    for (const side of [-1, 1]) for (let i = 6; i >= 0; i--) { const k = i / 6, x = 480 + side * (54 + (1 - k) ** 1.5 * 470), top = 250 - (1 - k) ** 1.4 * 320, bot = 296 + (1 - k) ** 1.5 * 270, w = 10 + (1 - k) * 22; rect("#2c5a86", x - w / 8, top, w / 4, bot - top); for (let lv = 0; lv < 4; lv++) { const y = top + ((bot - top) * (lv + 1)) / 4.3, bw = 18 + (1 - k) * 96, bh = (bot - top) / 6.5; rect("#c96a2b", side > 0 ? x : x - bw, y, bw, 3 + (1 - k) * 4); for (let b = 0; b < 2; b++) rect(`hsl(${28 + rnd(i, lv, b) * 14} ${26 + rnd(i, lv, b + 5) * 18}% ${40 + rnd(i, lv, b + 9) * 20}%)`, (side > 0 ? x : x - bw) + (b * bw) / 2 + 2, y - bh, bw / 2 - 4, bh); } }
    for (let i = 0; i < 5; i++) { g.fillStyle = `rgb(255 255 246 / ${0.95 - i * 0.12})`; g.fillRect(480 - 36 + i * 7, 16 + i * 46, 72 - i * 14, 9 - i); }
  } else if (id === 5) {
    rect(grad(0, 0, 0, 380, "#d9d4c8", "#c8c2b4"), 0, 0, W, 380); rect(grad(0, 370, 0, H, "#8f8578", "#a69a8a"), 0, 370, W, H - 370);
    for (let i = -6; i < 12; i++) poly("rgb(0 0 0 / 5%)", 480 + (i - 3) * 70, 372, 482 + (i - 3) * 70, 372, 480 + (i - 3) * 190, H, 474 + (i - 3) * 190, H);
    rect("#b7c9d0", 640, 60, 270, 316); rect("#dbe6e9", 648, 68, 122, 300); rect("#dbe6e9", 780, 68, 122, 300); rect("#5c6669", 770, 60, 10, 316); for (let i = 0; i < 5; i++) poly("rgb(255 255 255 / 35%)", 660 + i * 50, 68, 690 + i * 50, 68, 640 + i * 50, 368, 610 + i * 50 + 20, 368);
    rect(grad(60, 280, 60, 440, "#6d4e33", "#523923"), 60, 290, 400, 150); rect("#8a6746", 48, 278, 424, 16); rect("#23282a", 150, 226, 84, 54); rect("#39474d", 155, 231, 74, 44); rect("#23282a", 184, 278, 16, 6);
    rect("#2f6f62", 110, 90, 260, 86); g.fillStyle = "#f3f1ea"; g.font = "600 34px sans-serif"; g.fillText("Nordlicht", 148, 144);
    rect("#7a5a3c", 520, 330, 44, 56); for (let i = 0; i < 14; i++) { g.fillStyle = `hsl(${110 + rnd(i, 5) * 30} 34% ${24 + rnd(i, 6) * 16}%)`; g.beginPath(); g.ellipse(542 + (rnd(i, 7) - 0.5) * 76, 300 - rnd(i, 8) * 80, 12, 32, (rnd(i, 9) - 0.5) * 2, 0, 7); g.fill(); }
  } else {
    // Serverraum: Doppelboden, Rackreihe links, USV und Klimagerät rechts, Tür hinten
    rect(grad(0, 0, 0, 330, "#8d979a", "#b4bcbd"), 0, 0, W, 330);
    poly(grad(0, 0, 0, 120, "#70797c", "#8f989b"), 0, 0, W, 0, 720, 92, 300, 92);
    for (let i = 0; i < 4; i++) { g.fillStyle = "#f4f8f6"; poly("#eef5f2", 452 - i * 6, 84 - i * 25, 572 + i * 12, 84 - i * 25, 578 + i * 13, 75 - i * 24, 448 - i * 7, 75 - i * 24); }
    poly(grad(0, 330, 0, H, "#848d90", "#a3abac"), 300, 330, 720, 330, 1150, H, -160, H);
    for (let i = 0; i <= 10; i++) { const x = 300 + i * 42; g.strokeStyle = "rgb(0 0 0 / 16%)"; g.lineWidth = 1.5; g.beginPath(); g.moveTo(x, 330); g.lineTo(-160 + i * 131, H); g.stroke(); }
    for (const y of [346, 368, 398, 438, 492]) { g.strokeStyle = "rgb(0 0 0 / 16%)"; g.beginPath(); g.moveTo(300 - (y - 330) * 2.2, y); g.lineTo(720 + (y - 330) * 2.05, y); g.stroke(); }
    poly("#a2abad", 720, 92, W, 0, W, 455, 720, 330); rect("#adb5b6", 300, 92, 420, 238);
    // Fenster zum Hof: draußen Himmel, Bäume, das Nachbarhaus und ein Gehweg. In Ophanim ist es eine Privatzone.
    rect("#c4cbcb", 312, 150, 242, 120);
    g.save(); g.beginPath(); g.rect(318, 156, 230, 106); g.clip();
    rect(grad(0, 156, 0, 262, "#9fb7c6", "#c9d6da"), 318, 156, 230, 106);
    rect("#d8d2c4", 448, 166, 100, 70); for (let i = 0; i < 6; i++) rect("#7d8b92", 458 + (i % 3) * 30, 176 + Math.floor(i / 3) * 28, 16, 18);
    for (let i = 0; i < 9; i++) { g.fillStyle = `hsl(${96 + rnd(i, 3, 60) * 20} 22% ${30 + rnd(i, 4, 60) * 10}%)`; g.beginPath(); g.arc(322 + i * 16, 222 - rnd(i, 5, 60) * 14, 14 + rnd(i, 6, 60) * 8, 0, 7); g.fill(); }
    rect("#8e9192", 318, 236, 230, 26); rect("#a7a9a8", 318, 236, 230, 4);
    g.restore();
    rect("#c4cbcb", 430, 156, 6, 106); rect("#b2babb", 306, 268, 254, 8);
    // Tür mit Sichtfenster und Zutrittsleser
    rect("#4f5a5e", 566, 148, 104, 184); rect("#6e7c80", 573, 155, 90, 177); rect("#b9ccd2", 586, 172, 34, 62); rect("#2c3336", 648, 244, 8, 20); rect("#1d2426", 682, 226, 16, 26); rect("#3fbf7a", 687, 231, 6, 4);
    g.fillStyle = "#e8b53c"; g.beginPath(); g.moveTo(640, 108); g.lineTo(660, 140); g.lineTo(620, 140); g.fill(); g.fillStyle = "#1d1d1d"; g.font = "800 20px sans-serif"; g.fillText("!", 636, 137);
    rect("#23605a", 350, 112, 152, 34); g.fillStyle = "#eef5f2"; g.font = "600 20px sans-serif"; g.fillText("R 0.12", 394, 136);
    // Kabeltrasse
    poly("#5c6669", 300, 104, 560, 104, 548, 114, 296, 114); poly("#6b7679", -40, 6, 300, 100, 300, 112, -40, 36);
    for (let i = 0; i < 7; i++) { g.strokeStyle = ["#2c6fb0", "#c6872c", "#3f8b5c", "#9c3b3b"][i % 4]; g.lineWidth = 3; g.beginPath(); g.moveTo(-40, 14 + i * 3); g.lineTo(300, 102 + i * 1.6); g.stroke(); }
    // Racks in Perspektive
    const rx = [300, 246, 182, 104, 8, -110], ty = [128, 112, 94, 72, 44, 8], by = [336, 358, 386, 420, 464, 520];
    for (let i = 4; i >= 0; i--) {
      const x1 = rx[i + 1], x2 = rx[i], t1 = ty[i + 1], t2 = ty[i], b1 = by[i + 1], b2 = by[i];
      poly("#171b1d", x1, t1, x2, t2, x2, b2, x1, b1);
      const ix = (f: number) => x1 + (x2 - x1) * f, iy = (f: number, v: number) => { const top = t1 + (t2 - t1) * f, bot = b1 + (b2 - b1) * f; return top + (bot - top) * v; };
      poly("#262d30", ix(0.06), iy(0.06, 0.03), ix(0.94), iy(0.94, 0.03), ix(0.94), iy(0.94, 0.97), ix(0.06), iy(0.06, 0.97));
      for (let u = 0; u < 16; u++) { const v1 = 0.06 + u * 0.056, v2 = v1 + 0.044, c = u % 5 === 4 ? "#101416" : u % 3 ? "#3b454a" : "#4b565b"; poly(c, ix(0.1), iy(0.1, v1), ix(0.9), iy(0.9, v1), ix(0.9), iy(0.9, v2), ix(0.1), iy(0.1, v2)); }
    }
    // USV und Klimagerät
    poly("#3a4246", 772, 250, 846, 262, 846, 408, 772, 372); poly("#4c565b", 780, 262, 838, 272, 838, 318, 780, 302); rect("#63d39a", 792, 280, 20, 10);
    poly("#d5dbda", 878, 92, W, 72, W, 300, 878, 280); for (let y = 0; y < 8; y++) poly("rgb(0 0 0 / 14%)", 888, 190 + y * 10, W, 184 + y * 12, W, 187 + y * 12, 888, 193 + y * 10);
  }
  if (night && s.indoor && id === 6) {
    // Licht aus: Infrarotbild der E1
    const img = g.getImageData(0, 0, W, H), d = img.data;
    for (let i = 0; i < d.length; i += 4) { const px = (i / 4) % W, py = Math.floor(i / 4 / W), v = d[i] * 0.3 + d[i + 1] * 0.59 + d[i + 2] * 0.11, dist = Math.hypot((px - W * 0.46) / (W * 0.6), (py - H * 0.62) / (H * 0.72)), k = Math.max(0.16, 1.02 - dist * 0.7); d[i] = d[i + 1] = d[i + 2] = v * k * 0.82; }
    g.putImageData(img, 0, 0);
    backs.set(key, cv);
    return cv;
  }
  if (night && !s.indoor) {
    const img = g.getImageData(0, 0, W, H), d = img.data;
    for (let i = 0; i < d.length; i += 4) { const px = (i / 4) % W, py = Math.floor(i / 4 / W), v = d[i] * 0.3 + d[i + 1] * 0.59 + d[i + 2] * 0.11, dist = Math.hypot((px - W / 2) / (W * 0.62), (py - H * 0.7) / (H * 0.72)), k = Math.max(0.09, 1.02 - dist * 0.82) * (py < 170 ? 0.25 + py / 260 : 1); d[i] = d[i + 1] = d[i + 2] = v * k * 0.92; }
    g.putImageData(img, 0, 0);
  } else if (night && s.indoor) { g.fillStyle = "rgb(8 14 22 / 52%)"; g.fillRect(0, 0, W, H); }
  backs.set(key, cv);
  return cv;
}

const COATS = ["#e07b1f", "#2c5d8f", "#3a3f45", "#8a2f34", "#e8d23a", "#4b6b4a"];
function drawActor(g: CanvasRenderingContext2D, a: Actor, t: number, mono: boolean) {
  const p = place(a, t), x = p.x * W, y = p.y * H, h = p.h * H, dir = p.left ? -1 : 1, col = (c: string, n: string) => (mono ? n : c);
  g.save();
  g.translate(x, y);
  g.fillStyle = "rgb(0 0 0 / 28%)";
  g.beginPath(); g.ellipse(0, 0, (p.w * W) * 0.55, h * 0.06, 0, 0, 7); g.fill();
  g.scale(dir, 1);
  if (a.label === "person") {
    const swing = p.still ? Math.sin((t - a.start) * 1.3) * 0.06 : Math.sin((t - a.start) * 5.6) * 0.5, coat = COATS[Math.floor(a.seed * COATS.length)], vest = a.seed > 0.55;
    const limb = (bx: number, by: number, ang: number, len: number, w: number, c: string) => { g.strokeStyle = c; g.lineWidth = w; g.lineCap = "round"; g.beginPath(); g.moveTo(bx, by); g.lineTo(bx + Math.sin(ang) * len, by + Math.cos(ang) * len); g.stroke(); };
    const trousers = col("#2b3038", "#4a4a4a");
    limb(0, -h * 0.48, -swing, h * 0.46, h * 0.105, trousers); limb(0, -h * 0.48, swing, h * 0.46, h * 0.105, trousers);
    limb(-h * 0.02, -h * 0.79, swing * 0.9, h * 0.32, h * 0.07, col(coat, "#b0b0b0"));
    g.fillStyle = col(coat, "#c2c2c2"); g.beginPath(); g.roundRect(-h * 0.115, -h * 0.85, h * 0.23, h * 0.41, h * 0.07); g.fill();
    if (vest) { g.fillStyle = mono ? "#f4f4f4" : "#f3e34a"; g.fillRect(-h * 0.115, -h * 0.68, h * 0.23, h * 0.035); g.fillRect(-h * 0.115, -h * 0.58, h * 0.23, h * 0.035); }
    limb(h * 0.02, -h * 0.79, -swing * 0.9, h * 0.32, h * 0.07, col(coat, "#b8b8b8"));
    g.fillStyle = col("#d8a985", "#dcdcdc"); g.beginPath(); g.arc(h * 0.01, -h * 0.925, h * 0.07, 0, 7); g.fill();
    g.fillStyle = vest ? col("#e9e9e4", "#f4f4f4") : col("#3b2a1f", "#6a6a6a"); g.beginPath(); g.arc(0, -h * 0.94, h * 0.076, Math.PI, 0); g.fill();
  } else if (a.label === "vehicle" && a.cam === 4) {
    g.fillStyle = col("#e2a21f", "#d0d0d0"); g.beginPath(); g.roundRect(-h * 0.6, -h * 0.62, h * 1.1, h * 0.5, h * 0.06); g.fill(); g.strokeStyle = "#24282a"; g.lineWidth = h * 0.06; g.strokeRect(-h * 0.45, -h * 1.15, h * 0.75, h * 0.6); g.fillStyle = "#24282a"; g.fillRect(h * 0.55, -h * 1.2, h * 0.08, h * 1.15); g.fillRect(h * 0.6, -h * 0.1, h * 0.5, h * 0.06); g.fillStyle = col("#9b7446", "#a8a8a8"); g.fillRect(h * 0.64, -h * 0.55, h * 0.42, h * 0.44); g.fillStyle = "#151718"; for (const wx of [-0.35, 0.3]) { g.beginPath(); g.arc(h * wx, -h * 0.1, h * 0.14, 0, 7); g.fill(); }
  } else if (a.label === "vehicle") {
    const w = h * 2.3, c = col(["#c9ced0", "#7f8b92", "#9c3029", "#26384f", "#dfe0da", "#1f2527"][Math.floor(a.seed * 6)], "#b9b9b9"), van = a.seed > 0.6;
    g.fillStyle = c; g.beginPath(); g.roundRect(-w / 2, -h * 0.62, w, h * 0.5, h * 0.14); g.fill();
    g.beginPath(); if (van) g.roundRect(-w / 2, -h, w * 0.76, h * 0.8, h * 0.1); else g.roundRect(-w * 0.3, -h * 0.98, w * 0.55, h * 0.5, h * 0.2); g.fill();
    g.fillStyle = mono ? "#3a3a3a" : "#24313a"; g.beginPath(); if (van) g.roundRect(w * 0.06, -h * 0.9, w * 0.17, h * 0.34, h * 0.05); else g.roundRect(-w * 0.25, -h * 0.9, w * 0.45, h * 0.3, h * 0.1); g.fill();
    g.fillStyle = "#141617"; for (const wx of [-0.3, 0.3]) { g.beginPath(); g.arc(w * wx, -h * 0.13, h * 0.2, 0, 7); g.fill(); }
    g.fillStyle = mono ? "#fff" : "#fff6cf"; g.beginPath(); g.ellipse(w * 0.48, -h * 0.4, h * 0.06, h * 0.08, 0, 0, 7); g.fill();
    if (mono) { const l = g.createLinearGradient(w * 0.48, 0, w * 1.15, 0); l.addColorStop(0, "rgb(255 255 255 / 45%)"); l.addColorStop(1, "rgb(255 255 255 / 0%)"); g.fillStyle = l; g.beginPath(); g.moveTo(w * 0.48, -h * 0.42); g.lineTo(w * 1.15, -h * 0.7); g.lineTo(w * 1.15, h * 0.15); g.closePath(); g.fill(); }
  } else {
    const c = col(a.seed > 0.5 ? "#8a5a2f" : "#33302d", "#cfcfcf"), leg = Math.sin((t - a.start) * 10) * 0.5;
    g.strokeStyle = c; g.lineWidth = h * 0.13; g.lineCap = "round"; for (const [lx, s] of [[-0.45, 1], [-0.3, -1], [0.35, 1], [0.5, -1]]) { g.beginPath(); g.moveTo(h * lx, -h * 0.45); g.lineTo(h * (lx + leg * s * 0.4), 0); g.stroke(); }
    g.fillStyle = c; g.beginPath(); g.ellipse(0, -h * 0.55, h * 0.68, h * 0.27, 0, 0, 7); g.fill(); g.beginPath(); g.arc(h * 0.72, -h * 0.8, h * 0.23, 0, 7); g.fill(); g.beginPath(); g.moveTo(-h * 0.6, -h * 0.62); g.quadraticCurveTo(-h * 1.05, -h * 0.8, -h * 0.95, -h * 1.15); g.stroke();
    if (mono) { g.fillStyle = "#fff"; g.beginPath(); g.arc(h * 0.8, -h * 0.83, h * 0.05, 0, 7); g.fill(); }
  }
  g.restore();
}

let noise: HTMLCanvasElement | null = null;
function grain() {
  if (noise) return noise;
  noise = document.createElement("canvas"); noise.width = noise.height = 220;
  const g = noise.getContext("2d")!, im = g.createImageData(220, 220);
  for (let i = 0; i < im.data.length; i += 4) { const v = Math.random() * 255; im.data[i] = im.data[i + 1] = im.data[i + 2] = v; im.data[i + 3] = 20; }
  g.putImageData(im, 0, 0);
  return noise;
}

/** Zeichnet ein Kamerabild für einen Zeitpunkt. */
export function render(cv: HTMLCanvasElement, cam: number, t: number, live: boolean) {
  if (cv.width !== W) { cv.width = W; cv.height = H; }
  const g = cv.getContext("2d")!, s = scene(cam), h = hourOf(t), st = ptz(cam), there = actors(cam, t - 2, t + 0.5), dark = cam === 6 ? !there.length && !(live && st.light) : h < 7 || h > 18.2, mono = cam === 6 ? dark : dark && !s.indoor && !(live && st.light);
  g.setTransform(1, 0, 0, 1, 0, 0);
  g.save();
  if (live) {
    st.x = Math.min(1, Math.max(-1, st.x + st.vx)); st.y = Math.min(1, Math.max(-1, st.y + st.vy)); st.z = Math.min(3, Math.max(1, st.z * (1 + st.vz)));
    if (st.track) { const a = actors(cam, t, t + 0.01)[0]; const tx = a ? (place(a, t).x - 0.5) * 2 : 0; st.x += (tx - st.x) * 0.03; st.z += ((a ? 1.5 : 1) - st.z) * 0.03; }
    const z = Math.max(st.z, 1 + Math.max(Math.abs(st.x), Math.abs(st.y)) * 0.28), mx = ((z - 1) / 2) * W, my = ((z - 1) / 2) * H;
    g.translate(W / 2 - st.x * mx, H / 2 - st.y * my); g.scale(z, z); g.translate(-W / 2, -H / 2);
  }
  g.drawImage(background(cam, dark), 0, 0);
  if (live && st.light && dark && !s.indoor) { const r = g.createRadialGradient(W / 2, H * 0.75, 30, W / 2, H * 0.75, 520); r.addColorStop(0, "rgb(255 244 214 / 42%)"); r.addColorStop(1, "rgb(255 244 214 / 0%)"); g.globalCompositeOperation = "lighter"; g.fillStyle = r; g.fillRect(0, 0, W, H); g.globalCompositeOperation = "source-over"; }
  if (cam === 6) for (let i = 0; i < 110; i++) if (rnd(i, Math.floor(t * 3), 77) > 0.4) { const r = i % 5, f = 0.14 + (Math.floor(i / 5) % 4) * 0.06, u = Math.floor(i / 20) + (i % 11), xs = [300, 246, 182, 104, 8, -110], ts = [128, 112, 94, 72, 44, 8], bs = [336, 358, 386, 420, 464, 520], x = xs[r + 1] + (xs[r] - xs[r + 1]) * f, top = ts[r + 1] + (ts[r] - ts[r + 1]) * f, bot = bs[r + 1] + (bs[r] - bs[r + 1]) * f, sz = 1.6 + r * 0.5; g.fillStyle = mono ? "#f2f2f2" : i % 6 ? "#4fd08a" : i % 4 ? "#4aa3ff" : "#f2b441"; g.fillRect(x, top + (bot - top) * (0.08 + u * 0.054), sz, sz); }
  if (cam === 6 && !dark) passerBy(g, t);
  for (const a of actors(cam, t, t + 0.01)) drawActor(g, a, t, mono);
  // Schwenk und Zoom der Vorführung: Die Privatzone wandert mit, wie auf dem Server.
  const m = g.getTransform();
  g.restore();
  if (privacy[cam]?.length) frost(g, cv, privacy[cam], actors(cam, t, t + 0.01).map((a) => place(a, t)), m);
  g.globalAlpha = mono ? 1 : 0.6;
  const n = grain(), ox = Math.floor(Math.random() * 110), oy = Math.floor(Math.random() * 110);
  for (let x = -ox; x < W; x += 220) for (let y = -oy; y < H; y += 220) g.drawImage(n, x, y);
  g.globalAlpha = 1;
  const d = new Date((t + tzOffset(t)) * 1000).toISOString();
  g.font = "600 17px ui-monospace, Consolas, monospace";
  g.fillStyle = "rgb(0 0 0 / 60%)"; const txt = `${d.slice(8, 10)}.${d.slice(5, 7)}.${d.slice(0, 4)} ${d.slice(11, 19)}`;
  g.fillText(txt, W - 211, 31); g.fillStyle = "#fff"; g.fillText(txt, W - 212, 30);
}

/** Draußen vor dem Fenster des Serverraums geht alle 50 Sekunden jemand vorbei. */
function passerBy(g: CanvasRenderingContext2D, t: number) {
  const k = (t % 50) / 13;
  if (k >= 1) return;
  const x = 310 + k * 250, y = 258;
  g.save(); g.beginPath(); g.rect(318, 156, 230, 106); g.clip();
  g.fillStyle = "#3d4a63"; g.fillRect(x - 6, y - 36, 12, 24); g.fillStyle = "#2b2f36"; g.fillRect(x - 5, y - 13, 4, 13); g.fillRect(x + 1, y - 13, 4, 13);
  g.fillStyle = "#d6a98a"; g.beginPath(); g.arc(x, y - 42, 6, 0, 7); g.fill();
  g.restore();
}

/** Weichzeichnen wie auf dem Server: auf 1/48 der Breite verkleinern und wieder vergrößern. Personen im Raum bleiben scharf. */
const small = document.createElement("canvas");
function frost(g: CanvasRenderingContext2D, cv: HTMLCanvasElement, sceneZones: [number, number][][], scenePeople: ReturnType<typeof place>[], m: DOMMatrix) {
  // Zonen und Personen liegen in der Szene. Mit Schwenk und Zoom auf das Bild umrechnen, normiert.
  const at = (x: number, y: number): [number, number] => { const p = m.transformPoint({ x: x * W, y: y * H }); return [p.x / W, p.y / H]; };
  const zones = sceneZones.map((z) => z.map(([x, y]) => at(x, y)));
  const people = scenePeople.filter((p) => inRoom(p.x, p.y, sceneZones)).map((p) => { const [x, y] = at(p.x, p.y); return { ...p, x, y, w: p.w * m.a, h: p.h * m.d }; });
  small.width = Math.round(W / 48); small.height = Math.round(H / 48);
  const s = small.getContext("2d")!;
  s.imageSmoothingQuality = "high"; s.drawImage(cv, 0, 0, small.width, small.height);
  g.save();
  g.beginPath();
  for (const z of zones) { z.forEach(([x, y], i) => (i ? g.lineTo(x * W, y * H) : g.moveTo(x * W, y * H))); g.closePath(); }
  g.clip();
  const open = people;
  if (open.length) {
    g.beginPath(); g.rect(0, 0, W, H);
    // Wie auf dem Server: eine Ellipse um den etwas erweiterten Rahmen, nicht das ganze Rechteck.
    for (const p of open) { const w = p.w * 1.1, top = p.y - p.h * 1.05, rx = (w / 2) * 1.1 * W, ry = ((p.y - top) / 2) * 1.1 * H; g.moveTo(p.x * W + rx, ((top + p.y) / 2) * H); g.ellipse(p.x * W, ((top + p.y) / 2) * H, rx, ry, 0, 0, Math.PI * 2); }
    g.clip("evenodd");
  }
  g.imageSmoothingEnabled = true; g.imageSmoothingQuality = "high";
  g.drawImage(small, 0, 0, W, H);
  g.restore();
}

const imgCache = new Map<string, string>();
export function still(cam: number, t: number, w = 480): string {
  const key = `${cam}:${t.toFixed(1)}:${w}`;
  const hit = imgCache.get(key);
  if (hit) return hit;
  const cv = document.createElement("canvas"), out = document.createElement("canvas");
  render(cv, cam, t, false);
  out.width = w; out.height = Math.round((w * 9) / 16);
  out.getContext("2d")!.drawImage(cv, 0, 0, out.width, out.height);
  const u = out.toDataURL("image/jpeg", 0.82);
  if (imgCache.size > 500) imgCache.clear();
  imgCache.set(key, u);
  return u;
}

/** Lageplan der erfundenen Firma. */
function roomPlan(): string {
  const cv = document.createElement("canvas"); cv.width = 1200; cv.height = 620;
  const g = cv.getContext("2d")!;
  g.fillStyle = "#20272a"; g.fillRect(0, 0, 1200, 620);
  g.fillStyle = "#30383b"; g.fillRect(180, 50, 840, 520); g.strokeStyle = "#7b8a8f"; g.lineWidth = 8; g.strokeRect(180, 50, 840, 520);
  g.strokeStyle = "rgb(255 255 255 / 5%)"; g.lineWidth = 1; for (let x = 180; x < 1020; x += 60) { g.beginPath(); g.moveTo(x, 50); g.lineTo(x, 570); g.stroke(); } for (let y = 50; y < 570; y += 60) { g.beginPath(); g.moveTo(180, y); g.lineTo(1020, y); g.stroke(); }
  const box = (x: number, y: number, w: number, h: number, n: string) => { g.fillStyle = "#46545a"; g.fillRect(x, y, w, h); g.strokeStyle = "#8d9ca1"; g.lineWidth = 2; g.strokeRect(x, y, w, h); g.fillStyle = "#c3cfd1"; g.font = "600 18px sans-serif"; g.textAlign = "center"; g.fillText(n, x + w / 2, y + h / 2 + 6); };
  for (let i = 0; i < 5; i++) box(270 + i * 104, 80, 96, 110, `Rack ${i + 1}`);
  box(880, 330, 110, 80, "USV"); box(820, 80, 170, 70, "Klima");
  g.fillStyle = "#30383b"; g.fillRect(172, 380, 18, 110); g.strokeStyle = "#8d9ca1"; g.beginPath(); g.arc(186, 380, 110, 0, Math.PI / 2); g.stroke(); g.fillStyle = "#c3cfd1"; g.fillText("Tür", 232, 470);
  return cv.toDataURL("image/jpeg", 0.9);
}

export function planImage(): string {
  if (SITE) return roomPlan();
  const cv = document.createElement("canvas"); cv.width = 1200; cv.height = 660;
  const g = cv.getContext("2d")!;
  g.fillStyle = "#262d30"; g.fillRect(0, 0, 1200, 660);
  g.fillStyle = "#30383b"; g.fillRect(60, 50, 1080, 560);
  g.strokeStyle = "#56646a"; g.lineWidth = 3; g.strokeRect(60, 50, 1080, 560);
  const b = (x: number, y: number, w: number, h: number, n: string) => { g.fillStyle = "#414c51"; g.fillRect(x, y, w, h); g.strokeStyle = "#76858a"; g.lineWidth = 3; g.strokeRect(x, y, w, h); g.fillStyle = "#b9c5c8"; g.font = "600 22px sans-serif"; g.textAlign = "center"; g.fillText(n, x + w / 2, y + 34); };
  b(380, 110, 420, 210, "Halle 2"); b(850, 110, 240, 170, "Verwaltung"); b(380, 420, 260, 130, "Halle 1");
  g.fillStyle = "#394346"; g.fillRect(100, 90, 210, 420); g.strokeStyle = "#62717a"; g.lineWidth = 2; for (let y = 110; y < 500; y += 46) { g.beginPath(); g.moveTo(110, y); g.lineTo(180, y); g.stroke(); g.beginPath(); g.moveTo(230, y); g.lineTo(300, y); g.stroke(); }
  g.fillStyle = "#9aa8ac"; g.font = "500 18px sans-serif"; g.fillText("Parkplatz", 205, 540); g.fillText("Ladezone", 720, 400);
  g.fillStyle = "#262d30"; g.fillRect(900, 606, 130, 10);
  return cv.toDataURL("image/jpeg", 0.9);
}
