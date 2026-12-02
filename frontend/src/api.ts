import { getLang, locale, plural, t } from "./i18n";
/** Vorführversion ohne Server: alle Daten und Bilder entstehen im Browser. */
export const DEMO = import.meta.env.VITE_DEMO === "1";

export type Perm = "live" | "audio" | "playback" | "export" | "approve" | "ptz" | "control" | "arm" | "talk" | "review" | "configure";

export interface Me {
  id: number; username: string; display_name: string; email: string; role: "admin" | "auditor" | "user";
  totp: boolean; passkeys: number; recovery_left: number; enroll_2fa: boolean; session_id: number; org_name: string;
  layouts: Layout[]; permissions: Record<Perm, string>; armed: boolean; timezone: string; four_eyes_export: boolean; passkeys_possible?: boolean;
  camera_permissions: Record<number, Perm[]>;
  language?: "en" | "de"; language_own?: "" | "en" | "de"; server_language?: "en" | "de";
}
export interface Layout { name: string; cameras: number[]; cols: number; fill?: boolean }
export interface CamInfo {
  model?: string; firmware?: string; hardware?: string; mac?: string; ai_types?: string[]; ptz?: boolean; zoom?: boolean;
  two_way_audio?: boolean; siren?: boolean; spotlight?: boolean; auto_track?: boolean; patrol?: boolean; guard?: boolean;
}
export interface CamStatus {
  online: boolean; link: { online: boolean; error: string } | null;
  recorders: { stream: string; state: string; error: string; last_segment: number; probe: { codec: string; width: number; height: number; fps: number } | null }[];
  detector: { state: string; fps: number; motion: number } | null;
}
export interface Zone { name: string; mode: "include" | "ignore"; points: [number, number][]; labels: string[]; dwell: number }
export interface Sched { days: number[]; start: string; end: string }
export interface Camera {
  id: number; name: string; location: string; kind: "reolink" | "rtsp"; enabled: boolean; position: number; group_ids: number[];
  permissions: Perm[]; record_mode: "continuous" | "events" | "off"; has_audio: boolean; status: CamStatus; info: CamInfo;
}
export interface CameraFull extends Camera {
  host: string; channel: number; username: string; transport: "rtsp" | "flv"; record_sub: boolean; record_audio: boolean;
  record_schedule: Sched[]; retention_hours: number; event_retention_hours: number; pre_seconds: number; post_seconds: number;
  detect_camera: boolean; detect_server: boolean; detect_labels: string[]; detect_motion_events: boolean; detect_threshold: number;
  motion_sensitivity: number; zones: Zone[]; has_password: boolean; has_main_url: boolean; has_sub_url: boolean; face_recognition: boolean;
}
export interface Ev {
  id: number; camera_id: number; label: string; sources: string[]; start: number; end: number | null; score: number; zone: string;
  box: [number, number, number, number] | null; has_snapshot: boolean; reviewed_by: string; locked: boolean; note: string;
  /** Erkannte bekannte Person. Kommt oft erst einige Sekunden nach dem Beginn mit event_update.
   *  Nummer und Name nur für Administratoren, alle anderen bekommen { known: true }. */
  person?: { id: number; name: string } | { known: true; id?: undefined; name?: undefined } | null; person_score?: number | null;
}
/** Bekannte Person für die Gesichtserkennung. Nur Administratoren sehen sie. */
export interface Person {
  id: number; name: string; consent_at: number; consent_by: string; consent_note: string; created_at: number;
  last_seen: number | null; last_camera: string; samples: { id: number; source: "upload" | "event" | "phone"; created_at: number }[];
  /** Die Person hat auf ihrem eigenen Handy selbst eingewilligt. */
  self_consent_at: number | null;
  /** Angelegt mit "unterschreibt am Handy", noch nicht unterschrieben: keine Fotos, keine Erkennung. */
  consent_pending: boolean;
  /** Es gibt eine Unterschrift vom Handy (/people/{id}/signature.png). */
  signed: boolean;
  /** Offener Link zum Einlernen mit dem Handy und die Blickrichtungen, die schon erfasst sind. */
  enroll: { expires_at: number; poses: Pose[] } | null;
}
export type Pose = "center" | "left" | "right" | "up" | "down";
/** Zustand eines Handy-Links, wie ihn die öffentliche Seite /enroll/:token sieht. */
export interface EnrollState { name: string; org: string; consented: boolean; poses: Pose[]; needed: Pose[]; expires_at: number }
export interface EnrollFrame extends EnrollState { accepted: boolean; pose: Pose | null; hint: string; done?: boolean }
export interface EnrollLink { url: string; qr: string; expires_at: number }
export interface FaceEngine { available: boolean; error: string; samples: number; people: number; compare_ms: number | null }
export interface PeopleData { enabled: boolean; engine: FaceEngine; cameras: { id: number; name: string }[]; people: Person[] }
export interface Group { id: number; name: string; description: string; camera_ids: number[] }
export interface Grant { group_id: number; permissions: Perm[]; history_hours: number }
export interface UserRow {
  id: number; username: string; display_name: string; email: string; role: Me["role"]; enabled: boolean; expires_at: number | null;
  last_login: number | null; totp: boolean; passkeys: number; pending: boolean; locked: boolean; grants: Grant[];
}
export interface ExportRow {
  id: number; camera_id: number | null; camera_name: string; requested_by: string; approved_by: string; reason: string; start: number; end: number;
  status: string; error: string; size: number; sha256: string; created_at: number; mine: boolean; can_approve: boolean;
}
export type TimelineData = Record<number, { ranges: [number, number][]; events: { id: number; label: string; start: number; end: number | null; locked: boolean }[] }>;

export class ApiError extends Error {
  constructor(public status: number, message: string, public code?: string) { super(message); }
}

/**
 * API-Pfad mit eingesetzten Werten: apiPath`/cameras/${id}/sd?start=${a}`. Jeder Wert wird kodiert und bleibt ein Stück,
 * "../", "/" oder "?" aus Adresse oder Daten führen so nie auf einen anderen Endpunkt.
 */
export const apiPath = (s: TemplateStringsArray, ...v: (string | number)[]) => s.reduce((a, x, i) => a + encodeURIComponent(String(v[i - 1])) + x);
/** Kennung aus der Adresse: nur Ziffern. */
export const isId = (v: unknown): v is string => typeof v === "string" && /^\d{1,15}$/.test(v);
/** Link-Token aus der Adresse (Einladung, Handy-Link). */
export const isToken = (v: unknown): v is string => typeof v === "string" && /^[\w-]{1,200}$/.test(v);

/** SHA-256 des Stammzertifikats, wie es dieser Server ausliefert, als AA:BB:…; leer, wenn es sich nicht sicher ermitteln lässt. */
let certFp: Promise<string> | null = null;
export function rootCertFingerprint(): Promise<string> {
  // Nur über https: sonst könnte, wer die Verbindung abhört, Datei und Fingerabdruck gemeinsam fälschen. crypto.subtle gibt es dort ohnehin nicht.
  if (DEMO || typeof crypto === "undefined" || !crypto.subtle || location.protocol !== "https:") return Promise.resolve("");
  return certFp ??= (async () => {
    try {
      const r = await fetch("/ophanim-root.crt", { credentials: "omit", cache: "no-store" });
      const pem = r.ok ? (await r.text()).match(/-----BEGIN CERTIFICATE-----([A-Za-z0-9+/=\s]+)-----END CERTIFICATE-----/) : null;
      if (!pem) return "";
      const der = Uint8Array.from(atob(pem[1].replace(/\s+/g, "")), (c) => c.charCodeAt(0));
      const sum = new Uint8Array(await crypto.subtle.digest("SHA-256", der));
      return Array.from(sum, (b) => b.toString(16).padStart(2, "0").toUpperCase()).join(":");
    } catch { return ""; }
  })();
}

// Wird von der Oberfläche gesetzt: öffnet den Dialog „Identität bestätigen“.
export const hooks: { reauth: null | (() => Promise<boolean>); unauthorized: null | (() => void) } = { reauth: null, unauthorized: null };

export async function api<T = any>(path: string, method = "GET", body?: unknown): Promise<T> {
  if (import.meta.env.VITE_DEMO === "1") return (await import("./demo/api")).demoApi(path, method, body) as Promise<T>;
  let r: Response;
  try {
    r = await fetch(`/api${path}`, {
      method, credentials: "same-origin",
      headers: { "x-ophanim": "1", "x-ophanim-lang": getLang(), ...(body !== undefined ? { "content-type": "application/json" } : {}) },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, t("The server cannot be reached. Check the network connection and try again."));
  }
  if (r.ok) return r.json();
  let detail: any;
  try { detail = (await r.json()).detail; } catch { /* keine lesbare Antwort */ }
  if (r.status === 403 && detail?.code === "reauth" && hooks.reauth && path !== "/auth/reauth") {
    if (await hooks.reauth()) return api(path, method, body);
    throw new ApiError(403, t("Canceled."), "cancelled");
  }
  if (r.status === 401 && !path.startsWith("/auth/")) hooks.unauthorized?.();
  const msg = typeof detail === "string" ? detail
    : Array.isArray(detail) ? t("Check these fields: {fields}.", { fields: detail.map((d: any) => d.loc?.at(-1)).join(", ") })
    : detail?.message ?? t("The server reported an error ({status}). Try again; if it keeps happening, check the server log.", { status: r.status });
  throw new ApiError(r.status, msg, detail?.code);
}

/** Datei hochladen (Lageplan, Foto einer Person). Fragt wie api() nach der Identität, wenn der Server sie verlangt. */
export async function upload<T = any>(path: string, file: File): Promise<T> {
  if (import.meta.env.VITE_DEMO === "1") return (await import("./demo/api")).demoApi(path, "POST", file) as Promise<T>;
  const form = new FormData();
  form.append("file", file);
  let r: Response;
  try {
    r = await fetch(`/api${path}`, { method: "POST", body: form, credentials: "same-origin", headers: { "x-ophanim": "1", "x-ophanim-lang": getLang() } });
  } catch {
    throw new ApiError(0, t("The server cannot be reached. Check the network connection and try again."));
  }
  if (r.ok) return r.json();
  const detail = (await r.json().catch(() => ({}))).detail;
  if (r.status === 403 && detail?.code === "reauth" && hooks.reauth) {
    if (await hooks.reauth()) return upload(path, file);
    throw new ApiError(403, t("Canceled."), "cancelled");
  }
  throw new ApiError(r.status, typeof detail === "string" ? detail : detail?.message ?? t("The upload failed."), detail?.code);
}

/** Laufende Meldungen vom Server. Gibt eine Funktion zum Beenden zurück. */
export function openStream(onMsg: (m: any) => void, onOpen: () => void): () => void {
  if (import.meta.env.VITE_DEMO === "1") {
    let stop = () => {}, off = false;
    import("./demo/api").then((m) => { if (!off) { onOpen(); stop = m.demoStream(onMsg); } });
    return () => { off = true; stop(); };
  }
  const es = new EventSource("/api/events/stream");
  es.onmessage = (e) => onMsg(JSON.parse(e.data));
  // Nach einem Verbindungsabriss könnten Ende-Meldungen fehlen.
  es.onopen = onOpen;
  return () => es.close();
}

/** Kleiner Merker im Browser, darf fehlen. */
export const store = {
  get: (k: string) => { try { return localStorage.getItem(`ophanim-${k}`); } catch { return null; } },
  set: (k: string, v: string) => { try { localStorage.setItem(`ophanim-${k}`, v); } catch { /* privates Fenster */ } },
};

export const LABELS: Record<string, string> = {
  person: t("Person"), vehicle: t("Vehicle"), animal: t("Animal"), motion: t("Motion"), face: t("Face"), package: t("Package"), line: t("Line crossed"),
  intrusion: t("Area entered"), loitering: t("Loitering"), left_item: t("Item left behind"), taken_item: t("Item removed"),
  visitor: t("Doorbell"), cry: t("Crying"), offline: t("Camera offline"), alarm: t("Manual alarm"), bookmark: t("Bookmark"),
};
export const labelName = (l: string) => LABELS[l] ?? l;
/** Was ein Ereignis auf seinem Etikett trägt: den Namen einer erkannten Person, sonst die Art. */
export const evTitle = (e: { label: string; person?: Ev["person"] }) => (e.person ? personName(e.person) : labelName(e.label));
/** Name einer erkannten Person. Wer kein Administrator ist, erfährt nur, dass sie bekannt ist. */
export const personName = (p: NonNullable<Ev["person"]>) => p.name ?? t("Known person");
/** Übereinstimmung in Prozent, wie sie Ereignis und Protokoll zeigen. */
export const matchText = (e: Pick<Ev, "person" | "person_score">) => e.person ? t("{name}, {p} % match", { name: personName(e.person), p: Math.round((e.person_score ?? 0) * 100) }) : "";
export const evColor = (l: string) =>
  ["person", "vehicle", "animal", "motion"].includes(l) ? `var(--ev-${l})` : ["offline", "alarm", "intrusion"].includes(l) ? "var(--ev-alarm)" : "var(--ev-other)";

let tz = "Europe/Berlin";
export const setTz = (z: string) => { tz = z; };
export const getTz = () => tz;
const fmt = (o: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat(locale(), { timeZone: tz, ...o });
export const fTime = (t: number, sec = true) => fmt({ hour: "2-digit", minute: "2-digit", ...(sec ? { second: "2-digit" } : {}) }).format(t * 1000);
export const fDate = (t: number) => fmt({ weekday: "short", day: "2-digit", month: "2-digit", year: "numeric" }).format(t * 1000);
/** Datum und Uhrzeit. seconds: false für Angaben wie "zuletzt angemeldet", Sekunden nur dort, wo es darauf ankommt (Protokoll). */
export const fDateTime = (t: number, o: { seconds?: boolean } = {}) => fmt({ day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", ...(o.seconds === false ? {} : { second: "2-digit" }) }).format(t * 1000);
/** Kurzes Datum ohne Jahr und Wochentag: 26/11 bzw. 26.11. */
export const fShortDate = (t: number) => fmt({ day: "2-digit", month: "2-digit" }).format(t * 1000);
/** Datum ohne Wochentag: 26/11/2026 bzw. 26.11.2026. */
export const fDay = (t: number) => fmt({ day: "2-digit", month: "2-digit", year: "numeric" }).format(t * 1000);
/** Kurzer Wochentag ohne Punkt: Mon bzw. Mo. */
export const fWeekday = (t: number) => fmt({ weekday: "short" }).format(t * 1000).replace(/\.$/, "");
const de = (n: number, d: number) => n.toLocaleString(locale(), { maximumFractionDigits: d });
export const fBytes = (b: number) => b > 1e12 ? `${de(b / 1e12, 2)} TB` : b > 1e9 ? `${de(b / 1e9, b > 1e11 ? 0 : 1)} GB` : b > 1e6 ? `${de(b / 1e6, 0)} MB` : `${Math.ceil(b / 1e3)} kB`;
export function fDuration(s: number) {
  s = Math.round(s);
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${s % 60 ? `${s % 60} s` : ""}`.trim();
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return h >= 48 ? plural(Math.round(h / 24), "{n} day", "{n} days") : `${h} h${m ? ` ${m} min` : ""}`;
}

/** Offset der eingestellten Zeitzone zu UTC in Sekunden. */
export function tzOffset(t: number) {
  const p = Object.fromEntries(fmt({ year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", second: "numeric", hourCycle: "h23" })
    .formatToParts(t * 1000).map((x) => [x.type, +x.value]));
  return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) / 1000 - Math.floor(t);
}
/** Wert für <input type="datetime-local"> in der eingestellten Zeitzone. */
export const toLocalInput = (t: number) => new Date((t + tzOffset(t)) * 1000).toISOString().slice(0, 19);
export function fromLocalInput(v: string) {
  const naive = Date.parse(v.length === 16 ? `${v}:00Z` : `${v}Z`) / 1000;
  const guess = naive - tzOffset(naive);
  return naive - tzOffset(guess);
}
