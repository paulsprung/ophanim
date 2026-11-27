import { Download } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, fDate, fDuration, fTime, getTz } from "../api";
import { locale, plural, t } from "../i18n";
import { ask, Row, Section, toast, useBusy, useLoad } from "../ui";

interface Commit { commit: string; committed_at: number; subject: string }
interface Result { finished_at: number; status: "ok" | "error"; reason: string; stage: string; rolled_back: 0 | 1 | 2; from_version: string; version: string; backup: string }
export interface UpdateStatus {
  version: string; agent_installed: boolean; running: boolean; pending: boolean; stage: string; started_at: number | null; checking: boolean;
  available: { checked_at: number | null; behind: number; latest: string; commits: Commit[]; repo: string; error: string; detail: string };
  build: { commit: string; at: number | null } | null;
  last: Result | null; log: string[]; server_time: number;
}

const STAGES = ["download", "build", "backup", "restart", "verify"] as const;
const stageName = (s: string) => ({
  queued: t("Waiting for the server"), download: t("Downloading"), backup: t("Saving a backup"), build: t("Building"),
  restart: t("Restarting"), verify: t("Checking"), rollback: t("Going back to the previous version"),
}[s] ?? s);
const reasonText = (r: string) => ({
  not_connected: t("This server is not connected to its repository yet."),
  no_env: t("The server has no .env file."), no_docker: t("Docker Compose is missing on the server."),
  download: t("The new version could not be downloaded."), backup: t("The backup before the update failed."),
  build: t("Building the new version failed."), restart: t("The new version did not start."),
  verify: t("The new version did not answer."),
}[r] ?? r);

/** "vor 56 Min." bzw. "56 min ago", gemessen an der Uhr des Servers. */
const ago = (ts: number, now: number) => {
  const s = Math.max(0, now - ts), rtf = new Intl.RelativeTimeFormat(locale(), { numeric: "auto", style: "short" });
  if (s < 60) return rtf.format(0, "second");
  if (s < 3600) return rtf.format(-Math.floor(s / 60), "minute");
  if (s < 86400) return rtf.format(-Math.floor(s / 3600), "hour");
  return rtf.format(-Math.floor(s / 86400), "day");
};
const buildDay = (ts: number) => new Intl.DateTimeFormat(locale(), { timeZone: getTz(), day: "numeric", month: "short" }).format(ts * 1000);

const CONNECT = "sudo /opt/ophanim/update.sh --connect https://github.com/OWNER/NAME";

/** Updates per Knopfdruck. update.sh läuft auf dem Server, die Seite zeigt nur, wie weit es ist. */
export default function UpdatesSection() {
  const [fast, setFast] = useState(false);
  const { data: u, error, reload } = useLoad<UpdateStatus>("/system/update", fast ? 2000 : 15000);
  const [busy, run] = useBusy();
  const loaded = useRef<string | null>(null);
  const active = !!u && (u.running || u.pending);
  // Während eines Updates öfter fragen. Ist die App gerade weg (Neustart), ebenfalls.
  useEffect(() => { setFast(active || (!!error && fast)); }, [active, error]);
  useEffect(() => { if (u && !loaded.current) loaded.current = u.version; }, [u]);
  if (!u) return null;

  const a = u.available;
  const restarting = !!error && fast;
  const newer = loaded.current && u.version !== loaded.current;
  const check = () => run(async () => { await api("/system/update/check", "POST"); setFast(true); await reload(); setTimeout(() => setFast((f) => f && active), 30000); });
  const start = async () => {
    const what = a.latest && a.latest !== u.version ? t("Ophanim {from} is updated to {to}.", { from: u.version, to: a.latest }) : t("Ophanim is updated to the newest state.");
    if (!(await ask(t("Update now?"), `${what} ${t("A backup is saved first. Live view and recording pause for about a minute while Ophanim restarts. If the new version does not start, Ophanim goes back to this one.")}`, t("Update now")))) return;
    run(async () => { await api("/system/update", "POST"); setFast(true); await reload(); toast(t("Update started.")); });
  };

  // Eine Zeile wie bei anderen Programmen: Symbol, Name mit Version und Build, darunter der Stand, rechts die Knöpfe.
  const checked = a.checked_at ? t("checked {when}", { when: ago(a.checked_at, u.server_time) }) : "";
  // "vor 1 Std." endet schon mit einem Punkt.
  const withChecked = (text: string) => { const out = checked ? `${text} · ${checked}` : text; return out.endsWith(".") ? out : `${out}.`; };
  let sub: React.ReactNode;
  if (!u.agent_installed) sub = t("The update helper is not set up on this server. Run sudo ./install.sh on the server once.");
  else if (a.error === "not_connected") sub = t("This server is not connected to its repository yet.");
  else if (a.error === "unreachable") sub = <span className="warn">{t("GitHub could not be reached.")} {a.detail}</span>;
  else if (a.error === "no_upstream") sub = <span className="warn">{t("The branch on the server has no remote branch to update from.")}</span>;
  else if (a.behind) sub = <span className="warn">{withChecked(a.latest && a.latest !== u.version ? t("Version {version} is available", { version: a.latest }) : plural(a.behind, "{n} change is available", "{n} changes are available"))}</span>;
  else if (a.checked_at) sub = withChecked(t("Up to date"));
  else sub = t("Not checked yet.");
  if (u.checking) sub = t("Checking for a new version …");
  if (active) sub = a.latest && a.latest !== u.version ? t("Updating to version {version}.", { version: a.latest }) : t("Update is running.");
  const ready = u.agent_installed && a.error !== "not_connected" && !active;

  const last = u.last;
  const showLast = last && !active && u.server_time - last.finished_at < 7 * 86400;
  const at = STAGES.indexOf(u.stage as (typeof STAGES)[number]);

  return (
    <Section>
      <div className="settings">
        <div className="setting wide">
          <div className="upcard">
            <span className="upicon" aria-hidden="true"><Download size={20} /></span>
            <div className="upmain">
              <div className="uptitle">
                <b>Ophanim</b> <span className="upver">v{u.version}</span>
                {u.build && <span className="upbuild">{t("build {commit}", { commit: u.build.commit })}{u.build.at ? ` · ${buildDay(u.build.at)}` : ""}</span>}
              </div>
              <div className="upsub" aria-live="polite">{sub}</div>
            </div>
            {ready && (
              <span className="row upactions">
                <button type="button" className="btn quiet" disabled={busy || u.checking} onClick={check}>{t("Check for updates")}</button>
                <button type="button" className={`btn ${a.behind > 0 ? "primary" : ""}`} disabled={busy} onClick={start}>{t("Update now")}</button>
              </span>
            )}
          </div>
          {u.agent_installed && a.error === "not_connected" && <small>{t("Connect this server to its repository once, on the server:")}<code className="cmd">{CONNECT}</code></small>}
        </div>

        {a.behind > 0 && !active && a.commits.length > 0 && (
          <div className="setting wide">
            <div>{t("What changes")}
              <ul className="changes">
                {a.commits.slice(0, 6).map((c) => <li key={c.commit}><span>{c.subject}</span><small>{fDate(c.committed_at)}</small></li>)}
              </ul>
              {a.commits.length > 6 && <small>{plural(a.commits.length - 6, "and {n} more change", "and {n} more changes")}</small>}
            </div>
          </div>
        )}

        {(active || restarting) && (
          <div className="setting wide" aria-live="polite">
            <div>
              {restarting ? t("Ophanim is restarting. This page reconnects by itself.") : t("{stage} …", { stage: stageName(u.stage) })}
              {u.started_at && !restarting && <small>{t("Running for {duration}", { duration: fDuration(u.server_time - u.started_at) })}</small>}
              <ol className="upsteps">
                {STAGES.map((s, i) => <li key={s} className={u.stage === "rollback" ? "" : i < at ? "done" : i === at ? "now" : ""}>{stageName(s)}</li>)}
              </ol>
            </div>
          </div>
        )}

        {newer && !active && (
          <Row as="div" label={t("Ophanim {version} is running.", { version: u.version })} hint={t("Reload the page to use the new version.")}>
            <button type="button" className="btn primary" onClick={() => location.reload()}>{t("Reload")}</button>
          </Row>
        )}

        {showLast && !newer && (
          <div className="setting wide">
            <div>
              {last.status === "ok"
                ? t("Updated from {from} to {to}, {when}.", { from: last.from_version, to: last.version, when: `${fDate(last.finished_at)} ${fTime(last.finished_at, false)}` })
                : <span className="line bad">{t("The update on {when} did not work.", { when: `${fDate(last.finished_at)} ${fTime(last.finished_at, false)}` })} {reasonText(last.reason)}</span>}
              {last.status === "error" && <small>
                {last.rolled_back === 1 ? t("Ophanim went back to version {version} and runs as before.", { version: last.from_version })
                  : last.rolled_back === 2 ? <span className="line bad">{t("Version {version} did not start again either. Check the server: docker compose logs app", { version: last.from_version })}</span>
                  : t("Nothing was changed. Ophanim runs version {version}.", { version: last.version })}
              </small>}
              {last.backup && <small>{t("Backup before the update: {name}", { name: last.backup })}</small>}
            </div>
          </div>
        )}

        {u.log.length > 0 && (active || showLast) && (
          <details className="setting wide uplog" open={active || last?.status === "error"}>
            <summary>{t("Log")}</summary>
            <pre>{u.log.slice(active ? -14 : -40).join("\n")}</pre>
          </details>
        )}
      </div>
    </Section>
  );
}
