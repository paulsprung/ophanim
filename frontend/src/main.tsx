import "@fontsource-variable/sofia-sans/wght.css";
import "./styles.css";
import { createRoot } from "react-dom/client";
import { BrowserRouter, MemoryRouter } from "react-router-dom";
import { DEMO } from "./api";
import { App } from "./app";
import { applyTheme } from "./theme";

applyTheme();
if (!DEMO && "serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

// Die Vorführung kennt Sprungmarken wie #live oder #system, damit sich einzelne Seiten verlinken lassen.
const DEMO_PAGES: Record<string, string> = {
  live: "/live", search: "/search", exports: "/exports", account: "/account", cameras: "/admin/cameras", plans: "/admin/plans", alarms: "/admin/alarms",
  users: "/admin/users", ai: "/admin/ai", audit: "/admin/audit", system: "/admin/system", people: "/admin/people",
  // Handy-Seite zum Einlernen eines Gesichts, gültig und abgelaufen
  enroll: "/enroll/demo", "enroll-expired": "/enroll/expired",
  // Ältere Sprungmarken
  suche: "/search", exporte: "/exports", konto: "/account", kameras: "/admin/cameras", plaene: "/admin/plans", alarme: "/admin/alarms",
  benutzer: "/admin/users", ki: "/admin/ai", protokoll: "/admin/audit",
};
createRoot(document.getElementById("root")!).render(DEMO ? <MemoryRouter initialEntries={[DEMO_PAGES[location.hash.slice(1)] ?? "/"]}><App /></MemoryRouter> : <BrowserRouter><App /></BrowserRouter>);
