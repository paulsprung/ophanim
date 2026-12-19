import { browserSupportsWebAuthn } from "@simplewebauthn/browser";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, apiPath, DEMO, fDateTime, type Me } from "../api";
import { useApp } from "../app";
import { Select } from "../fields";
import { createPasskey, Rules } from "../gate";
import { LANGS, t } from "../i18n";
import { getTheme, setTheme, type Theme } from "../theme";
import { ask, CertHint, Dialog, Field, PasswordInput, Row, SaveBar, Section, Seg, toast, useBusy, useLoad } from "../ui";

interface Pk { id: number; name: string; created_at: number; last_used: number | null }
interface PushDevice { id: number; created_at: number; service: string; user_agent: string; current: boolean }
const ROLE = { admin: t("Administrator"), auditor: t("Privacy / audit"), user: t("User") } as const;
const copy = (text: string, done: string) => navigator.clipboard.writeText(text).then(() => toast(done)).catch(() => toast(t("Copying is not allowed here. Select the text by hand.")));

/** Womit sich jemand ausweist: Passkeys, Authenticator-App, Wiederherstellungscodes, Passwort. */
export function SecurityPanel({ me, reload }: { me: Me; reload: () => Promise<void> }) {
  const { data: keys, reload: reloadKeys } = useLoad<Pk[]>("/auth/passkeys");
  const [totp, setTotp] = useState<{ state: string; secret: string; qr: string } | null>(null);
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [naming, setNaming] = useState(false);
  const [name, setName] = useState("");
  const [pw, setPw] = useState<{ current: string; new: string; again: string } | null>(null);
  const [busy, run] = useBusy();
  const finish = async (c: string[] | null) => { if (c) setCodes(c); else await reload(); };
  const last = me.passkeys + (me.totp ? 1 : 0) === 1;

  const addKey = () => run(async () => {
    const codes = await createPasskey(name);
    setNaming(false); setName("");
    await reloadKeys();
    toast(t("Passkey added."));
    await finish(codes);
  });
  const changePw = () => {
    if (!pw) return;
    if (pw.new !== pw.again) { toast(t("The new passwords do not match.")); return; }
    run(async () => { await api("/auth/password", "POST", { current: pw.current, new: pw.new }); setPw(null); await reload(); toast(t("Password changed. Other sessions, push devices and AI keys are removed.")); });
  };

  return (
    <>
      <div className="settings">
        {/* Unter einer IP-Adresse gehen Passkeys nicht. Dann taucht das Thema gar nicht erst auf. */}
        {me.passkeys_possible !== false && <>
        <Row as="div" label={t("Passkeys")} hint={t("Fingerprint, face or security key.")}><button className="btn" disabled={!DEMO && !browserSupportsWebAuthn()} onClick={() => setNaming(true)}>{t("Add passkey")}</button></Row>
        {!!keys?.length && <div className="settings sub">{keys.map((k) => (
          <Row as="div" key={k.id} label={k.name} hint={k.last_used ? t("Last used {date}", { date: fDateTime(k.last_used, { seconds: false }) }) : t("Added {date}", { date: fDateTime(k.created_at, { seconds: false }) })}>
            <button className="btn quiet danger" onClick={async () => (await ask(t("Remove passkey?"), last ? t("“{name}” is your only second factor. Without it, only your password protects your account.", { name: k.name }) : t("You will no longer be able to sign in with “{name}”.", { name: k.name }), t("Remove passkey"))) && run(async () => { await api(apiPath`/auth/passkeys/${k.id}`, "DELETE"); await reloadKeys(); await reload(); })}>{t("Remove")}</button>
          </Row>))}</div>}
        </>}
        <Row as="div" label={t("Authenticator app")} hint={me.totp ? t("Set up") : t("Six-digit code from your phone.")}>
          {me.totp ? <button className="btn quiet danger" onClick={async () => (await ask(t("Remove app?"), last ? t("The app is your only second factor. Without it, only your password protects your account.") : t("You will then sign in with a passkey."), t("Remove app"))) && run(async () => { await api("/auth/totp", "DELETE"); await reload(); })}>{t("Remove")}</button> : <button className="btn" onClick={() => run(async () => { setTotp(await api("/auth/totp/begin", "POST")); setCode(""); })}>{t("Set up app")}</button>}
        </Row>
        {(me.totp || me.passkeys > 0) && <Row as="div" label={t("Recovery codes")} hint={t("{n} left", { n: me.recovery_left })}><button className="btn" onClick={async () => (await ask(t("Create new codes?"), t("Your current codes will stop working."), t("Create new codes"))) && run(async () => setCodes((await api("/auth/recovery-codes", "POST")).recovery_codes))}>{t("Create new codes")}</button></Row>}
        <Row as="div" label={t("Password")}><button className="btn" onClick={() => setPw({ current: "", new: "", again: "" })}>{t("Change password")}</button></Row>
      </div>

      {naming && <Dialog title={t("Add passkey")} onClose={() => setNaming(false)}><form className="stack" onSubmit={(e) => { e.preventDefault(); addKey(); }}><Field label={t("Name")}><input className="input" autoFocus maxLength={80} placeholder={t("e.g. Work laptop")} value={name} onChange={(e) => setName(e.target.value)} /></Field><div className="dlg-foot"><button type="button" className="btn" onClick={() => setNaming(false)}>{t("Cancel")}</button><button className="btn primary" disabled={busy}>{t("Continue")}</button></div></form></Dialog>}
      {totp && <Dialog title={t("Set up authenticator app")} onClose={() => setTotp(null)}><form className="stack" onSubmit={(e) => { e.preventDefault(); run(async () => { const r = await api("/auth/totp/confirm", "POST", { state: totp.state, code }); setTotp(null); toast(t("Authenticator app set up.")); await finish(r.recovery_codes); }); }}>

        <div className="row" style={{ alignItems: "flex-start", gap: 18 }}><img className="qr" src={totp.qr} alt={t("QR code for the authenticator app")} /><div className="grow small"><span className="muted">{t("Or enter this key manually:")}</span><div style={{ overflowWrap: "anywhere", userSelect: "all", marginTop: 6, fontFamily: "var(--mono)" }}>{totp.secret.match(/.{1,4}/g)?.join(" ")}</div></div></div>
        <Field label={t("Code from the app")}><input className="input otp" inputMode="numeric" autoComplete="one-time-code" required autoFocus maxLength={6} placeholder="000000" value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} /></Field>
        <div className="dlg-foot"><button className="btn primary" disabled={busy}>{t("Confirm")}</button></div></form></Dialog>}
      {codes && <Dialog title={t("Recovery codes")} onClose={() => { setCodes(null); reload(); }}>
        <p>{t("Shown only once. Keep them safe.")}</p>
        <div className="codes">{codes.map((c) => <span key={c}>{c}</span>)}</div>
        <div className="dlg-foot"><button className="btn" onClick={() => copy(codes.join("\n"), t("Codes copied."))}>{t("Copy")}</button><button className="btn primary" onClick={() => { setCodes(null); reload(); }}>{t("I have stored the codes safely")}</button></div></Dialog>}
      {pw && <Dialog title={t("Change password")} onClose={() => setPw(null)}><form className="stack" onSubmit={(e) => { e.preventDefault(); changePw(); }}>
        <input type="text" hidden autoComplete="username" value={me.username} readOnly />
        <Field label={t("Current password")}><PasswordInput id="pw-old" autoComplete="current-password" value={pw.current} onChange={(v) => setPw({ ...pw, current: v })} /></Field>
        <Field label={t("New password")}><PasswordInput id="pw-new" autoComplete="new-password" value={pw.new} onChange={(v) => setPw({ ...pw, new: v })} /></Field>
        <Rules pw={pw.new} user={me.username} />
        <Field label={t("Repeat new password")}><PasswordInput id="pw-new2" autoComplete="new-password" value={pw.again} onChange={(v) => setPw({ ...pw, again: v })} /></Field>
        <div className="dlg-foot"><button type="button" className="btn" onClick={() => setPw(null)}>{t("Cancel")}</button><button className="btn primary" disabled={busy}>{t("Change password")}</button></div></form></Dialog>}
    </>
  );
}

/** Auf dem Handy gibt es nur diese Seite, und man kommt her, um Alarme einzurichten. */
function usePhone() {
  const q = "(max-width: 700px)";
  const [on, set] = useState(() => matchMedia(q).matches);
  useEffect(() => { const m = matchMedia(q), f = () => set(m.matches); m.addEventListener("change", f); return () => m.removeEventListener("change", f); }, []);
  return on;
}

export function AccountPage() {
  const { me, reloadMe } = useApp();
  const [params] = useSearchParams();
  // Vom Hinweis auf dem Handy (/account?push) oder auf dem Handy überhaupt: Alarme zuerst.
  const alarmsFirst = usePhone() || params.has("push");
  const alarmsRef = useRef<HTMLDivElement>(null);
  useEffect(() => { if (params.has("push")) alarmsRef.current?.scrollIntoView({ block: "start" }); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const { data: sessions, reload: reloadSessions } = useLoad<any[]>("/auth/sessions");
  const { data: pushes, reload: reloadPushes } = useLoad<PushDevice[]>("/auth/push-devices");
  // Zählt hoch, wenn sich Push-Geräte ändern. Der Schalter für dieses Gerät fragt dann neu nach.
  const [pushTick, setPushTick] = useState(0);
  const reload = async () => { await Promise.all([reloadSessions(), reloadPushes()]); setPushTick((n) => n + 1); };
  const profile = () => ({ display_name: me.display_name, email: me.email, language: me.language_own ?? "" });
  const [p, setP] = useState<{ display_name: string; email: string; language: string }>(profile);
  const [theme, setT] = useState<Theme>(getTheme());
  const [busy, run] = useBusy();
  const dirty = p.display_name !== me.display_name || p.email !== me.email || p.language !== (me.language_own ?? "");
  const METHOD: Record<string, string> = { password: t("Password"), passkey: t("Passkey"), "password+totp": t("Password and app"), "password+recovery": t("Recovery code"), invite: t("Invitation") };
  const device = (ua: string) => t("{browser} on {os}", { browser: /Edg/.test(ua) ? "Edge" : /Firefox/.test(ua) ? "Firefox" : /Chrome/.test(ua) ? "Chrome" : /Safari/.test(ua) ? "Safari" : t("Browser"), os: /Android/.test(ua) ? "Android" : /iPhone|iPad/.test(ua) ? "iOS" : /Windows/.test(ua) ? "Windows" : /Mac/.test(ua) ? "macOS" : "Linux" });
  const logout = async () => {
    // Push gehört zum Gerät. Wer sich abmeldet, soll hier keine Alarmbilder mehr bekommen.
    try {
      const sub = await (await navigator.serviceWorker?.getRegistration())?.pushManager.getSubscription();
      if (sub) { await api("/push/unsubscribe", "POST", sub.toJSON()).catch(() => {}); await sub.unsubscribe(); }
    } catch { /* ohne Push gibt es nichts abzumelden */ }
    await api("/auth/logout", "POST").catch(() => {});
    if (DEMO) await reloadMe(); else location.href = "/";
  };
  const alarmsSection = (
    <div ref={alarmsRef}>
      <Section title={t("Alarms")} about={t("You get alarms from the rules that list you as a recipient.")}>
        <PushPanel tick={pushTick} changed={reloadPushes} />
        {!!pushes?.length && <div className="settings joined">{pushes.map((p) => (
          <Row as="div" key={`push-${p.id}`} label={<>{p.user_agent ? device(p.user_agent) : t("Push device")}{p.current && <span className="tag blue" style={{ marginLeft: 12 }}>{t("this device")}</span>}</>} hint={t("Receives alarms by push, added {date}", { date: fDateTime(p.created_at, { seconds: false }) })}>
            <button className="btn quiet danger" onClick={async () => (await ask(t("Remove push device?"), t("This device will no longer receive alarms."), t("Remove push device"))) && run(async () => { await api(apiPath`/auth/push-devices/${p.id}`, "DELETE"); await reload(); toast(t("Push device removed.")); })}>{t("Remove")}</button>
          </Row>))}</div>}
      </Section>
    </div>
  );
  return (
    <div className="page-in narrow">
      <div className="page-head"><div><h1>{me.display_name || me.username}</h1><div className="page-sub">{me.username}, {ROLE[me.role]}</div></div><button className="btn" onClick={logout}>{t("Sign out")}</button></div>
      {alarmsFirst && alarmsSection}
      <Section title={t("Profile")}>
        {/* Nach dem Speichern lädt reloadMe die Seite neu, falls sich die Sprache geändert hat. */}
        <form className="settings" onSubmit={(e) => { e.preventDefault(); run(async () => { await api("/auth/profile", "PUT", p); await reloadMe(); toast(t("Profile saved.")); }); }}>
          <Row label={t("Name")}><input className="input" maxLength={120} autoComplete="name" value={p.display_name} onChange={(e) => setP({ ...p, display_name: e.target.value })} /></Row>
          <Row label={t("Email for alarms")}><input className="input" type="email" autoComplete="email" value={p.email} onChange={(e) => setP({ ...p, email: e.target.value })} /></Row>
          <Row as="div" label={t("Language")}>
            <Select<string> label={t("Language")} value={p.language} onChange={(v) => setP({ ...p, language: v })} options={[{ value: "", label: t("Server default ({lang})", { lang: me.server_language === "de" ? "Deutsch" : "English" }) }, ...LANGS]} />
          </Row>
          <SaveBar dirty={dirty} busy={busy} onReset={() => setP(profile())} />
        </form>
        <div className="settings joined"><Row as="div" label={t("Appearance")}><Seg<Theme> className="full" label={t("Appearance")} value={theme} options={[{ value: "dark", label: t("Dark") }, { value: "light", label: t("Light") }, { value: "auto", label: t("Same as device") }]} onChange={(v) => { setT(v); setTheme(v); }} /></Row></div>
      </Section>
      <Section title={t("Sign-in")}><SecurityPanel me={me} reload={async () => { await reloadMe(); await reload(); }} /></Section>
      {!alarmsFirst && alarmsSection}
      <Section title={t("Signed-in devices")} about={t("Unknown device? End the session and change your password.")}>
        <div className="settings">{sessions?.map((s) => (
          <Row as="div" key={s.id} label={<>{device(s.user_agent)}{s.current && <span className="tag blue" style={{ marginLeft: 12 }}>{t("this device")}</span>}</>} hint={t("{method}, {ip}, last active {date}", { method: METHOD[s.method] ?? s.method, ip: s.ip, date: fDateTime(s.last_seen) })}>
            {s.current ? <span /> : <button className="btn quiet" onClick={() => run(async () => { await api(apiPath`/auth/sessions/${s.id}`, "DELETE"); await reload(); })}>{t("End session")}</button>}
          </Row>))}</div>
      </Section>
    </div>
  );
}

const b64 = (s: string) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));

function PushPanel({ tick, changed }: { tick: number; changed: () => Promise<void> }) {
  const [sub, setSub] = useState<PushSubscription | null>(null);
  const [busy, run] = useBusy();
  const ok = "serviceWorker" in navigator && "PushManager" in window;
  const [why, setWhy] = useState("");
  // Ohne vertrautes Zertifikat startet der Browser den Hintergrunddienst nicht, und ohne ihn gibt es kein Push.
  // Das soll man sehen, bevor man den Schalter umlegt, statt dass er still hängen bleibt.
  const certText = t("Your browser does not trust the Ophanim certificate. Install the root certificate and reload the page.");
  const worker = () => navigator.serviceWorker.register("/sw.js").catch((e: Error) => {
    throw new Error(e.name === "SecurityError" || /ssl|certificate|zertifikat/i.test(e.message) ? certText : t("The background service could not start: {error}", { error: e.message }));
  });
  // An einem geteilten Rechner kann die Push-Anmeldung des Browsers noch jemand anderem gehören. An ist der Schalter nur,
  // wenn der Server sie diesem Konto zuordnet.
  const mine = async (s: PushSubscription | null) => s && (await api<{ mine: boolean }>("/auth/push-devices/check", "POST", { endpoint: s.endpoint })).mine ? s : null;
  useEffect(() => {
    if (ok && !DEMO) worker().then((r) => r.pushManager.getSubscription()).then(mine).then((s) => { setSub(s); setWhy(""); }).catch((e) => setWhy(e.message));
  }, [ok, tick]); // eslint-disable-line react-hooks/exhaustive-deps
  const enable = () => run(async () => {
    if (Notification.permission === "denied") throw new Error(t("Notifications are blocked for this site. Allow them using the icon to the left of the address bar."));
    if ((await Notification.requestPermission()) !== "granted") throw new Error(t("Notifications were not allowed."));
    const { key } = await api("/push/key");
    await worker();
    const reg = await Promise.race([navigator.serviceWorker.ready, new Promise<never>((_, no) => setTimeout(() => no(new Error(t("The background service is not responding. Reload the page and try again."))), 10000))]);
    const s = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64(key) }).catch((e: Error) => {
      // Chrome und Edge stellen Push über Google zu, Firefox über Mozilla. Brave hat es von Haus aus abgeschaltet.
      throw new Error(e.name === "NotAllowedError" ? t("Notifications are blocked for this site.") : t("The browser's push service is not responding. Chrome and Edge need internet access to Google for this, Firefox needs access to Mozilla. In Brave, turn on push in the settings first."));
    });
    await api("/push/subscribe", "POST", s.toJSON());
    setSub(s);
    await changed();
    toast(t("This device now receives alarms."));
  });
  const disable = () => run(async () => { await api("/push/unsubscribe", "POST", sub!.toJSON()); await sub!.unsubscribe(); setSub(null); await changed(); });
  return (
    <div className="settings">
      <Row label={t("Push on this device")} hint={!ok ? t("This browser does not support push. On iPhone, add the page to the home screen first.")
        : why ? <span className="line warn">{why}{why === certText && <> <a href={`${location.protocol}//${location.host}/ophanim-root.crt`}>{t("Download certificate")}</a><CertHint /></>}</span>
        : undefined}>
        <input type="checkbox" className="switch" role="switch" checked={!!sub} disabled={busy || !ok || !!why} onChange={(e) => (e.target.checked ? enable() : disable())} />
      </Row>
      {sub && <Row as="div" label={t("Test message")}><button className="btn" disabled={busy} onClick={() => run(async () => { await api("/push/test", "POST"); toast(t("Test message sent.")); })}>{t("Send test")}</button></Row>}
    </div>
  );
}
