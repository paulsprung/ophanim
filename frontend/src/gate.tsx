import { applyLang, t } from "./i18n";
import { browserSupportsWebAuthn, startAuthentication, startRegistration } from "@simplewebauthn/browser";
import { ArrowLeft, Check as Tick, KeyRound, Smartphone } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { api, ApiError, DEMO, type Me } from "./api";
import { Check, Dialog, Field, PasswordInput, toast, useBusy } from "./ui";
import { Gyro } from "./wheels";

/** Passkey-Abfrage im Browser, liefert Zustand und Antwort für den Server. */
export async function passkeyAssertion(ticket = "") {
  const o = await api("/auth/passkey/options", "POST", { ticket });
  if (DEMO) return { state: "demo", credential: {} };
  try {
    return { state: o.state, credential: await startAuthentication({ optionsJSON: o.options }) };
  } catch (e) {
    if ((e as Error).name === "NotAllowedError") throw new ApiError(0, t("Canceled."), "cancelled");
    throw e;
  }
}

/** Passkey anlegen. Gibt die Wiederherstellungscodes zurück, wenn es der erste zweite Faktor ist. */
export async function createPasskey(name: string): Promise<string[] | null> {
  const o = await api("/auth/passkey/register/options", "POST");
  let credential: unknown = {};
  if (!DEMO)
    try { credential = await startRegistration({ optionsJSON: o.options }); } catch (e) {
      const n = (e as Error).name;
      if (n === "NotAllowedError") throw new ApiError(0, t("Canceled."), "cancelled");
      throw new Error(n === "InvalidStateError" ? t("This passkey is already set up.") : (e as Error).message);
    }
  return (await api("/auth/passkey/register", "POST", { state: o.state, credential, name: name || "Passkey" })).recovery_codes;
}

const STEPS = [t("Server"), t("Account"), t("Second factor"), t("Camera")];
function Steps({ at }: { at: number }) {
  return (
    <div className="steps" role="group" aria-label={t("Step {n} of {total}: {name}", { n: at + 1, total: STEPS.length, name: STEPS[at] })}>
      <b>{STEPS[at]}</b><span>{t("Step {n} of {total}", { n: at + 1, total: STEPS.length })}</span>
      <div className="steps-bar" aria-hidden>{STEPS.map((s, i) => <i key={s} className={i <= at ? "on" : ""} />)}</div>
    </div>
  );
}

const HOST = DEMO ? "ophanim.firma.lan" : location.host;
const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
let reveal: { x: number; y: number } | null = null;
let firstRun = false;
/** Ort der Linse, aus der sich die Anwendung nach der Anmeldung öffnet. Gilt genau einmal. */
export const takeReveal = () => { const r = reveal; reveal = null; return r; };

/** Beide Räder rasten ein, dann geht es hinein. */
async function unlock(setLocked: (n: number) => void, go: () => Promise<void>) {
  setLocked(2);
  if (!calm()) {
    const g = document.querySelector(".gyro")?.getBoundingClientRect(), w = document.querySelector(".wrap-in")?.getBoundingClientRect();
    if (g && w) reveal = { x: g.left + g.width / 2 - w.left, y: g.top + g.height / 2 - w.top };
    await new Promise((r) => setTimeout(r, 620));
  }
  await go();
}

type Gy = { locked?: number; busy?: boolean; shut?: boolean; jolt?: number };
function Frame({ children, foot, at = "", dir = "", locked = 0, busy, shut, jolt }: { children: ReactNode; foot: string; at?: string | number; dir?: string } & Gy) {
  return (
    <div className={`gate ${locked >= 2 ? "leaving" : ""}`}>
      <div className="gate-stage">
        <div className="gate-art"><Gyro locked={locked} busy={busy} shut={shut} jolt={jolt} /></div>
        <div className="gate-form"><div key={at} className={`step-in ${dir}`}>{children}</div></div>
      </div>
      <p className="gate-foot"><span>{foot}</span><span>{HOST}</span></p>
    </div>
  );
}

/** Eingabe für sechs Ziffern, schickt sich selbst ab. */
function CodeInput({ value, onChange, onFull, label }: { value: string; onChange: (v: string) => void; onFull: (v: string) => void; label: string }) {
  return (
    <Field label={label}>
      <input id="otp" className="input otp" autoFocus required inputMode="numeric" autoComplete="one-time-code" maxLength={7} placeholder="000 000" value={value}
        onChange={(e) => { const v = e.target.value.replace(/\D/g, "").slice(0, 6); onChange(v.length > 3 ? `${v.slice(0, 3)} ${v.slice(3)}` : v); if (v.length === 6) onFull(v); }} />
    </Field>
  );
}

export function Gate({ onDone }: { onDone: () => Promise<void> }) {
  const [st, setSt] = useState<{ setup_required: boolean; org_name: string; passkeys_possible: boolean } | null>(null);
  useEffect(() => { api("/auth/state").then((s) => { if (!applyLang(s.language)) setSt(s); }).catch(() => setSt({ setup_required: false, org_name: "", passkeys_possible: true })); }, []);
  if (!st) return null;
  return st.setup_required ? <Setup onDone={onDone} /> : <Login org={st.org_name} passkeys={DEMO || (st.passkeys_possible && browserSupportsWebAuthn())} onDone={onDone} />;
}

function Login({ org, passkeys, onDone }: { org: string; passkeys: boolean; onDone: () => Promise<void> }) {
  const [user, setUser] = useState(DEMO ? "admin" : ""), [pw, setPw] = useState(DEMO ? "nur-zur-Vorführung" : ""), [code, setCode] = useState("");
  const [mfa, setMfa] = useState<{ methods: string[]; ticket: string; mode: "totp" | "recovery" | "passkey" } | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false), [open, setOpen] = useState(0), [jolt, setJolt] = useState(0), [shut, setShut] = useState(false), [dir, setDir] = useState("");
  const guard = async (f: () => Promise<void>) => {
    setBusy(true); setErr("");
    try { await f(); } catch (e) {
      if ((e as ApiError).code !== "cancelled") { setErr((e as Error).message); setJolt((n) => n + 1); }
      setCode(""); setOpen(0);
      if (e instanceof ApiError && e.status === 401 && /abgelaufen|expired/i.test(e.message)) { setMfa(null); setDir("back"); }
    } finally { setBusy(false); }
  };
  const enter = () => unlock(setOpen, onDone);
  const passkey = (ticket = "") => guard(async () => { await api("/auth/passkey/verify", "POST", await passkeyAssertion(ticket)); await enter(); });
  const send = (c: string) => guard(async () => { await api("/auth/login/code", "POST", { ticket: mfa!.ticket, code: c }); await enter(); });
  const problem = err && <div className="note bad" role="alert">{err}</div>;
  const gy = { locked: Math.max(open, mfa ? 1 : 0), busy, shut, jolt };
  const foot = t("Sign-ins are recorded in the audit log.");

  if (mfa)
    return (
      <Frame foot={foot} at={mfa.mode === "recovery" ? "recovery" : "mfa"} dir={dir} {...gy}>
        <button className="btn quiet back" onClick={() => { setMfa(null); setErr(""); setDir("back"); }}><ArrowLeft size={18} />{t("Back")}</button>
        <div><h1>{mfa.mode === "recovery" ? t("Recovery code") : t("Second factor")}</h1><p className="muted">{mfa.mode === "recovery" ? t("Each code works once.") : mfa.mode === "totp" ? t("Code from your authenticator app.") : t("Confirm with your passkey.")}</p></div>
        {problem}
        {mfa.mode === "totp" && <form onSubmit={(e) => { e.preventDefault(); send(code); }}><CodeInput label={t("Six-digit code")} value={code} onChange={setCode} onFull={send} /><button className="btn primary wide" disabled={busy}>{t("Confirm")}</button></form>}
        {mfa.mode === "recovery" && <form onSubmit={(e) => { e.preventDefault(); send(code); }}><Field label={t("Code")}><input id="recovery" className="input otp" style={{ letterSpacing: "0.06em" }} autoFocus required autoComplete="off" placeholder="ABCDE-FGHJK" value={code} onChange={(e) => setCode(e.target.value.toUpperCase())} /></Field><button className="btn primary wide" disabled={busy}>{t("Confirm")}</button></form>}
        {mfa.methods.includes("passkey") && passkeys && mfa.mode !== "recovery" && <button className={`btn wide ${mfa.mode === "passkey" ? "primary" : ""}`} disabled={busy} onClick={() => passkey(mfa.ticket)}><KeyRound size={18} />{t("Confirm with passkey")}</button>}
        <button className="link" onClick={() => { setMfa({ ...mfa, mode: mfa.mode === "recovery" ? (mfa.methods.includes("totp") ? "totp" : "passkey") : "recovery" }); setCode(""); setErr(""); setDir(mfa.mode === "recovery" ? "back" : "next"); }}>{mfa.mode === "recovery" ? t("Use app or passkey instead") : t("Lost your app and passkey?")}</button>
      </Frame>
    );
  return (
    <Frame foot={foot} at="login" dir={dir} {...gy}>
      <div><h1 className="wordmark">Ophanim</h1><p className="muted">{org || t("Video surveillance")}</p></div>
      {problem}
      {passkeys && <><button className="btn primary wide" disabled={busy} onClick={() => passkey()}><KeyRound size={18} />{t("Sign in with passkey")}</button><div className="or">{t("or with password")}</div></>}
      <form onSubmit={(e) => { e.preventDefault(); guard(async () => {
        const r = await api("/auth/login", "POST", { username: user, password: pw });
        if (r.mfa) { setMfa({ methods: r.mfa, ticket: r.ticket, mode: r.mfa.includes("totp") ? "totp" : "passkey" }); setCode(""); setDir("next"); } else await enter();
      }); }}>
        <Field label={t("Username")}><input id="user" className="input" autoComplete="username webauthn" autoCapitalize="none" spellCheck={false} autoFocus required readOnly={DEMO} value={user} onChange={(e) => setUser(e.target.value)} /></Field>
        <Field label={t("Password")}><PasswordInput id="pw" autoComplete="current-password" readOnly={DEMO} value={pw} onChange={setPw} onFocusChange={setShut} /></Field>
        <button className={`btn wide ${passkeys ? "" : "primary"}`} disabled={busy}>{t("Sign in")}</button>
      </form>
    </Frame>
  );
}

/** Zeigt beim Tippen, ob das Passwort die Regeln des Servers erfüllt. */
export function Rules({ pw, user }: { pw: string; user: string }) {
  const low = pw.toLowerCase();
  const list: [boolean, string][] = [[pw.length >= 12, t("at least 12 characters")], [new Set(low).size >= 5, t("at least 5 different characters")], [!!pw && (!user || !low.includes(user.toLowerCase())), t("does not contain the username")]];
  return <ul className="rules">{list.map(([ok, txt]) => <li key={txt} className={ok ? "ok" : ""}><i>{ok && <Tick size={11} strokeWidth={3.5} />}</i>{txt}</li>)}</ul>;
}

function Setup({ onDone }: { onDone: () => Promise<void> }) {
  const [step, setStep] = useState(0), [dir, setDir] = useState("");
  const [f, set] = useState(DEMO ? { token: "8f3a1c90d27be465", org_name: "Muster GmbH", username: "kim", display_name: "Kim Berger", password: "nur-zur-Vorführung-12" } : { token: "", org_name: "", username: "", display_name: "", password: "" });
  const [again, setAgain] = useState(DEMO ? f.password : "");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false), [jolt, setJolt] = useState(0), [shut, setShut] = useState(false);
  const bind = (k: keyof typeof f) => ({ id: `su-${k}`, className: "input", readOnly: DEMO, value: f[k], onChange: (e: React.ChangeEvent<HTMLInputElement>) => set({ ...f, [k]: e.target.value }) });
  const go = (n: number) => { setDir(n > step ? "next" : "back"); setStep(n); };
  const fail = (m: string) => { setErr(m); setJolt((n) => n + 1); };
  const create = async () => {
    if (f.password !== again) { fail(t("The passwords do not match.")); return; }
    setBusy(true); setErr("");
    try { await api("/auth/setup", "POST", { ...f, token: f.token.trim(), timezone: Intl.DateTimeFormat().resolvedOptions().timeZone ?? "" }); firstRun = true; await onDone(); } catch (e) {
      fail((e as Error).message);
      if (e instanceof ApiError && e.status === 403) go(0);
    } finally { setBusy(false); }
  };
  return (
    <Frame foot="" at={step} dir={dir} busy={busy} shut={shut} jolt={jolt}>
      <Steps at={step} />
      {step === 0 ? (
        <form onSubmit={(e) => { e.preventDefault(); setErr(""); go(1); }}>
          <div><h1>{t("Set up Ophanim")}</h1></div>
          {err && <div className="note bad" role="alert">{err}</div>}
          <Field label={t("Setup code")} hint={t("Shown at the end of the installation.")}><input {...bind("token")} className="input code-in" required autoFocus autoComplete="off" spellCheck={false} /></Field>
          <Field label={t("Company")}><input {...bind("org_name")} autoComplete="organization" maxLength={120} /></Field>
          <button className="btn primary wide">{t("Continue")}</button>
        </form>
      ) : (
        <form onSubmit={(e) => { e.preventDefault(); create(); }}>
          <div><h1>{t("Create the administrator account")}</h1><p className="muted">{t("The first account has all permissions.")}</p></div>
          {err && <div className="note bad" role="alert">{err}</div>}
          <div className="cols" style={{ gridTemplateColumns: "1fr 1fr", gap: 12 }}><Field label={t("Your name")}><input {...bind("display_name")} autoComplete="name" autoFocus maxLength={120} /></Field><Field label={t("Username")}><input {...bind("username")} required autoCapitalize="none" spellCheck={false} autoComplete="username" pattern="[A-Za-z0-9._@\-]{2,64}" title={t("Letters without accents, digits and . _ @ -")} /></Field></div>
          <Field label={t("Password")}><PasswordInput id="su-pw" autoComplete="new-password" readOnly={DEMO} value={f.password} onChange={(password) => set({ ...f, password })} onFocusChange={setShut} /></Field>
          <Rules pw={f.password} user={f.username} />
          <Field label={t("Repeat password")}><PasswordInput id="su-pw2" autoComplete="new-password" readOnly={DEMO} value={again} onChange={setAgain} onFocusChange={setShut} /></Field>
          <div className="row" style={{ flexWrap: "nowrap" }}><button type="button" className="btn" style={{ minHeight: 46 }} onClick={() => go(0)}>{t("Back")}</button><button className="btn primary wide" disabled={busy}>{t("Create account")}</button></div>
        </form>
      )}
    </Frame>
  );
}

/** Pflicht zum zweiten Faktor: direkt nach der Einrichtung oder nach einer Einladung. */
export function Enroll({ me, reload }: { me: Me; reload: () => Promise<void> }) {
  const nav = useNavigate();
  const [totp, setTotp] = useState<{ state: string; secret: string; qr: string } | null>(null);
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [saved, setSaved] = useState(false);
  const [open, setOpen] = useState(1), [dir, setDir] = useState(""), [jolt, setJolt] = useState(0);
  const [busy, go] = useBusy();
  const run = async (f: () => Promise<unknown>) => { if (!(await go(f))) setJolt((n) => n + 1); };
  const confirm = (c: string) => run(async () => { try { setCodes((await api("/auth/totp/confirm", "POST", { state: totp!.state, code: c })).recovery_codes ?? []); setDir("next"); } catch (e) { setCode(""); throw e; } });
  const first = firstRun && me.role === "admin";
  const steps = first && <Steps at={2} />;
  const foot = "";
  const finish = () => unlock(setOpen, async () => { if (first) nav("/admin/cameras/new"); firstRun = false; await reload(); });
  if (codes)
    return (
      <Frame foot={foot} at="codes" dir={dir} locked={open}>
        {steps}
        <div><h1>{t("For emergencies")}</h1><p className="muted">{t("These codes replace your second factor if you lose it. They are shown only once.")}</p></div>
        <div className="codes">{codes.map((c) => <span key={c}>{c}</span>)}</div>
        <button className="btn wide" onClick={() => navigator.clipboard.writeText(codes.join("\n")).then(() => toast(t("Codes copied."))).catch(() => toast(t("Copying is not allowed here. Select the text by hand.")))}>{t("Copy codes")}</button>
        <Check checked={saved} onChange={setSaved} label={t("I have stored the codes safely")} />
        <button className="btn primary wide" disabled={!saved || open >= 2} onClick={finish}>{first ? t("Continue to the first camera") : t("Go to Ophanim")}</button>
      </Frame>
    );
  if (totp)
    return (
      <Frame foot={foot} at="totp" dir={dir} locked={open} busy={busy} jolt={jolt}>
        {steps}
        <button className="btn quiet back" onClick={() => { setTotp(null); setCode(""); setDir("back"); }}><ArrowLeft size={18} />{t("Back")}</button>
        <div><h1>{t("Connect your app")}</h1><p className="muted">{t("Scan the QR code with your authenticator app.")}</p></div>
        <div className="row" style={{ flexWrap: "nowrap", alignItems: "flex-start", gap: 18 }}><img className="qr" src={totp.qr} alt={t("QR code for the authenticator app")} /><div className="grow small"><span className="muted">{t("Or enter this key manually:")}</span><div style={{ overflowWrap: "anywhere", userSelect: "all", marginTop: 6, fontFamily: "var(--mono)" }}>{totp.secret.match(/.{1,4}/g)?.join(" ")}</div></div></div>
        <form onSubmit={(e) => { e.preventDefault(); confirm(code); }}><CodeInput label={t("Code from the app")} value={code} onChange={setCode} onFull={confirm} /><button className="btn primary wide" disabled={busy}>{t("Confirm")}</button></form>
      </Frame>
    );
  return (
    <Frame foot={foot} at="pick" dir={dir} locked={open} busy={busy} jolt={jolt}>
      {steps}
      <div><h1>{t("How do you want to confirm sign-ins?")}</h1></div>
      <div className="choice">
        {(DEMO || me.passkeys_possible !== false) && <button disabled={busy || (!DEMO && !browserSupportsWebAuthn())} onClick={() => run(async () => { setCodes((await createPasskey(t("First passkey"))) ?? []); setDir("next"); })}><KeyRound size={22} /><span><b>Passkey</b><small>{t("Fingerprint, face or security key.")}</small></span></button>}
        <button disabled={busy} onClick={() => run(async () => { setTotp(await api("/auth/totp/begin", "POST")); setDir("next"); })}><Smartphone size={22} /><span><b>{t("Authenticator app")}</b><small>{t("Six-digit code from your phone.")}</small></span></button>
      </div>
      <button className="link" onClick={async () => { await api("/auth/logout", "POST").catch(() => {}); if (DEMO) await reload(); else location.href = "/"; }}>{t("Sign out")}</button>
    </Frame>
  );
}

export function InvitePage({ token, onDone }: { token: string; onDone: () => Promise<void> }) {
  const [info, setInfo] = useState<{ username: string; display_name: string } | null>(null);
  const [err, setErr] = useState("");
  const [a, setA] = useState(""), [b, setB] = useState(""), [shut, setShut] = useState(false);
  const [busy, run] = useBusy();
  useEffect(() => { api(`/auth/invite/${token}`).then(setInfo).catch((e) => setErr(e.message)); }, [token]);
  const home = async () => { history.replaceState(null, "", "/"); await onDone(); location.href = "/"; };
  const [pre, post] = t("From now on, you sign in as {name}. Choose a password.").split("{name}");
  return (
    <Frame foot={t("This link works only once.")} at={info ? "form" : "wait"} busy={busy} shut={shut}>
      <div><h1>{info ? t("Hello {name}", { name: info.display_name || info.username }) : t("Set password")}</h1>{info && <p className="muted">{pre}<b>{info.username}</b>{post}</p>}</div>
      {err && <div className="note bad" role="alert">{err}</div>}
      {!info && err && <a className="btn wide" href="/">{t("Go to sign in")}</a>}
      {info && (
        <form onSubmit={(e) => { e.preventDefault(); if (a !== b) { setErr(t("The passwords do not match.")); return; } setErr(""); run(async () => { await api(`/auth/invite/${token}`, "POST", { password: a }); await home(); }); }}>
          <input type="text" hidden autoComplete="username" value={info.username} readOnly />
          <Field label={t("Password")}><PasswordInput id="inv-pw" autoComplete="new-password" value={a} onChange={setA} onFocusChange={setShut} /></Field>
          <Rules pw={a} user={info.username} />
          <Field label={t("Repeat password")}><PasswordInput id="inv-pw2" autoComplete="new-password" value={b} onChange={setB} onFocusChange={setShut} /></Field>
          <button className="btn primary wide" disabled={busy}>{t("Save password")}</button>
        </form>
      )}
    </Frame>
  );
}

export function ReauthDialog({ me, done }: { me: Me; done: (v: boolean) => void }) {
  const [pw, setPw] = useState(""), [code, setCode] = useState(""), [err, setErr] = useState("");
  const go = async (f: () => Promise<unknown>) => { setErr(""); try { await f(); done(true); } catch (e) { if ((e as ApiError).code !== "cancelled") setErr((e as Error).message); } };
  const needPasskey = me.passkeys > 0 && !me.totp;
  return (
    <Dialog title={t("Confirm your identity")} onClose={() => done(false)}>
      <p>{t("Confirm it is you to make this change. This stays valid for 15 minutes.")}</p>
      {err && <div className="note bad" role="alert">{err}</div>}
      {me.passkeys > 0 && <button className="btn primary wide" onClick={() => go(async () => api("/auth/reauth", "POST", await passkeyAssertion()))}><KeyRound size={18} />{t("Confirm with passkey")}</button>}
      {!needPasskey && (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); go(() => api("/auth/reauth", "POST", { password: pw, code })); }}>
          {me.passkeys > 0 && <div className="or">{t("or with password")}</div>}
          <Field label={t("Password")}><PasswordInput id="re-pw" autoComplete="current-password" value={pw} onChange={setPw} /></Field>
          {me.totp && <Field label={t("Code from the authenticator app")}><input id="re-code" className="input num" inputMode="numeric" autoComplete="one-time-code" required value={code} onChange={(e) => setCode(e.target.value)} /></Field>}
          <div className="dlg-foot"><button className={`btn ${me.passkeys ? "" : "primary"}`}>{t("Confirm")}</button></div>
        </form>
      )}
    </Dialog>
  );
}
