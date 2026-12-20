import { Link } from "react-router-dom";
import { Copy, Download, Trash2 } from "lucide-react";
import { useState } from "react";
import { api, apiPath, fBytes, fDateTime, fDuration, fromLocalInput, toLocalInput, type Camera, type ExportRow } from "../api";
import { useApp, useMessages } from "../app";
import { t } from "../i18n";
import { Download as DownloadLink } from "../media";
import { ask, Check, Dialog, Empty, Field, toast, useBusy, useLoad, Section } from "../ui";
import { DateTime } from "../fields";

export function ExportDialog({ cam, range, onRange, onClose }: { cam: Camera; range: [number, number]; onRange: (r: [number, number]) => void; onClose: () => void }) {
  const { me } = useApp();
  const [convert, setConvert] = useState(false), [audio, setAudio] = useState(false), [reason, setReason] = useState("");
  const [busy, run] = useBusy();
  const len = range[1] - range[0];
  return (
    <Dialog title={t("Export: {name}", { name: cam.name })} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); run(async () => {
        const r = await api("/exports", "POST", { camera_id: cam.id, start: range[0], end: range[1], convert, audio, reason });
        toast(r.status === "pending" ? t("Export requested. Someone else needs to approve it.") : t("Creating the export. You can find it under Exports."));
        onClose();
      }); }}>
        <div className="cols">
          <Field label={t("From")}><DateTime label={t("From")} seconds value={toLocalInput(range[0])} onChange={(v) => v && onRange([fromLocalInput(v), range[1]])} /></Field>
          <Field label={t("To")}><DateTime label={t("To")} seconds value={toLocalInput(range[1])} onChange={(v) => v && onRange([range[0], fromLocalInput(v)])} /></Field>
        </div>
        <p className="muted">{len > 0 ? t("Length {duration}", { duration: fDuration(len) }) : t("The end is before the start.")}</p>
        <Check checked={convert} onChange={setConvert} label={t("Convert to H.264")} hint={t("Plays everywhere, takes longer.")} />
        {cam.has_audio && cam.permissions.includes("audio") && <Check checked={audio} onChange={setAudio} label={t("Include audio")} />}
        <Field label={me.four_eyes_export ? t("Reason") : t("Reason (optional)")} hint={t("Recorded in the audit log.")}><textarea className="input" required={me.four_eyes_export} minLength={me.four_eyes_export ? 5 : 0} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
        <div className="dlg-foot"><button type="button" className="btn" onClick={onClose}>{t("Cancel")}</button><button className="btn primary" disabled={busy || len <= 0}>{me.four_eyes_export ? t("Request export") : t("Create export")}</button></div>
      </form>
    </Dialog>
  );
}

const STATUS: Record<string, [string, string]> = {
  pending: [t("Awaiting approval"), "yellow"], queued: [t("Queued"), ""], running: [t("In progress"), "blue"], done: [t("Done"), "green"], failed: [t("Failed"), "red"], rejected: [t("Rejected"), "red"],
};

const copySum = (sum: string) => navigator.clipboard.writeText(sum).then(() => toast(t("Checksum copied."))).catch(() => toast(t("Copying is not allowed here. Select the text by hand.")));

export default function ExportsPage() {
  const { me, canAny } = useApp();
  // Wer nichts exportieren darf, kommt nur über eine Benachrichtigung zu eigenen, älteren Exporten hierher.
  const mayExport = canAny("export");
  const { data, reload } = useLoad<ExportRow[]>("/exports", 5000);
  const [busy, run] = useBusy();
  useMessages((m) => { if (m.type === "export") reload(); });
  const decide = (id: number, approve: boolean) => run(async () => { await api(apiPath`/exports/${id}/decide`, "POST", { approve }); toast(approve ? t("Export approved.") : t("Export rejected.")); reload(); });
  return (
    <div className="page-in">
      <div className="page-head"><h1>{t("Exports")}</h1></div>
      {me.four_eyes_export && (mayExport || canAny("approve")) && <div className="note">{t("Exports need approval from a second person.")}</div>}
      <Section flush>
      {data && !data.length && (mayExport
        ? <Empty title={t("No exports yet")}><p>{t("In the live view, choose Export clip at the bottom.")}</p><Link className="btn" to="/live">{t("Go to live view")}</Link></Empty>
        : <Empty title={t("No exports for you")}><p>{t("You may not export clips from any camera. An administrator can give you that right.")}</p></Empty>)}
      {!!data?.length && (
        <div className="scroll-x"><table className="list exports">
          <thead><tr><th>{t("Recording")}</th><th className="opt">{t("Requested")}</th><th>{t("Status")}</th><th /></tr></thead>
          <tbody>{data.map((e) => (
            <tr key={e.id}>
              <td><b>{e.camera_name}</b><div className="num small"><span className="nowrap">{fDateTime(e.start)}</span>, <span className="nowrap">{fDuration(e.end - e.start)}</span></div>{e.reason && <div className="muted small">{e.reason}</div>}</td>
              <td className="opt small"><span title={e.requested_by}>{e.requested_by_display || e.requested_by}</span><div className="muted num nowrap">{fDateTime(e.created_at)}</div></td>
              <td><span className={`tag ${STATUS[e.status]?.[1]}`}>{STATUS[e.status]?.[0]}</span>{e.approved_by && <div className="small muted" title={e.approved_by}>{t("by {name}", { name: e.approved_by_display || e.approved_by })}</div>}{e.error && <div className="small danger-text">{e.error}</div>}{e.sha256 && <div className="small muted sha" title={`${t("File checksum")}: SHA-256 ${e.sha256}`}><span>SHA-256 {e.sha256.slice(0, 12)}…</span><button type="button" className="btn quiet icon" aria-label={t("Copy checksum")} title={t("Copy checksum")} onClick={() => copySum(e.sha256!)}><Copy size={14} /></button></div>}</td>
              <td className="acts"><div className="row" style={{ justifyContent: "flex-end" }}>
                {e.can_approve && <><button className="btn primary" disabled={busy} onClick={() => decide(e.id, true)}>{t("Approve")}</button><button className="btn" disabled={busy} onClick={() => decide(e.id, false)}>{t("Reject")}</button></>}
                {e.status === "done" && (e.mine || me.role === "admin") && <DownloadLink className="btn" path={apiPath`/exports/${e.id}/file`}><Download size={17} />{t("Download ({size})", { size: fBytes(e.size) })}</DownloadLink>}
                {(e.mine || me.role === "admin") && e.status !== "running" && <button className="btn quiet icon" aria-label={t("Delete export")} title={t("Delete export")} onClick={async () => (await ask(t("Delete export?"), t("This deletes the file from the server. The recording itself is kept until its retention period ends."), t("Delete export"))) && run(async () => { await api(apiPath`/exports/${e.id}`, "DELETE"); toast(t("Export deleted.")); reload(); })}><Trash2 size={17} /></button>}
              </div></td>
            </tr>))}</tbody>
        </table></div>
      )}
      </Section>
    </div>
  );
}
