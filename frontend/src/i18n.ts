// Sprachen. Im Code steht Englisch, das ist auch die Vorgabe. Jede weitere Sprache ist ein Sprachpaket unter locales/,
// das englische Sätze auf die Übersetzung abbildet. Fehlt eine Übersetzung, erscheint der englische Satz.
//
//   t("Save settings")                         → "Einstellungen speichern"
//   t("{n} cameras online", { n: 3 })          → Platzhalter in geschweiften Klammern
//   plural(n, "{n} camera", "{n} cameras")     → Einzahl und Mehrzahl
import de from "./locales/de";

export type Lang = "en" | "de";
export const LANGS: { value: Lang; label: string }[] = [{ value: "en", label: "English" }, { value: "de", label: "Deutsch" }];
const PACKS: Record<Lang, Record<string, string>> = { en: {}, de };
const KEY = "ophanim-lang";

let lang: Lang = (() => {
  try { const s = localStorage.getItem(KEY); if (s === "en" || s === "de") return s; } catch { /* ohne Speicher gilt die Vorgabe */ }
  return "en";
})();
if (typeof document !== "undefined") document.documentElement.lang = lang;

export const getLang = () => lang;
/** Für Datum und Zahlen: Englisch mit europäischer Schreibweise (27/11/2026, 24 Stunden). */
export const locale = () => (lang === "de" ? "de-DE" : "en-GB");

/**
 * Stellt die Sprache um. Weil jeder Text beim Zeichnen übersetzt wird, lädt die Seite danach neu.
 * Gibt true zurück, wenn neu geladen wird.
 */
export function applyLang(l: string | undefined | null): boolean {
  const next: Lang = l === "de" ? "de" : "en";
  try { localStorage.setItem(KEY, next); } catch { /* egal */ }
  if (next === lang) return false;
  location.reload();
  return true;
}

export function t(en: string, vars?: Record<string, string | number>): string {
  const s = (lang === "en" ? en : PACKS[lang][en]) ?? en;
  return vars ? s.replace(/\{(\w+)\}/g, (m, k: string) => (k in vars ? String(vars[k]) : m)) : s;
}

/** Einzahl oder Mehrzahl, {n} wird ersetzt. Beide Formen stehen einzeln im Sprachpaket. */
export const plural = (n: number, one: string, other: string, vars?: Record<string, string | number>) => t(n === 1 ? one : other, { n: n.toLocaleString(locale()), ...vars });

/** Die KI steht in Protokoll und Quittierungen als "KI:Name" (gespeichert, Teil der Hash-Kette). Angezeigt wird es übersetzt. */
export const who = (user: string) => (user.startsWith("KI:") ? t("AI: {name}", { name: user.slice(3) }) : user);
