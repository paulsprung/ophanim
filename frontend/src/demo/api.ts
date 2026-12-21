// Nachgebaute Server-API für die Vorführung. Alles bleibt im Arbeitsspeicher der Seite.
import { ApiError, type Camera, type EnrollState, type Ev, type ExportRow, type Grant, type Group, type Me, type Perm, type Person, type Pose, type UserRow, type Zone } from "../api";
import { getLang, plural, t } from "../i18n";
import { actorById, actors, edits, extra, faces, hourOf, planImage, privacy, ptz, scene, SCENES, SITE, still, toEvent, type Actor } from "./world";

const PERMS: Record<Perm, string> = { live: t("View live video"), audio: t("Listen to audio"), playback: t("View recordings"), export: t("Export recordings"), approve: t("Approve other people's exports"), ptz: t("Pan and zoom the camera"), control: t("Operate light, siren and alarm"), arm: t("Arm and disarm the system"), talk: t("Talk through the camera"), review: t("Acknowledge and keep events"), configure: t("Configure the camera") };
const ALL = Object.keys(PERMS) as Perm[];
const now = () => Date.now() / 1000;
const T0 = now();
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

let groups: Group[] = SITE ? [{ id: 1, name: "Serverraum", description: t("R 0.12 in the basement"), camera_ids: [6] }] : [
  { id: 1, name: t("Outdoor areas"), description: t("Tor Nord, Hof and Parkplatz"), camera_ids: [1, 2, 3] },
  { id: 2, name: t("Indoor areas"), description: t("Halle 2 and Empfang"), camera_ids: [4, 5] },
  { id: 3, name: "IT", description: t("IT only"), camera_ids: [6] },
];
const g = (group_id: number, permissions: Perm[], history_hours = 0): Grant => ({ group_id, permissions, history_hours });
const U = (id: number, username: string, display_name: string, role: UserRow["role"], grants: Grant[], x: Partial<UserRow> = {}): UserRow => ({ id, username, display_name, email: `${username}@nordlicht.example`, role, enabled: true, expires_at: null, last_login: now() - id * 5300, totp: true, passkeys: id % 2, pending: false, locked: false, grants, ...x });
const SITE_USERS: UserRow[] = [
  U(1, "admin", `Kim Berger (${t("Head of IT")})`, "admin", [], { passkeys: 2 }),
  U(2, "vertretung", `Alex Winter (${t("Deputy")})`, "admin", []),
  U(3, "technik", `Sam Kurz (${t("IT technician")})`, "user", [g(1, ["live", "playback", "ptz", "review"], 72)]),
  U(4, "bereitschaft", `Jona Fuchs (${t("On call")})`, "user", [g(1, ["live", "playback", "ptz", "control", "arm", "talk", "review"], 24)]),
  U(5, "leitung", `Robin Vogt (${t("Managing director")})`, "user", [g(1, ["live", "playback", "approve"], 72)]),
  U(6, "dsb", `Mika Sommer (${t("Data protection")})`, "auditor", []),
  U(7, "betriebsrat", `Chris Adler (${t("Works council")})`, "auditor", []),
  U(8, "klima", t("Frostig Ltd (air conditioning)"), "user", [], { expires_at: now() + 2 * 86400, pending: true, totp: false, passkeys: 0, last_login: null }),
];
let users: UserRow[] = SITE ? SITE_USERS : [
  U(1, "admin", "Kim Berger", "admin", [], { passkeys: 2 }),
  U(2, "wache", t("Night watch"), "user", [g(1, ["live", "playback", "ptz", "control", "arm", "talk", "review"], 24), g(2, ["live"])]),
  U(3, "dsb", t("Data protection"), "auditor", []),
  U(4, "leitung", "Robin Vogt", "user", [g(1, ["live", "playback", "export", "approve", "review"]), g(2, ["live", "playback", "export", "approve"])]),
  U(5, "praktikum", "Toni Lang", "user", [g(2, ["live"])], { totp: false, passkeys: 0, pending: true, last_login: null }),
];
let current = "admin";
// Die Vorführung lässt sich direkt auf einem Bildschirm öffnen: #anmeldung oder #einrichtung.
export const HASH = { setup: "einrichtung", login: "anmeldung", app: "" } as const;
export const startScreen = (): "app" | "login" | "setup" => (location.hash === "#einrichtung" ? "setup" : location.hash === "#anmeldung" ? "login" : "app");
let screen: "app" | "login" | "setup" | "enroll" = startScreen();
const layouts: Record<string, Me["layouts"]> = SITE ? {} : { admin: [{ name: t("Tor Nord and Hof"), cameras: [1, 2], cols: 2 }] };
const conf: Record<string, any> = { org_name: SITE ? "IT-Serverraum" : "Nordlicht Logistik", timezone: "Europe/Berlin", require_2fa: "all", session_idle_minutes: 60, session_max_hours: 12, key_saved: false, four_eyes_export: true, export_quota_gb: 50, export_days: 14, max_disk_percent: 90, audit_days: 365, armed: SITE, arm_schedule: SITE ? [{ days: [0, 1, 2, 3, 4], start: "18:00", end: "07:00" }, { days: [5, 6], start: "00:00", end: "24:00" }] : [{ days: [0, 1, 2, 3, 4], start: "20:00", end: "06:00" }], smtp_host: "mail.nordlicht.example", smtp_port: 587, smtp_security: "starttls", smtp_user: "ophanim", smtp_password_set: true, smtp_from: "ophanim@nordlicht.example", webhook_url: "", mcp_enabled: true, faces_enabled: true };
const AI_KEY = t("IT assistant");
let tokens: any[] = [{ id: 1, name: AI_KEY, hint: "oph_7kQ2", owner: "admin", scopes: ["read", "people"], allowed_nets: ["10.0.20.0/24"], expires_at: now() + 61 * 86400, created_at: now() - 29 * 86400, last_used: now() - 940, last_ip: "10.0.20.7", calls: 1284 }];
let rules: any[] = SITE ? [
  { id: 1, name: t("Person outside working hours"), enabled: true, camera_ids: [6], labels: ["person"], people: "unknown", zone: "", schedule: [{ days: [0, 1, 2, 3, 4], start: "18:00", end: "07:00" }, { days: [5, 6], start: "00:00", end: "24:00" }], only_armed: true, cooldown: 300, user_ids: [1, 2, 4], actions: { push: true, email: true, lock: true } },
  { id: 2, name: t("Camera offline"), enabled: true, camera_ids: [], labels: ["offline"], zone: "", schedule: [], only_armed: false, cooldown: 600, user_ids: [1, 2, 4], actions: { push: true, email: true } },
] : [
  { id: 1, name: t("Person in Hof at night"), enabled: true, camera_ids: [2], labels: ["person"], zone: "", schedule: [{ days: [0, 1, 2, 3, 4, 5, 6], start: "21:00", end: "05:30" }], only_armed: true, cooldown: 120, user_ids: [2, 4], actions: { push: true, spotlight: true, spotlight_seconds: 60, lock: true } },
  { id: 2, name: t("Camera offline"), enabled: true, camera_ids: [], labels: ["offline"], zone: "", schedule: [], only_armed: false, cooldown: 600, user_ids: [1], actions: { push: true, email: true } },
  { id: 3, name: t("Unknown person at reception"), enabled: true, camera_ids: [5], labels: ["person"], people: "unknown", zone: "", schedule: [{ days: [0, 1, 2, 3, 4], start: "18:00", end: "07:00" }, { days: [5, 6], start: "00:00", end: "24:00" }], only_armed: false, cooldown: 300, user_ids: [1, 2], actions: { push: true, lock: true } },
];
let plans = SITE ? [{ id: 1, name: "Serverraum R 0.12", v: "2", markers: [{ camera_id: 6, x: 0.82, y: 0.86, angle: -145, spread: 88, reach: 0.52 }] }] : [{ id: 1, name: t("Premises"), v: "1", markers: [{ camera_id: 1, x: 0.8, y: 0.88, angle: -110, spread: 80, reach: 0.17 }, { camera_id: 2, x: 0.56, y: 0.5, angle: 60, spread: 95, reach: 0.17 }, { camera_id: 3, x: 0.1, y: 0.18, angle: 55, spread: 70, reach: 0.22 }, { camera_id: 4, x: 0.42, y: 0.3, angle: 70, spread: 80, reach: 0.13 }, { camera_id: 5, x: 0.89, y: 0.25, angle: 160, spread: 75, reach: 0.12 }, { camera_id: 6, x: 0.35, y: 0.7, angle: -10, spread: 80, reach: 0.12 }] }];
// Fenster zum Hof im Serverraum: Privatzone. Gleiche Lage wie in world.ts gezeichnet.
const WINDOW: Zone = { name: t("Window"), mode: "privacy", points: [[0.322, 0.272], [0.58, 0.272], [0.58, 0.5], [0.322, 0.5]], labels: [], dwell: 0 };
const ZONES_ROOM: Zone[] = [{ name: "Racks", mode: "include", points: [[0, 0.5], [0.32, 0.55], [0.56, 0.7], [0.52, 0.99], [0, 0.99]], labels: ["person"], dwell: 0 }, { name: "USV", mode: "include", points: [[0.66, 0.6], [0.95, 0.62], [0.97, 0.95], [0.66, 0.95]], labels: ["person"], dwell: 0 }];
const full: Record<number, any> = {};
for (const s of SCENES)
  full[s.id] = { id: s.id, name: s.name, location: s.location, kind: "reolink", host: `192.168.40.${20 + s.id}`, channel: 0, username: "admin", transport: "rtsp", enabled: true, position: s.id, record_mode: SITE ? "events" : "continuous", record_sub: true, record_audio: false, record_schedule: [], retention_hours: 72, event_retention_hours: 72, pre_seconds: 10, post_seconds: 20, detect_camera: true, detect_server: true, detect_labels: SITE ? ["person"] : ["person", "vehicle", "animal"], detect_motion_events: false, detect_threshold: 0.5, motion_sensitivity: 50, zones: s.id === 6 ? [WINDOW, ...(SITE ? ZONES_ROOM : [])] : s.id === 2 ? [{ name: "Ladezone", mode: "include", points: [[0.02, 0.6], [0.65, 0.58], [0.75, 0.97], [0.02, 0.97]], labels: ["person", "vehicle"], dwell: 0 }] : [], has_password: true, has_main_url: false, has_sub_url: false, face_recognition: (SITE ? [6] : [1, 5]).includes(s.id), privacy_full_res: false,
    info: { model: s.box, firmware: "v3.1.0.4366", hardware: "IPC_566SD65MP", mac: `ec:71:db:40:10:0${s.id}`, ai_types: ["people", "vehicle", "dog_cat"], ptz: s.box !== "RLC-810A", zoom: s.box === "E1 Outdoor Pro", two_way_audio: true, siren: true, spotlight: s.box === "E1 Outdoor Pro", auto_track: s.box === "E1 Outdoor Pro", patrol: true, guard: true } };
/** Privatzonen an die Zeichnung weitergeben, damit Livebild, Aufnahme und Standbild weichgezeichnet sind wie auf dem Server. */
const syncPrivacy = (id: number) => { privacy[id] = (full[id]?.zones ?? []).filter((z: Zone) => z.mode === "privacy").map((z: Zone) => z.points); };
SCENES.forEach((s) => syncPrivacy(s.id));
const presets: Record<number, { id: number; name: string }[]> = SITE ? { 6: [{ id: 1, name: "Racks" }, { id: 2, name: t("Door") }, { id: 3, name: t("UPS and air conditioning") }] } : { 1: [{ id: 1, name: t("Barrier") }, { id: 2, name: t("Gatehouse") }], 2: [{ id: 1, name: t("Ramp {n}", { n: 1 }) }, { id: 2, name: t("Ramp {n}", { n: 3 }) }], 3: [{ id: 1, name: t("Row A") }] };
const POS: Record<number, [number, number, number]> = SITE ? { 1: [-0.9, 0.1, 1.5], 2: [0.35, -0.1, 2], 3: [0.95, 0.2, 1.7] } : { 1: [-0.6, 0, 1.6], 2: [0.6, 0.1, 1.8], 3: [0, 0.6, 1.5] };
const ctl: Record<number, any[]> = {};
const OSD_POS = [{ value: "Off", label: t("Off") }, { value: "Upper Left", label: t("Top left") }, { value: "Top Center", label: t("Top center") }, { value: "Upper Right", label: t("Top right") }, { value: "Lower Left", label: t("Bottom left") }, { value: "Bottom Center", label: t("Bottom center") }, { value: "Lower Right", label: t("Bottom right") }];
const controls = (id: number) => (ctl[id] ??= [
  { key: "auto_track", section: t("Tracking"), group: "tracking", label: t("Auto-tracking"), kind: "switch", value: ptz(id).track, hint: "" },
  { key: "guard", section: t("Tracking"), group: "tracking", label: t("Return to home position"), kind: "switch", value: true, hint: "" },
  { key: "guard_time", section: t("Tracking"), group: "tracking", label: t("Return after"), kind: "range", value: 60, min: 10, max: 300, unit: " s", hint: "" },
  { key: "spotlight_mode", section: t("Light and alarm"), group: "light-and-alarm", label: t("Spotlight mode"), kind: "select", value: 1, hint: "", options: [{ value: 0, label: t("Off") }, { value: 1, label: t("Automatic") }, { value: 2, label: t("On at night") }] },
  { key: "spotlight_brightness", section: t("Light and alarm"), group: "light-and-alarm", label: t("Spotlight brightness"), kind: "range", value: 80, min: 1, max: 100, hint: "" },
  { key: "ir", section: t("Light and alarm"), group: "light-and-alarm", label: t("Automatic infrared light"), kind: "switch", value: true, hint: "", admin: true },
  { key: "audio", section: t("Sound"), group: "sound", label: t("Camera microphone"), kind: "switch", value: false, hint: t("Needed for sound in the live view and in recordings.") },
  { key: "orientation", section: t("Image"), group: "image", label: t("Orientation"), kind: "select", value: "normal", admin: true, hint: t("The camera turns the picture itself, for live view, recordings and detection. Draw zones again afterwards."), options: [{ value: "normal", label: t("Normal") }, { value: "rotate", label: t("Rotated 180°") }, { value: "mirror", label: t("Mirrored (left and right)") }, { value: "flip", label: t("Upside down (top and bottom)") }] },
  { key: "day_night", section: t("Image"), group: "image", label: t("Day/night"), kind: "select", value: "Auto", hint: "", admin: true, options: [{ value: "Auto", label: t("Automatic") }, { value: "Color", label: t("Color") }, { value: "Black&White", label: t("Black and white") }] },
  { key: "brightness", section: t("Image"), group: "image", label: t("Brightness"), kind: "range", value: 128, min: 0, max: 255, hint: "", admin: true },
  { key: "encoding", section: "Stream", group: "stream", label: t("Main stream codec"), kind: "select", value: "h265", hint: "", admin: true, options: [{ value: "h264", label: "H.264" }, { value: "h265", label: "H.265" }] },
  { key: "md_sensitivity", section: t("Camera AI"), group: "camera-ai", label: t("Motion sensitivity"), kind: "range", value: 20, min: 1, max: 50, hint: "", admin: true },
  { key: "ai_sens:people", section: t("Camera AI"), group: "camera-ai", label: t("People sensitivity"), kind: "range", value: 60, min: 0, max: 100, hint: "", admin: true },
  { key: "osd_time", section: t("Overlay"), group: "overlay", label: t("Date and time"), kind: "select", value: "Upper Right", hint: "", options: OSD_POS },
  { key: "osd_name", section: t("Overlay"), group: "overlay", label: t("Camera name"), kind: "select", value: "Off", hint: "", options: OSD_POS },
  { key: "osd_24h", section: t("Overlay"), group: "overlay", label: t("24-hour clock"), kind: "switch", value: true, hint: "" },
  { key: "osd_date", section: t("Overlay"), group: "overlay", label: t("Date format"), kind: "select", value: "DD/MM/YYYY", hint: "", options: [{ value: "DD/MM/YYYY", label: "27/11/2026" }, { value: "YYYY/MM/DD", label: "2026/11/27" }, { value: "MM/DD/YYYY", label: "11/27/2026" }] },
  { key: "privacy_mode", section: t("Privacy and sharing"), group: "privacy-and-sharing", label: t("Privacy mode"), kind: "switch", value: false, hint: t("The camera sends no image, so nothing is recorded."), admin: true },
  { key: "sd_recording", section: t("SD card"), group: "sd-card", label: t("Also record to SD card"), kind: "switch", value: true, hint: "", admin: true },
  { key: "cloud_push", section: t("Privacy and sharing"), group: "privacy-and-sharing", label: t("Push via Reolink cloud"), kind: "switch", value: false, hint: t("Not needed, Ophanim sends its own notifications.") },
]);

let exportsList: ExportRow[] = SITE ? [
  { id: 1, camera_id: 6, camera_name: "Serverraum", requested_by: "admin", approved_by: "", reason: t("Unclear entry in the evening, ticket 4711"), start: now() - 9000, end: now() - 8880, status: "pending", error: "", size: 0, sha256: "", created_at: now() - 1400, mine: false, can_approve: true },
] : [
  { id: 2, camera_id: 2, camera_name: "Hof", requested_by: "leitung", approved_by: "", reason: t("Damage at ramp 3, case 2291"), start: now() - 9000, end: now() - 8700, status: "pending", error: "", size: 0, sha256: "", created_at: now() - 2400, mine: false, can_approve: true },
  { id: 1, camera_id: 1, camera_name: "Tor Nord", requested_by: "admin", approved_by: "leitung", reason: t("Accident at the barrier"), start: now() - 92000, end: now() - 91760, status: "done", error: "", size: 148_300_000, sha256: "9f2c41d07be9a1c3558e0c7be7d3b1aa20f46e1d07c9be85f7a1dd64bb0913ce", created_at: now() - 88000, mine: true, can_approve: false },
];
// ---------------------------------------------------------------- Bekannte Personen
// Erfundene Personen. Ihre "Fotos" sind gezeichnete Umrisse, keine Gesichter echter Menschen, die Unterschriften Kritzeleien.
const FACE_CAMS = SITE ? [6] : [1, 5];
let sampleId = 100;
// Fotos vom Handy-Link warten wie beim Server auf die Freigabe, alle anderen zählen sofort.
const sample = (source: Person["samples"][number]["source"], ago = 0, approved = source !== "phone") => ({ id: ++sampleId, source, created_at: now() - ago, approved });
type Sample = ReturnType<typeof sample>;
const approvedOf = (p: Person) => (p.samples as Sample[]).filter((s) => s.approved !== false);
// Im Protokoll steht eine Person nur mit Nummer, wie beim Server. Der Handy-Link schreibt als "enroll-link".
const ref = (p: Person | number) => `person #${typeof p === "number" ? p : p.id}`;
const LINK_USER = "enroll-link";
let people: Person[] = [
  { id: 1, name: "Paul Kramer", consent_at: now() - 41 * 86400, consent_by: "admin", consent_note: t("Signed form, privacy folder 2026"), created_at: now() - 41 * 86400, last_seen: null, last_camera: "", self_consent_at: null, consent_pending: false, signed: false, enroll: null, samples: [sample("upload", 41 * 86400), sample("upload", 41 * 86400), sample("event", 9 * 86400)] },
  // Lena Ott hat ihr Gesicht selbst mit dem Handy eingelernt und dort unterschrieben.
  { id: 2, name: "Lena Ott", consent_at: now() - 12 * 86400, consent_by: "admin", consent_note: t("Employment contract, annex 3"), created_at: now() - 12 * 86400, last_seen: null, last_camera: "", self_consent_at: now() - 12 * 86400 + 240, consent_pending: false, signed: true, enroll: null, samples: ["center", "left", "right", "up", "down"].map(() => sample("phone", 12 * 86400 - 300, true)) },
  // Jonas Becker soll am Handy unterschreiben und hat es noch nicht getan. Die Handy-Seite der Vorführung (#enroll) gehört ihm.
  { id: 3, name: "Jonas Becker", consent_at: now() - 7200, consent_by: "", consent_note: "", created_at: now() - 7200, last_seen: null, last_camera: "", self_consent_at: null, consent_pending: true, signed: false, enroll: null, samples: [] },
  // Mira Sommer hat heute am Handy unterschrieben und eingelernt. Ihre Fotos warten auf die Freigabe.
  { id: 4, name: "Mira Sommer", consent_at: now() - 3000, consent_by: "", consent_note: t("Signed on their own phone"), created_at: now() - 3600, last_seen: null, last_camera: "", self_consent_at: now() - 3000, consent_pending: false, signed: true, enroll: null, samples: ["center", "left", "right", "up", "down"].map(() => sample("phone", 2900)) },
];
/** Unterschriften als Bild-URL: vom Handy der Vorführung ein echtes PNG, sonst eine gezeichnete Kritzelei. */
const sigs: Record<number, string> = { 2: scribble("Lena Ott"), 4: scribble("Mira Sommer") };
/** Unterschrift am Handy, wie beim Server: Wer noch ausstand, gilt ab jetzt als eingewilligt. */
function signed(p: Person, png: string) {
  sigs[p.id] = png; p.signed = true; p.self_consent_at = now();
  if (p.consent_pending) Object.assign(p, { consent_pending: false, consent_at: p.self_consent_at, consent_note: t("Signed on their own phone") });
  log("face_consent", ref(p), t("Signed on their own device"), LINK_USER, now(), "10.0.30.57");
}
/** Schreibschrift aus Schleifen (Trochoide) mit wechselnder Höhe, leicht schräg, mit einem Schwung darunter. */
function scribble(name: string) {
  let h = 7;
  for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  const rnd = () => (h = (h * 1103515245 + 12345) >>> 0) / 2 ** 32;
  const slant = (x: number, y: number) => `${(x + (70 - y) * 0.32).toFixed(1)} ${y.toFixed(1)}`;
  const loops = 6 + (name.length % 3), heights = Array.from({ length: loops }, () => 10 + rnd() * 26);
  const pts: string[] = [];
  for (let s = 0; s <= loops * Math.PI * 2; s += 0.18) {
    const k = Math.min(loops - 1, Math.floor(s / (Math.PI * 2))), hh = heights[k];
    pts.push(slant(40 + s * 5.4 - 7.2 * Math.sin(s), 70 - (hh * (1 - Math.cos(s + Math.PI))) / 2));
  }
  const end = 40 + loops * Math.PI * 2 * 5.4;
  const path = `M14 72 C16 40 30 18 38 22 C46 27 36 58 30 70 C27 76 34 72 40 70 L${pts.join(" L")} M${end - 30} 84 C${end - 90} 92 60 90 22 84`;
  const w = Math.ceil(end + 24);
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${w * 2}" height="200" viewBox="0 0 ${w} 100"><rect width="100%" height="100%" fill="#fff"/><path d="${path}" fill="none" stroke="#15191c" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}
/** Dunkle Punkte einer Unterschrift, gezählt wie beim Server: Grauwert unter 128. */
async function inkOf(url: string) {
  const img = new Image();
  img.src = url;
  try { await img.decode(); } catch { return 0; }
  const c = document.createElement("canvas");
  c.width = img.naturalWidth; c.height = img.naturalHeight;
  const x = c.getContext("2d", { willReadFrequently: true })!;
  x.drawImage(img, 0, 0);
  const d = x.getImageData(0, 0, c.width, c.height).data;
  let n = 0;
  for (let i = 0; i < d.length; i += 4) if (0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2] < 128) n++;
  return n;
}
const NONE = { person: null, person_score: null };
// Wer bei einem Personen-Ereignis erkannt wird, hängt nur vom Ereignis ab. Der Name kommt wie beim Server erst nach einigen Sekunden.
faces.of = (a: Actor) => {
  if (a.label !== "person" || Date.now() / 1000 - a.start < 3) return NONE;
  const on = a.start < T0 ? FACE_CAMS.includes(a.cam) : conf.faces_enabled && full[a.cam]?.face_recognition;
  const bucket = Math.floor(a.seed * 10), pid = bucket < 2 ? 1 : bucket < 4 ? 2 : bucket === 4 ? 3 : 0;
  const p = on && pid ? people.find((x) => x.id === pid && approvedOf(x).length) : undefined;
  return p ? { person: { id: p.id, name: p.name }, person_score: Math.round((0.58 + ((a.seed * 97) % 1) * 0.34) * 100) / 100 } : NONE;
};
/** Wie der Server: zuletzt erkannt, Zahl der Fotos und Personen. */
function personView(p: Person): Person {
  let best: Ev | null = null;
  for (const s of SCENES) for (const a of actors(s.id, now() - 72 * 3600, now())) {
    if (a.label !== "person" || (best && a.start <= best.start)) continue;
    const e = toEvent(a);
    if (e.person?.id === p.id) best = e;
  }
  return structuredClone({ ...p, consent_by_display: nameOf(p.consent_by) || p.consent_by, last_seen: best ? best.start + 3 : p.last_seen, last_camera: best ? full[best.camera_id].name : p.last_camera, enroll: p.enroll && p.enroll.expires_at > now() ? p.enroll : null });
}

// ---------------------------------------------------------------- Einlernen mit dem Handy
// Ein Link aus der Verwaltung lässt in der Vorführung ein Handy mitspielen: Einwilligung nach einigen Sekunden, dann alle 3 s eine Blickrichtung.
// Die Handy-Seite selbst (#enroll, Link "demo") rechnet ohne Kamera Bild für Bild weiter, mit Kamera höchstens alle 1,5 s eine Richtung.
const POSES: Pose[] = ["center", "left", "right", "up", "down"];
const LINK_SECONDS = 15 * 60;
const phoneSim: Record<number, number> = {};
type Visit = { pid: number; consented: boolean; poses: Pose[]; expires_at: number; last: number; used: boolean };
const visits: Record<string, Visit> = {};
const EXPIRED = () => new ApiError(404, t("The link has expired or has already been used. Ask an administrator for a new one."));
function visit(token: string): Visit {
  if (token === "demo") visits.demo ??= { pid: 3, consented: false, poses: [], expires_at: now() + LINK_SECONDS, last: 0, used: false };
  const v = visits[token];
  if (!v || v.used || v.expires_at < now() || !people.some((p) => p.id === v.pid)) throw EXPIRED();
  return v;
}
const visitState = (v: Visit): EnrollState => ({ name: people.find((p) => p.id === v.pid)!.name, org: conf.org_name, consented: v.consented, poses: [...v.poses], needed: [...POSES], expires_at: v.expires_at });
/** Eine neue Blickrichtung lernen: Foto bei der Person, Fortschritt am Link. */
function learn(p: Person, poses: Pose[], ip: string) {
  const pose = POSES.find((x) => !poses.includes(x))!;
  poses.push(pose);
  p.samples.push(sample("phone"));
  if (p.enroll) p.enroll.poses = [...poses];
  const done = poses.length === POSES.length;
  if (done) { p.enroll = null; log("face_added", ref(p), t("Phone, {n} directions, waiting for approval", { n: POSES.length }), LINK_USER, now(), ip); }
  return { pose, done };
}
function simulatePhone(p: Person) {
  clearInterval(phoneSim[p.id]);
  const start = now(), poses: Pose[] = [];
  let last = 0;
  phoneSim[p.id] = window.setInterval(() => {
    if (!p.enroll || !people.includes(p)) { clearInterval(phoneSim[p.id]); return; }
    // Nach etwa 5 s unterschreibt das gedachte Handy, danach kommt alle 3 s eine Blickrichtung.
    if (!p.self_consent_at || p.self_consent_at < start) { if (now() - start >= 5) signed(p, scribble(p.name)); return; }
    if (now() - Math.max(p.self_consent_at, last) < 3) return;
    last = now();
    if (learn(p, poses, "10.0.30.57").done) clearInterval(phoneSim[p.id]);
  }, 1000);
}
const faceEngine = () => ({ available: true, error: "", samples: people.reduce((n, p) => n + approvedOf(p).length, 0), people: people.filter((p) => approvedOf(p).length).length, compare_ms: 0.4 });
/** Neutraler Umriss als Bild: Kopf und Schultern, je Person ein Farbton, je Foto leicht gedreht. */
function silhouette(pid: number, sid: number) {
  const hue = [205, 28, 160, 265, 340, 95][pid % 6], dx = (((sid * 7) % 5) - 2) * 6, dy = ((sid * 3) % 3) - 1;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 112 112"><rect width="112" height="112" fill="hsl(${hue} 14% 34%)"/><circle cx="${56 + dx * 0.6}" cy="${32 + dy * 2}" r="58" fill="hsl(${hue} 18% 40%)"/><path d="M${12 + dx * 0.3} 112 C${16 + dx * 0.3} 84 ${34 + dx * 0.5} 76 ${56 + dx * 0.5} 76 C${78 + dx * 0.5} 76 ${96 + dx * 0.3} 84 ${100 + dx * 0.3} 112 Z" fill="hsl(${hue} 10% 66%)"/><ellipse cx="${56 + dx}" cy="${48 + dy * 2}" rx="20" ry="24" fill="hsl(${hue} 12% 78%)"/></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

const auditLog: any[] = [];
const log = (action: string, target = "", detail = "", user = current, ts = now(), ip = "10.0.10.24") => auditLog.unshift({ id: 1000 + auditLog.length, ts, user, ip, action, target, detail });
const keyOf = (user: string, args: string) => t("Key owned by {user}. {args}", { user, args }).trim();
const reasonOf = (id: number, reason: string) => t("Export {id}. Reason: {reason}", { id, reason });
const SITE_LOG: any[] = [["login", "", "Passkey", "admin", 5200], ["live_view", "Serverraum", "", "technik", 6100], ["alarm", "Serverraum", t("Rule “{name}”", { name: t("Person outside working hours") }), "system", 8990], ["playback", "Serverraum", "", "bereitschaft", 8700], ["export_requested", "Serverraum", reasonOf(1, t("Unclear entry in the evening, ticket 4711")), "admin", 1400], ["mcp_call", "ophanim_diagnose_camera", keyOf("admin", "camera_id 6"), `KI:${AI_KEY}`, 900], ["user_created", "klima", t("Role user. Access ends in 2 days"), "admin", 90000], ["settings_changed", "", "four_eyes_export=True", "admin", 180000], ["face_recognized", "Serverraum", t("person #{pid}, event {id}, {score} % match", { pid: 2, id: 9120, score: 68 }), "system", 3100]];
(SITE ? SITE_LOG : [["login", "", "Passkey", "admin", 5200], ["live_view", "Hof", "", "wache", 6100], ["mcp_call", "ophanim_security_check", keyOf("admin", ""), `KI:${AI_KEY}`, 940], ["mcp_call", "ophanim_diagnose_camera", keyOf("admin", "camera_id 4"), `KI:${AI_KEY}`, 900], ["export_requested", "Hof", reasonOf(2, t("Damage at ramp 3, case 2291")), "leitung", 2400], ["playback", "Hof", "", "leitung", 2700], ["login_failed", "", t("Second factor"), "praktikum", 7300], ["export_approved", "Tor Nord", t("Export {id} by {user}", { id: 1, user: "admin" }), "leitung", 87000], ["settings_changed", "", "four_eyes_export=True", "admin", 180000],
  ["face_recognized", "Empfang", t("person #{pid}, event {id}, {score} % match", { pid: 1, id: 48213, score: 71 }), "system", 1900], ["face_recognized", "Tor Nord", t("person #{pid}, event {id}, {score} % match", { pid: 2, id: 48190, score: 64 }), "system", 6900],
  ["face_added", ref(2), t("Phone, {n} directions", { n: 5 }), LINK_USER, 12 * 86400 - 300], ["faces_approved", ref(2), t("{n} photos from the phone", { n: 5 }), "admin", 12 * 86400 - 200], ["face_consent", ref(2), t("Signed on their own device"), LINK_USER, 12 * 86400 - 240], ["person_created", ref(3), t("Consent pending, the person signs on their phone"), "admin", 7200], ["enroll_link_created", ref(3), t("Valid for {n} minutes", { n: 15 }), "admin", 7195], ["enroll_link_created", ref(2), t("Valid for {n} minutes", { n: 15 }), "admin", 12 * 86400 - 120], ["person_created", ref(2), t("Consent: {note}", { note: t("Employment contract, annex 3") }), "admin", 12 * 86400],
  ["person_created", ref(4), t("Consent pending, the person signs on their phone"), "admin", 3600], ["enroll_link_created", ref(4), t("Valid for {n} minutes", { n: 15 }), "admin", 3590], ["face_consent", ref(4), t("Signed on their own device"), LINK_USER, 3000], ["face_added", ref(4), t("Phone, {n} directions, waiting for approval", { n: 5 }), LINK_USER, 2900], ["person_deleted", ref(5), "", "admin", 20 * 86400], ["settings_changed", "", "faces_enabled=True", "admin", 41 * 86400 + 600]]).sort((a, b) => (b[4] as number) - (a[4] as number)).forEach(([a, t, d, u, s]) => log(a as string, t as string, d as string, u as string, now() - (s as number)));

// ---------------------------------------------------------------- Rechte

const me = () => users.find((u) => u.username === current)!;
/** Name aus dem Benutzerkonto, wie der Server ihn zu Exporten und Protokoll mitschickt. */
const nameOf = (username: string) => users.find((x) => x.username === username)?.display_name ?? "";
function access(): Record<number, { perms: Perm[]; hours: number }> {
  const u = me(), out: Record<number, { perms: Perm[]; hours: number }> = {};
  if (u.role === "admin") { SCENES.forEach((s) => full[s.id] && (out[s.id] = { perms: ALL, hours: 0 })); return out; }
  for (const gr of u.grants) for (const id of groups.find((x) => x.id === gr.group_id)?.camera_ids ?? []) {
    const o = (out[id] ??= { perms: [], hours: gr.history_hours });
    o.perms = [...new Set([...o.perms, ...gr.permissions])];
  }
  return out;
}
const deny = (text = t("You do not have permission for this.")) => { throw new ApiError(403, text); };
const need = (id: number, p: Perm) => { const a = access()[id]; if (!a) throw new ApiError(404, t("This camera does not exist.")); if (!a.perms.includes(p)) deny(t("You do not have the “{perm}” permission for this camera.", { perm: PERMS[p] })); return a; };
const adminOnly = () => { if (me().role !== "admin") deny(t("Only administrators can do this.")); };
const from = (a: { hours: number }) => (a.hours ? now() - a.hours * 3600 : now() - 72 * 3600);
const recorders = (id: number) => (full[id].record_mode === "off" ? [] : [["main", 3840, 2160, "h265", 20], ["sub", 640, 360, "h264", 10]].map(([stream, width, height, codec, fps]) => ({ stream, state: "recording", error: "", last_segment: now() - 8, probe: { codec, width, height, fps } })));
const status = (id: number) => ({ online: full[id].enabled, link: { online: true, error: "" }, recorders: recorders(id), detector: full[id].detect_server ? { state: "running", fps: 5, motion: 0.01 } : null });
const cam = (id: number): Camera => { const c = full[id]; return { id, name: c.name, location: c.location, kind: c.kind, enabled: c.enabled, position: c.position, group_ids: groups.filter((x) => x.camera_ids.includes(id)).map((x) => x.id), permissions: access()[id].perms, record_mode: c.record_mode, has_audio: c.record_audio, status: status(id) as any, info: c.info }; };
const removed = new Set<number>();
const find = (id: number): Ev => { if (removed.has(id)) throw new ApiError(404, t("This event does not exist.")); const x = extra.find((e) => e.id === id); if (x) return x; const a = actorById(id); if (!a) throw new ApiError(404, t("This event does not exist.")); return toEvent(a); };

// ---------------------------------------------------------------- Bilder

/** Aufgenommene Abschnitte: durchgehend oder nur um Ereignisse herum. */
function spans(cam: number, a: number, b: number): [number, number][] {
  if (b <= a || full[cam].record_mode === "off") return [];
  if (full[cam].record_mode === "events") {
    const out: [number, number][] = [];
    for (const x of actors(cam, a - 30, b + 30)) { const s = Math.max(a, x.start - full[cam].pre_seconds), e = Math.min(b, x.end + full[cam].post_seconds); if (e <= s) continue; const l = out.at(-1); if (l && s <= l[1] + 1) l[1] = Math.max(l[1], e); else out.push([s, e]); }
    return out;
  }
  const gp = gaps[cam];
  return gp && gp[0] < b && gp[1] > a ? [[a, gp[0]], [gp[1], b]] : [[a, b]];
}
export const recorded = (cam: number, t: number) => spans(cam, t - 0.5, t + 0.5).length > 0;
export const roles = () => users.filter((x) => x.enabled && !x.pending).map((x) => [x.username, x.display_name] as const);

export async function demoImage(path: string): Promise<string> {
  const [p, qs] = path.split("?"), q = new URLSearchParams(qs), m = p.match(/^\/events\/(\d+)\//);
  await wait(0);
  if (m) { const e = find(+m[1]), a = actorById(e.id); return still(e.camera_id, a && e.label !== "bookmark" ? Math.min(now(), a.start + (a.end - a.start) * 0.5) : e.start, 640); }
  if (p.startsWith("/plans/")) return planImage();
  const f = p.match(/^\/people\/(\d+)\/samples\/(\d+)\.jpg$/);
  if (f) return silhouette(+f[1], +f[2]);
  const sg = p.match(/^\/people\/(\d+)\/signature\.png$/);
  if (sg) return sigs[+sg[1]] ?? "";
  const c = p.match(/^\/(?:cameras|playback)\/(\d+)\//);
  if (c) return still(+c[1], q.get("t") ? +q.get("t")! : Math.floor(now() / 5) * 5, p.includes("frame") ? 240 : 640);
  return "";
}

export function demoStream(on: (m: any) => void): () => void {
  let last = now();
  const open = new Map<number, Ev>();
  const tick = () => {
    const t = now(), acc = access();
    for (const s of SCENES) {
      if (!acc[s.id]?.perms.includes("playback")) continue;
      for (const a of actors(s.id, last - 30, t)) {
        const e = toEvent(a);
        if (a.start <= t && a.end > t && !open.has(a.id) && full[s.id].enabled) {
          open.set(a.id, e); on({ type: "event_start", camera_id: s.id, event: e });
          // Wie beim Server: Der Name einer erkannten Person kommt einige Sekunden später als event_update.
          if (a.label === "person" && !e.person) setTimeout(() => { const n = toEvent(a); if (n.person) on({ type: "event_update", camera_id: s.id, event: n }); }, Math.max(0, (a.start + 3.2 - now()) * 1000));
        }
      }
    }
    for (const [id, e] of open) { const a = actorById(id); if (a && a.end <= t) { open.delete(id); on({ type: "event_end", camera_id: e.camera_id, event: toEvent(a) }); } }
    last = t;
  };
  listeners.add(on);
  const i = setInterval(tick, 1000);
  tick();
  return () => { clearInterval(i); listeners.delete(on); };
}
const listeners = new Set<(m: any) => void>();
const emit = (m: any) => listeners.forEach((f) => f(m));

function search(q: URLSearchParams): Ev[] {
  const acc = access(), ids = (q.get("cameras")?.split(",").map(Number) ?? Object.keys(acc).map(Number)).filter((i) => acc[i]?.perms.includes("playback"));
  const labels = q.get("labels")?.split(","), end = Math.min(now(), +(q.get("end") || now())), limit = +(q.get("limit") || 60), before = +(q.get("before") || 0), area = q.get("area")?.split(",").map(Number);
  const ref = before ? find(before).start : Infinity;
  let out: Ev[] = [];
  for (const id of ids) { const a = Math.max(from(acc[id]), +(q.get("start") || 0)); if (full[id].enabled) out.push(...actors(id, a, end).filter((x) => x.start >= a && x.start < end).map(toEvent)); out.push(...extra.filter((e) => e.camera_id === id && e.start >= a && e.start <= end)); }
  const person = q.get("person");
  out = out.filter((e) => !removed.has(e.id) && e.start < ref && (!labels || labels.includes(e.label)) && (!person || (person === "unknown" ? e.label === "person" && !e.person : !!e.person && person.split(",").includes(String(e.person.id)))) && (!q.get("locked") || e.locked) && (!q.get("unreviewed") || !e.reviewed_by) && (!area || (e.box && e.box[0] < area[2] && e.box[2] > area[0] && e.box[1] < area[3] && e.box[3] > area[1])));
  return out.sort((a, b) => b.start - a.start).slice(0, limit);
}
const gaps: Record<number, [number, number]> = { 3: [T0 - 5.2 * 3600, T0 - 5.1 * 3600] };

// ---------------------------------------------------------------- Weiche

export async function demoApi(path: string, method: string, body: any): Promise<any> {
  // Ein echter Server braucht für die Passwortprüfung einen Moment. Die Vorführung tut so, damit man die Anmeldung arbeiten sieht.
  if (method === "POST" && /^\/auth\/(login|passkey\/verify|setup|totp\/confirm)/.test(path)) await wait(520);
  await wait(30);
  const [p, qs] = path.split("?"), q = new URLSearchParams(qs), seg = p.split("/").slice(1), id = +seg[1];
  const u = me();
  switch (seg[0]) {
    case "demo": if (seg[1] === "screen") { screen = body.screen; enrolled = false; } else current = body.username; return {};
    case "auth": return auth(seg, method, body);
    case "overview": {
      const list = Object.keys(access()).map(Number);
      return { armed: conf.armed, cameras: list.map((i) => ({ id: i, name: full[i].name, enabled: full[i].enabled, online: full[i].enabled, problems: [], coverage_24h: full[i].record_mode !== "continuous" ? null : i === 3 ? 99.6 : 100 })), ...(u.role === "admin" ? { storage: SITE ? { total: 1e12, used: 6.4e10, percent: 6.4, recordings: 1.1e10, daily_estimate: 3.7e9, needed_for_retention: 1.1e10, fits: true } : { total: 8e12, used: 3.4e12, percent: 42.5, recordings: 1.02e12, daily_estimate: 3.4e11, needed_for_retention: 1.02e12, fits: true }, findings: findings() } : {}) };
    }
    case "cameras": return cameras(seg, method, body, q, id);
    case "groups":
      if (method === "GET") return groups.map((x) => ({ ...x, camera_ids: x.camera_ids.filter((i) => access()[i]) })).filter((x) => x.camera_ids.length || u.role === "admin");
      adminOnly();
      if (method === "DELETE") { groups = groups.filter((x) => x.id !== id); users.forEach((x) => (x.grants = x.grants.filter((y) => y.group_id !== id))); return {}; }
      if (id) Object.assign(groups.find((x) => x.id === id)!, { name: body.name, description: body.description, camera_ids: body.camera_ids });
      else groups.push({ id: Math.max(0, ...groups.map((x) => x.id)) + 1, name: body.name, description: body.description, camera_ids: body.camera_ids });
      log(id ? "group_updated" : "group_created", body.name);
      return { id };
    case "users":
      adminOnly();
      if (method === "GET") return structuredClone(users);
      if (method === "DELETE") { users = users.filter((x) => x.id !== id); return {}; }
      if (seg[2] === "reset") return { invite: "https://ophanim.nordlicht.example/invite/demo-link" };
      if (seg[2] === "reset-2fa") { Object.assign(users.find((x) => x.id === id)!, { totp: false, passkeys: 0 }); return {}; }
      if (id) { Object.assign(users.find((x) => x.id === id)!, structuredClone(body)); log("user_updated", body.username); return {}; }
      users.push(U(Math.max(...users.map((x) => x.id)) + 1, body.username, body.display_name, body.role, structuredClone(body.grants), { email: body.email, pending: true, totp: false, passkeys: 0, last_login: null }));
      log("user_created", body.username);
      return { invite: "https://ophanim.nordlicht.example/invite/demo-link" };
    case "events": {
      if (seg[1] === "review") { body.ids.forEach((i: number) => edits.set(i, { ...edits.get(i), reviewed_by: current })); log("events_reviewed", "", plural(body.ids.length, "{n} event", "{n} events")); return { count: body.ids.length }; }
      if (!seg[1]) return search(q);
      const e = find(id);
      if (method === "DELETE") {
        adminOnly();
        const n = { ...e, ...edits.get(id) };
        if (n.locked) throw new ApiError(409, t("This event is kept. Choose Stop keeping first."));
        removed.add(id);
        log("event_deleted", full[e.camera_id].name, t("Event {id}, {n} recording pieces ({mb} MB). Reason: {reason}", { id, n: 3, mb: 41.6, reason: body.reason }));
        emit({ type: "event_deleted", camera_id: e.camera_id, id });
        return { ok: true, pieces: 3, bytes: 41_600_000 };
      }
      if (method === "PATCH") {
        need(e.camera_id, "review");
        const c: Partial<Ev> = {};
        if ("reviewed" in body) c.reviewed_by = body.reviewed ? current : "";
        if ("locked" in body) c.locked = body.locked;
        if ("note" in body) c.note = body.note;
        edits.set(id, { ...edits.get(id), ...c });
        log("event_updated", full[e.camera_id].name, t("Event {id}", { id }));
        const n = { ...find(id), ...edits.get(id) };
        emit({ type: "event_update", camera_id: e.camera_id, event: n });
        return n;
      }
      return e;
    }
    case "bookmarks": { need(body.camera_id, "review"); const e: Ev = { id: -Date.now(), camera_id: body.camera_id, label: "bookmark", sources: ["manual"], start: body.t, end: body.t + 1, score: 0, zone: "", box: null, has_snapshot: true, reviewed_by: current, locked: false, note: body.note }; extra.push(e); emit({ type: "event_end", camera_id: e.camera_id, event: e }); return e; }
    case "timeline": {
      const acc = access(), out: any = {}, a = +q.get("start")!, b = Math.min(now(), +q.get("end")!);
      for (const i of (q.get("cameras") || "").split(",").map(Number)) if (acc[i]?.perms.includes("playback")) {
        const s = Math.max(a, from(acc[i]));
        out[i] = { ranges: spans(i, s, b), events: [...actors(i, s, b).map(toEvent), ...extra.filter((e) => e.camera_id === i && e.start > s && e.start < b)].map((e) => ({ id: e.id, label: e.label, start: e.start, end: e.end, locked: e.locked })) };
      }
      return out;
    }
    case "exports":
      if (method === "GET") return exportsList.filter((e) => u.role === "admin" || e.requested_by === current || access()[e.camera_id!]?.perms.includes("approve")).map((e) => ({ ...e, requested_by_display: nameOf(e.requested_by), approved_by_display: nameOf(e.approved_by), mine: e.requested_by === current, can_approve: e.status === "pending" && e.requested_by !== current && !!access()[e.camera_id!]?.perms.includes("approve") }));
      if (method === "DELETE") { exportsList = exportsList.filter((e) => e.id !== id); return {}; }
      if (seg[2] === "decide") { const e = exportsList.find((x) => x.id === id)!; Object.assign(e, { status: body.approve ? "running" : "rejected", approved_by: current }); log(body.approve ? "export_approved" : "export_rejected", e.camera_name, `Export ${id}`); if (body.approve) finish(e); return {}; }
      need(body.camera_id, "export");
      { const e: ExportRow = { id: Math.max(0, ...exportsList.map((x) => x.id)) + 1, camera_id: body.camera_id, camera_name: full[body.camera_id].name, requested_by: current, approved_by: "", reason: body.reason, start: body.start, end: body.end, status: conf.four_eyes_export ? "pending" : "running", error: "", size: 0, sha256: "", created_at: now(), mine: true, can_approve: false }; exportsList.unshift(e); log("export_requested", e.camera_name, reasonOf(e.id, body.reason)); if (e.status === "running") finish(e); return { id: e.id, status: e.status }; }
    case "rules":
      adminOnly();
      if (seg[1] === "preview") { const list = (body.camera_ids.length ? body.camera_ids : SCENES.map((s) => s.id)), day = [0, 0, 0, 0, 0, 0, 0]; let hits: Ev[] = []; for (const c of list) { let last = 0; for (const a of actors(c, now() - 72 * 3600, now())) if ((!body.labels.length || body.labels.includes(a.label)) && a.start - last >= body.cooldown && inPlan(body.schedule, a.start) && (!body.people || a.label !== "person" || (body.people === "known") === !!toEvent(a).person)) { last = a.start; hits.push(toEvent(a)); day[6 - Math.min(6, Math.floor((now() - a.start) / 86400))]++; } } hits = hits.sort((a, b) => b.start - a.start); return { count: hits.length, per_day: day, recent: hits.slice(0, 6) }; }
      if (method === "GET") return structuredClone(rules);
      if (method === "DELETE") { rules = rules.filter((r) => r.id !== id); return {}; }
      if (id) rules = rules.map((r) => (r.id === id ? { ...body, id } : r)); else rules.push({ ...body, id: Math.max(0, ...rules.map((r) => r.id)) + 1 });
      return {};
    case "plans":
      if (method === "GET") return plans.map((x) => ({ ...x, markers: x.markers.filter((m) => access()[m.camera_id]) })).filter((x) => x.markers.length);
      adminOnly();
      if (method === "DELETE") plans = plans.filter((x) => x.id !== id); else plans = plans.map((x) => (x.id === id ? { ...x, ...body } : x));
      return {};
    case "mcp":
      adminOnly();
      if (method === "GET") return { enabled: conf.mcp_enabled, url: "https://ophanim.nordlicht.example/mcp", scopes: { read: t("Read status, cameras, events, storage and security check"), people: t("Read the user list and audit log, never names of recognised people"), images: t("View snapshots and event images") }, tokens: [...tokens] };
      if (method === "DELETE") { tokens = tokens.filter((t) => t.id !== +seg[2]); return {}; }
      tokens.push({ id: Date.now(), name: body.name, hint: "oph_DEMO", owner: current, scopes: body.scopes, allowed_nets: body.allowed_nets, expires_at: body.days ? now() + body.days * 86400 : null, created_at: now(), last_used: null, last_ip: "", calls: 0 });
      log("mcp_token_created", body.name);
      return { token: t("oph_DEMO-only-works-on-the-real-server") };
    case "people": {
      adminOnly();
      if (!seg[1]) {
        if (method === "GET") return { enabled: !!conf.faces_enabled, engine: faceEngine(), cameras: SCENES.filter((s) => full[s.id]?.face_recognition).map((s) => ({ id: s.id, name: full[s.id].name })), people: people.map(personView) };
        // Ohne Einwilligung kein Eintrag, wie beim Server. Oder die Person unterschreibt selbst am Handy, bis dahin steht sie aus.
        const sign = !!body.sign_on_phone;
        if (!body.consent && !sign) throw new ApiError(400, t("Confirm that this person has explicitly consented."));
        const p: Person = { id: Math.max(0, ...people.map((x) => x.id)) + 1, name: String(body.name).trim().slice(0, 120), consent_at: now(), consent_by: sign ? "" : current, consent_note: sign ? "" : String(body.consent_note ?? "").trim(), created_at: now(), last_seen: null, last_camera: "", self_consent_at: null, consent_pending: sign, signed: false, enroll: null, samples: [] };
        people = [...people, p].sort((a, b) => a.name.localeCompare(b.name));
        log("person_created", ref(p), sign ? t("Consent pending, the person signs on their phone") : t("Consent: {note}", { note: p.consent_note || "-" }));
        return personView(p);
      }
      const p = people.find((x) => x.id === id);
      if (!p) throw new ApiError(404, t("This person does not exist."));
      if (seg[2] === "enroll-link") {
        clearInterval(phoneSim[p.id]);
        if (method === "DELETE") { p.enroll = null; return personView(p); }
        p.enroll = { expires_at: now() + LINK_SECONDS, poses: [] };
        log("enroll_link_created", ref(p), t("Valid for {n} minutes", { n: LINK_SECONDS / 60 }));
        simulatePhone(p);
        return { url: "https://ophanim.nordlicht.example/enroll/demo-link", qr: demoQr(), expires_at: p.enroll.expires_at };
      }
      if (seg[2] === "samples") {
        if (method === "DELETE") {
          const gone = (p.samples as Sample[]).find((s) => s.id === parseInt(seg[3]));
          p.samples = p.samples.filter((s) => s !== gone);
          log("face_removed", ref(p), gone && !gone.approved ? t("Not approved") : "");
          return personView(p);
        }
        if (seg[3] === "approve") {
          const wait = (p.samples as Sample[]).filter((s) => !s.approved && (!body?.ids || body.ids.includes(s.id)));
          if (!wait.length) throw new ApiError(400, t("No photos are waiting for approval."));
          wait.forEach((s) => { s.approved = true; });
          log("faces_approved", ref(p), t("{n} photos from the phone", { n: wait.length }));
          return personView(p);
        }
        if (p.consent_pending) throw new ApiError(409, t("This person has not signed the consent yet."));
        if (p.samples.length >= 20) throw new ApiError(400, t("A person can have at most {n} photos. Remove one first.", { n: 20 }));
        await wait(420);
        if (seg[3] === "from-event") { p.samples.push(sample("event")); log("face_added", ref(p), t("Event {id}", { id: seg[4] })); return personView(p); }
        // Sehr kleine Dateien enthalten kein brauchbares Gesicht. So zeigt die Vorführung auch die Ablehnung eines Fotos.
        if (body instanceof Blob && body.size < 4000) throw new ApiError(400, t("No face found in this image. Use a photo where the face is clearly visible."));
        p.samples.push(sample("upload"));
        log("face_added", ref(p), t("Photo"));
        return personView(p);
      }
      if (method === "DELETE") { clearInterval(phoneSim[p.id]); people = people.filter((x) => x.id !== id); log("person_deleted", ref(p)); return { ok: true }; }
      Object.assign(p, { name: String(body.name).trim().slice(0, 120), consent_note: String(body.consent_note ?? "").trim() });
      log("person_updated", ref(p));
      return personView(p);
    }
    case "enroll": {
      // Öffentlich wie beim Server: Der Link ist die Berechtigung, keine Rolle.
      const v = visit(seg[1]), p = people.find((x) => x.id === v.pid)!;
      if (seg[2] === "consent") {
        if (!body?.consent) throw new ApiError(400, t("Without your consent nothing is stored."));
        // Wie beim Server: ein PNG mit genug dunklem Strich, sonst keine Einwilligung.
        const png = typeof body.signature === "string" && body.signature.startsWith("data:image/png;base64,") ? body.signature : "";
        if (!png) throw new ApiError(400, t("Sign in the field with your finger."));
        await wait(300);
        if ((await inkOf(png)) < 120) throw new ApiError(400, t("The signature is too short. Sign in the field with your finger."));
        v.consented = true;
        signed(p, png);
      } else if (seg[2] === "frame") {
        if (!v.consented) throw new ApiError(403, t("Confirm your consent first."));
        await wait(380);
        // Ohne echte Gesichtserkennung: Jedes Bild bringt die nächste Richtung, aber höchstens eine alle 1,5 s.
        if (now() - v.last < 1.5) return { ...visitState(v), accepted: false, pose: null, hint: "" };
        v.last = now();
        const { pose, done } = learn(p, v.poses, "10.0.30.57");
        if (done) v.used = true;
        return { ...visitState(v), accepted: true, pose, hint: "", done };
      } else if (seg[2] === "finish") {
        if (!["center", "left", "right"].every((x) => v.poses.includes(x as Pose))) throw new ApiError(400, t("Look straight ahead and turn your head to both sides first."));
        v.used = true;
        log("face_added", ref(p), t("Phone, {n} directions, waiting for approval", { n: v.poses.length }), LINK_USER, now(), "10.0.30.57");
        return { done: true };
      }
      return visitState(v);
    }
    case "settings": adminOnly(); if (method === "GET") return { ...conf, metrics_enabled: !!conf.metrics }; if (seg[1]) return {}; Object.assign(conf, body); log("settings_changed", "", Object.keys(body).length === 1 && "faces_enabled" in body ? `faces_enabled=${body.faces_enabled ? "True" : "False"}` : ""); return {};
    case "arm": conf.armed = body.armed; log(body.armed ? "armed" : "disarmed"); emit({ type: "armed", armed: body.armed }); return {};
    case "audit": {
      if (!["admin", "auditor"].includes(u.role)) deny();
      if (seg[1] === "verify") return { ok: true, count: auditLog.length, broken_at: null };
      return auditLog.filter((e) => (!q.get("user") || e.user === q.get("user")) && (!q.get("action") || e.action === q.get("action")) && e.ts >= +(q.get("start") || 0) && e.ts <= +(q.get("end") || 9e12) && (!q.get("before") || e.id < +q.get("before")!)).map((e) => ({ ...e, user_name: nameOf(e.user) }));
    }
    case "system": adminOnly();
      if (seg[1] === "update") {
        if (seg[2] === "check") { upd.checked = now(); await wait(500); }
        else if (method === "POST") { upd.start = now(); log("update_started", "1.0.0", "1.1.0"); }
        return updateState();
      }
      if (seg[1] === "metrics-key") { conf.metrics = method === "POST"; log(method === "POST" ? "metrics_key_created" : "metrics_disabled"); return method === "POST" ? { token: "Demo-" + Math.random().toString(36).slice(2, 14) } : { ok: true }; }
      if (seg[1] === "backup-now") { await wait(900); backupState = { ts: now(), ok: true, name: stampName(), size: 18_400_000, error: "", reason: "von Hand" }; return backupState; } return { version: "1.0.0", cpu: 23 + Math.round(Math.random() * 6), memory: 41.2, disk: SITE ? { total: 1e12, used: 6.4e10, percent: 6.4 } : { total: 8e12, used: 3.4e12, percent: 42.5 }, recordings_bytes: SITE ? 1.1e10 : 1.02e12, usage: Object.fromEntries(SCENES.map((s) => [s.id, { bytes: SITE ? 1.1e10 : 1.7e11, oldest: now() - 72 * 3600 }])), events: SCENES.reduce((n, s) => n + actors(s.id, now() - 72 * 3600, now()).length, 0), go2rtc: true, detector: { available: true, error: "", provider: "CPUExecutionProvider", inference_ms: 20.8 }, faces: { ...faceEngine(), enabled: !!conf.faces_enabled }, cameras: Object.fromEntries(SCENES.map((s) => [s.id, status(s.id)])), public_url: "https://ophanim.nordlicht.example", started_at: T0 - 9 * 86400,
      backup: { ...backupState, dir: "/backup", keep: 14, count: 14, hour: 3 }, notices: [],
      recipients: { admins: users.filter((x) => x.role === "admin").length, mails: users.filter((x) => x.role === "admin" && x.email).length, devices: 2, smtp: true } };
    case "push": throw new ApiError(400, t("The demo has no push notifications."));
  }
  return {};
}

const inPlan = (plan: any[], t: number) => !plan.length || plan.some((s) => { const h = hourOf(t), a = +s.start.slice(0, 2) + +s.start.slice(3) / 60, b = +s.end.slice(0, 2) + +s.end.slice(3) / 60; return a < b ? h >= a && h < b : h >= a || h < b; });
const finish = (e: ExportRow) => setTimeout(() => { Object.assign(e, { status: "done", size: Math.round((e.end - e.start) * 640_000), sha256: Array.from({ length: 64 }, () => "0123456789abcdef"[Math.floor(Math.random() * 16)]).join("") }); emit({ type: "export", id: e.id, status: "done" }); }, 2500);
// Die nächtliche Sicherung der Vorführung: heute um 3:15 Uhr.
const stampName = (t = Date.now()) => { const d = new Date(t), p = (n: number) => String(n).padStart(2, "0"); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`; };
// Update unter System: läuft in der Demo in einer halben Minute durch.
const upd = { start: 0, checked: 0 };
const UPD_STAGES: [string, number][] = [["download", 3], ["build", 15], ["backup", 18], ["restart", 23], ["verify", 27]];
const UPD_LOG = ["==> Updating Ophanim 1.0.0", "    Downloading the new version …", "    ✓ 3 changes fetched (1.0.0 → 1.1.0).", "    Building the new version. This takes a few minutes; Ophanim keeps running meanwhile …", "#14 [app 6/9] RUN pip install --no-cache-dir -r requirements.txt", "#17 [app 9/9] COPY --from=ui /ui/dist /app/static", "#18 exporting to image", "    ✓ The new version is built.", "    Saving a backup of the database …", "    ✓ Backup 2026-11-27_031204 saved in /backup.", "    Restarting Ophanim with the new version …", "    Checking the new version …", "    ✓ Ophanim runs version 1.1.0 (4be21c7)."];
const UPD_COMMITS = [
  { commit: "4be21c7", committed_at: Math.floor(Date.now() / 1000) - 2 * 86400, subject: "Site plan: cameras keep their angle after moving" },
  { commit: "9a03e11", committed_at: Math.floor(Date.now() / 1000) - 4 * 86400, subject: "Search: filter by image area in German and English" },
  { commit: "17c5d2f", committed_at: Math.floor(Date.now() / 1000) - 6 * 86400, subject: "Exports: faster checksums for long clips" },
];
function updateState() {
  const t0 = Math.floor(Date.now() / 1000), el = upd.start ? t0 - upd.start : -1;
  const done = upd.start > 0 && el >= 30;
  const stage = upd.start && !done ? (UPD_STAGES.find(([, end]) => el < end)?.[0] ?? "verify") : "";
  const lines = done ? UPD_LOG : UPD_LOG.slice(0, Math.max(1, Math.round((el / 30) * UPD_LOG.length)));
  return {
    version: done ? "1.1.0" : "1.0.0", agent_installed: true, running: !!stage, pending: false, stage, started_at: upd.start || null, checking: false,
    available: { checked_at: upd.checked || t0 - 3600, behind: done ? 0 : 3, latest: done ? "" : "1.1.0", commits: done ? [] : UPD_COMMITS, error: "", detail: "" },
    build: done ? { commit: "4be21c7", at: t0 - 2 * 86400 } : { commit: "e2821f0", at: t0 - 9 * 86400 },
    last: done ? { finished_at: upd.start + 30, status: "ok", reason: "", stage: "verify", rolled_back: 0, from_version: "1.0.0", version: "1.1.0", backup: "2026-11-27_031204" } : null,
    log: upd.start ? lines : [], server_time: t0,
  };
}
let backupState: Record<string, any> = (() => { const d = new Date(); if (d.getHours() < 4) d.setDate(d.getDate() - 1); d.setHours(3, 15, 4, 0); return { ts: d.getTime() / 1000, ok: true, name: stampName(d.getTime()), size: 18_200_000, error: "", reason: "nachts" }; })();
function findings() {
  const out: any[] = [];
  const add = (severity: string, text: string, where = "") => out.push({ severity, text, where });
  add("medium", t("Version {version} is available.", { version: "1.1.0" }), "update");
  if (!conf.key_saved) add("medium", t("secret.key has not been backed up separately yet. Without this file every backup is useless."), "system");
  if (conf.require_2fa !== "all") add("low", t("A second factor is only required for administrators."), "system");
  const no = users.filter((x) => x.enabled && !x.totp && !x.passkeys).map((x) => x.display_name || x.username);
  if (no.length) add("medium", plural(no.length, "{names} has no second factor.", "{names} have no second factor.", { names: no.join(", ") }), "users");
  if (users.filter((x) => x.role === "admin").length === 1) add("medium", t("There is only one administrator."), "users");
  for (const c of Object.values(full)) { if (c.record_audio) add("high", t("Sound is being recorded (in Germany, check § 201 StGB)."), c.name); if (Math.max(c.retention_hours, c.event_retention_hours) > 72) add("medium", t("Recordings are kept for more than 72 hours."), c.name); }
  return out.sort((a, b) => "high medium low".indexOf(a.severity) - "high medium low".indexOf(b.severity));
}

let enrolled = false;
/** Muster statt echtem QR-Code, damit niemand versehentlich etwas einrichtet. */
function demoQr() {
  const n = 25, c: string[] = [], on = (x: number, y: number) => { for (const [a, b] of [[0, 0], [18, 0], [0, 18]]) if (x >= a && x < a + 7 && y >= b && y < b + 7) { const i = x - a, j = y - b; return i === 0 || i === 6 || j === 0 || j === 6 || (i > 1 && i < 5 && j > 1 && j < 5); } return ((x * 7 + y * 13 + ((x * y) % 5)) % 3) === 0; };
  for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) if (on(x, y)) c.push(`<rect x="${x}" y="${y}" width="1" height="1"/>`);
  return `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="-2 -2 29 29" shape-rendering="crispEdges"><rect x="-2" y="-2" width="29" height="29" fill="#fff"/>${c.join("")}</svg>`)}`;
}

function auth(seg: string[], method: string, body: any) {
  const u = me();
  const CODES = ["K7MQD-X2RTV", "P9HWA-3JCNE", "T4ZGB-6YKMS", "B8XRC-QD2WH", "M3VEN-7PTAK", "W6JSG-H9ZXB", "C2YKT-M4DRP", "H5NAQ-V8EGJ", "R7BWZ-K3XMC", "D9PTH-S6VYN"];
  switch (seg[1]) {
    case "state": return { setup_required: screen === "setup", org_name: conf.org_name, passkeys_possible: true, language: getLang() };
    case "login": if (seg[2] === "code") { screen = "app"; return {}; } return { mfa: ["totp", "passkey"], ticket: "demo" };
    case "passkey": if (seg[2] === "verify") { screen = "app"; return {}; } if (seg[2] === "register" && seg[3] === "options") return { state: "demo", options: {} }; if (seg[2] === "register") { enrolled = true; return { recovery_codes: screen === "enroll" ? CODES : null }; } return { state: "demo", options: {} };
    case "setup": screen = "enroll"; current = "admin"; return {};
    case "totp": if (seg[2] === "begin") return { state: "demo", secret: "DEMODEMODEMODEMODEMODEMODEMODEMO", qr: demoQr() }; if (seg[2] === "confirm") { enrolled = true; return { recovery_codes: screen === "enroll" ? CODES : null }; } break;
    case "me": if (screen === "login" || screen === "setup") throw new ApiError(401, t("Not signed in.")); return { id: u.id, username: u.username, display_name: u.display_name, email: u.email, role: u.role, totp: u.totp, passkeys: u.passkeys, recovery_left: 9, enroll_2fa: screen === "enroll" && !enrolled, session_id: 1, org_name: conf.org_name, layouts: layouts[current] ?? [], permissions: PERMS, armed: conf.armed, timezone: "Europe/Berlin", four_eyes_export: conf.four_eyes_export, language: (u as any).language || getLang(), language_own: (u as any).language || "", server_language: "en", camera_permissions: Object.fromEntries(Object.entries(access()).map(([k, v]) => [k, v.perms])) } satisfies Me;
    case "layouts": layouts[current] = body.layouts; return {};
    case "passkeys": return Array.from({ length: u.passkeys }, (_, i) => ({ id: i, name: [t("Work phone"), "YubiKey"][i], created_at: now() - 4e6, last_used: now() - 5200 * (i + 1) }));
    case "sessions": return [{ id: 1, created_at: T0, last_seen: now(), ip: "10.0.10.24", user_agent: navigator.userAgent, method: "passkey", current: true }, { id: 2, created_at: T0 - 9e4, last_seen: now() - 4000, ip: "10.0.10.31", user_agent: "Android Chrome", method: "password+totp", current: false }];
    case "push-devices": return method === "GET" ? [{ id: 1, created_at: T0 - 9e4, service: "fcm.googleapis.com", user_agent: "Android Chrome", current: false }] : {};
    case "profile": Object.assign(u, body); return {};
    case "fresh": return {};
    case "logout": screen = "login"; return {};
  }
  if (method === "GET") return {};
  throw new ApiError(400, t("Sign-in, passkeys and passwords only work on the real server."));
}

function cameras(seg: string[], method: string, body: any, q: URLSearchParams, id: number) {
  if (!seg[1]) { if (method === "POST") throw new ApiError(400, t("The demo cannot connect real cameras.")); return Object.keys(access()).map((i) => cam(+i)).filter((c) => c.enabled || c.permissions.includes("configure")); }
  if (seg[1] === "test") throw new ApiError(400, t("The demo cannot connect real cameras."));
  const a = need(id, "live"), st = ptz(id);
  if (!seg[2]) {
    if (method === "DELETE") throw new ApiError(400, t("Demo cameras cannot be deleted."));
    if (method === "PUT") { need(id, "configure"); const { group_ids, password, main_url, sub_url, ...rest } = body; Object.assign(full[id], rest); syncPrivacy(id); if (group_ids && me().role === "admin") groups.forEach((x) => (x.camera_ids = group_ids.includes(x.id) ? [...new Set([...x.camera_ids, id])] : x.camera_ids.filter((i) => i !== id))); log("camera_updated", full[id].name); return {}; }
    return a.perms.includes("configure") ? { ...structuredClone(full[id]), ...cam(id), info: full[id].info } : cam(id);
  }
  switch (seg[2]) {
    case "state": return { online: true, presets: presets[id] ?? [], spotlight_on: full[id].info.spotlight ? st.light : null, auto_track: full[id].info.auto_track ? st.track : null, wifi_signal: 3, siren_on: false };
    case "ptz": {
      need(id, "ptz");
      const v = 0.0012 * (body.speed ?? 25), m = body.move;
      st.vx = m.includes("left") ? -v : m.includes("right") ? v : 0; st.vy = m.includes("up") ? -v : m.includes("down") ? v : 0; st.vz = m === "zoomin" ? 0.02 : m === "zoomout" ? -0.02 : 0;
      return {};
    }
    case "preset": {
      if (seg[3] === "goto") { need(id, "ptz"); const [x, y, z] = POS[body.id] ?? [0, 0, 1]; let n = 0; const i = setInterval(() => { st.x += (x - st.x) * 0.16; st.y += (y - st.y) * 0.16; st.z += (z - st.z) * 0.16; if (++n > 40) clearInterval(i); }, 40); return {}; }
      need(id, "configure");
      if (seg[3] === "save") { (presets[id] ??= []).push({ id: body.id, name: body.name }); POS[body.id] = [st.x, st.y, st.z]; } else presets[id] = (presets[id] ?? []).filter((p) => p.id !== body.id);
      return {};
    }
    case "action": {
      const x = body.action;
      need(id, ["guard_set", "calibrate", "reboot"].includes(x) ? "configure" : /patrol|guard|track/.test(x) ? "ptz" : "control");
      if (x === "light_on") st.light = true; if (x === "light_off") st.light = false; if (x === "track_on") st.track = true; if (x === "track_off") { st.track = false; st.x = st.y = 0; st.z = 1; }
      if (x === "guard_goto") { st.x = st.y = 0; st.z = 1; }
      if (x === "alarm") { const e: Ev = { id: -Date.now(), camera_id: id, label: "alarm", sources: ["manual"], start: now(), end: null, score: 1, zone: "", box: null, has_snapshot: true, reviewed_by: "", locked: false, note: t("Triggered by {name}", { name: me().display_name }) }; extra.push(e); emit({ type: "event_start", camera_id: id, event: e }); setTimeout(() => { e.end = now(); emit({ type: "event_end", camera_id: id, event: { ...e } }); }, 10000); }
      log(x === "alarm" ? "manual_alarm" : "camera_action", full[id].name, x);
      return {};
    }
    case "controls": { need(id, "configure"); const l = controls(id); if (method === "PUT") { l.find((c) => c.key === body.key).value = body.value; if (body.key === "auto_track") st.track = body.value; log("camera_setting", full[id].name, `${body.key}=${body.value}`); } return structuredClone(l); }
    case "sd": { need(id, "playback"); if (method === "POST") throw new ApiError(409, t("The server already has recordings for this period.")); const s = +q.get("start")!, e = Math.min(now(), +q.get("end")!); return actors(id, s, e).map((x) => ({ start: x.start - 5, end: x.end + 10, size: 9e6, triggers: [x.label] })); }
  }
  return {};
}

export const demoScene = scene;
