import { Lock, LockOpen, MoreHorizontal, Play, ScanFace, SquareDashedMousePointer, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, apiPath, evColor, evTitle, fDate, fDateTime, fDuration, fromLocalInput, fShortDate, fTime, labelName, matchText, type Ev, type PeopleData, type Person } from "../api";
import { useApp, useMessages } from "../app";
import { t, plural, who } from "../i18n";
import { Crop, Img } from "../media";
import { Dialog, Empty, Field, toast, toastError, useBusy, useLoad } from "../ui";
import { DateTime, Select, usePop } from "../fields";
import { dayStartOf } from "../wheels";
import { ExportDialog } from "./exports";

const KINDS = ["person", "vehicle", "animal", "motion", "bookmark", "alarm", "offline"];
const WHEN = ["today", "night", "yesterday", "week", "all", "own"] as const;
type When = (typeof WHEN)[number];
/** Aus der Adresse: /search?open=1&when=night zeigt, was letzte Nacht niemand quittiert hat. */
const fromUrl = (p: URLSearchParams) => ({ open: p.get("open") === "1", when: (WHEN as readonly string[]).includes(p.get("when") ?? "") ? (p.get("when") as When) : "today" });
const css = (c: string) => ({ "--c": c }) as React.CSSProperties;
const flip = <T,>(l: T[], x: T) => (l.includes(x) ? l.filter((y) => y !== x) : [...l, x]);

/** Ein Treffer: Bild auf das Objekt zugeschnitten, darunter Ort und Zeit. */
/** Pfeiltasten wandern durch die Treffer wie durch ein Raster, Enter öffnet. */
function gridKeys(e: React.KeyboardEvent) {
  const cur = (e.target as HTMLElement).closest(".hit") as HTMLElement | null;
  if (!cur || !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) return;
  const all = [...(e.currentTarget as HTMLElement).querySelectorAll<HTMLElement>(".hit")];
  const i = all.indexOf(cur), r = cur.getBoundingClientRect();
  let next: HTMLElement | undefined;
  if (e.key === "ArrowLeft") next = all[i - 1];
  else if (e.key === "ArrowRight") next = all[i + 1];
  else {
    // Nächste Zeile darunter oder darüber, dort das Bild, das am nächsten über dem jetzigen steht.
    const down = e.key === "ArrowDown";
    const rows = all.filter((h) => { const t = h.getBoundingClientRect().top; return down ? t > r.top + 4 : t < r.top - 4; });
    const rowTop = rows.length ? (down ? Math.min(...rows.map((h) => h.getBoundingClientRect().top)) : Math.max(...rows.map((h) => h.getBoundingClientRect().top))) : null;
    next = rows.filter((h) => Math.abs(h.getBoundingClientRect().top - rowTop!) < 4).sort((a, b) => Math.abs(a.getBoundingClientRect().left - r.left) - Math.abs(b.getBoundingClientRect().left - r.left))[0];
  }
  if (next) { e.preventDefault(); next.focus(); next.scrollIntoView({ block: "nearest" }); }
}

/** "Heute", "Gestern" oder "Mo., 24.11.", das Jahr nur, wenn es nicht das laufende ist. */
function dayName(at: number) {
  const d0 = dayStartOf(Date.now() / 1000), d = dayStartOf(at);
  if (d === d0) return t("Today");
  if (d === d0 - 86400) return t("Yesterday");
  const s = fDate(at);
  return s.endsWith(String(new Date().getFullYear())) ? s.slice(0, -4) : s;
}

/** Schrift auf der Farbe einer Ereignisart: auf Elektrum und hellem Beryll dunkel, sonst weiß. */
export const kindInk = (label: string) => (label === "person" ? "on-light" : evColor(label) === "var(--ev-other)" ? "on-beryl" : "");

export function Hit({ e, onClick, children, date }: { e: Ev; onClick: () => void; children?: React.ReactNode; date?: boolean }) {
  const { cams } = useApp();
  return (
    <div className="hit" role="button" tabIndex={0} style={css(evColor(e.label))} onClick={onClick} onKeyDown={(k) => k.key === "Enter" && onClick()}>
      <div className="pic"><Crop e={e} /><span className={`kind ${kindInk(e.label)}`} title={e.person ? t("Recognised: {match}", { match: matchText(e) }) : undefined}>{evTitle(e)}</span>{e.end === null && <span className="live" title={t("Happening now")} />}{children}</div>
      <div className="txt"><b className="ell">{cams.find((c) => c.id === e.camera_id)?.name}</b><span className="muted num">{date ? `${fShortDate(e.start)} ${fTime(e.start, false)}` : fTime(e.start)}{e.zone && `, ${e.zone}`}</span></div>
    </div>
  );
}

export default function SearchPage() {
  const { cams, can, canAny, me } = useApp();
  const views = cams.filter((c) => c.permissions.includes("playback"));
  // Bekannte Personen kann nur ein Administrator lesen, also gibt es nur für ihn den Filter "Wer".
  const { data: known } = useLoad<PeopleData>(me.role === "admin" ? "/people" : null);
  const [params] = useSearchParams();
  const [f, setF] = useState(() => ({ kinds: [] as string[], cams: [] as number[], from: "", to: "", locked: false, area: null as number[] | null, who: [] as string[], ...fromUrl(params) }));
  // Ein Link auf diese Seite, während sie schon offen ist, setzt Status und Zeitraum neu.
  const urlKey = `${params.get("open")}|${params.get("when")}`, seen = useRef(urlKey);
  useEffect(() => { if (seen.current !== urlKey) { seen.current = urlKey; setF((x) => ({ ...x, ...fromUrl(params) })); } }, [urlKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const [list, setList] = useState<Ev[] | null>(null);
  const [more, setMore] = useState(false);
  const [sel, setSel] = useState<Ev | null>(null);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [draw, setDraw] = useState(false);

  const query = useCallback((before = 0, onlyOpen = false) => {
    const q = new URLSearchParams({ limit: onlyOpen ? "200" : "90" }), t0 = dayStartOf(Date.now() / 1000);
    if (f.cams.length) q.set("cameras", f.cams.join(","));
    if (f.kinds.length) q.set("labels", f.kinds.join(","));
    if (f.when === "today") q.set("start", String(t0));
    if (f.when === "yesterday") { q.set("start", String(t0 - 86400)); q.set("end", String(t0)); }
    // Letzte Nacht: gestern 18 Uhr bis heute 8 Uhr.
    if (f.when === "night") { q.set("start", String(t0 - 6 * 3600)); q.set("end", String(t0 + 8 * 3600)); }
    if (f.when === "week") q.set("start", String(t0 - 6 * 86400));
    if (f.when === "own") { if (f.from) q.set("start", String(fromLocalInput(f.from))); if (f.to) q.set("end", String(fromLocalInput(f.to))); }
    if (f.locked) q.set("locked", "true");
    if (f.open || onlyOpen) q.set("unreviewed", "true");
    if (f.area) q.set("area", f.area.map((v) => v.toFixed(3)).join(","));
    if (f.who.length) q.set("person", f.who.join(","));
    if (before) q.set("before", String(before));
    return `/events?${q}`;
  }, [f]);
  const load = useCallback(async (before = 0) => {
    try { const r = await api<Ev[]>(query(before)); setList((l) => (before ? [...(l ?? []), ...r] : r)); setMore(r.length === 90); } catch (e) { toastError(e); }
  }, [query]);
  // Wie viele Treffer noch niemand quittiert hat. Der Server zählt nicht, deshalb höchstens 200 holen.
  const [open, setOpen] = useState<number | null>(null);
  const count = useCallback(() => { if (canAny("review")) api<Ev[]>(query(0, true)).then((r) => setOpen(r.length)).catch(() => setOpen(null)); }, [query, canAny]);
  useEffect(() => { setPicked(new Set()); load(); count(); }, [load, count]);
  const upd = (e: Ev) => { setList((l) => l?.map((x) => (x.id === e.id ? e : x)) ?? null); setSel((s) => (s?.id === e.id ? e : s)); };
  const drop = (id: number) => { setList((l) => l?.filter((x) => x.id !== id) ?? null); setSel((s) => (s?.id === id ? null : s)); };
  useMessages((m) => { if (m.type === "event_end" || m.type === "event_update") upd(m.event); if (m.type === "event_update" || m.type === "event_deleted") count(); if (m.type === "event_deleted") drop(m.id); });

  const groups = useMemo(() => {
    const out: [string, Ev[]][] = [];
    // Nach Stunden gruppieren lohnt erst bei vielen Treffern, sonst stünde in jeder Reihe nur ein Bild.
    const hours = new Set((list ?? []).map((e) => Math.floor(e.start / 3600))).size, byHour = (list?.length ?? 0) / Math.max(1, hours) > 4;
    for (const e of list ?? []) { const k = byHour ? t("{day}, {hour}:00", { day: dayName(e.start), hour: fTime(e.start, false).slice(0, 2), h: +fTime(e.start, false).slice(0, 2) }) : dayName(e.start); if (out.at(-1)?.[0] === k) out.at(-1)![1].push(e); else out.push([k, [e]]); }
    return out;
  }, [list]);
  const oneCam = f.cams.length === 1 ? f.cams[0] : views.length === 1 ? views[0].id : null;

  return (
    <div className="search">
      <aside className="filters" aria-label={t("Filters")}>
        <h1>{t("Search")}</h1>
        <details className="fgroup" open={true}><summary><span>{t("What")}</span><small>{f.kinds.length ? f.kinds.map(labelName).join(", ") : t("everything")}</small></summary><div className="fbody"><div className="picks">{KINDS.map((k) => <button key={k} className="pickrow" aria-pressed={f.kinds.includes(k)} onClick={() => setF({ ...f, kinds: flip(f.kinds, k) })}><i className="dot" style={css(evColor(k))} />{labelName(k)}</button>)}</div></div></details>
        {/* Was noch niemand angesehen hat, ist die tägliche Frage der Wache. Deshalb steht der Status gleich nach "Was". */}
        <details className="fgroup" open={true}><summary><span>{t("State")}</span><small>{[f.open && t("not acknowledged"), f.locked && t("kept")].filter(Boolean).join(", ") || t("any")}</small></summary><div className="fbody"><div className="picks"><button className="pickrow" aria-pressed={f.open} onClick={() => setF({ ...f, open: !f.open })}>{t("Not acknowledged")}</button><button className="pickrow" aria-pressed={f.locked} onClick={() => setF({ ...f, locked: !f.locked })}>{t("Kept")}</button></div></div></details>
        {known && <details className="fgroup" open={f.who.length > 0}><summary><span>{t("Who")}</span><small>{!f.who.length ? t("everyone") : f.who[0] === "unknown" ? t("unknown people") : known.people.filter((p) => f.who.includes(String(p.id))).map((p) => p.name).join(", ")}</small></summary><div className="fbody"><div className="picks">
          {/* Der Server kennt entweder "unbekannt" oder eine Liste von Personen, deshalb schließen sich beide aus. */}
          <button className="pickrow" aria-pressed={f.who[0] === "unknown"} onClick={() => setF({ ...f, who: f.who[0] === "unknown" ? [] : ["unknown"] })}><i className="dot" style={css(evColor("person"))} />{t("Unknown people")}</button>
          {known.people.map((p) => <button key={p.id} className="pickrow" aria-pressed={f.who.includes(String(p.id))} onClick={() => setF({ ...f, who: flip(f.who.filter((x) => x !== "unknown"), String(p.id)) })}><ScanFace size={15} className="pick-icon" aria-hidden />{p.name}</button>)}
          {!known.people.length && <Link className="small pick-note" to="/admin/people">{t("Add known people")}</Link>}
        </div></div></details>}
        <details className="fgroup" open={true}><summary><span>{t("When")}</span><small>{{ today: t("today"), night: t("last night"), yesterday: t("yesterday"), week: t("7 days"), all: t("everything"), own: t("date range") }[f.when]}</small></summary><div className="fbody"><div className="chips">{([["today", t("Today")], ["night", t("Last night")], ["yesterday", t("Yesterday")], ["week", t("7 days")], ["all", t("All time")], ["own", t("Date range")]] as const).map(([v, l]) => <button key={v} className="chip" aria-pressed={f.when === v} onClick={() => setF({ ...f, when: v })}>{l}</button>)}</div>
          {f.when === "own" && <><Field label={t("From")}><DateTime id="s-from" label={t("From")} clearable placeholder={t("Any time")} value={f.from} onChange={(v) => setF({ ...f, from: v })} /></Field><Field label={t("To")}><DateTime id="s-to" label={t("To")} clearable placeholder={t("Open end")} emptyTime="23:59:59" value={f.to} onChange={(v) => setF({ ...f, to: v })} /></Field></>}</div></details>
        <details className="fgroup" open={true}><summary><span>{t("Where")}</span><small>{[f.cams.length ? views.filter((c) => f.cams.includes(c.id)).map((c) => c.name).join(", ") : t("all cameras"), f.area && t("image area")].filter(Boolean).join(", ")}</small></summary><div className="fbody">{views.length > 1 && <div className="picks">{views.map((c) => <button key={c.id} className="pickrow" aria-pressed={f.cams.includes(c.id)} onClick={() => setF({ ...f, cams: flip(f.cams, c.id), area: null })}><i className="dot blank" aria-hidden />{c.name}</button>)}</div>}
</div></details>
      </aside>
      <div className="results" onKeyDown={gridKeys}>
        {/* Links die Trefferzahl, rechts was die Treffer weiter eingrenzt oder bearbeitet. */}
        <div className="page-head results-head">
          <div className="results-count"><h2 className="count">{list ? (more ? t("{n}+ results", { n: list.length }) : plural(list.length, "{n} result", "{n} results")) : ""}</h2>
            {open !== null && (open > 0 || f.open) && <button className="chip open-chip" aria-pressed={f.open} title={f.open ? t("Show all events again") : t("Show only events nobody has acknowledged")} onClick={() => setF({ ...f, open: !f.open })}>{t("{n} not acknowledged", { n: open >= 200 ? "200+" : open })}{f.open && <X size={14} aria-hidden />}</button>}</div>
          <div className="row results-tools">
            {picked.size > 0 && <div className="row"><span>{t("{n} selected", { n: picked.size })}</span><button className="btn primary" onClick={async () => { try { const r = await api("/events/review", "POST", { ids: [...picked] }); toast(plural(r.count, "{n} event acknowledged.", "{n} events acknowledged.")); setPicked(new Set()); load(); count(); } catch (e) { toastError(e); } }}>{t("Acknowledge")}</button></div>}
            {/* Der Bildbereich ist der stärkste Filter ("wer kam durch dieses Tor"), deshalb steht er hier und nicht versteckt in der Spalte. */}
            {f.area ? <button className="chip" aria-pressed onClick={() => setF({ ...f, area: null })}><SquareDashedMousePointer size={15} />{t("Only in image area")}<X size={14} aria-label={t("Clear area")} /></button>
            : <span className="area-pick"><button className="btn quiet" disabled={!oneCam} aria-describedby={oneCam ? undefined : "area-why"} title={oneCam ? t("Only events in part of the image") : undefined} onClick={() => setDraw(true)}><SquareDashedMousePointer size={17} />{t("Image area")}</button>{!oneCam && <small id="area-why">{t("Choose one camera under “Where”")}</small>}</span>}
          </div>
        </div>
        {list && !list.length && <Empty title={t("Nothing found")}><p>{t("Remove a filter or choose a longer time range.")}</p></Empty>}
        {groups.map(([k, evs]) => <section key={k} className="stack" style={{ gap: 10 }}><h2 className="hour">{k}</h2><div className="hits">{evs.map((e) => (
          <Hit key={e.id} e={e} onClick={() => setSel(e)}>{can(e.camera_id, "review") && <input className="pick" type="checkbox" aria-label={t("Select")} checked={picked.has(e.id)} onClick={(x) => x.stopPropagation()} onChange={() => { const n = new Set(picked); n.has(e.id) ? n.delete(e.id) : n.add(e.id); setPicked(n); }} />}</Hit>))}</div></section>)}
        {more && list && <div className="row" style={{ justifyContent: "center" }}><button className="btn" onClick={() => load(list.at(-1)!.id)}>{t("Load older")}</button></div>}
        {!canAny("review") && !!list?.length && <p className="muted small">{t("You do not have permission to acknowledge or keep events.")}</p>}
      </div>
      {sel && <EventDialog e={sel} onClose={() => setSel(null)} onChange={(e) => { upd(e); count(); }} onDeleted={() => { drop(sel.id); count(); }} />}
      {draw && oneCam && <AreaDialog cam={oneCam} onClose={() => setDraw(false)} onDone={(area) => { setF({ ...f, area }); setDraw(false); }} />}
    </div>
  );
}

function AreaDialog({ cam, onClose, onDone }: { cam: number; onClose: () => void; onDone: (a: number[]) => void }) {
  const [a, setA] = useState<number[] | null>(null);
  const [from, setFrom] = useState<[number, number] | null>(null);
  const pos = (e: React.PointerEvent): [number, number] => { const r = e.currentTarget.getBoundingClientRect(); return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))]; };
  return (
    <Dialog wide title={t("Image area")} onClose={onClose}>
      <p className="muted">{t("Drag a box on the image.")}</p>
      <div className="zone-edit"><Img path={apiPath`/cameras/${cam}/snapshot.jpg`} alt={t("Current camera image")} draggable={false} />
        <svg viewBox="0 0 1000 1000" preserveAspectRatio="none" onPointerDown={(e) => { const p = pos(e); setFrom(p); setA([...p, ...p]); e.currentTarget.setPointerCapture(e.pointerId); }}
          onPointerMove={(e) => { if (from) { const p = pos(e); setA([Math.min(from[0], p[0]), Math.min(from[1], p[1]), Math.max(from[0], p[0]), Math.max(from[1], p[1])]); } }} onPointerUp={() => setFrom(null)}>
          {a && <rect x={a[0] * 1000} y={a[1] * 1000} width={(a[2] - a[0]) * 1000} height={(a[3] - a[1]) * 1000} fill="var(--beryl)" fillOpacity={0.25} stroke="var(--beryl)" strokeWidth={4} vectorEffect="non-scaling-stroke" />}
        </svg></div>
      <div className="dlg-foot"><button className="btn primary" disabled={!a || a[2] - a[0] < 0.01} onClick={() => onDone(a!)}>{t("Search here")}</button></div>
    </Dialog>
  );
}

const SRC: Record<string, string> = { camera: t("camera AI"), server: t("server AI"), manual: t("manually") };

/** Gesicht aus dem Standbild eines Ereignisses einer bekannten Person beibringen. */
function TeachDialog({ e, onClose }: { e: Ev; onClose: () => void }) {
  const { data } = useLoad<PeopleData>("/people");
  const [pid, setPid] = useState<number | null>(e.person?.id ?? null);
  const [busy, run] = useBusy();
  const people = data?.people ?? [];
  const chosen = people.find((p) => p.id === (pid ?? people[0]?.id));
  const save = (p: Person) => run(async () => { await api(apiPath`/people/${p.id}/samples/from-event/${e.id}`, "POST"); toast(t("Face added to {name}.", { name: p.name })); onClose(); });
  return (
    <Dialog title={t("Teach face")} onClose={onClose}>
      {data && !people.length ? <Empty title={t("No known people yet")}><p>{t("Add the person with their consent first.")}</p><Link className="btn" to="/admin/people">{t("Go to Known people")}</Link></Empty> : <>
        <p className="muted">{t("The face in this event image is added to the person's photos. Only use it if it is really them.")}</p>
        <Field label={t("Person")}><Select id="teach-person" label={t("Person")} value={chosen?.id ?? null} placeholder={t("Choose person")} onChange={setPid} options={people.map((p) => ({ value: p.id, label: p.name }))} /></Field>
        <div className="dlg-foot"><button type="button" className="btn" onClick={onClose}>{t("Cancel")}</button><button className="btn primary" disabled={busy || !chosen} onClick={() => chosen && save(chosen)}>{t("Add face")}</button></div>
      </>}
    </Dialog>
  );
}

/** Löschen nur für Administratoren, mit Grund fürs Protokoll. Etwa wenn jemand nach DSGVO die Löschung verlangt. */
function DeleteEventDialog({ e, onClose, onDeleted }: { e: Ev; onClose: () => void; onDeleted: () => void }) {
  const [reason, setReason] = useState("");
  const [busy, run] = useBusy();
  const go = () => run(async () => {
    await api(apiPath`/events/${e.id}`, "DELETE", { reason: reason.trim(), recording: true });
    toast(t("Event deleted."));
    onDeleted();
  });
  return (
    <Dialog title={t("Delete event?")} onClose={onClose}>
      <p>{t("This deletes the event and its recording from the server, including lead-in and follow-up. Parts another event still needs are kept. This cannot be undone.")}</p>
      <Field label={t("Reason")} hint={t("Recorded in the audit log.")}><textarea className="input" value={reason} maxLength={500} onChange={(x) => setReason(x.target.value)} /></Field>
      <div className="dlg-foot">
        <button className="btn" onClick={onClose}>{t("Cancel")}</button>
        <button className="btn danger" disabled={busy || reason.trim().length < 3} onClick={go}><Trash2 size={17} />{t("Delete event")}</button>
      </div>
    </Dialog>
  );
}

type Action = { label: string; icon: React.ReactNode; run: () => void; danger?: boolean; disabled?: boolean };
/** Seltenere Aktionen des Ereignisses hinter "…", damit der Dialog auf einen Bildschirm passt. Wie "Weitere Werkzeuge" im Livebild. */
function MoreActions({ items }: { items: (Action | false)[] }) {
  const btn = useRef<HTMLButtonElement>(null);
  const p = usePop(btn, "start");
  const list = items.filter(Boolean) as Action[];
  if (!list.length) return null;
  return (
    <>
      <button ref={btn} type="button" className={`btn quiet icon ${p.open ? "on" : ""}`} style={{ marginRight: "auto" }} popoverTarget={p.id} aria-label={t("More actions")} title={t("More actions")} aria-haspopup="menu" aria-expanded={p.open}><MoreHorizontal size={19} /></button>
      {p.portal(
        <div className="menu-list" role="menu">{list.map((i) => (
          <button key={i.label} type="button" role="menuitem" className={i.danger ? "danger" : ""} disabled={i.disabled} onClick={() => { p.hide(); i.run(); }}>{i.icon}<span>{i.label}</span></button>
        ))}</div>,
      )}
    </>
  );
}

export function EventDialog({ e, onClose, onChange, onDeleted }: { e: Ev; onClose: () => void; onChange: (e: Ev) => void; onDeleted?: () => void }) {
  const { cams, can, me } = useApp();
  const nav = useNavigate();
  const cam = cams.find((c) => c.id === e.camera_id);
  const [note, setNote] = useState(e.note);
  const [range, setRange] = useState<[number, number] | null>(null);
  const [teach, setTeach] = useState(false);
  const [del, setDel] = useState(false);
  const [busy, run] = useBusy();
  const patch = (b: object, msg: string) => run(async () => { onChange(await api<Ev>(`/events/${e.id}`, "PATCH", b)); toast(msg); });
  const review = can(e.camera_id, "review");
  if (range && cam) return <ExportDialog cam={cam} range={range} onRange={setRange} onClose={() => setRange(null)} />;
  if (teach) return <TeachDialog e={e} onClose={() => setTeach(false)} />;
  if (del) return <DeleteEventDialog e={e} onClose={() => setDel(false)} onDeleted={() => { onDeleted?.(); onClose(); }} />;
  return (
    <Dialog wide title={`${evTitle(e)}, ${cam?.name ?? ""}`} onClose={onClose}>
      {e.has_snapshot && <div className="still ev-still" style={css(evColor(e.label))}><Img path={apiPath`/events/${e.id}/snapshot.jpg`} alt={t("Event snapshot")} />{e.box && <div className="bbox" style={{ left: `${e.box[0] * 100}%`, top: `${e.box[1] * 100}%`, width: `${(e.box[2] - e.box[0]) * 100}%`, height: `${(e.box[3] - e.box[1]) * 100}%` }} />}</div>}
      <dl className="kv ev-kv">
        <dt>{t("Time")}</dt><dd className="num">{fDateTime(e.start)}{e.end ? `, ${fDuration(e.end - e.start)}` : `, ${t("still in progress")}`}</dd>
        {e.person && <><dt>{t("Recognised")}</dt><dd><span className="who"><i className="dot" style={css(evColor("person"))} />{matchText(e)}</span></dd></>}
        <dt>{t("Detected by")}</dt><dd>{e.sources.map((s) => SRC[s] ?? s).join(` ${t("and")} `)}{e.score > 0 && e.sources.includes("server") && ` ${t("({p}% confidence)", { p: Math.round(e.score * 100) })}`}</dd>
        {e.zone && <><dt>{t("Zone")}</dt><dd>{e.zone}</dd></>}
        <dt>{t("Acknowledged")}</dt><dd>{e.reviewed_by ? who(e.reviewed_by) : t("not yet")}</dd>
        <dt>{t("Retention status")}</dt><dd>{e.locked ? t("kept, not deleted automatically") : t("deleted when the retention period ends")}</dd>
      </dl>
      {review && <Field label={t("Note")}><textarea id="ev-note" className="input" value={note} maxLength={2000} onChange={(x) => setNote(x.target.value)} onBlur={() => note !== e.note && patch({ note }, t("Note saved."))} /></Field>}
      <div className="dlg-foot">
        <MoreActions items={[
          review && { label: e.locked ? t("Stop keeping") : t("Keep event"), icon: e.locked ? <LockOpen size={17} /> : <Lock size={17} />, disabled: busy, run: () => patch({ locked: !e.locked }, e.locked ? t("Event no longer kept.") : t("Event kept.")) },
          me.role === "admin" && e.label === "person" && e.has_snapshot && { label: t("Teach face…"), icon: <ScanFace size={17} />, run: () => setTeach(true) },
          // Aufbewahrte Ereignisse lassen sich erst löschen, wenn sie nicht mehr aufbewahrt werden. Laufende gar nicht.
          me.role === "admin" && e.end != null && !e.locked && { label: t("Delete…"), icon: <Trash2 size={17} />, danger: true, run: () => setDel(true) },
        ]} />
        {review && <button className="btn" disabled={busy} onClick={() => patch({ reviewed: !e.reviewed_by }, e.reviewed_by ? t("Event reopened.") : t("Event acknowledged."))}>{e.reviewed_by ? t("Reopen") : t("Acknowledge")}</button>}
        {can(e.camera_id, "export") && <button className="btn" onClick={() => setRange([e.start - 10, (e.end ?? e.start + 30) + 10])}>{t("Export")}</button>}
        <button className="btn primary" onClick={() => nav(`/live?k=${e.camera_id}&t=${Math.floor(e.start)}`)}><Play size={17} />{t("View recording")}</button>
      </div>
    </Dialog>
  );
}
