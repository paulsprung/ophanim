import { ArrowLeft, Keyboard, BookmarkPlus, CalendarDays, Camera as CamIcon, Check as CheckIcon, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, LayoutGrid, Maximize, MoreHorizontal, Mic, PanelLeft, PanelRight, Pause, Play, Plus, Scissors, Shield, ShieldOff, Trash2, Volume2, VolumeX } from "lucide-react";
import { useArming } from "../arm";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, apiPath, DEMO, evColor, evTitle, fDate, fromLocalInput, fTime, labelName, store, toLocalInput, type Camera, type Ev, type Group, type Layout, type TimelineData } from "../api";
import { useApp, useMessages } from "../app";
import { locale, t } from "../i18n";
import { Download } from "../media";
import { canHevc, LivePlayer, mainIsH264, PlaybackPlayer, PlayClock, Talk, type Quality } from "../player";
import { Timeline } from "../timeline";
import { ask, Check, Dialog, Empty, Field, Seg, toast, useBusy, useLoad } from "../ui";
import { DateTime, Select, usePop } from "../fields";
import { Console } from "./console";
import { Hit, kindInk } from "./events";
import { ExportDialog } from "./exports";

const SPANS = [{ value: 600, label: "10 min" }, { value: 3600, label: "1 h" }, { value: 21600, label: "6 h" }, { value: 86400, label: "24 h" }];
const nowS = () => Date.now() / 1000;
/** Spaltenzahl, bei der n 16:9-Bilder auf der Fläche am größten werden. */
function bestCols(n: number, w: number, h: number) {
  let best = 1, size = 0;
  for (let c = 1; c <= n; c++) {
    const width = Math.min(w / c, ((h / Math.ceil(n / c)) * 16) / 9);
    if (width > size + 1) { best = c; size = width; }
  }
  return best;
}

export function Desk() {
  const { me, cams, can, canAny, active } = useApp();
  const [params, setParams] = useSearchParams();
  const root = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<string>(() => store.get("view") || "all");
  const [single, setSingle] = useState<number | null>(null);
  const [live, setLive] = useState(true);
  const [span, setSpan] = useState(3600);
  const [playing, setPlaying] = useState(true);
  const [rate, setRate] = useState(1);
  const [hd, setHd] = useState(false);
  const [sound, setSound] = useState(false);
  const wide = window.innerWidth > 1000;
  const [tree, setTree] = useState(wide), [side, setSide] = useState(wide);
  const [edit, setEdit] = useState<Layout | "new" | null>(null);
  const [sel, setSel] = useState<[number, number] | null>(null);
  const [exportCam, setExportCam] = useState<Camera | null>(null);
  const [mark, setMark] = useState<{ cam: Camera; t: number } | null>(null);
  const [keys, setKeys] = useState(false);
  const clock = useRef(new PlayClock()).current;
  const [seekTick, setSeekTick] = useState(0);
  const { data: groups } = useLoad<Group[]>("/groups");
  // Ob die Anlage wirklich scharf ist, auch laut Zeitplan, steht nur in der Übersicht.
  const { data: sys, reload: reloadSys } = useLoad<{ armed: boolean }>(canAny("arm") ? "/overview" : null, 60000);
  const arming = useArming(sys?.armed, reloadSys);

  const usable = useMemo(() => cams.filter((c) => c.enabled && c.permissions.includes("live")), [cams]);
  const layout: Layout | undefined = view.startsWith("l:") ? me.layouts.find((l) => l.name === view.slice(2)) : undefined;
  const shown = useMemo(() => {
    if (single) return usable.filter((c) => c.id === single);
    if (layout) return layout.cameras.map((id) => usable.find((c) => c.id === id)).filter(Boolean) as Camera[];
    if (view.startsWith("g:")) return usable.filter((c) => c.group_ids.includes(+view.slice(2)));
    return usable;
  }, [usable, single, layout, view]);
  useEffect(() => store.set("view", view), [view]);
  // Bei nur einer Kamera gibt es nichts auszuwählen: gleich groß zeigen, Liste zu.
  const solo = usable.length === 1;
  useEffect(() => { if (solo) { setSingle(usable[0].id); setTree(false); } }, [solo]);
  const [panel, setPanel] = useState<"console" | "feed">("console");

  // ------------------------------------------------ Position
  const time = useCallback(() => (live ? nowS() : clock.now()), [live]);
  const canPlay = shown.some((c) => c.permissions.includes("playback"));
  const seek = useCallback((t: number) => {
    if (t > nowS() - 12) { setLive(true); return; }
    clock.seek(t);
    clock.setPlaying(true);
    setPlaying(true);
    setLive(false);
    setSeekTick((n) => n + 1);
  }, []);
  const goLive = () => { setLive(true); setSel(null); setExportCam(null); };
  const togglePlay = () => { if (live) { clock.seek(nowS() - 15); clock.setPlaying(false); setPlaying(false); setLive(false); } else { clock.setPlaying(!playing); setPlaying(!playing); } };

  // Aus Übersicht, Suche und Benachrichtigungen: ?k=Kamera&t=Zeit
  useEffect(() => {
    const k = +(params.get("k") || 0), t = +(params.get("t") || 0);
    if (!k && !t) return;
    if (k && usable.some((c) => c.id === k)) setSingle(k);
    if (t && can(k, "playback")) seek(t - 4);
    setParams({}, { replace: true });
  }, [params, usable.length]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement;
      if (el.closest("input, select, textarea, dialog")) return;
      const jump = (s: number) => { e.preventDefault(); seek(time() + s); };
      if (e.key === " " && el.tagName !== "BUTTON" && el.getAttribute("role") !== "button") { e.preventDefault(); togglePlay(); }
      else if (e.key === "ArrowLeft") jump(e.shiftKey ? -60 : -10);
      else if (e.key === "ArrowRight") jump(e.shiftKey ? 60 : 10);
      else if (e.key === "l") goLive();
      else if (e.key === "Escape" && single && !solo) setSingle(null);
      else if (/^[1-9]$/.test(e.key) && usable[+e.key - 1]) setSingle(usable[+e.key - 1].id);
      else if (e.key === "?") setKeys(true);
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  });

  // Läuft die Wiedergabe bis zur Gegenwart, wird sie zum Livebild.
  useEffect(() => {
    if (live) return;
    const t = setInterval(() => clock.now() > nowS() - 8 && clock.playing && setLive(true), 1000);
    return () => clearInterval(t);
  }, [live]);

  // ------------------------------------------------ Zeitband-Daten
  const [tl, setTl] = useState<TimelineData>({});
  const loaded = useRef({ a: 0, b: 0, key: "", at: 0 });
  const rows = useMemo(() => shown.filter((c) => c.permissions.includes("playback")).slice(0, 12), [shown]);
  const key = rows.map((c) => c.id).join(",");
  const loadTl = useCallback(async (force = false) => {
    if (!key) { setTl({}); return; }
    const mid = time(), a = mid - span * 1.5, b = Math.min(nowS() + 5, mid + span * 1.5), l = loaded.current;
    const inside = l.key === key && mid - span / 2 >= l.a && Math.min(nowS() - 40, mid + span / 2) <= l.b;
    if (!force && inside && Date.now() - l.at < 30000) return;
    loaded.current = { a, b, key, at: Date.now() };
    try { setTl(await api<TimelineData>(`/timeline?start=${a}&end=${b}&cameras=${key}`)); } catch { loaded.current.at = 0; }
  }, [key, span, time]);
  useEffect(() => { loadTl(true); const t = setInterval(() => loadTl(), 1500); return () => clearInterval(t); }, [loadTl]);
  useMessages((m) => { if (m.type === "event_start" || m.type === "event_end") setTimeout(() => loadTl(true), 500); if (m.type === "armed") reloadSys(); });

  const jumpEvent = (dir: 1 | -1) => {
    const at = time(), all = Object.values(tl).flatMap((d) => d.events.map((e) => e.start)).sort((a, b) => a - b);
    const target = dir > 0 ? all.find((s) => s > at + 5) : all.filter((s) => s < at - 5).at(-1);
    if (target) seek(target - 3); else toast(dir > 0 ? t("No later event in this time range.") : t("No earlier event in this time range."));
  };

  const wall = useRef<HTMLDivElement>(null);
  const [area, setArea] = useState({ w: 1200, h: 700 });
  useEffect(() => {
    if (!wall.current) return;
    const ro = new ResizeObserver(([e]) => setArea({ w: e.contentRect.width, h: e.contentRect.height }));
    ro.observe(wall.current);
    return () => ro.disconnect();
  }, [usable.length > 0]);
  const cols = single ? 1 : layout?.cols || bestCols(shown.length, area.w, area.h);
  const one = shown.length === 1 ? shown[0] : null;
  // H.265 kann nicht jeder Browser, dann rechnet der Server um. Ist der Hauptstream schon H.264, braucht es das nicht.
  const quality: Quality = one && hd ? (canHevc || mainIsH264(one) ? "main" : "h264") : "sub";
  const hasAudio = !!one && can(one.id, "audio");
  // Ausschnitt und Lesezeichen gehen auch in der Wand. Bei mehreren Kameras fragt ein Menü, welche gemeint ist.
  const withRec = shown.filter((c) => c.permissions.includes("playback"));
  const exportable = withRec.filter((c) => can(c.id, "export")), markable = withRec.filter((c) => can(c.id, "review"));
  const startExport = (c: Camera) => { const at = time(); setExportCam(c); setSel([at - 30, Math.min(nowS(), at + 30)]); };

  if (!usable.length)
    return <div className="page-in"><Empty title={t("No camera access")}><p>{t("An administrator needs to give you access to a camera group.")}</p></Empty></div>;

  return (
    <div className="desk" ref={root}>
      {tree ? <Tree usable={usable} groups={groups ?? []} view={view} single={single} active={active} onView={(v) => { setSingle(null); setView(v); }} onCam={(id) => setSingle(id)} onEdit={setEdit} /> : <span />}

      <div className="wall" ref={wall} style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}>
        {single && !solo && <div className="wall-tools"><button className="glass text" onClick={() => setSingle(null)}><ArrowLeft size={18} />{t("Show all")}</button></div>}
        {shown.map((c) => (
          <Tile key={c.id} cam={c} live={live} clock={clock} quality={quality} hd={!!one && hd} sound={!!one && sound} fill={!!layout?.fill && !one} hot={active.filter((e) => e.camera_id === c.id)} single={!!single} onOpen={() => !solo && setSingle(single ? null : c.id)} />
        ))}
        {!shown.length && <Empty title={t("This view is empty")}><button className="btn" onClick={() => setView("all")}>{t("Show all cameras")}</button></Empty>}
      </div>

      {side ? <div className="side">{single && one && live && <div className="side-tabs"><Seg label={t("Sidebar")} value={panel} options={[{ value: "console", label: t("Controls") }, { value: "feed", label: t("Recent events") }]} onChange={setPanel} /></div>}{single && one && live && panel === "console" ? <Console cam={one} /> : <Feed cams={shown} inTabs={!!(single && one && live)} onPick={(e) => { setSingle(e.camera_id); seek(e.start - 4); }} />}</div> : <span />}

      <div className="band">
        <div className="band-bar">
          <button className={`btn quiet icon desk-only ${tree ? "on" : ""}`} onClick={() => setTree(!tree)} aria-label={t("Camera list")} title={t("Camera list")}><PanelLeft size={19} /></button>
          <Clock time={time} tick={seekTick} onSeek={canPlay ? seek : undefined} />
          {canPlay && <>
            <button className={`btn livekey ${live ? "on" : ""}`} aria-pressed={live} onClick={goLive}><i className="dot" />{t("Live")}</button>
            <button className="btn quiet icon" aria-label={t("Previous event")} title={t("Previous event")} onClick={() => jumpEvent(-1)}><ChevronLeft size={21} /></button>
            <button className="btn quiet icon" aria-label={playing && !live ? t("Pause") : t("Play")} title={t("Space")} onClick={togglePlay}>{live || playing ? <Pause size={19} /> : <Play size={19} />}</button>
            <button className="btn quiet icon" aria-label={t("Next event")} title={t("Next event")} onClick={() => jumpEvent(1)}><ChevronRight size={21} /></button>
            {!live && <Select id="rate" compact style={{ width: 84 }} label={t("Speed")} value={rate} onChange={(v) => { setRate(v); clock.setRate(v); }} options={[0.25, 0.5, 1, 2, 4, 8, 16].map((r) => ({ value: r, label: `${r.toLocaleString(locale())}×` }))} />}
            <CamPick label={t("Export clip")} icon={<Scissors size={18} />} cams={exportable} onPick={startExport} />
            <CamPick label={t("Add bookmark")} icon={<BookmarkPlus size={18} />} cams={markable} onPick={(c) => setMark({ cam: c, t: time() })} iconOnly />
          </>}
          <div className="grow" />
          {hasAudio && <button className={`btn quiet icon ${sound ? "on" : ""}`} onClick={() => setSound(!sound)} aria-label={sound ? t("Mute") : t("Unmute")} title={sound ? t("Mute") : t("Unmute")}>{sound ? <Volume2 size={19} /> : <VolumeX size={19} />}</button>}
          {canPlay && <>
            <Seg label={t("Timeline")} value={SPANS.find((s) => Math.abs(s.value - span) < 1)?.value ?? 0} options={SPANS} onChange={setSpan} />
          </>}
          {arming.can && <button className={`btn quiet arm ${arming.armed ? "on" : ""}`} aria-pressed={arming.armed} title={arming.bySchedule ? t("System armed by schedule") : arming.armed ? t("Disarm the system") : t("Arm the system")} onClick={arming.toggle}>{arming.armed ? <Shield size={19} /> : <ShieldOff size={19} />}{arming.label}</button>}
          {/* Seltenes steht im Menü, damit die Leiste auch bei 1280 Pixeln in eine Zeile passt. */}
          <More items={[
            one && { label: t("HD quality"), icon: <span className="menu-tag">HD</span>, on: hd, run: () => setHd(!hd) },
            { label: t("Keyboard shortcuts"), icon: <Keyboard size={17} />, run: () => setKeys(true) },
            { label: t("Full screen"), icon: <Maximize size={17} />, run: () => (document.fullscreenElement ? document.exitFullscreen() : root.current?.requestFullscreen().catch(() => {})) },
          ]} />
          <button className={`btn quiet icon desk-only ${side ? "on" : ""}`} onClick={() => setSide(!side)} aria-label={t("Recent events")} title={t("Recent events")}><PanelRight size={19} /></button>
        </div>
        {canPlay && <Timeline cams={rows} data={tl} time={time} span={span} live={live} selection={sel} onSeek={(t) => seek(t)} onZoom={setSpan} />}
      </div>
      {edit && <LayoutDialog current={edit === "new" ? undefined : edit} onClose={() => setEdit(null)} onSaved={(n) => { setView(n ? `l:${n}` : "all"); setEdit(null); }} cams={usable} />}
      {sel && exportCam && <ExportDialog cam={exportCam} range={sel} onRange={setSel} onClose={() => { setSel(null); setExportCam(null); }} />}
      {keys && <Dialog title={t("Keyboard shortcuts")} onClose={() => setKeys(false)}>
        <dl className="keylist">{([[t("Space"), t("Play and pause")], ["← →", t("Back or forward 10 seconds")], [`${t("Shift")} + ← →`, t("Back or forward 1 minute")], ["L", t("Back to live view")], ["1–9", t("Enlarge camera 1 to 9")], ["Esc", t("Back to all cameras")], ["?", t("Show this list")]] as const).map(([k, d]) => <div key={k}><dt>{k.split(" ").map((x, i) => x === "+" ? <span key={i}> + </span> : <kbd key={i}>{x}</kbd>)}</dt><dd>{d}</dd></div>)}</dl>
      </Dialog>}
      {mark && <BookmarkDialog cam={mark.cam} t={mark.t} onClose={() => setMark(null)} onDone={() => { setMark(null); loadTl(true); }} />}
    </div>
  );
}

function Tree({ usable, groups, view, single, active, onView, onCam, onEdit }: { usable: Camera[]; groups: Group[]; view: string; single: number | null; active: Ev[]; onView: (v: string) => void; onCam: (id: number) => void; onEdit: (l: Layout | "new") => void }) {
  const { me } = useApp();
  const [q, setQ] = useState("");
  const match = (c: Camera) => `${c.name} ${c.location}`.toLowerCase().includes(q.toLowerCase());
  const row = (c: Camera) => {
    const ev = active.find((e) => e.camera_id === c.id);
    return <button key={c.id} aria-pressed={single === c.id} onClick={() => onCam(c.id)}><i className={`lamp ${c.status.online ? "ok" : "bad"}`} /><span className="ell">{c.name}</span>{ev && <i className="dot" title={evTitle(ev)} style={{ "--c": evColor(ev.label) } as React.CSSProperties} />}</button>;
  };
  const grouped = new Set(groups.flatMap((g) => g.camera_ids)), rest = usable.filter((c) => !grouped.has(c.id));
  return (
    <aside className="tree" aria-label={t("Cameras")}>
      {usable.length > 5 && <input id="tree-q" className="input" type="search" placeholder={t("Search cameras")} aria-label={t("Search cameras")} value={q} onChange={(e) => setQ(e.target.value)} />}
      <div className="tree-g"><button className="head" aria-pressed={!single && view === "all"} onClick={() => onView("all")}><LayoutGrid size={16} /><span className="ell">{t("All cameras")}</span></button></div>
      {/* Eigene Ansichten sind eine Wahl wie "Alle Kameras", deshalb gleich darunter. */}
      <div className="tree-g" role="group" aria-labelledby="tree-views">
        <span className="tree-h" id="tree-views">{t("Views")}</span>
        {me.layouts.map((l) => <button key={l.name} aria-pressed={!single && view === `l:${l.name}`} onClick={() => onView(`l:${l.name}`)} onDoubleClick={() => onEdit(l)}><span className="ell">{l.name}</span></button>)}
        <button className="add" onClick={() => onEdit(me.layouts.find((l) => view === `l:${l.name}`) ?? "new")}><Plus size={16} /><span className="ell">{view.startsWith("l:") ? t("Edit view") : t("Custom view")}</span></button>
      </div>
      {groups.map((g) => { const list = usable.filter((c) => g.camera_ids.includes(c.id) && match(c)); return !!list.length && <div className="tree-g" key={g.id}><button className="head" aria-pressed={!single && view === `g:${g.id}`} onClick={() => onView(`g:${g.id}`)}><span className="ell">{g.name}</span></button>{list.map(row)}</div>; })}
      {!!rest.filter(match).length && <div className="tree-g">{!!groups.length && <button className="head" onClick={() => onView("all")}><span className="ell">{t("No group")}</span></button>}{rest.filter(match).map(row)}</div>}
    </aside>
  );
}

/**
 * Die große Uhr zeigt, wo die Wiedergabe steht. Ein Klick öffnet das Feld zum Springen; ein zweites, ständig sichtbares
 * Datumsfeld daneben sah aus wie eine zweite Uhr, die nicht ganz stimmt.
 */
function Clock({ time, onSeek }: { time: () => number; tick: number; onSeek?: (t: number) => void }) {
  const [at, set] = useState(time());
  useEffect(() => { const i = setInterval(() => set(time()), 250); return () => clearInterval(i); }, [time]);
  const btn = useRef<HTMLButtonElement>(null);
  const p = usePop(btn, "start");
  // Beim Öffnen steht im Feld der jetzige Zeitpunkt. Danach tickt es nicht mit, sonst lässt sich nichts eintippen.
  const [v, setV] = useState("");
  useEffect(() => { if (p.open) setV(toLocalInput(time())); }, [p.open]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!onSeek) return <div className="clock num">{fTime(at)}<small>{fDate(at)}</small></div>;
  return (
    <>
      <button ref={btn} type="button" className={`clock num ${p.open ? "on" : ""}`} popoverTarget={p.id} title={t("Jump to time")} aria-label={`${fDate(at)} ${fTime(at)}, ${t("Jump to time")}`}>
        {fTime(at)}<small>{fDate(at)}<CalendarDays size={14} aria-hidden /></small>
      </button>
      {p.portal(
        <div className="jump-pop">
          <span className="menu-head">{t("Jump to time")}</span>
          <DateTime id="jump" label={t("Jump to time")} seconds value={v} max={toLocalInput(nowS())} onChange={(x) => { if (!x) return; setV(x); onSeek(fromLocalInput(x)); p.hide(); }} />
        </div>,
      )}
    </>
  );
}

function Tile({ cam, live, clock, quality, hd, sound, hot, single, fill, onOpen }: { cam: Camera; live: boolean; clock: PlayClock; quality: Quality; hd: boolean; sound: boolean; hot: Ev[]; single: boolean; fill: boolean; onOpen: () => void }) {
  const { can } = useApp();
  const [talk, setTalk] = useState<Talk | null>(null);
  useEffect(() => () => talk?.stop(), [talk]);
  const color = hot.length ? evColor((hot.find((e) => ["person", "alarm", "intrusion"].includes(e.label)) ?? hot[0]).label) : undefined;
  const toggleTalk = async (e: React.MouseEvent) => {
    e.stopPropagation();
    if (talk) { talk.stop(); setTalk(null); return; }
    if (DEMO) { toast(t("Talk is not available in the demo.")); return; }
    const tk = new Talk(cam.id);
    try { await tk.start((why) => { setTalk(null); toast(why); }); setTalk(tk); } catch { tk.stop(); toast(t("No access to the microphone.")); }
  };
  return (
    <div className={`tile ${fill ? "fill" : ""} ${live && color ? "hot" : ""} ${cam.enabled && !cam.status.online ? "off" : ""}`} style={{ "--hot": color } as React.CSSProperties} onDoubleClick={onOpen} onClick={() => !single && onOpen()}
      tabIndex={0} role="button" aria-label={single ? t("{name}, back to all cameras", { name: cam.name }) : t("{name}, show large", { name: cam.name })} onKeyDown={(e) => { if (e.key === "Enter" && e.target === e.currentTarget) { e.preventDefault(); onOpen(); } }}>
      {live ? <LivePlayer key={quality} cam={cam.id} quality={quality} muted={!sound} /> : cam.permissions.includes("playback") ? <PlaybackPlayer cam={cam.id} clock={clock} quality={hd && canHevc ? "main" : "sub"} muted={!sound} /> : <div className="tile-msg">{t("No permission to view recordings")}</div>}
      {cam.enabled && !cam.status.online && <span className="tile-state">{t("No connection")}</span>}
      <div className="tile-name"><i className={`lamp ${cam.status.online ? "ok" : "bad"}`} title={cam.status.online ? t("Connected") : t("No connection")} /><span className="ell">{cam.name}</span></div>
      {/* Je Art ein Etikett, erkannte Personen stehen mit Namen da. */}
      {live && !!hot.length && <div className="tile-events">{[...new Map(hot.map((e) => [e.person ? `p${e.person.id ?? "known"}` : e.label, e])).values()].map((e) => <span key={e.person ? `p${e.person.id ?? "known"}` : e.label} className={kindInk(e.label)} style={{ "--c": evColor(e.label) } as React.CSSProperties}>{evTitle(e)}</span>)}</div>}
      <div className="tile-tools">{live && <Download className="glass" path={apiPath`/cameras/${cam.id}/snapshot.jpg`} name={`${cam.name}.jpg`} label={t("Save snapshot")}><CamIcon size={18} /></Download>}</div>
      {live && single && cam.info.two_way_audio && can(cam.id, "talk") && <div className="tile-talk"><button className={`glass text ${talk ? "hot" : ""}`} onClick={toggleTalk}><Mic size={18} />{talk ? t("End talk") : t("Talk")}</button></div>}
    </div>
  );
}

const FILTERS = ["person", "vehicle", "animal"];
function Feed({ cams, onPick, inTabs }: { cams: Camera[]; onPick: (e: Ev) => void; inTabs?: boolean }) {
  const ids = cams.filter((c) => c.permissions.includes("playback")).map((c) => c.id).join(",");
  const [kind, setKind] = useState("");
  const { data, reload, set } = useLoad<Ev[]>(ids ? `/events?${new URLSearchParams({ limit: "40", cameras: ids, ...(kind ? { labels: kind } : {}) })}` : null);
  useMessages((m) => {
    if (!m.type.startsWith("event_") || !data || !ids.split(",").includes(String(m.camera_id)) || (kind && m.event.label !== kind)) return;
    if (m.type === "event_start") set([m.event, ...data.filter((e) => e.id !== m.event.id)].slice(0, 60));
    else set(data.map((e) => (e.id === m.event.id ? m.event : e)));
  });
  useEffect(() => { const t = setInterval(reload, 60000); return () => clearInterval(t); }, [reload]);
  return (
    <aside className="feed" aria-label={t("Recent events")}>
      {/* Unter dem Reiter "Letzte Ereignisse" steht der Titel schon. */}
      <div className="feed-head" style={inTabs ? { justifyContent: "flex-end" } : undefined}>{!inTabs && <h2>{t("Recent events")}</h2>}<Link to="/search" className="small">{t("Open search")}</Link></div>
      <div className="chips">{FILTERS.map((k) => <button key={k} className="chip" aria-pressed={kind === k} onClick={() => setKind(kind === k ? "" : k)}><i className="dot" style={{ "--c": evColor(k) } as React.CSSProperties} />{labelName(k)}</button>)}</div>
      <div className="feed-list">
        {data?.map((e) => <Hit key={e.id} e={e} onClick={() => onPick(e)} />)}
        {data && !data.length && <p className="muted small" style={{ gridColumn: "1 / -1" }}>{t("No events yet.")}</p>}
      </div>
    </aside>
  );
}

function BookmarkDialog({ cam, t: at, onClose, onDone }: { cam: Camera; t: number; onClose: () => void; onDone: () => void }) {
  const [note, setNote] = useState("");
  const [busy, run] = useBusy();
  return (
    <Dialog title={t("Bookmark")} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); run(async () => { await api("/bookmarks", "POST", { camera_id: cam.id, t: at, note }); toast(t("Bookmark added.")); onDone(); }); }}>
        <p className="muted num">{cam.name}, {fDate(at)}, {fTime(at)}</p>
        <Field label={t("Note")}><textarea id="bm-note" className="input" autoFocus maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} /></Field>
        <div className="dlg-foot"><button type="button" className="btn" onClick={onClose}>{t("Cancel")}</button><button className="btn primary" disabled={busy}>{t("Add bookmark")}</button></div>
      </form>
    </Dialog>
  );
}

function LayoutDialog({ current, onClose, onSaved, cams }: { current?: Layout; onClose: () => void; onSaved: (n: string | null) => void; cams: Camera[] }) {
  const { me, reloadMe } = useApp();
  const [l, set] = useState<Layout>(current ?? { name: "", cameras: cams.map((c) => c.id), cols: 0, fill: false });
  const [busy, run] = useBusy();
  const save = async (list: Layout[]) => { await api("/auth/layouts", "PUT", { layouts: list }); await reloadMe(); };
  const move = (i: number, d: number) => { const c = [...l.cameras]; [c[i], c[i + d]] = [c[i + d], c[i]]; set({ ...l, cameras: c }); };
  return (
    <Dialog title={current ? t("Edit view") : t("Custom view")} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); run(async () => { await save([...me.layouts.filter((x) => x.name !== (current?.name ?? l.name)), l]); onSaved(l.name); }); }}>
        <div className="cols"><Field label={t("Name")}><input id="lay-name" className="input" required maxLength={40} value={l.name} onChange={(e) => set({ ...l, name: e.target.value })} /></Field>
          <Field label={t("Columns")}><Select id="lay-cols" label={t("Columns")} value={l.cols} onChange={(v) => set({ ...l, cols: v })} options={[{ value: 0, label: t("Automatic") }, ...[1, 2, 3, 4, 5, 6].map((n) => ({ value: n, label: String(n) }))]} /></Field></div>
        <Check checked={!!l.fill} onChange={(v) => set({ ...l, fill: v })} label={t("Fill tiles completely")} />
        <div className="stack tight"><span className="legend">{t("Camera order")}</span>
          {l.cameras.map((id, i) => { const c = cams.find((x) => x.id === id); return c && (
            <div className="row" key={id} style={{ flexWrap: "nowrap" }}><span className="grow">{c.name}</span>
              <button type="button" className="btn quiet icon" disabled={!i} aria-label={t("Move up")} title={t("Move up")} onClick={() => move(i, -1)}><ChevronUp size={18} /></button>
              <button type="button" className="btn quiet icon" disabled={i === l.cameras.length - 1} aria-label={t("Move down")} title={t("Move down")} onClick={() => move(i, 1)}><ChevronDown size={18} /></button>
              <button type="button" className="btn quiet icon" aria-label={t("Remove")} title={t("Remove")} onClick={() => set({ ...l, cameras: l.cameras.filter((x) => x !== id) })}><Trash2 size={17} /></button>
            </div>); })}
          {cams.some((c) => !l.cameras.includes(c.id)) && <Select id="lay-add" label={t("Add camera")} value={null} placeholder={t("Add camera")} onChange={(v) => set({ ...l, cameras: [...l.cameras, v] })} options={cams.filter((c) => !l.cameras.includes(c.id)).map((c) => ({ value: c.id, label: c.name }))} />}
        </div>
        <div className="dlg-foot">
          {current && <button type="button" className="btn danger" onClick={async () => { if (await ask(t("Delete view?"), t("“{name}” will be removed. The cameras are not affected.", { name: current.name }), t("Delete view"))) run(async () => { await save(me.layouts.filter((x) => x.name !== current.name)); onSaved(null); }); }}>{t("Delete")}</button>}
          <button type="button" className="btn" onClick={onClose}>{t("Cancel")}</button>
          <button className="btn primary" disabled={busy}>{t("Save view")}</button>
        </div>
      </form>
    </Dialog>
  );
}

/** Werkzeug für eine Kamera. Zeigt die Leiste mehrere, fragt ein Menü, welche gemeint ist. */
function CamPick({ label, icon, cams, onPick, iconOnly }: { label: string; icon: React.ReactNode; cams: Camera[]; onPick: (c: Camera) => void; iconOnly?: boolean }) {
  const btn = useRef<HTMLButtonElement>(null);
  const p = usePop(btn, "start");
  if (!cams.length) return null;
  const many = cams.length > 1;
  return (
    <>
      <button ref={btn} type="button" className={`btn quiet ${iconOnly ? "icon" : ""} ${p.open ? "on" : ""}`} title={label} aria-label={label}
        popoverTarget={many ? p.id : undefined} aria-haspopup={many ? "menu" : undefined} aria-expanded={many ? p.open : undefined} onClick={many ? undefined : () => onPick(cams[0])}>
        {icon}{!iconOnly && <span className="lbl">{label}</span>}
      </button>
      {p.portal(
        <div className="menu-list" role="menu" aria-label={label}>
          <span className="menu-head">{t("Which camera?")}</span>
          {cams.map((c) => <button key={c.id} type="button" role="menuitem" onClick={() => { p.hide(); onPick(c); }}><i className={`lamp ${c.status.online ? "ok" : "bad"}`} /><span className="ell">{c.name}</span></button>)}
        </div>,
      )}
    </>
  );
}

type MenuItem = { label: string; icon: React.ReactNode; on?: boolean; run: () => void };
/** Weitere Werkzeuge der Leiste. Ein Klick führt aus und schließt das Menü. */
function More({ items }: { items: (MenuItem | false | null | undefined | 0)[] }) {
  const btn = useRef<HTMLButtonElement>(null);
  const p = usePop(btn, "end");
  const list = items.filter(Boolean) as MenuItem[];
  if (!list.length) return null;
  return (
    <>
      <button ref={btn} type="button" className={`btn quiet icon ${p.open ? "on" : ""}`} popoverTarget={p.id} aria-label={t("More tools")} title={t("More tools")} aria-haspopup="menu" aria-expanded={p.open}><MoreHorizontal size={19} /></button>
      {p.portal(
        <div className="menu-list" role="menu">{list.map((i) => (
          <button key={i.label} type="button" role="menuitem" onClick={() => { p.hide(); i.run(); }}>{i.icon}<span>{i.label}</span>{i.on && <CheckIcon size={16} aria-label={t("on")} />}</button>
        ))}</div>,
      )}
    </>
  );
}
