import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// VITE_DEMO=1 baut die Vorführversion ohne Server in einem Stück (siehe demo-artifact.mjs).
export default defineConfig(({ mode }) => {
  // "vite --mode demo" oder "--mode demo-serverraum" startet die Vorführung auch ohne Umgebungsvariable.
  const demo = process.env.VITE_DEMO === "1" || mode.startsWith("demo");
  const site = process.env.VITE_DEMO_SITE ?? (mode.startsWith("demo-") ? mode.slice(5) : "");
  return {
  plugins: [react()],
  define: { "import.meta.env.VITE_DEMO": JSON.stringify(demo ? "1" : ""), "import.meta.env.VITE_DEMO_SITE": JSON.stringify(site) },
  publicDir: demo ? false : "public",
  build: demo
    ? { outDir: "dist-demo", assetsInlineLimit: 1e8, cssCodeSplit: false, chunkSizeWarningLimit: 4000, rolldownOptions: { output: { codeSplitting: false } } }
    : { chunkSizeWarningLimit: 1200, assetsInlineLimit: 0 }, // die Inhaltsrichtlinie des Servers erlaubt keine data:-Schriften
  server: { proxy: { "/mcp": "http://localhost:8080", "/api": { target: "http://localhost:8080", ws: true } } },
};
});
