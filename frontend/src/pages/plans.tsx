import { ImagePlus, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, DEMO, upload, type Camera, type Ev } from "../api";
import { useApp } from "../app";
import { Img } from "../media";
import { ask, Dialog, Empty, Field, Range, toast, toastError, useBusy, useLoad } from "../ui";
import { Select, FileDrop } from "../fields";
import { t } from "../i18n";

export interface Marker { camera_id: number; x: number; y: number; angle: number; spread: number; reach: number }
export interface Plan { id: number; name: string; markers: Marker[]; v: string }

/** Sichtkegel in Bildpunkten des Plans. */
function cone(m: Marker, w: number, h: number) {
  const r = m.reach * w, cx = m.x * w, cy = m.y * h, a = ((m.angle - m.spread / 2) * Math.PI) / 180, b = ((m.angle + m.spread / 2) * Math.PI) / 180;
  if (m.spread >= 359) return `M${cx - r} ${cy} a${r} ${r} 0 1 0 ${2 * r} 0 a${r} ${r} 0 1 0 ${-2 * r} 0`;
  return `M${cx} ${cy} L${cx + r * Math.cos(a)} ${cy + r * Math.sin(a)} A${r} ${r} 0 ${m.spread > 180 ? 1 : 0} 1 ${cx + r * Math.cos(b)} ${cy + r * Math.sin(b)} Z`;
}

export function PlanView({ plan, cams, hot = [], onPick, onMove, selected }: { plan: Plan; cams: Camera[]; hot?: Ev[]; onPick: (cam: number) => void; onMove?: (cam: number, x: number, y: number) => void; selected?: number }) {
  const box = useRef<HTMLDivElement>(null);
  const [ar, setAr] = useState(0.6);
  const [drag, setDrag] = useState<number | null>(null);
  const W = 1000, H = W * ar;
  useEffect(() => {
    const el = box.current?.querySelector("img");
    const on = () => el && el.naturalWidth && setAr(el.naturalHeight / el.naturalWidth);
    const t = setInterval(on, 300);
    on();
    return () => clearInterval(t);
  }, [plan.id]);
  return (
    <div className="plan" ref={box}>
      <Img path={`/plans/${plan.id}/image?v=${plan.v}`} alt={plan.name} draggable={false} />
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none"
        onPointerMove={(e) => { if (drag === null || !onMove) return; const r = e.currentTarget.getBoundingClientRect(); onMove(drag, Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))); }}
        onPointerUp={() => setDrag(null)} onPointerLeave={() => setDrag(null)}>
        {plan.markers.map((m) => {
          const c = cams.find((x) => x.id === m.camera_id);
          if (!c) return null;
          const on = hot.some((e) => e.camera_id === c.id), fill = !c.status.online ? "var(--red)" : on ? "var(--ev-person)" : "var(--beryl)";
          return (
            <g key={m.camera_id} className="cam" role="button" tabIndex={0} aria-label={c.name} onClick={() => onPick(c.id)} onKeyDown={(e) => e.key === "Enter" && onPick(c.id)} onPointerDown={() => onMove && setDrag(c.id)}>
              <path d={cone(m, W, H)} fill={fill} fillOpacity={selected === c.id ? 0.55 : on ? 0.5 : 0.28} stroke={fill} strokeWidth={selected === c.id ? 2.5 : 1} />
              {/* Ereignis oder Ausfall: Die Kamera ruft leise, damit man sie auf dem Plan sofort findet. */}
              {(on || !c.status.online) && <circle className="halo" cx={m.x * W} cy={m.y * H} r="13" fill="none" stroke={fill} strokeWidth="3" />}
              <circle cx={m.x * W} cy={m.y * H} r="13" fill="var(--panel)" stroke={fill} strokeWidth="3" /><circle cx={m.x * W} cy={m.y * H} r="5" fill={fill} />
              <text x={m.x * W} y={m.y * H + 34} textAnchor="middle" fontSize="19" fontWeight="650" fill="var(--ink)" stroke="var(--panel)" strokeWidth="6" paintOrder="stroke">{c.name}</text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

export default function PlansPage() {
  const { cams } = useApp();
  const { data, reload } = useLoad<Plan[]>("/plans");
  const [cur, setCur] = useState(0);
  const [p, setP] = useState<Plan | null>(null);
  const [sel, setSel] = useState<number | undefined>();
  const [add, setAdd] = useState(false);
  const [name, setName] = useState("");
  const [busy, run] = useBusy();
  useEffect(() => { if (data) setP(data[Math.min(cur, data.length - 1)] ?? null); }, [data, cur]);
  const patch = (cam: number, v: Partial<Marker>) => setP((x) => x && { ...x, markers: x.markers.map((m) => (m.camera_id === cam ? { ...m, ...v } : m)) });
  const m = p?.markers.find((x) => x.camera_id === sel);
  const free = cams.filter((c) => !p?.markers.some((x) => x.camera_id === c.id));
  const create = (f: File) => run(async () => { await upload(`/plans?name=${encodeURIComponent(name || f.name.replace(/\.\w+$/, ""))}`, f); await reload(); setAdd(false); setName(""); setCur(data?.length ?? 0); toast(t("Plan added. Now place the cameras.")); });
  return (
    <div className="page-in">
      <div className="page-head"><h1>{t("Site plans")}</h1><button className="btn primary" onClick={() => setAdd(true)}><ImagePlus size={18} />{t("Add plan")}</button></div>
      {data && !data.length && <Empty title={t("No site plans yet")}><p>{t("Upload a floor plan and place cameras on it.")}</p><button className="btn primary" onClick={() => setAdd(true)}><ImagePlus size={18} />{t("Add first plan")}</button></Empty>}
      {p && <>
        {data!.length > 1 && <div className="seg" style={{ justifySelf: "start" }}>{data!.map((x, i) => <button key={x.id} aria-pressed={x.id === p.id} onClick={() => setCur(i)}>{x.name}</button>)}</div>}
        <PlanView plan={p} cams={cams} selected={sel} onPick={setSel} onMove={(c, x, y) => patch(c, { x, y })} />
        <div className="cols">
          <Field label={t("Plan name")}><input id="plan-name" className="input" value={p.name} onChange={(e) => setP({ ...p, name: e.target.value })} /></Field>
          {!!free.length && <Field label={t("Place camera")}><Select id="plan-add" label={t("Place camera")} value={null} placeholder={t("Choose camera")} onChange={(id) => { setP({ ...p, markers: [...p.markers, { camera_id: id, x: 0.5, y: 0.5, angle: 0, spread: 80, reach: 0.18 }] }); setSel(id); }} options={free.map((c) => ({ value: c.id, label: c.name }))} /></Field>}
        </div>
        {m && <div className="subbox"><div className="row between"><b>{cams.find((c) => c.id === sel)?.name}</b><button className="btn quiet" onClick={() => { setP({ ...p, markers: p.markers.filter((x) => x !== m) }); setSel(undefined); }}>{t("Remove from plan")}</button></div>
          <div className="cols"><Field label={t("Direction")}><Range value={m.angle} min={-180} max={180} unit="°" live onCommit={(v) => patch(m.camera_id, { angle: v })} /></Field><Field label={t("Field of view")}><Range value={m.spread} min={10} max={360} unit="°" live onCommit={(v) => patch(m.camera_id, { spread: v })} /></Field><Field label={t("Range")}><Range value={Math.round(m.reach * 100)} min={3} max={80} live onCommit={(v) => patch(m.camera_id, { reach: v / 100 })} /></Field></div></div>}
        <div className="row between">
          <button className="btn primary" disabled={busy} onClick={() => run(async () => { await api(`/plans/${p.id}`, "PUT", { name: p.name, markers: p.markers }); await reload(); toast(t("Plan saved.")); })}>{t("Save plan")}</button>
          <button className="btn danger" onClick={async () => (await ask(t("Delete plan?"), t("“{name}” will be deleted. The cameras are not affected.", { name: p.name }), t("Delete plan"))) && run(async () => { await api(`/plans/${p.id}`, "DELETE"); setCur(0); setSel(undefined); await reload(); })}><Trash2 size={17} />{t("Delete plan")}</button>
        </div>
      </>}
      {add && <Dialog title={t("Add plan")} onClose={() => setAdd(false)}>
        <Field label={t("Name")}><input id="plan-new" className="input" value={name} maxLength={120} onChange={(e) => setName(e.target.value)} /></Field>
        <div className="field"><span>{t("Image")}</span><FileDrop accept="image/png,image/jpeg" hint={t("PNG or JPEG, up to 12 MB.")} disabled={busy} onFile={(f) => { if (DEMO) { toastError(new Error(t("Plans cannot be uploaded in the demo."))); return; } create(f); }} /></div>
      </Dialog>}
    </div>
  );
}
