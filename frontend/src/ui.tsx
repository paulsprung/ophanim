import { Eye, EyeOff, Plus, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError, type Sched } from "./api";
import { NumInput, TimeInput } from "./fields";
import { t } from "./i18n";

// ---------------------------------------------------------------- Hinweise

type Toast = { id: number; text: string; bad?: boolean; action?: { label: string; run: () => void } };
let push: (t: Omit<Toast, "id">) => void = () => {};
export const toast = (text: string, action?: Toast["action"]) => push({ text, action });
export const toastError = (e: unknown) => {
  if (e instanceof ApiError && e.code === "cancelled") return;
  push({ text: e instanceof Error ? e.message : String(e), bad: true });
};

export function Toasts() {
  const [list, set] = useState<Toast[]>([]);
  useEffect(() => {
    let n = 0;
    push = (t) => {
      const id = ++n;
      set((l) => [...l.slice(-3), { ...t, id }]);
      setTimeout(() => set((l) => l.filter((x) => x.id !== id)), t.bad ? 8000 : 5000);
    };
  }, []);
  return (
    <div className="toasts" role="status" aria-live="polite">
      {list.map((t) => (
        <div key={t.id} className={`toast ${t.bad ? "bad" : ""}`}>
          <span>{t.text}</span>
          {t.action && <button onClick={t.action.run}>{t.action.label}</button>}
        </div>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- Dialoge

export function Dialog({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { if (!ref.current?.open) ref.current?.showModal(); }, []);
  return (
    <dialog ref={ref} className={wide ? "wide" : ""} aria-label={title} onCancel={(e) => { e.preventDefault(); onClose(); }}>
      <div className="dlg-head">
        <h2>{title}</h2>
        <button className="btn quiet icon" onClick={onClose} aria-label={t("Close")}><X size={19} /></button>
      </div>
      <div className="dlg-body">{children}</div>
    </dialog>
  );
}

type Ask = { title: string; text: string; ok: string; tone: "danger" | "primary"; resolve: (v: boolean) => void };
let openAsk: (a: Ask) => void = () => {};
/** Rückfrage vor nicht umkehrbaren Aktionen. tone="primary", wenn nichts verloren geht (zum Beispiel ein Update). */
export const ask = (title: string, text: string, ok: string, tone: "danger" | "primary" = "danger") => new Promise<boolean>((resolve) => openAsk({ title, text, ok, tone, resolve }));

export function AskHost() {
  const [a, set] = useState<Ask | null>(null);
  useEffect(() => { openAsk = set; }, []);
  if (!a) return null;
  const done = (v: boolean) => { set(null); a.resolve(v); };
  return (
    <Dialog title={a.title} onClose={() => done(false)}>
      <p>{a.text}</p>
      <div className="dlg-foot">
        <button className="btn" onClick={() => done(false)}>{t("Cancel")}</button>
        <button className={`btn ${a.tone}`} onClick={() => done(true)}>{a.ok}</button>
      </div>
    </Dialog>
  );
}

// ---------------------------------------------------------------- Felder

export function Field({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  return <label className="field"><span>{label}</span>{children}{hint && <small>{hint}</small>}</label>;
}

// ---------------------------------------------------------------- Bausteine für Einstellungen und Listen
// Eine Seite besteht aus Kästen (Section). Ein Kasten hat einen Titel und Zeilen (Row): Beschriftung links, Bedienelement rechts
// in einer festen Spalte. So stehen alle Regler einer Seite untereinander, egal wie lang die Beschriftung ist.

/** Kasten mit Titel. flush: ohne Innenabstand, für Tabellen. tone="danger" für Löschen und Ähnliches. */
export function Section({ title, about, action, children, flush, tone }: { title?: string; about?: ReactNode; action?: ReactNode; children: ReactNode; flush?: boolean; tone?: "danger" }) {
  return (
    <section className={`panel ${flush ? "flush" : ""} ${tone ?? ""}`}>
      {(title || action) && <header className="panel-head"><div>{title && <h2>{title}</h2>}{about && <p>{about}</p>}</div>{action}</header>}
      <div className="panel-body">{children}</div>
    </section>
  );
}
/** Eine Einstellung: Name und kurzer Hinweis links, das Bedienelement rechts. */
export function Row({ label, hint, children, as: Tag = "label", wide }: { label: ReactNode; hint?: ReactNode; children: ReactNode; as?: "label" | "div"; wide?: boolean }) {
  return <Tag className={`setting ${wide ? "wide" : ""}`}><div>{label}{hint && <small>{hint}</small>}</div>{children}</Tag>;
}

/** Zahl mit Einheit, rechtsbündig in der Reglerspalte. */
export function NumberUnit({ value, onChange, unit, min, max, label }: { value: number; onChange: (v: number) => void; unit: string; min?: number; max?: number; label?: string }) {
  return <span className={`unit ${unit ? "" : "bare"}`}><NumInput label={label} min={min} max={max} value={value} onChange={(v) => v !== null && onChange(v)} />{unit && <span>{unit}</span>}</span>;
}

/** Mehrfachauswahl als Chips. Leere Auswahl kann für "alle" stehen, dann zeigt allLabel einen eigenen Chip dafür. */
export function Chips<T extends string | number>({ value, options, onChange, allLabel, label }: { value: T[]; options: { value: T; label: ReactNode; color?: string }[]; onChange: (v: T[]) => void; allLabel?: string; label: string }) {
  const flip = (x: T) => onChange(value.includes(x) ? value.filter((y) => y !== x) : [...value, x]);
  return (
    <div className="chips" role="group" aria-label={label}>
      {allLabel && <button type="button" className="chip" aria-pressed={!value.length} onClick={() => onChange([])}>{allLabel}</button>}
      {options.map((o) => <button type="button" key={String(o.value)} className="chip" aria-pressed={value.includes(o.value)} onClick={() => flip(o.value)}>{o.color && <i className="dot" style={{ "--c": o.color } as React.CSSProperties} />}{o.label}</button>)}
    </div>
  );
}

/** Entwurf eines Formulars: weiß, ob etwas geändert wurde, und kann zurückgesetzt werden. */
export function useDraft<T>(base: T) {
  const [f, set] = useState(base);
  const key = JSON.stringify(base);
  useEffect(() => set(base), [key]); // eslint-disable-line react-hooks/exhaustive-deps
  const dirty = JSON.stringify(f) !== key;
  return { f, set, dirty, reset: () => set(base) } as const;
}

/** Leiste unten, sobald etwas geändert ist. Eine Art zu speichern für alle Seiten. */
export function SaveBar({ dirty, busy, onReset, label = t("Save") }: { dirty: boolean; busy: boolean; onReset: () => void; label?: string }) {
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    addEventListener("beforeunload", warn);
    return () => removeEventListener("beforeunload", warn);
  }, [dirty]);
  if (!dirty) return null;
  return <div className="savebar" role="status"><span>{t("Unsaved changes")}</span><button type="button" className="btn quiet" onClick={onReset}>{t("Discard")}</button><button className="btn primary" disabled={busy}>{label}</button></div>;
}

export function PasswordInput({ id, value, onChange, autoComplete, readOnly, onFocusChange }: { id: string; value: string; onChange: (v: string) => void; autoComplete: string; readOnly?: boolean; onFocusChange?: (hidden: boolean) => void }) {
  const [show, setShow] = useState(false);
  const [caps, setCaps] = useState(false);
  const key = (e: React.KeyboardEvent) => setCaps(e.getModifierState("CapsLock"));
  return (
    <span className="pw">
      <input id={id} className="input" type={show ? "text" : "password"} required autoComplete={autoComplete} spellCheck={false} autoCapitalize="none" readOnly={readOnly} maxLength={256} value={value} onChange={(e) => onChange(e.target.value)} onKeyDown={key} onKeyUp={key} onFocus={() => onFocusChange?.(!show)} onBlur={() => { setCaps(false); onFocusChange?.(false); }} />
      <button type="button" tabIndex={-1} aria-label={show ? t("Hide password") : t("Show password")} title={show ? t("Hide password") : t("Show password")} onClick={() => setShow(!show)}>{show ? <EyeOff size={18} /> : <Eye size={18} />}</button>
      {caps && <small>{t("Caps Lock is on")}</small>}
    </span>
  );
}

export function Check({ checked, onChange, label, hint, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: string; hint?: string; disabled?: boolean }) {
  return (
    <label className="check">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span>{label}{hint && <small>{hint}</small>}</span>
    </label>
  );
}

/** Schieberegler mit Wert daneben. label: Name für Bildschirmleser, wenn keine sichtbare Beschriftung das Feld umschließt. */
export function Range({ value, min, max, step = 1, onCommit, unit = "", live, label, disabled }: { value: number; min: number; max: number; step?: number; onCommit: (v: number) => void; unit?: string; live?: boolean; label?: string; disabled?: boolean }) {
  const [v, set] = useState(value);
  useEffect(() => set(value), [value]);
  return (
    <div className="rangewrap">
      <input type="range" aria-label={label} disabled={disabled} aria-valuetext={unit ? `${v}${unit}` : undefined} min={min} max={max} step={step} value={v} onChange={(e) => { set(+e.target.value); if (live) onCommit(+e.target.value); }} onPointerUp={() => v !== value && onCommit(v)} onKeyUp={() => v !== value && onCommit(v)} />
      <span className="num">{v}{unit}</span>
    </div>
  );
}

export function Seg<T extends string | number>({ value, options, onChange, label, className }: { value: T; options: { value: T; label: ReactNode }[]; onChange: (v: T) => void; label: string; className?: string }) {
  return (
    <div className={className ? `seg ${className}` : "seg"} role="group" aria-label={label}>
      {options.map((o) => <button key={String(o.value)} type="button" aria-pressed={o.value === value} onClick={() => onChange(o.value)}>{o.label}</button>)}
    </div>
  );
}

const DAYS = [t("Mon"), t("Tue"), t("Wed"), t("Thu"), t("Fri"), t("Sat"), t("Sun")];
export function ScheduleEdit({ value, onChange, empty }: { value: Sched[]; onChange: (v: Sched[]) => void; empty?: string }) {
  const patch = (i: number, p: Partial<Sched>) => onChange(value.map((s, j) => (i === j ? { ...s, ...p } : s)));
  return (
    <div className="stack tight">
      {!value.length && empty && <span className="muted small">{empty}</span>}
      {value.map((s, i) => (
        <div className="row" key={i}>
          <div className="days">
            {DAYS.map((d, n) => (
              <button type="button" key={d} aria-pressed={s.days.includes(n)} onClick={() => patch(i, { days: s.days.includes(n) ? s.days.filter((x) => x !== n) : [...s.days, n].sort() })}>{d}</button>
            ))}
          </div>
          <TimeInput label={t("Start")} value={s.start} onChange={(v) => patch(i, { start: v })} />
          <span>{t("to")}</span>
          <TimeInput label={t("End")} value={s.end} onChange={(v) => patch(i, { end: v })} />
          <button type="button" className="btn quiet icon" aria-label={t("Remove time range")} onClick={() => onChange(value.filter((_, j) => j !== i))}><X size={17} /></button>
        </div>
      ))}
      <div><button type="button" className="btn" onClick={() => onChange([...value, { days: [0, 1, 2, 3, 4], start: "18:00", end: "06:00" }])}><Plus size={17} aria-hidden />{t("Add time range")}</button></div>
    </div>
  );
}

// ---------------------------------------------------------------- Daten laden

export function useLoad<T>(path: string | null, every = 0) {
  const [data, set] = useState<T | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    if (!path) return;
    try { set(await api<T>(path)); setError(""); } catch (e) { setError((e as Error).message); }
  }, [path]);
  useEffect(() => {
    load();
    if (!every) return;
    const t = setInterval(() => document.visibilityState === "visible" && load(), every);
    return () => clearInterval(t);
  }, [load, every]);
  return { data, error, reload: load, set };
}

/** Führt eine Aktion aus, sperrt währenddessen und zeigt Fehler an. */
export function useBusy() {
  const [busy, set] = useState(false);
  const run = async (f: () => Promise<unknown>) => {
    set(true);
    try { await f(); return true; } catch (e) { toastError(e); return false; } finally { set(false); }
  };
  return [busy, run] as const;
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return <div className="empty"><strong>{title}</strong>{children}</div>;
}

/** Hinweis neben jedem Link zum Stammzertifikat. Einen Fingerabdruck rechnet die Seite bewusst nicht selbst aus: Wer die
 * Seite nach einer weggeklickten Zertifikatswarnung sieht, könnte von einem Angreifer stammen, der zu seinem gefälschten
 * Zertifikat den echten Fingerabdruck anzeigt. Verlässlich ist nur, was das Gerät beim Installieren zeigt. */
export function CertHint() {
  return <span className="muted small certhint">{t("When installing, your device shows a fingerprint. It must match the one shown at the end of the installation.")}</span>;
}
