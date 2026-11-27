import { CalendarDays, Check, ChevronDown, ChevronLeft, ChevronRight, ImageUp } from "lucide-react";
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";
import { toLocalInput } from "./api";
import { getLang, locale, t as tr } from "./i18n";

const nowS = () => Date.now() / 1000;

// Eigene Eingabefelder statt der Browser-Bausteine. Die sehen je nach Browser und Systemsprache anders aus
// (mm/dd/yyyy, AM/PM, weiße Listen) und lassen sich nicht an die Oberfläche anpassen.
// Aufklappendes liegt im Top-Layer (popover), damit es weder von Kästen noch von Dialogen abgeschnitten wird.

// ---------------------------------------------------------------- Aufklapper

export function usePop<T extends HTMLElement>(anchor: RefObject<T | null>, align: "start" | "end" = "start", side: "below" | "right" = "below") {
  const id = "pop" + useId().replace(/[^a-zA-Z0-9]/g, "");
  const pop = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [host, setHost] = useState<Element | null>(null);
  // In einem modalen Dialog ist alles außerhalb des Dialogs gesperrt, deshalb hängt der Aufklapper im Dialog.
  useLayoutEffect(() => setHost(anchor.current?.closest("dialog") ?? document.body), [anchor]);
  const place = useCallback(() => {
    const a = anchor.current, p = pop.current;
    if (!a || !p) return;
    const r = a.getBoundingClientRect();
    if (side === "below") p.style.minWidth = `${Math.round(r.width)}px`;
    const w = p.offsetWidth, h = p.offsetHeight, vw = innerWidth, vh = innerHeight;
    let top = r.bottom + 4, left = align === "end" ? r.right - w : r.left;
    if (side === "right") {
      // Neben dem Auslöser, unten bündig: so öffnet sich etwas aus der Leiste heraus in die Seite.
      left = r.right + 8;
      top = r.bottom - h;
    } else if (top + h > vh - 8 && r.top - 4 - h > 8) top = r.top - 4 - h;
    top = Math.max(8, Math.min(top, vh - h - 8));
    left = Math.max(8, Math.min(left, vw - w - 8));
    p.style.top = `${Math.round(top)}px`;
    p.style.left = `${Math.round(left)}px`;
  }, [anchor, align, side]);
  useEffect(() => {
    const p = pop.current;
    if (!p) return;
    const t = (e: Event) => { const o = (e as ToggleEvent).newState === "open"; setOpen(o); if (o) place(); };
    p.addEventListener("toggle", t);
    return () => p.removeEventListener("toggle", t);
  }, [place, host]);
  useEffect(() => {
    if (!open) return;
    const outside = (e: Event) => { if (!pop.current?.contains(e.target as Node)) place(); };
    addEventListener("resize", place);
    addEventListener("scroll", outside, true);
    return () => { removeEventListener("resize", place); removeEventListener("scroll", outside, true); };
  }, [open, place]);
  const hide = () => { try { pop.current?.hidePopover(); } catch { /* schon zu */ } };
  const show = () => { try { pop.current?.showPopover(); } catch { /* schon offen */ } };
  const portal = (children: ReactNode, className = "") =>
    host ? createPortal(<div ref={pop} id={id} popover="auto" className={`pop ${className}`} onClick={(e) => e.stopPropagation()}>{children}</div>, host) : null;
  return { id, open, place, hide, show, portal };
}

// ---------------------------------------------------------------- Auswahlliste

export type Opt<T> = { value: T; label: string; hint?: string };

/** Auswahlliste. Ab 12 Einträgen mit Suchfeld. value null zeigt den Platzhalter, etwa für "Kamera hinzufügen". */
export function Select<T extends string | number>({ value, options, onChange, label, placeholder = "", disabled, id, style, compact }: {
  value: T | null; options: Opt<T>[]; onChange: (v: T) => void; label?: string; placeholder?: string; disabled?: boolean; id?: string; style?: CSSProperties; compact?: boolean;
}) {
  const btn = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const p = usePop(btn);
  const [q, setQ] = useState("");
  const [act, setAct] = useState(0);
  const searchable = options.length > 12;
  const shown = useMemo(() => (q ? options.filter((o) => o.label.toLowerCase().includes(q.trim().toLowerCase())) : options), [q, options]);
  const cur = options.find((o) => o.value === value);
  useEffect(() => {
    if (!p.open) return;
    setQ("");
    setAct(Math.max(0, options.findIndex((o) => o.value === value)));
    (searchable ? search.current : list.current)?.focus();
  }, [p.open]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { list.current?.querySelector<HTMLElement>(`[data-i="${act}"]`)?.scrollIntoView({ block: "nearest" }); }, [act, p.open]);
  useLayoutEffect(() => { if (p.open) p.place(); }, [shown.length]); // eslint-disable-line react-hooks/exhaustive-deps
  const pick = (o: Opt<T>) => { p.hide(); btn.current?.focus(); if (o.value !== value) onChange(o.value); };
  const keys = (e: KeyboardEvent) => {
    const n = shown.length;
    if (e.key === "ArrowDown") setAct((a) => Math.min(n - 1, a + 1));
    else if (e.key === "ArrowUp") setAct((a) => Math.max(0, a - 1));
    else if (e.key === "Home" && !searchable) setAct(0);
    else if (e.key === "End" && !searchable) setAct(n - 1);
    else if (e.key === "Enter") { if (shown[act]) pick(shown[act]); }
    else if (e.key === "Tab") { p.hide(); return; }
    else if (!searchable && e.key.length === 1) {
      const i = shown.findIndex((o) => o.label.toLowerCase().startsWith(e.key.toLowerCase()));
      if (i >= 0) setAct(i);
      return;
    } else return;
    e.preventDefault();
  };
  return (
    <>
      <button type="button" ref={btn} id={id} className={`input select ${compact ? "compact" : ""}`} popoverTarget={p.id} disabled={disabled} style={style}
        aria-haspopup="listbox" aria-expanded={p.open} aria-label={label ? `${label}: ${cur?.label ?? placeholder}` : undefined}
        onKeyDown={(e) => { if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); p.show(); } }}>
        <span className={cur ? "" : "ph"}>{cur?.label ?? placeholder}</span><ChevronDown size={16} aria-hidden />
      </button>
      {p.portal(<>
        {searchable && <input ref={search} className="input" type="search" placeholder={tr("Type to search")} aria-label={tr("Search the list")} value={q} onChange={(e) => { setQ(e.target.value); setAct(0); }} onKeyDown={keys} />}
        <ul ref={list} role="listbox" tabIndex={-1} aria-label={label} aria-activedescendant={shown[act] ? `${p.id}-${act}` : undefined} onKeyDown={keys}>
          {shown.map((o, i) => (
            <li key={String(o.value)} id={`${p.id}-${i}`} data-i={i} role="option" aria-selected={o.value === value} className={i === act ? "act" : ""} onPointerMove={() => i !== act && setAct(i)} onClick={() => pick(o)}>
              <span>{o.label}{o.hint && <small>{o.hint}</small>}</span>{o.value === value && <Check size={16} aria-hidden />}
            </li>
          ))}
          {!shown.length && <li className="none">{tr("Nothing found")}</li>}
        </ul>
      </>, "menu")}
    </>
  );
}

// ---------------------------------------------------------------- Zahlen

// Dezimaltrenner nach Sprache. Eingegeben werden darf beides.
const fmtNum = (v: number | null | undefined) => (v === null || v === undefined || Number.isNaN(v) ? "" : getLang() === "de" ? String(+v.toFixed(2)).replace(".", ",") : String(+v.toFixed(2)));
const parseNum = (t: string) => (t.trim() === "" ? NaN : Number(t.trim().replace(",", ".")));

/** Zahlenfeld ohne Pfeilchen. Während des Tippens darf es leer oder außerhalb der Grenzen sein, erst beim Verlassen wird begrenzt. */
export function NumInput({ value, onChange, min, max, step = 1, label, id, optional, style, decimals }: {
  value: number | null | undefined; onChange: (v: number | null) => void; min?: number; max?: number; step?: number; label?: string; id?: string; optional?: boolean; style?: CSSProperties; decimals?: boolean;
}) {
  const [t, setT] = useState(fmtNum(value));
  const editing = useRef(false);
  useEffect(() => { if (!editing.current) setT(fmtNum(value)); }, [value]);
  const ok = (n: number) => !Number.isNaN(n) && (min === undefined || n >= min) && (max === undefined || n <= max);
  const clamp = (n: number) => Math.min(max ?? Infinity, Math.max(min ?? -Infinity, n));
  const commit = () => {
    editing.current = false;
    const n = parseNum(t);
    if (Number.isNaN(n)) {
      if (optional) { setT(""); if (value !== null && value !== undefined) onChange(null); }
      else setT(fmtNum(value));
      return;
    }
    const c = clamp(decimals ? n : Math.round(n));
    setT(fmtNum(c));
    if (c !== value) onChange(c);
  };
  return (
    <input className="input num" type="text" inputMode={decimals ? "decimal" : "numeric"} autoComplete="off" id={id} aria-label={label} style={style} value={t}
      onFocus={() => { editing.current = true; }}
      onChange={(e) => {
        const raw = e.target.value.replace(decimals ? /[^\d,.-]/g : /[^\d-]/g, "");
        setT(raw);
        const n = parseNum(raw);
        if (raw === "" && optional) onChange(null);
        else if (ok(n) && n !== value) onChange(decimals ? n : Math.round(n));
      }}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === "Enter") commit();
        if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
        e.preventDefault();
        const base = Number.isNaN(parseNum(t)) ? (min ?? 0) : parseNum(t);
        const n = clamp(base + (e.key === "ArrowUp" ? 1 : -1) * step * (e.shiftKey ? 10 : 1));
        setT(fmtNum(n));
        onChange(n);
      }} />
  );
}

// ---------------------------------------------------------------- Uhrzeit

const two = (n: number) => String(n).padStart(2, "0");

/** "7" → 07:00, "730" → 07:30, "22.4" → 22:04 ... gibt null zurück, wenn es keine Uhrzeit ist. */
function parseTime(t: string, seconds: boolean): string | null {
  const s = t.trim();
  let h: number, m = 0, sec = 0;
  const parts = s.split(/[:.\s]/).filter(Boolean);
  if (parts.length > 1) [h, m, sec = 0] = parts.map(Number);
  else if (/^\d{1,2}$/.test(s)) h = +s;
  else if (/^\d{3,4}$/.test(s)) { h = +s.slice(0, -2); m = +s.slice(-2); }
  else if (/^\d{5,6}$/.test(s)) { h = +s.slice(0, -4); m = +s.slice(-4, -2); sec = +s.slice(-2); }
  else return null;
  if (![h, m, sec].every(Number.isInteger) || h > 23 || m > 59 || sec > 59 || h < 0 || m < 0 || sec < 0) return null;
  return `${two(h)}:${two(m)}${seconds ? `:${two(sec)}` : ""}`;
}

/** Uhrzeit im 24-Stunden-Format. Tippen wie auf einer Uhr: 2243 wird 22:43. Pfeiltasten: Minuten, mit Umschalt Stunden. */
export function TimeInput({ value, onChange, label, seconds = false, id }: { value: string; onChange: (v: string) => void; label?: string; seconds?: boolean; id?: string }) {
  const [t, setT] = useState(value);
  const editing = useRef(false);
  useEffect(() => { if (!editing.current) setT(value); }, [value]);
  const commit = () => {
    editing.current = false;
    const v = parseTime(t, seconds);
    if (!v) { setT(value); return; }
    setT(v);
    if (v !== value) onChange(v);
  };
  return (
    <input className={`input num time ${seconds ? "sec" : ""}`} type="text" inputMode="numeric" autoComplete="off" id={id} aria-label={label} value={t} placeholder={seconds ? "hh:mm:ss" : "hh:mm"}
      onFocus={(e) => { editing.current = true; e.target.select(); }}
      onChange={(e) => {
        setT(e.target.value);
        const v = /^\d{1,2}:\d{2}(:\d{2})?$/.test(e.target.value.trim()) ? parseTime(e.target.value, seconds) : null;
        if (v && v !== value) onChange(v);
      }}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === "Enter") { e.preventDefault(); commit(); }
        if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
        e.preventDefault();
        const v = parseTime(t, true) ?? "00:00:00";
        const [h, m, s] = v.split(":").map(Number);
        const total = ((h * 60 + m + (e.key === "ArrowUp" ? 1 : -1) * (e.shiftKey ? 60 : 1)) % 1440 + 1440) % 1440;
        const n = `${two(Math.floor(total / 60))}:${two(total % 60)}${seconds ? `:${two(s)}` : ""}`;
        setT(n);
        onChange(n);
      }} />
  );
}

// ---------------------------------------------------------------- Datum und Uhrzeit

// Monats- und Wochentagsnamen aus dem Browser, passend zur Sprache. Die Woche beginnt am Montag.
const MONTHS = Array.from({ length: 12 }, (_, m) => new Intl.DateTimeFormat(locale(), { month: "long", timeZone: "UTC" }).format(Date.UTC(2024, m, 1)));
const WEEK = Array.from({ length: 7 }, (_, d) => new Intl.DateTimeFormat(locale(), { weekday: "short", timeZone: "UTC" }).format(Date.UTC(2024, 0, 1 + d)).replace(/\.$/, "").slice(0, 2));
const SEP = getLang() === "de" ? "." : "/";
type Parts = { y: number; mo: number; d: number; time: string };

const daysIn = (y: number, mo: number) => new Date(Date.UTC(y, mo, 0)).getUTCDate();
const iso = (y: number, mo: number, d: number) => `${y}-${two(mo)}-${two(d)}`;
function split(v: string): Parts | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}:\d{2}(?::\d{2})?))?/.exec(v);
  return m ? { y: +m[1], mo: +m[2], d: +m[3], time: m[4] ?? "00:00:00" } : null;
}
/** Tag zuerst, mit Punkt oder Schrägstrich: "26.11.2026 22:43", "26/11/26 2243", "26.11. 7:30" oder ISO. */
function parseDate(t: string, ref: Parts, withTime: boolean, seconds: boolean): string | null {
  const s = t.trim();
  if (/^\d{4}-\d{2}-\d{2}/.test(s)) return s.slice(0, withTime ? (seconds ? 19 : 16) : 10).replace(" ", "T");
  const m = /^(\d{1,2})[./](\d{1,2})[./]?(\d{2}|\d{4})?(?:[\s,]+(.+))?$/.exec(s);
  if (!m) return null;
  const d = +m[1], mo = +m[2];
  let y = m[3] ? +m[3] : ref.y;
  if (y < 100) y += 2000;
  if (mo < 1 || mo > 12 || d < 1 || d > daysIn(y, mo)) return null;
  if (!withTime) return iso(y, mo, d);
  const time = m[4] ? parseTime(m[4], true) : ref.time.length === 5 ? `${ref.time}:00` : ref.time;
  if (!time) return null;
  return `${iso(y, mo, d)}T${seconds ? time : time.slice(0, 5)}`;
}
function show(v: string, withTime: boolean, seconds: boolean) {
  const p = split(v);
  if (!p) return "";
  const date = `${two(p.d)}${SEP}${two(p.mo)}${SEP}${p.y}`;
  return withTime ? `${date} ${p.time.slice(0, seconds ? 8 : 5)}` : date;
}

/**
 * Datum oder Datum mit Uhrzeit. Wert im Format von datetime-local ("2026-11-26T22:43[:05]") oder nur "2026-11-26",
 * in der eingestellten Zeitzone. Man kann tippen (26.11.2026 22:43) oder im Kalender wählen.
 */
export function DateTime({ value, onChange, date: dateOnly, seconds = false, clearable, max, label, id, placeholder, emptyTime = "00:00:00" }: {
  value: string; onChange: (v: string) => void; date?: boolean; seconds?: boolean; clearable?: boolean; max?: string; label?: string; id?: string;
  /** Was ein leeres Feld bedeutet, etwa "Beliebig" oder "Bis jetzt". Ohne Angabe das Datumsformat oder "unbefristet". */
  placeholder?: string;
  /** Uhrzeit, wenn ein leeres Feld nur einen Tag bekommt. Für "bis" 23:59:59. */
  emptyTime?: string;
}) {
  const withTime = !dateOnly;
  const box = useRef<HTMLSpanElement>(null);
  const p = usePop(box, "start");
  const [t, setT] = useState(show(value, withTime, seconds));
  const editing = useRef(false);
  useEffect(() => { if (!editing.current) setT(show(value, withTime, seconds)); }, [value, withTime, seconds]);
  const now = () => toLocalInput(nowS()).slice(0, withTime ? (seconds ? 19 : 16) : 10);
  const cur = split(value) ?? { ...split(now())!, time: emptyTime };
  const [view, setView] = useState({ y: cur.y, mo: cur.mo });
  const [focus, setFocus] = useState(cur.d);
  useEffect(() => { if (p.open) { const c = split(value) ?? split(now())!; setView({ y: c.y, mo: c.mo }); setFocus(c.d); } }, [p.open]); // eslint-disable-line react-hooks/exhaustive-deps
  useLayoutEffect(() => { if (p.open) p.place(); }, [view.y, view.mo]); // eslint-disable-line react-hooks/exhaustive-deps
  const grid = useRef<HTMLDivElement>(null);
  const cap = (v: string) => (max && v > max ? max.slice(0, v.length) : v);
  const emit = (v: string) => { const c = cap(v); setT(show(c, withTime, seconds)); if (c !== value) onChange(c); };
  const commit = () => {
    editing.current = false;
    if (!t.trim() && clearable) { if (value) onChange(""); return; }
    const v = parseDate(t, cur, withTime, seconds);
    if (v) emit(v); else setT(show(value, withTime, seconds));
  };
  const time = withTime ? cur.time.slice(0, seconds ? 8 : 5) : "";
  const pickDay = (y: number, mo: number, d: number) => {
    emit(withTime ? `${iso(y, mo, d)}T${time}` : iso(y, mo, d));
    if (!withTime) p.hide();
  };
  const moveMonth = (n: number) => setView(({ y, mo }) => { const i = y * 12 + mo - 1 + n; return { y: Math.floor(i / 12), mo: (i % 12) + 1 }; });
  const first = (new Date(Date.UTC(view.y, view.mo - 1, 1)).getUTCDay() + 6) % 7;
  const total = daysIn(view.y, view.mo);
  const todayIso = toLocalInput(nowS()).slice(0, 10);
  const selIso = value.slice(0, 10);
  const gridKeys = (e: KeyboardEvent) => {
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key];
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pickDay(view.y, view.mo, focus); return; }
    if (!step) return;
    e.preventDefault();
    let d = focus + step;
    if (d < 1) { moveMonth(-1); const i = view.y * 12 + view.mo - 2; d += daysIn(Math.floor(i / 12), (i % 12) + 1); }
    else if (d > total) { d -= total; moveMonth(1); }
    setFocus(d);
    requestAnimationFrame(() => grid.current?.querySelector<HTMLElement>(`[data-d="${d}"]`)?.focus());
  };
  return (
    <span className={`dt ${withTime ? (seconds ? "sec" : "") : "day"}`} ref={box}>
      <input className="input num" type="text" inputMode="numeric" autoComplete="off" id={id} aria-label={label} value={t}
        placeholder={placeholder ?? (withTime ? (clearable ? tr("no end date") : tr("dd/mm/yyyy hh:mm")) : tr("dd/mm/yyyy"))}
        onFocus={() => { editing.current = true; }} onChange={(e) => setT(e.target.value)} onBlur={commit}
        onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); commit(); } if (e.key === "ArrowDown" && e.altKey) p.show(); }} />
      <button type="button" className="dt-btn" popoverTarget={p.id} aria-label={label ? `${label}, ${tr("calendar")}` : tr("Calendar")} title={tr("Calendar")}><CalendarDays size={17} /></button>
      {p.portal(
        <div className="cal">
          <div className="cal-head">
            <b>{MONTHS[view.mo - 1]} {view.y}</b>
            <button type="button" className="btn quiet icon" aria-label={tr("Previous month")} onClick={() => moveMonth(-1)}><ChevronLeft size={18} /></button>
            <button type="button" className="btn quiet icon" aria-label={tr("Next month")} onClick={() => moveMonth(1)}><ChevronRight size={18} /></button>
          </div>
          <div className="cal-grid" role="grid" aria-label={`${MONTHS[view.mo - 1]} ${view.y}`} ref={grid} onKeyDown={gridKeys}>
            {WEEK.map((w) => <span key={w} className="wd" aria-hidden>{w}</span>)}
            {Array.from({ length: first }, (_, i) => <span key={`x${i}`} />)}
            {Array.from({ length: total }, (_, i) => {
              const d = i + 1, at = iso(view.y, view.mo, d), late = !!max && at > max.slice(0, 10);
              return (
                <button type="button" key={d} data-d={d} tabIndex={d === Math.min(focus, total) ? 0 : -1} disabled={late}
                  className={`${at === todayIso ? "today" : ""}`} aria-pressed={at === selIso} aria-label={new Intl.DateTimeFormat(locale(), { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }).format(Date.UTC(view.y, view.mo - 1, d))}
                  onClick={() => { setFocus(d); pickDay(view.y, view.mo, d); }}>{d}</button>
              );
            })}
          </div>
          <div className="cal-foot">
            {withTime && <label className="row tight"><span className="muted small">{tr("Time of day")}</span><TimeInput label={tr("Time of day")} seconds={seconds} value={time || (seconds ? "00:00:00" : "00:00")} onChange={(v) => emit(`${iso(cur.y, cur.mo, cur.d)}T${v}`)} /></label>}
            <span className="grow" />
            {clearable && value && <button type="button" className="btn quiet" onClick={() => { onChange(""); setT(""); p.hide(); }}>{tr("Clear")}</button>}
            <button type="button" className="btn quiet" onClick={() => { emit(now()); if (!withTime) p.hide(); }}>{withTime ? tr("Now") : tr("Today")}</button>
            {withTime && <button type="button" className="btn" onClick={() => p.hide()}>{tr("Done")}</button>}
          </div>
        </div>,
      )}
    </span>
  );
}

// ---------------------------------------------------------------- Datei

/** Datei wählen oder hineinziehen. Statt des Browser-Feldes, das je nach System anders aussieht und "Keine Datei ausgewählt" zeigt. */
export function FileDrop({ accept, onFile, disabled, hint }: { accept: string; onFile: (f: File) => void; disabled?: boolean; hint?: string }) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [name, setName] = useState("");
  const [bad, setBad] = useState(false);
  const take = (f?: File) => {
    if (!f) return;
    const ok = accept.split(",").some((a) => f.type === a.trim());
    setBad(!ok);
    setName(ok ? f.name : "");
    if (ok) onFile(f);
  };
  return (
    <div className={`drop ${over ? "over" : ""} ${disabled ? "off" : ""}`}
      onDragOver={(e) => { e.preventDefault(); if (!disabled) setOver(true); }} onDragLeave={() => setOver(false)}
      onDrop={(e) => { e.preventDefault(); setOver(false); if (!disabled) take(e.dataTransfer.files[0]); }}>
      <ImageUp size={22} aria-hidden />
      <span className="grow"><b>{name || tr("Drop a file here")}</b><small className={bad ? "bad" : ""}>{bad ? tr("This file type is not supported.") : hint}</small></span>
      <button type="button" className="btn" disabled={disabled} onClick={() => input.current?.click()}>{tr("Choose file")}</button>
      <input ref={input} type="file" accept={accept} hidden onChange={(e) => { take(e.target.files?.[0]); e.target.value = ""; }} />
    </div>
  );
}
