import { Link } from "react-router-dom";
import { Download, Trash2 } from "lucide-react";
import { useState } from "react";
import { api, fBytes, fDateTime, fDuration, fromLocalInput, toLocalInput, type Camera, type ExportRow } from "../api";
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
  pending: [t("Awaiting approval"), "yellow"], queued: [t("Queued"), ""], running: [t("In progress"), "blue"], done: [t("Done"), ""], failed: [t("Failed"), "red"], rejected: [t("Rejected"), "red"],
};

export default function ExportsPage() {
  const { me } = useApp();
  const { data, reload } = useLoad<ExportRow[]>("/exports", 5000);
  const [busy, run] = useBusy();
  useMessages((m) => { if (m.type === "export") reload(); });
  const decide = (id: number, approve: boolean) => run(async () => { await api(`/exports/${id}/decide`, "POST", { approve }); toast(approve ? t("Export approved.") : t("Export rejected.")); reload(); });
  return (
    <div className="page-in">
      <div className="page-head"><h1>{t("Exports")}</h1></div>
      {me.four_eyes_export && <div className="note">{t("Exports need approval from a second person.")}</div>}
      <Section flush>
      {data && !data.length && <Empty title={t("No exports yet")}><p>{t("Open a camera in live view and choose Export clip in the “…” menu at the bottom.")}</p><Link className="btn" to="/live">{t("Go to live view")}</Link></Empty>}
      {!!data?.length && (
        <div className="scroll-x"><table className="list">
          <thead><tr><th>{t("Recording")}</th><th className="opt">{t("Requested")}</th><th>{t("Status")}</th><th /></tr></thead>
          <tbody>{data.map((e) => (
            <tr key={e.id}>
              <td><b>{e.camera_name}</b><div className="num small">{fDateTime(e.start)}, {fDuration(e.end - e.start)}</div>{e.reason && <div className="muted small">{e.reason}</div>}</td>
              <td className="opt small">{e.requested_by}<div className="muted num">{fDateTime(e.created_at)}</div></td>
              <td><span className={`tag ${STATUS[e.status]?.[1]}`}>{STATUS[e.status]?.[0]}</span>{e.approved_by && <div className="small muted">{t("by {name}", { name: e.approved_by })}</div>}{e.error && <div className="small danger-text">{e.error}</div>}{e.sha256 && <div className="small muted" style={{ overflowWrap: "anywhere", maxWidth: 330 }} title={t("File checksum")}>SHA-256 {e.sha256}</div>}</td>
              <td><div className="row" style={{ justifyContent: "flex-end" }}>
                {e.can_approve && <><button className="btn primary" disabled={busy} onClick={() => decide(e.id, true)}>{t("Approve")}</button><button className="btn" disabled={busy} onClick={() => decide(e.id, false)}>{t("Reject")}</button></>}
                {e.status === "done" && (e.mine || me.role === "admin") && <DownloadLink className="btn" path={`/exports/${e.id}/file`}><Download size={17} />{fBytes(e.size)}</DownloadLink>}
                {(e.mine || me.role === "admin") && e.status !== "running" && <button className="btn quiet icon" aria-label={t("Delete export")} onClick={async () => (await ask(t("Delete export?"), t("This deletes the file from the server. The recording itself is kept until its retention period ends."), t("Delete export"))) && run(async () => { await api(`/exports/${e.id}`, "DELETE"); reload(); })}><Trash2 size={17} /></button>}
              </div></td>
            </tr>))}</tbody>
        </table></div>
      )}
      </Section>
    </div>
  );
}
