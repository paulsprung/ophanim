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

// Merker für das eine Neuladen je Sprachwechsel, siehe applyLang.
const RELOAD = "ophanim-lang-reload";

// Die gewählte Sprache dieser Seite. Ohne localStorage (gesperrt, privates Fenster) hilft sessionStorage, sonst gilt die Vorgabe.
const lang: Lang = (() => {
  for (const s of [() => localStorage, () => sessionStorage]) {
    try { const v = s().getItem(KEY); if (v === "en" || v === "de") return v; } catch { /* ohne Speicher */ }
  }
  return "en";
})();
let reloading = false;
if (typeof document !== "undefined") document.documentElement.lang = lang;

export const getLang = () => lang;
/** Für Datum und Zahlen: Englisch mit europäischer Schreibweise (27/11/2026, 24 Stunden). */
export const locale = () => (lang === "de" ? "de-DE" : "en-GB");

/**
 * Stellt die Sprache um. Weil jeder Text beim Zeichnen übersetzt wird, lädt die Seite danach neu.
 * Gibt true zurück, wenn neu geladen wird.
 *
 * Neu geladen wird nur, wenn sich die Sprache wirklich ändert, und für dieselbe Sprache nur einmal: Kommt sie nach dem
 * Neuladen nicht an (kein Speicher im Browser), bleibt die Seite in der jetzigen Sprache, statt endlos neu zu laden.
 */
export function applyLang(l: string | undefined | null): boolean {
  const next: Lang = l === "de" ? "de" : "en";
  for (const s of [() => localStorage, () => sessionStorage]) {
    try { s().setItem(KEY, next); } catch { /* egal */ }
  }
  if (next === lang) {
    try { sessionStorage.removeItem(RELOAD); } catch { /* egal */ }
    return false;
  }
  if (reloading) return true;
  try {
    if (sessionStorage.getItem(RELOAD) === next) return false;
    sessionStorage.setItem(RELOAD, next);
  } catch { return false; }
  reloading = true;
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
