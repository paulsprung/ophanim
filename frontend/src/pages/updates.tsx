import { Check, ChevronDown, Download, RefreshCw, TriangleAlert } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, fDate, fDay, fDuration, fTime, getTz } from "../api";
import { locale, plural, t } from "../i18n";
import { ask, Row, Section, toast, useBusy, useLoad } from "../ui";

interface Commit { commit: string; committed_at: number; subject: string }
interface Result { finished_at: number; status: "ok" | "error"; reason: string; stage: string; rolled_back: 0 | 1 | 2; from_version: string; version: string; from_commit?: string; commit?: string; backup: string }
export interface UpdateStatus {
  version: string; agent_installed: boolean; running: boolean; pending: boolean; stage: string; started_at: number | null; checking: boolean;
  available: { checked_at: number | null; behind: number; latest: string; commits: Commit[]; error: string; detail: string };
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
  rate_limited: t("Another update ran a few minutes ago. Try again in 10 minutes."),
  unsafe_folder: t("The install folder is not safe for automatic updates. Run sudo ./install.sh once on the server."),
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

/** Was das letzte Update gemacht hat. Gleiche Version heißt nicht gleicher Stand: Dann zählt der Build. */
const lastTitle = (r: Result) => {
  if (r.status === "error") return `${t("The update did not work.")} ${reasonText(r.reason)}`;
  if (r.from_version && r.from_version !== r.version) return t("Updated from {from} to {to}", { from: r.from_version, to: r.version });
  if (r.commit && r.from_commit !== r.commit) return t("Updated to build {commit}", { commit: r.commit.slice(0, 7) });
  return t("Rebuilt version {version}", { version: r.version });
};

const CONNECT = "sudo /opt/ophanim/update.sh --connect https://github.com/OWNER/NAME";

/** Updates per Knopfdruck. update.sh läuft auf dem Server, die Seite zeigt nur, wie weit es ist. */
export default function UpdatesSection() {
  const [fast, setFast] = useState(false);
  const { data: u, error, reload } = useLoad<UpdateStatus>("/system/update", fast ? 2000 : 15000);
  const [busy, run] = useBusy();
  const [logOpen, setLogOpen] = useState<boolean | null>(null);
  const [commitsOpen, setCommitsOpen] = useState(false);
  const loaded = useRef<string | null>(null);
  const active = !!u && (u.running || u.pending);
  // Während eines Updates öfter fragen. Ist die App gerade weg (Neustart), ebenfalls.
  useEffect(() => { setFast(active || (!!error && fast)); }, [active, error]);
  useEffect(() => { if (u && !loaded.current) loaded.current = u.version; }, [u]);
  // Ein neues Update zeigt sein Log wieder von selbst.
  useEffect(() => { if (active) setLogOpen(null); }, [active]);
  if (!u) return null;

  const a = u.available;
  const restarting = !!error && fast;
  const newer = loaded.current && u.version !== loaded.current;
  const check = () => run(async () => { await api("/system/update/check", "POST"); setFast(true); await reload(); setTimeout(() => setFast((f) => f && active), 30000); });
  const start = async () => {
    const what = a.latest && a.latest !== u.version ? t("Updating Ophanim from {from} to {to}.", { from: u.version, to: a.latest }) : t("Updating Ophanim to the latest version.");
    if (!(await ask(t("Update now?"), `${what} ${t("A backup is saved first. Live view and recording pause for about a minute while Ophanim restarts. If the new version does not start, Ophanim goes back to this one.")}`, t("Update now"), "primary"))) return;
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
  // Das Symbol links ist das eine Signal für den Zustand: aktuell, neue Version, läuft, Problem.
  const state = active || restarting ? "busy" : !u.agent_installed || a.error ? "warn" : a.behind ? "new" : a.checked_at ? "ok" : "idle";
  const StateIcon = { busy: RefreshCw, warn: TriangleAlert, new: Download, ok: Check, idle: Download }[state];

  const last = u.last;
  const showLast = last && !active && u.server_time - last.finished_at < 7 * 86400;
  // Das Log bleibt zu, außer während eines Updates und nach einem Fehler.
  const showLog = logOpen ?? (active || last?.status === "error");
  const at = STAGES.indexOf(u.stage as (typeof STAGES)[number]);

  return (
    <Section>
      <div className="settings">
        <div className="setting wide">
          <div className="upcard">
            <span className={`upicon ${state}`} aria-hidden="true"><StateIcon size={20} /></span>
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
          {u.agent_installed && a.error === "not_connected" && <small>{t("Run this once on the server to connect it to its repository:")}<code className="cmd">{CONNECT}</code></small>}
        </div>

        {/* Commit-Betreffs sind für Entwickler geschrieben, oft auf Englisch. Vorn stehen nur Anzahl und Versionen, die Liste auf Wunsch. */}
        {a.behind > 0 && !active && (
          <div className="setting wide">
            <div className="upchanges">
              <div className="upchanges-text">
                <span className="changes-label">{t("What changes")}</span>
                <span>{a.latest && a.latest !== u.version
                  ? plural(a.behind, "{n} change, from version {from} to {to}.", "{n} changes, from version {from} to {to}.", { from: u.version, to: a.latest })
                  : plural(a.behind, "{n} change since this build.", "{n} changes since this build.")}</span>
              </div>
              {a.commits.length > 0 && (
                <button type="button" className="btn quiet uplog-toggle" aria-expanded={commitsOpen} aria-controls="upcommits" onClick={() => setCommitsOpen(!commitsOpen)}>
                  {commitsOpen ? t("Hide commits") : t("Show commits")}<ChevronDown size={16} />
                </button>
              )}
            </div>
            {commitsOpen && (
              <div id="upcommits">
                <ul className="changes">
                  {a.commits.slice(0, 20).map((c) => <li key={c.commit}><span><code className="upcommit">{c.commit.slice(0, 7)}</code> {c.subject}</span><small>{fDay(c.committed_at)}</small></li>)}
                </ul>
                {a.commits.length > 20 && <small>{plural(a.commits.length - 20, "and {n} more change", "and {n} more changes")}</small>}
              </div>
            )}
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
            <div className={`uplast ${last.status === "ok" ? "ok" : "bad"}`}>
              <span className="uplast-mark" aria-hidden="true">{last.status === "ok" ? <Check size={16} /> : <TriangleAlert size={16} />}</span>
              <div className="uplast-text">
                <span>{lastTitle(last)}</span>
                {last.status === "error" && <small>
                  {last.rolled_back === 1 ? t("Ophanim went back to version {version} and runs as before.", { version: last.from_version })
                    : last.rolled_back === 2 ? <span className="line bad">{t("Version {version} did not start again either. Check the server: docker compose logs app", { version: last.from_version })}</span>
                    : t("Nothing was changed. Ophanim runs version {version}.", { version: last.version })}
                </small>}
                <small>{[`${fDate(last.finished_at)} ${fTime(last.finished_at, false)}`, last.backup && t("backup {name}", { name: last.backup })].filter(Boolean).join(" · ")}</small>
              </div>
              {u.log.length > 0 && (
                <button type="button" className="btn quiet uplog-toggle" aria-expanded={showLog} aria-controls="uplog" onClick={() => setLogOpen(!showLog)}>
                  {showLog ? t("Hide log") : t("Show log")}<ChevronDown size={16} />
                </button>
              )}
            </div>
          </div>
        )}

        {u.log.length > 0 && showLog && (active || showLast) && (
          <div className="setting wide">
            <pre id="uplog" className="uplog">{u.log.slice(active ? -14 : -40).join("\n")}</pre>
          </div>
        )}
      </div>
    </Section>
  );
}
