import { ExternalLink } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, fDate, fDuration, fTime } from "../api";
import { plural, t } from "../i18n";
import { ask, Row, Section, toast, useBusy, useLoad } from "../ui";

interface Commit { commit: string; committed_at: number; subject: string }
interface Result { finished_at: number; status: "ok" | "error"; reason: string; stage: string; rolled_back: 0 | 1 | 2; from_version: string; version: string; backup: string }
export interface UpdateStatus {
  version: string; agent_installed: boolean; running: boolean; pending: boolean; stage: string; started_at: number | null; checking: boolean;
  available: { checked_at: number | null; behind: number; latest: string; commits: Commit[]; repo: string; error: string; detail: string };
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

  let hint: React.ReactNode;
  if (!u.agent_installed) hint = t("The update helper is not set up on this server. Run sudo ./install.sh on the server once.");
  else if (a.error === "not_connected") hint = <>{t("Connect this server to its repository once, on the server:")}<code className="cmd">{CONNECT}</code></>;
  else if (a.error === "unreachable") hint = <span className="line warn">{t("GitHub could not be reached.")} {a.detail}</span>;
  else if (a.error === "no_upstream") hint = <span className="line warn">{t("The branch on the server has no remote branch to update from.")}</span>;
  else if (a.behind) hint = <span className="line warn">{a.latest && a.latest !== u.version ? t("Version {version} is available.", { version: a.latest }) : plural(a.behind, "{n} change is available.", "{n} changes are available.")}</span>;
  else if (a.checked_at) hint = t("Up to date. Checked {when}.", { when: `${fDate(a.checked_at)} ${fTime(a.checked_at, false)}` });
  else hint = t("Not checked yet.");
  if (u.checking) hint = t("Checking for a new version …");
  if (active) hint = a.latest && a.latest !== u.version ? t("Updating to version {version}.", { version: a.latest }) : t("Update is running.");

  const last = u.last;
  const showLast = last && !active && u.server_time - last.finished_at < 7 * 86400;
  const at = STAGES.indexOf(u.stage as (typeof STAGES)[number]);

  return (
    <Section title={t("Updates")}>
      <div className="settings">
        <Row as="div" label={t("Version {version}", { version: u.version })} hint={hint}>
          <span className="row btnrow">
            {u.agent_installed && a.error !== "not_connected" && !active && <button type="button" className="btn quiet" disabled={busy || u.checking} onClick={check}>{t("Check now")}</button>}
            {a.repo && <a className="btn quiet" href={a.repo} target="_blank" rel="noopener noreferrer"><ExternalLink size={16} />GitHub</a>}
            {u.agent_installed && a.behind > 0 && !active && <button type="button" className="btn primary" disabled={busy} onClick={start}>{t("Update now")}</button>}
          </span>
        </Row>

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
