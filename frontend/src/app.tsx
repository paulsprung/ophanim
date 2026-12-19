import { Download, LayoutDashboard, MonitorPlay, Search, SlidersHorizontal } from "lucide-react";
import { createContext, lazy, Suspense, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink, Navigate, Outlet, Route, Routes, useLocation } from "react-router-dom";
import { api, DEMO, hooks, openStream, setTz, type Camera, type Ev, type Me } from "./api";
import { Enroll, Gate, InvitePage, ReauthDialog, takeReveal } from "./gate";
import { AccountPage } from "./pages/account";
import { Desk } from "./pages/desk";
import ExportsPage from "./pages/exports";
import { HomePage } from "./pages/home";
import { AskHost, Toasts } from "./ui";
import { applyLang, t } from "./i18n";
import { Select } from "./fields";
import { AttentionBell } from "./attention";
import { Mark } from "./wheels";

const SearchPage = lazy(() => import("./pages/events"));
const CamerasPage = lazy(() => import("./pages/cameras"));
const PlansPage = lazy(() => import("./pages/plans"));
const UsersPage = lazy(() => import("./pages/users"));
const RulesPage = lazy(() => import("./pages/rules"));
const AiPage = lazy(() => import("./pages/ai"));
const PeoplePage = lazy(() => import("./pages/people"));
const AuditPage = lazy(() => import("./pages/audit"));
const SystemPage = lazy(() => import("./pages/system"));
const EnrollPage = lazy(() => import("./pages/enroll"));

type Msg = { type: string; [k: string]: any };
interface Ctx {
  me: Me; cams: Camera[]; reloadMe: () => Promise<void>; reloadCams: () => Promise<void>;
  can: (cam: number, p: Me["camera_permissions"][number][number]) => boolean; canAny: (p: string) => boolean;
  on: (f: (m: Msg) => void) => () => void; active: Ev[];
}
const C = createContext<Ctx>(null!);
export const useApp = () => useContext(C);
export const useMessages = (f: (m: Msg) => void) => {
  const { on } = useApp();
  const ref = useRef(f);
  ref.current = f;
  useEffect(() => on((m) => ref.current(m)), [on]);
};

export function App() {
  const [me, setMe] = useState<Me | null | undefined>(undefined);
  const [reauth, setReauth] = useState<((v: boolean) => void) | null>(null);
  const [gateKey, setGateKey] = useState(0);
  const loc = useLocation();

  const loadMe = useCallback(async () => {
    try {
      const m = await api<Me>("/auth/me");
      if (applyLang(m.language)) return; // Seite lädt in der Sprache des Kontos neu
      setTz(m.timezone); setMe(m);
    } catch { setMe(null); setGateKey((n) => n + 1); }
  }, []);
  useEffect(() => {
    hooks.unauthorized = () => setMe(null);
    hooks.reauth = () => new Promise((res) => setReauth(() => (v: boolean) => { setReauth(null); res(v); }));
    loadMe();
  }, [loadMe]);

  // Ältere Versionen hatten deutsche Adressen. Lesezeichen, Mails und Push-Nachrichten mit ihnen führen weiter ans Ziel.
  const moved = movedPath(loc.pathname);
  if (moved) return <Navigate to={moved + loc.search + loc.hash} replace />;
  const invite = loc.pathname.match(/^\/invite\/([\w-]+)$/);
  // Einlernen mit dem Handy: öffentlich, vor der Anmeldung und ohne den Hinweis für Handys.
  const enroll = loc.pathname.match(/^\/enroll\/([\w-]+)$/);
  let body;
  if (enroll) body = <Suspense fallback={null}><EnrollPage token={enroll[1]} /></Suspense>;
  else if (invite) body = <InvitePage token={invite[1]} onDone={loadMe} />;
  else if (me === undefined) body = null;
  else if (me === null) body = <Gate key={gateKey} onDone={loadMe} />;
  else if (me.enroll_2fa) body = <Enroll me={me} reload={loadMe} />;
  else body = <Shell key={me.id} me={me} reloadMe={loadMe} />;
  const bar = DEMO && !enroll;
  return <><div className={bar ? "demo-wrap" : "wrap"}>{bar && <DemoBar me={me ?? null} reload={loadMe} />}<div className="wrap-in">{body}</div></div>{reauth && me && <ReauthDialog me={me} done={reauth} />}<AskHost /><Toasts /></>;
}

const OLD_TOP: Record<string, string> = { suche: "search", exporte: "exports", konto: "account", verwaltung: "admin", einladung: "invite" };
const OLD_ADMIN: Record<string, string> = { kameras: "cameras", plaene: "plans", alarme: "alarms", benutzer: "users", ki: "ai", protokoll: "audit" };
/** Neue Adresse für eine alte deutsche, sonst null. */
function movedPath(path: string): string | null {
  const seg = path.split("/");
  if (!Object.hasOwn(OLD_TOP, seg[1])) return null;
  seg[1] = OLD_TOP[seg[1]];
  if (seg[1] === "admin" && Object.hasOwn(OLD_ADMIN, seg[2] ?? "")) seg[2] = OLD_ADMIN[seg[2]];
  if (seg[2] === "cameras" && seg[3] === "neu") seg[3] = "new";
  return seg.join("/");
}

function useMedia(q: string) {
  const [m, setM] = useState(() => matchMedia(q).matches);
  useEffect(() => { const l = matchMedia(q); const f = () => setM(l.matches); l.addEventListener("change", f); return () => l.removeEventListener("change", f); }, [q]);
  return m;
}

function PhoneNote() {
  const [pre, post] = t("Live view, search and admin are built for large screens. Open {host} on a PC or laptop.").split("{host}");
  return (
    <main className="phone-note">
      <Mark size={44} />
      <h1>{t("Ophanim is made for computers")}</h1>
      <p>{pre}<b>{location.host}</b>{post}</p>
      <p className="muted small">{t("This phone can still receive alarms.")}</p>
      <Link className="btn" to="/account?push">{t("Set up alarms on this phone")}</Link>
    </main>
  );
}

function Shell({ me, reloadMe }: { me: Me; reloadMe: () => Promise<void> }) {
  const loc = useLocation();
  const phone = useMedia("(max-width: 700px)");
  const [cams, setCams] = useState<Camera[] | null>(null);
  const [active, setActive] = useState<Ev[]>([]);
  const [pending, setPending] = useState(0);
  const subs = useRef(new Set<(m: Msg) => void>());

  const reloadCams = useCallback(async () => { try { setCams(await api<Camera[]>("/cameras")); } catch { setCams((c) => c ?? []); } }, []);
  useEffect(() => { reloadCams(); const t = setInterval(reloadCams, 20000); return () => clearInterval(t); }, [reloadCams]);

  const canAny = useCallback((p: string) => me.role === "admin" || Object.values(me.camera_permissions).some((l) => l.includes(p as any)), [me]);
  const loadPending = useCallback(async () => {
    if (!canAny("approve")) return;
    try { setPending((await api<any[]>("/exports")).filter((e) => e.can_approve).length); } catch { /* nächster Versuch folgt */ }
  }, [canAny]);
  useEffect(() => { loadPending(); const t = setInterval(loadPending, 60000); return () => clearInterval(t); }, [loadPending]);

  useEffect(() => openStream((m: Msg) => {
    if (m.type === "event_start") setActive((l) => [...l.filter((x) => x.id !== m.event.id), m.event]);
    if (m.type === "event_end") setActive((l) => l.filter((x) => x.id !== m.event.id));
    // Ein erkannter Name kommt einige Sekunden nach dem Beginn nach.
    if (m.type === "event_update") setActive((l) => l.map((x) => (x.id === m.event.id ? m.event : x)));
    if (m.type === "event_deleted") setActive((l) => l.filter((x) => x.id !== m.id));
    if (m.type === "camera") reloadCams();
    if (m.type === "armed") reloadMe();
    if (m.type === "export") loadPending();
    subs.current.forEach((f) => f(m));
  }, () => setActive([])), [reloadCams, reloadMe, loadPending]);

  const value = useMemo<Ctx>(() => ({
    me, cams: cams ?? [], reloadMe, reloadCams, active, canAny,
    can: (cam, p) => cams?.find((c) => c.id === cam)?.permissions.includes(p) ?? false,
    on: (f) => { subs.current.add(f); return () => void subs.current.delete(f); },
  }), [me, cams, active, reloadMe, reloadCams, canAny]);

  const admin = me.role === "admin", auditor = me.role === "auditor";
  const watch = admin || Object.keys(me.camera_permissions).length > 0;
  const manage = admin || auditor || canAny("configure");
  const nav = [
    watch && ["/", LayoutDashboard, t("Overview"), t("Overview")],
    watch && ["/live", MonitorPlay, t("Live"), t("Live and recordings")],
    watch && canAny("playback") && ["/search", Search, t("Search"), t("Search")],
    (canAny("export") || canAny("approve")) && ["/exports", Download, t("Exports"), pending ? t("Exports, {n} waiting for approval", { n: pending }) : t("Exports"), pending],
    manage && ["/admin", SlidersHorizontal, t("Admin"), t("Admin")],
  ].filter(Boolean) as [string, typeof Search, string, string, number?][];
  // Nach der Anmeldung öffnet sich die Anwendung aus der Linse des Zeichens heraus.
  const [rv, setRv] = useState(() => { const r = takeReveal(); return r && ({ "--rx": `${r.x}px`, "--ry": `${r.y}px`, "--rr": `${Math.ceil(Math.hypot(Math.max(r.x, innerWidth - r.x), Math.max(r.y, innerHeight - r.y)))}px` } as React.CSSProperties); });
  const initials = (me.display_name || me.username).split(/\s+/).map((s) => s[0]).slice(0, 2).join("").toUpperCase();
  const start = watch ? <HomePage /> : <Navigate to={auditor ? "/admin/audit" : "/account"} replace />;

  if (!cams) return null;
  // Ophanim ist für den Rechner gebaut. Am Handy bleibt nur das Konto erreichbar, damit man dort Push für Alarme einschalten kann.
  if (phone && loc.pathname !== "/account") return <PhoneNote />;
  return (
    <C.Provider value={value}>
      <div className={`shell ${rv ? "reveal" : ""}`} style={rv || undefined} onAnimationEnd={(e) => e.target === e.currentTarget && setRv(null)}>
        <nav className="rail" aria-label={t("Main menu")}>
          <Mark size={30} />
          {nav.map(([to, Icon, label, full, n]) => (
            <NavLink key={to} to={to} end={to === "/"} aria-label={full}><Icon size={21} strokeWidth={1.7} aria-hidden /><span>{label}</span>{!!n && <span className="badge" aria-hidden>{n}</span>}</NavLink>
          ))}
          <div className="spacer" />
          {(watch || admin) && <AttentionBell />}
          <NavLink to="/account" aria-label={t("My account, {name}", { name: me.display_name || me.username })}><span className="avatar" aria-hidden>{initials}</span><span>{t("Account")}</span></NavLink>
        </nav>
        <Suspense fallback={<main className="page" />}>
          <Routes>
            <Route path="/live" element={<main className="page flush">{watch ? <Desk /> : <Navigate to="/" replace />}</main>} />
            <Route element={<main className="page"><Outlet /></main>}>
              <Route path="/" element={start} />
              <Route path="/search" element={<SearchPage />} />
              <Route path="/exports" element={<ExportsPage />} />
              <Route path="/account" element={<AccountPage />} />
              <Route path="/admin" element={<AdminFrame />}>
                <Route index element={<Navigate to={admin || canAny("configure") ? "cameras" : "audit"} replace />} />
                <Route path="cameras/*" element={<CamerasPage />} />
                <Route path="plans" element={<PlansPage />} />
                <Route path="people" element={admin ? <PeoplePage /> : <Navigate to="/admin" replace />} />
                <Route path="alarms" element={<RulesPage />} />
                <Route path="users" element={<UsersPage />} />
                <Route path="ai" element={<AiPage />} />
                <Route path="audit" element={<AuditPage />} />
                <Route path="system/:tab?" element={<SystemPage />} />
              </Route>
              <Route path="*" element={<Navigate to="/" replace />} />
            </Route>
          </Routes>
        </Suspense>
      </div>
    </C.Provider>
  );
}

function AdminFrame() {
  const { me, canAny } = useApp();
  const admin = me.role === "admin";
  // Gruppiert nach dem, worum es geht: die Anlage, wer hinein darf, der Server selbst.
  const groups: [string, (false | [string, string])[]][] = [
    [t("Site"), [(admin || canAny("configure")) && ["cameras", t("Cameras")], admin && ["alarms", t("Alarm rules")], admin && ["plans", t("Site plans")], admin && ["people", t("Known people")]]],
    [t("Access"), [admin && ["users", t("Users")], admin && ["ai", t("AI access")]]],
    [t("Server"), [admin && ["system", t("System")], (admin || me.role === "auditor") && ["audit", t("Audit log")]]],
  ];
  return (
    <div className="admin">
      <nav className="admin-nav" aria-label={t("Admin")}><h2>{t("Admin")}</h2>
        {groups.map(([g, list]) => {
          const shown = list.filter(Boolean) as [string, string][];
          return shown.length ? <div key={g} className="admin-group"><div className="group">{g}</div>{shown.map(([to, l]) => <NavLink key={to} to={`/admin/${to}`}>{l}</NavLink>)}</div> : null;
        })}
      </nav>
      <div><Outlet /></div>
    </div>
  );
}

/** Nur in der Vorführung: Bildschirm und Rolle wechseln. */
function DemoBar({ me, reload }: { me: Me | null; reload: () => Promise<void> }) {
  const [roles, setRoles] = useState<(readonly [string, string])[]>([]);
  const [at, setAt] = useState(location.hash === "#einrichtung" ? "setup" : location.hash === "#anmeldung" ? "login" : "app");
  useEffect(() => { if (import.meta.env.VITE_DEMO === "1") import("./demo/api").then((m) => setRoles(m.roles())); }, []);
  const go = async (path: string, body: object) => { await api(path, "POST", body); await reload(); };
  const screen = me ? (me.enroll_2fa ? "setup" : "app") : "";
  return (
    <div className="demo-bar">
      <span>{t("Demo with made-up data")}</span>
      <div className="seg" role="group" aria-label={t("Screen")}>{([["setup", t("Setup")], ["login", t("Sign-in")], ["app", t("Application")]] as const).map(([k, l]) => <button key={k} aria-pressed={(screen === "app" ? "app" : at) === k} onClick={() => { setAt(k); try { history.replaceState(null, "", k === "app" ? location.pathname : k === "setup" ? "#einrichtung" : "#anmeldung"); } catch { /* eingebettet nicht erlaubt */ } go("/demo/screen", { screen: k }); }}>{l}</button>)}</div>
      {screen === "app" && <Select id="demo-role" compact label={t("Switch role")} value={me!.username} onChange={(v) => go("/demo/role", { username: v })} options={roles.map(([u, n]) => ({ value: u, label: n }))} />}
    </div>
  );
}
