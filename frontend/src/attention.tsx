import { Bell, ChevronRight } from "lucide-react";
import { useRef } from "react";
import { Link } from "react-router-dom";
import { fBytes } from "./api";
import { useApp, useMessages } from "./app";
import { usePop } from "./fields";
import { plural, t } from "./i18n";
import { useLoad } from "./ui";

interface Overview {
  cameras: { id: number; name: string; enabled: boolean; online: boolean; problems: string[] }[];
  storage?: { total: number; used: number; needed_for_retention: number; fits: boolean };
  findings?: { severity: "high" | "medium" | "low"; text: string; where: string; link?: string }[];
}
export type Todo = { key: string; tone: "bad" | "warn"; title: string; text?: string; to: string };

/** Was jemand tun muss: Kameras ohne Verbindung, zu wenig Platz, wichtige Punkte der Sicherheitsprüfung. */
export function useAttention(): Todo[] {
  const { me } = useApp();
  const { data: ov, reload } = useLoad<Overview>("/overview", 30000);
  useMessages((m) => { if (m.type === "camera") reload(); });
  const admin = me.role === "admin";
  return [
    ...(ov?.cameras ?? []).filter((c) => c.enabled && (!c.online || c.problems.length)).map((c): Todo => ({
      key: `c${c.id}`, tone: c.online ? "warn" : "bad", title: c.name, text: c.problems[0] ?? t("no connection"), to: admin ? `/admin/cameras/${c.id}` : `/live?k=${c.id}`,
    })),
    ...(ov?.storage && !ov.storage.fits ? [{ key: "disk", tone: "warn" as const, title: t("Not enough storage"), text: t("The retention periods need about {size} more space.", { size: fBytes(Math.max(0, ov.storage.needed_for_retention - (ov.storage.total - ov.storage.used))) }), to: "/admin/system" }] : []),
    // Eine neue Version zeigt die Update-Karte unter System, hier wäre sie doppelt.
    ...(ov?.findings ?? []).filter((x) => x.severity !== "low" && x.where !== "update").map((x, i): Todo => ({
      key: `f${i}`, tone: x.severity === "high" ? "bad" : "warn", title: x.text, to: x.link ?? (x.where === "users" ? "/admin/users" : "/admin/system"),
    })),
  ];
}

/** Glocke in der Leiste. Die Zahl zeigt, wie viel offen ist, die Farbe, wie dringend. Ein Klick öffnet die Liste. */
export function AttentionBell() {
  const todo = useAttention();
  const btn = useRef<HTMLButtonElement>(null);
  const p = usePop(btn, "start", "right");
  const urgent = todo.some((x) => x.tone === "bad");
  const label = todo.length ? plural(todo.length, "{n} alert", "{n} alerts") : t("No alerts");
  return (
    <>
      <button ref={btn} type="button" className={`railbtn ${p.open ? "on" : ""}`} popoverTarget={p.id} aria-label={label} aria-expanded={p.open}>
        <Bell size={21} strokeWidth={1.7} aria-hidden /><span>{t("Alerts")}</span>
        {!!todo.length && <span className={`badge ${urgent ? "bad" : ""}`} aria-hidden>{todo.length}</span>}
      </button>
      {p.portal(
        <div className="bell">
          <header><b>{todo.length ? t("Needs attention") : t("All good")}</b></header>
          {todo.length ? (
            <div className="todo">{todo.map((x) => (
              <Link key={x.key} to={x.to} onClick={() => p.hide()}><span className={`lamp ${x.tone}`} /><span className="grow">{x.title}{x.text && <small>{x.text}</small>}</span><ChevronRight size={16} /></Link>
            ))}</div>
          ) : <p className="muted small">{t("All cameras are running and nothing is pending.")}</p>}
        </div>,
      )}
    </>
  );
}
