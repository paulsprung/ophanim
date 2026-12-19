import { ChevronLeft, ChevronRight, MonitorPlay } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, apiPath, fDate, fTime, type TimelineData } from "../api";
import { useApp, useMessages } from "../app";
import { useArming } from "../arm";
import { t, plural } from "../i18n";
import { Img } from "../media";
import { Empty, Seg, useLoad } from "../ui";
import { DayWheel, dayStartOf } from "../wheels";
import { PLAN_COLORS, PlanView, type Plan } from "./plans";

interface Overview {
  armed: boolean;
  cameras: { id: number; name: string; enabled: boolean; online: boolean; problems: string[]; coverage_24h: number | null }[];
  storage?: { total: number; used: number; percent: number; recordings: number; daily_estimate: number; needed_for_retention: number; fits: boolean };
  findings?: { severity: "high" | "medium" | "low"; text: string; where: string }[];
}

export function HomePage() {
  const { me, cams, active, canAny } = useApp();
  const nav = useNavigate();
  const { data: ov, reload } = useLoad<Overview>("/overview", 15000);
  const { data: plans } = useLoad<Plan[]>("/plans");
  const [now, setNow] = useState(Date.now() / 1000);
  const [day, setDay] = useState(0); // Tage zurück
  const [tl, setTl] = useState<TimelineData>({});
  const [plan, setPlan] = useState(0);
  const [view, setView] = useState<"day" | "plan">("day");
  useEffect(() => { const t = setInterval(() => setNow(Date.now() / 1000), 1000); return () => clearInterval(t); }, []);
  const start = dayStartOf(now - day * 86400);
  const rows = useMemo(() => cams.filter((c) => c.enabled && c.permissions.includes("playback")), [cams]);
  const key = rows.map((c) => c.id).join(",");
  const load = () => key && api<TimelineData>(apiPath`/timeline?start=${start}&end=${start + 86400}&cameras=${key}`).then(setTl).catch(() => {});
  useEffect(() => { load(); const t = setInterval(load, 30000); return () => clearInterval(t); }, [key, start]);
  useMessages((m) => { if (m.type === "event_start" || m.type === "event_end") setTimeout(load, 400); if (m.type === "camera" || m.type === "armed") reload(); });
  const arming = useArming(ov?.armed, reload);
  // Was in den letzten sieben Tagen niemand quittiert hat. Der Server zählt nicht, deshalb höchstens 200 holen.
  const weekAgo = useMemo(() => Math.floor(Date.now() / 1000) - 7 * 86400, []);
  const { data: openEv, reload: reloadOpen } = useLoad<unknown[]>(canAny("review") ? `/events?unreviewed=true&limit=200&start=${weekAgo}` : null, 60000);
  useMessages((m) => { if (m.type === "event_update" || m.type === "event_deleted" || m.type === "event_end") reloadOpen(); });
  // Wer schalten darf, schaltet hier mit einem Klick. Alle anderen sehen nur den Zustand.
  const armState = ov && (arming.can
    ? <button type="button" className="armed" aria-pressed={arming.armed} title={arming.bySchedule ? undefined : arming.armed ? t("Disarm the system") : t("Arm the system")} onClick={arming.toggle}><i className={`lamp ${arming.armed ? "ok" : ""}`} />{arming.label}</button>
    : <span className="armed"><i className={`lamp ${arming.armed ? "ok" : ""}`} />{arming.label}</span>);

  const count = (l: string) => Object.values(tl).reduce((n, d) => n + d.events.filter((e) => e.label === l && e.start >= start && e.start < start + 86400).length, 0);
  const open = (k: number, t?: number) => nav(`/live?k=${k}${t ? `&t=${Math.floor(t)}` : ""}`);
  const showPlan = view === "plan" && !!plans?.length;

  if (!cams.length)
    return <div className="page-in"><Empty title={me.role === "admin" ? t("No cameras yet") : t("No camera access")}>{me.role === "admin" ? <><p>{t("You need the camera's IP address and password.")}</p><Link className="btn primary" to="/admin/cameras/new">{t("Add camera")}</Link></> : <p>{t("An administrator needs to give you access to a camera group.")}</p>}</Empty></div>;

  return (
    <div className={`page-in ${rows.length ? "home-page" : ""}`} style={{ maxWidth: 1040 }}>
      <div className="page-head">
        <h1>{me.org_name || t("Overview")}</h1>
        <div className="row home-tools">{!!plans?.length && <Seg label={t("View mode")} value={view} options={[{ value: "day", label: t("Day") }, { value: "plan", label: t("Site plan") }]} onChange={setView} />}<Link className="btn primary desk-only" to="/live"><MonitorPlay size={18} />{t("Open live view")}</Link></div>
      </div>
      {rows.length > 0 && <div className="home">
        {showPlan ? <div className="home-ring">
          {plans!.length > 1 && <div className="row" style={{ justifyContent: "center" }}><div className="seg">{plans!.map((p, i) => <button key={p.id} aria-pressed={i === plan} onClick={() => setPlan(i)}>{p.name}</button>)}</div></div>}
          {/* Die Legende hängt direkt unter dem Plan, nicht unten an der Seite. */}
          <div className="planslot"><div className="planfit">
            <PlanView plan={plans![Math.min(plan, plans!.length - 1)]} cams={cams} hot={active} onPick={(id) => open(id)} />
            <div className="legend-row">
              <span><i className="dot" style={{ "--c": PLAN_COLORS.ok } as React.CSSProperties} />{t("running")}</span>
              <span><i className="dot" style={{ "--c": PLAN_COLORS.event } as React.CSSProperties} />{t("event in progress")}</span>
              <span><i className="dot" style={{ "--c": PLAN_COLORS.offline } as React.CSSProperties} />{t("offline")}</span>
              {armState}
            </div>
          </div></div>
        </div> :         <div className="home-ring">
          <div className="row" style={{ justifyContent: "center" }}>
            <button className="btn quiet icon" aria-label={t("Previous day")} onClick={() => setDay(day + 1)}><ChevronLeft size={20} /></button>
            <b style={{ minWidth: 150, textAlign: "center", fontWeight: 600 }}>{day === 0 ? t("Today") : day === 1 ? t("Yesterday") : fDate(start + 43200)}</b>
            <button className="btn quiet icon" aria-label={t("Next day")} disabled={!day} onClick={() => setDay(day - 1)}><ChevronRight size={20} /></button>
          </div>
          <div className="wheelslot">
            <DayWheel cams={rows} data={tl} dayStart={start} now={now} onPick={(k, t) => open(k, t)}>
              <b className="num">{day === 0 ? fTime(now, false) : Object.values(tl).reduce((n, d) => n + d.events.length, 0)}</b>
              <span className="muted">{day === 0 ? (active.length ? plural(active.length, "{n} event in progress", "{n} events in progress") : t("All quiet")) : t("Events")}</span>
              {day === 0 && armState}
            </DayWheel>
          </div>
          <div className="legend-row">
            <span><i className="bar" />{t("recorded")}</span>
            {([["person", t("People")], ["vehicle", t("Vehicles")], ["animal", t("Animals")]] as const).filter(([l]) => l === "person" || count(l) > 0).map(([l, n]) => <span key={l}><i className="dot" style={{ "--c": `var(--ev-${l})` } as React.CSSProperties} />{n} <b className="num" style={{ color: "var(--ink)", fontWeight: 600 }}>{count(l)}</b></span>)}
          </div>
          {!!openEv?.length && <p className="small" style={{ textAlign: "center" }}><Link to="/search?open=1&when=week">{plural(openEv.length >= 200 ? 200 : openEv.length, "{n} event not yet acknowledged", "{n} events not yet acknowledged")}{openEv.length >= 200 ? "+" : ""}</Link></p>}
          {rows.length > 1 && <p className="muted small" style={{ textAlign: "center" }}>{t("From the outer ring inward: {names}.", { names: rows.slice(0, 8).map((c) => c.name).join(", ") })}{rows.length > 8 && ` ${t("You can find {n} more in Search.", { n: rows.length - 8 })}`}</p>}
        </div>}
      </div>}
      {!rows.length && <div className="cards">{cams.map((c) => <Link key={c.id} className="card" to={`/live?k=${c.id}`}><div className="pic"><Img path={apiPath`/cameras/${c.id}/snapshot.jpg`} alt="" /></div><b>{c.name}</b></Link>)}</div>}
    </div>
  );
}
