export type Theme = "auto" | "light" | "dark";
const KEY = "ophanim-theme";

export const getTheme = (): Theme => {
  // Nachtansicht ist Standard: neben Videobildern blendet alles Helle.
  try { return (localStorage.getItem(KEY) as Theme) || "dark"; } catch { return "dark"; }
};
export function applyTheme(t: Theme = getTheme()) {
  const dark = t === "dark" || (t === "auto" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
}
export function setTheme(t: Theme) {
  try { localStorage.setItem(KEY, t); } catch { /* privates Fenster */ }
  applyTheme(t);
}
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => applyTheme());
