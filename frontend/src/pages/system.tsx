import { LANGS, locale, plural, t } from "../i18n";
import { ExternalLink } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { api, DEMO, fBytes, fDateTime, fDuration, type CamStatus, type Sched } from "../api";
import { useApp } from "../app";
import { ask, Dialog, Row, ScheduleEdit, Section, toast, toastError, useBusy, useLoad } from "../ui";
import { NumInput, Select } from "../fields";

interface Backup { ts?: number; ok?: boolean; name?: string; size?: number; error?: string; failed_at?: number; dir: string; keep: number; count: number; hour: number }
interface Notice { key: string; title: string; text: string; since: number | null; sent: boolean }
interface Update { enabled: boolean; current: string; latest: string; available: boolean; url: string; checked_at: number; error: string }
interface Sys { update: Update; backup: Backup; notices: Notice[]; recipients: { admins: number; mails: number; devices: number; smtp: boolean }; version: string; cpu: number; memory: number; disk: { total: number; used: number; percent: number }; recordings_bytes: number; usage: Record<number, { bytes: number; oldest: number }>; events: number; go2rtc: boolean; detector: { available: boolean; error: string; provider: string; inference_ms: number | null }; cameras: Record<number, CamStatus>; public_url: string; started_at: number }
interface Set { key_saved: boolean; org_name: string; timezone: string; language: string; require_2fa: string; session_idle_minutes: number; session_max_hours: number; four_eyes_export: boolean; export_quota_gb: number; export_days: number; max_disk_percent: number; audit_days: number; arm_schedule: Sched[]; smtp_host: string; smtp_port: number; smtp_security: string; smtp_user: string; smtp_password?: string; smtp_password_set: boolean; smtp_from: string; webhook_url: string; metrics_enabled: boolean }

const copy = (text: string, msg: string) => navigator.clipboard.writeText(text).then(() => toast(msg)).catch(() => toast(t("Copying is not allowed here. Select the text by hand.")));
const prom = (url: string, key: string) => `scrape_configs:
  - job_name: ophanim
    scheme: https
    metrics_path: /api/metrics
    scrape_interval: 30s
    authorization:
      credentials: ${key}
    tls_config:
      ca_file: /etc/prometheus/ophanim-root.crt
    static_configs:
      - targets: ["${url.replace(/^https?:\/\//, "")}"]`;

const ZONES: string[] = (() => { try { return (Intl as any).supportedValuesOf("timeZone"); } catch { return []; } })();

export default function SystemPage() {
  const { cams, reloadMe, me } = useApp();
  const { data: s, reload: reloadSys } = useLoad<Sys>("/system", 5000);
  const { data: conf, reload } = useLoad<Set>("/settings");
  const { data: ov } = useLoad<{ findings?: { severity: "high" | "medium" | "low"; text: string; where: string }[] }>("/overview", 30000);
  const [f, set] = useState<Set | null>(null);
  const [busy, run] = useBusy();
  const [metricsKey, setMetricsKey] = useState("");
  const base = useMemo(() => (conf ? { ...conf, smtp_password: "" } : null), [conf]);
  useEffect(() => { if (base) set(base); }, [base]);
  const dirty = !!f && !!base && JSON.stringify(f) !== JSON.stringify(base);
  // Wer mit ungespeicherten Änderungen den Tab schließt, wird gefragt.
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    addEventListener("beforeunload", warn);
    return () => removeEventListener("beforeunload", warn);
  }, [dirty]);
  if (!s || !f) return null;

  const num = (k: keyof Set, unit: string, min: number, max: number) => (
    <span className="unit"><NumInput min={min} max={max} value={f[k] as number} onChange={(v) => v !== null && set({ ...f, [k]: v })} /><span>{unit}</span></span>
  );
  const txt = (k: keyof Set) => ({ className: "input", value: f[k] as string, onChange: (e: React.ChangeEvent<HTMLInputElement>) => set({ ...f, [k]: e.target.value }) });
  const save = (e: React.FormEvent) => {
    e.preventDefault();
    run(async () => {
      const { smtp_password_set, smtp_password, metrics_enabled, ...rest } = f;
      const { armed, ...b } = rest as any;
      await api("/settings", "PUT", smtp_password ? { ...b, smtp_password } : b);
      await Promise.all([reload(), reloadMe()]);
      toast(t("Settings saved."));
    });
  };
  const other = Math.max(0, s.disk.used - s.recordings_bytes);
  const mail = !!f.smtp_host;
  // Die fehlgeschlagene Sicherung steht schon in ihrer eigenen Zeile.
  const others = s.notices.filter((n) => !(n.key === "backup" && s.backup.ok === false));
  const devices = s.recipients.devices, mails = s.recipients.smtp ? s.recipients.mails : 0;
  const toDevices = devices ? plural(devices, "{n} device via push", "{n} devices via push") : "";
  const toMails = mails ? plural(mails, "{n} email address", "{n} email addresses") : "";
  const reach = toDevices && toMails ? t("{devices} and {mails}", { devices: toDevices, mails: toMails }) : toDevices || toMails;

  return (
    <div className="page-in narrow">
      <div className="page-head"><h1>{t("System")}</h1><span className="muted">{t("Ophanim {version}, running for {duration}", { version: s.version, duration: fDuration(Date.now() / 1000 - s.started_at) })}</span></div>
      <form className="stack" style={{ gap: 26 }} onSubmit={save}>
        <Section title={t("Updates")}>
          <div className="settings">
            <Row as="div" label={t("Version {version}", { version: s.update.current })} hint={
              !s.update.enabled ? t("Set OPHANIM_UPDATE_REPO in the server's .env to get notified about new versions.")
                : s.update.available ? <span className="line warn">{t("Version {version} is available.", { version: s.update.latest.replace(/^v/, "") })}</span>
                : s.update.error ? <span className="line warn">{t("Check failed: {error}", { error: s.update.error })}</span>
                : s.update.checked_at ? t("Up to date. Checked {when}.", { when: fDateTime(s.update.checked_at) }) : t("Not checked yet.")}>
              <span className="row btnrow">
                {s.update.enabled && <button type="button" className="btn quiet" disabled={busy} onClick={() => run(async () => { await api("/system/update-check", "POST"); await reloadSys(); })}>{t("Check now")}</button>}
                {s.update.url && <a className={`btn ${s.update.available ? "primary" : ""}`} href={s.update.url} target="_blank" rel="noopener noreferrer"><ExternalLink size={16} />{s.update.available ? t("Open release on GitHub") : t("GitHub")}</a>}
              </span>
            </Row>
          </div>
        </Section>

        <Section title={t("General")}>
          <div className="settings">
            <Row label={t("Company")}><input {...txt("org_name")} maxLength={120} /></Row>
            <Row label={t("Time zone")}>
              {ZONES.length ? <Select label={t("Time zone")} value={f.timezone} onChange={(v) => set({ ...f, timezone: v })} options={[...(ZONES.includes(f.timezone) ? [] : [f.timezone]), ...ZONES].map((z) => ({ value: z, label: z.replace(/_/g, " ") }))} /> : <input {...txt("timezone")} />}
            </Row>
            <Row label={t("Language")} hint={t("For emails, push notifications and system alerts. Users can choose their own under Account.")}>
              <Select<string> label={t("Language")} value={f.language || me.server_language || "en"} onChange={(v) => set({ ...f, language: v })} options={LANGS} />
            </Row>
          </div>
        </Section>

        <Section title={t("Sign-in")}>
          <div className="settings">
            <Row label={t("Second factor")}>
              <Select label={t("Second factor")} value={f.require_2fa} onChange={(v) => set({ ...f, require_2fa: v })} options={[{ value: "all", label: t("Required for everyone") }, { value: "admins", label: t("Required for administrator and privacy / audit roles") }, { value: "off", label: t("Optional") }]} />
            </Row>
            <Row label={t("Sign out after inactivity")} hint={t("An open live view counts as activity.")}>{num("session_idle_minutes", t("minutes"), 5, 10080)}</Row>
            <Row label={t("Sign in again after at most")}>{num("session_max_hours", t("hours"), 1, 720)}</Row>
          </div>
          {f.require_2fa !== "all" && <div className="note warn">{f.require_2fa === "off" ? t("Without a second factor, a password is enough to see camera images.") : t("Users without admin permissions only need a password.")}</div>}
        </Section>

        <Section title={t("Exports and audit log")}>
          <div className="settings">
            <Row label={t("Two-person approval")} hint={t("Requires a reason and approval from a second person.")}><input type="checkbox" className="switch" role="switch" checked={f.four_eyes_export} onChange={(e) => set({ ...f, four_eyes_export: e.target.checked })} /></Row>
            <Row label={t("Delete finished exports")}>{num("export_days", t("days after completion"), 1, 365)}</Row>
            <Row label={t("Export space per user")}>{num("export_quota_gb", "GB", 1, 2000)}</Row>
            <Row label={t("Keep audit log for")}>{num("audit_days", t("days"), 30, 3650)}</Row>
          </div>
        </Section>

        <Section title={t("Storage")} about={t("Recordings {rec}, other {other}, {free} free of {total}.", { rec: fBytes(s.recordings_bytes), other: fBytes(other), free: fBytes(s.disk.total - s.disk.used), total: fBytes(s.disk.total) })}>
          <div className="meter" role="img" aria-label={t("{n} percent used", { n: s.disk.percent })}><i className={s.disk.percent > f.max_disk_percent ? "hot" : ""} style={{ width: `${(s.recordings_bytes / s.disk.total) * 100}%` }} /><i style={{ width: `${(other / s.disk.total) * 100}%`, background: "var(--rec)" }} /></div>
          <div className="settings"><Row label={t("Delete oldest recordings at")} hint={t("Kept events are not deleted.")}>{num("max_disk_percent", t("% used"), 50, 98)}</Row></div>
          <div className="scroll-x"><table className="list"><thead><tr><th>{t("Camera")}</th><th>{t("Used")}</th><th className="opt">{t("Oldest recording")}</th><th>{t("Status")}</th></tr></thead><tbody>{cams.map((c) => {
            const st = s.cameras[c.id], u = s.usage[c.id], bad = st?.recorders.find((r) => r.state === "error");
            return <tr key={c.id}><td><span className="row" style={{ gap: 9, flexWrap: "nowrap" }}><span className={`lamp ${!c.enabled ? "" : st?.online ? (bad ? "warn" : "ok") : "bad"}`} />{c.name}</span></td><td>{fBytes(u?.bytes ?? 0)}</td><td className="opt">{u?.oldest ? fDateTime(u.oldest) : t("none")}</td><td>{!c.enabled ? t("turned off") : bad ? bad.error : st?.online ? t("running") : st?.link?.error || t("no connection")}</td></tr>;
          })}</tbody></table></div>
        </Section>

        <Section title={t("Arming")} about={t("Alarm rules only trigger while the system is armed.")}>
          <ScheduleEdit value={f.arm_schedule} onChange={(v) => set({ ...f, arm_schedule: v })} empty={t("No schedule. Arm manually in the live view.")} />
        </Section>

        <Section title={t("Email")} about={t("For alarms with images and for system alerts to administrators.")}>
          <div className="settings">
            <Row label={t("Mail server")}><input {...txt("smtp_host")} placeholder={t("smtp.example.com")} autoComplete="off" /></Row>
            <Row label={t("Port")}><NumInput label={t("Port")} min={1} max={65535} value={f.smtp_port} onChange={(v) => v !== null && set({ ...f, smtp_port: v })} style={{ width: 110, justifySelf: "end" }} /></Row>
            <Row label={t("Encryption")} hint={mail && f.smtp_security === "none" ? <span className="line warn">{t("Password and images are sent unencrypted.")}</span> : undefined}><Select label={t("Encryption")} value={f.smtp_security} onChange={(v) => set({ ...f, smtp_security: v })} options={[{ value: "starttls", label: "STARTTLS" }, { value: "tls", label: "TLS" }, { value: "none", label: t("None") }]} /></Row>
            <Row label={t("User")}><input {...txt("smtp_user")} autoComplete="off" /></Row>
            <Row label={t("Password")}><input {...txt("smtp_password")} type="password" autoComplete="new-password" placeholder={f.smtp_password_set ? t("Leave unchanged") : ""} /></Row>
            <Row label={t("Sender")}><input {...txt("smtp_from")} placeholder={t("ophanim@example.com")} /></Row>
            <Row as="div" label={t("Test")} hint={mail && (dirty ? t("Save first.") : !me.email ? t("Add your own email address under Account first.") : t("Sent to {email}.", { email: me.email }))}>
              <button type="button" className="btn" disabled={busy || dirty || !mail || !me.email} onClick={() => run(async () => { await api("/settings/test-mail", "POST"); toast(t("Test email sent to {email}.", { email: me.email })); })}>{t("Send test email")}</button>
            </Row>
          </div>
        </Section>

        <Section title={t("Webhook")} about={t("Ophanim sends JSON to this address on every alarm, for example for Teams or Home Assistant.")}>
          <div className="settings">
            <Row label={t("Address")} hint={t("Leave empty to turn off.")}><input {...txt("webhook_url")} placeholder="https://" inputMode="url" /></Row>
          </div>
        </Section>

        <Section title={t("Operations")}>
          <div className="settings">
            <Row as="div" label={t("Backup")} hint={<>
              <span className="line">{s.backup.ts ? t("Last {date}, {size}.", { date: fDateTime(s.backup.ts), size: fBytes(s.backup.size ?? 0) }) : t("None yet.")} {t("Every night at {hour}:00, {count} of {keep} kept.", { hour: s.backup.hour, count: s.backup.count, keep: s.backup.keep })}</span>
              {s.backup.ok === false && <span className="line bad">{s.backup.failed_at ? t("Last attempt on {date} failed.", { date: fDateTime(s.backup.failed_at) }) : t("Last attempt failed.")} {s.backup.error}</span>}
            </>}>
              <button type="button" className="btn" disabled={busy} onClick={() => run(async () => { await api("/system/backup-now", "POST"); await reloadSys(); toast(t("Backup created.")); })}>{t("Back up now")}</button>
            </Row>
            <Row label={t("secret.key is backed up separately")} hint={t("Backups are useless without this file. It is left out on purpose.")}>
              <input type="checkbox" className="switch" role="switch" checked={f.key_saved} onChange={(e) => set({ ...f, key_saved: e.target.checked })} />
            </Row>
            <Row as="div" label={t("System alerts")} hint={reach
              ? <span className="line">{t("Sent to {reach} on outages, a full disk or a failed backup.", { reach })}</span>
              : <span className="line warn">{t("Alerts currently reach no one. Turn on push under Account or add a mail server above.")}</span>}>
              <span className="state"><i className={`lamp ${s.notices.length ? "bad" : "ok"}`} />{s.notices.length ? t("{n} open", { n: s.notices.length }) : t("none open")}</span>
            </Row>
          </div>
          {!!others.length && <div className="status-list notices">{others.map((n) => (
            <div key={n.key}><span className="lamp bad" /><span className="grow"><b>{n.title}</b><span className="small muted">{n.text}</span></span>{n.since && <span className="small muted num">{t("since {date}", { date: fDateTime(n.since) })}</span>}</div>
          ))}</div>}
        </Section>

        {!!ov?.findings?.length && <Section title={t("Checks")} about={t("What makes the system easier to attack or less reliable.")}>
          <div className="status-list notices flat">{ov.findings.map((x, i) => (
            <div key={i}><span className={`lamp ${x.severity === "high" ? "bad" : x.severity === "medium" ? "warn" : ""}`} /><span className="grow">{x.text}</span><span className="small muted">{x.severity === "high" ? t("urgent") : x.severity === "medium" ? t("important") : t("note")}</span></div>
          ))}</div>
        </Section>}

        <Section title={t("Monitoring")} about={t("Prometheus metrics for Grafana, Zabbix or other monitoring tools. Covers cameras, recording, disks and backup.")}>
          <div className="settings">
            <Row as="div" label={t("Metrics address")} hint={<span className="line num">{s.public_url}/api/metrics</span>}>
              <button type="button" className="btn quiet" onClick={() => copy(`${s.public_url}/api/metrics`, t("Address copied."))}>{t("Copy")}</button>
            </Row>
            <Row as="div" label={t("Key")} hint={conf?.metrics_enabled ? t("Key created. A new key replaces the old one immediately.") : t("Without a key, the address is turned off.")}>
              <span className="row btnrow">
                {conf?.metrics_enabled && <button type="button" className="btn quiet" disabled={busy} onClick={async () => (await ask(t("Turn off metrics?"), t("Grafana and other monitoring tools will stop receiving data."), t("Turn off"))) && run(async () => { await api("/system/metrics-key", "DELETE"); await reload(); toast(t("Metrics turned off.")); })}>{t("Turn off")}</button>}
                <button type="button" className="btn" disabled={busy} onClick={async () => { if (conf?.metrics_enabled && !(await ask(t("Generate a new key?"), t("The old key stops working immediately. Enter the new key in your monitoring tool."), t("Generate new")))) return; run(async () => { const r = await api<{ token: string }>("/system/metrics-key", "POST"); setMetricsKey(r.token); await reload(); }); }}>{conf?.metrics_enabled ? t("Generate new") : t("Generate key")}</button>
              </span>
            </Row>
          </div>
        </Section>

        <Section title={t("Services")}>
          <dl className="kv"><dt>{t("Processor")}</dt><dd>{s.cpu.toLocaleString(locale())} %</dd><dt>{t("Memory")}</dt><dd>{s.memory.toLocaleString(locale())} %</dd><dt>{t("Streaming")}</dt><dd>{s.go2rtc ? t("running") : t("stopped")}</dd><dt>{t("Server AI")}</dt><dd>{s.detector.available ? (s.detector.inference_ms ? t("ready ({provider}, {ms} ms per image)", { provider: s.detector.provider.replace("ExecutionProvider", ""), ms: s.detector.inference_ms.toLocaleString(locale()) }) : t("ready ({provider})", { provider: s.detector.provider.replace("ExecutionProvider", "") })) : s.detector.error || t("off")}</dd><dt>{t("Events")}</dt><dd>{s.events.toLocaleString(locale())}</dd><dt>{t("Address")}</dt><dd>{s.public_url}</dd></dl>
          <div className="row"><button type="button" className="btn quiet" onClick={async () => { try { await api("/auth/fresh"); if (DEMO) { toast(t("The demo has no files to download.")); return; } location.href = "/api/system/backup"; } catch (e) { toastError(e); } }}>{t("Download database")}</button><span className="muted small">{t("Recordings are not included. Restoring also needs secret.key.")}</span></div>
        </Section>

        {metricsKey && <Dialog title={t("Metrics key")} onClose={() => setMetricsKey("")}>
          <p>{t("Shown only once. Enter it in Prometheus.")}</p>
          <div className="row" style={{ flexWrap: "nowrap" }}><pre className="code grow">{metricsKey}</pre><button type="button" className="btn" onClick={() => copy(metricsKey, t("Key copied."))}>{t("Copy")}</button></div>
          <h3 className="dlg-group">{t("For prometheus.yml")}</h3>
          <pre className="code">{prom(s.public_url, metricsKey)}</pre>
          <p className="muted small">{t("Get ophanim-root.crt from {url}.", { url: `${s.public_url.replace("https://", "http://")}/ophanim-root.crt` })}</p>
          <div className="dlg-foot"><button type="button" className="btn" onClick={() => copy(prom(s.public_url, metricsKey), t("Configuration copied."))}>{t("Copy configuration")}</button><button type="button" className="btn primary" onClick={() => setMetricsKey("")}>{t("Done")}</button></div>
        </Dialog>}
        {dirty && <div className="savebar" role="status"><span>{t("Unsaved changes")}</span><button type="button" className="btn quiet" onClick={() => set(base)}>{t("Discard")}</button><button className="btn primary" disabled={busy}>{t("Save settings")}</button></div>}
      </form>
    </div>
  );
}
