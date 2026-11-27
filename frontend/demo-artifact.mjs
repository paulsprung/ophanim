// Serverraum-Variante: zusätzlich VITE_DEMO_SITE=serverraum setzen, bei beiden Befehlen.
// Fasst die Demo zu einer einzigen HTML-Datei zusammen: VITE_DEMO=1 npx vite build && node demo-artifact.mjs
import { readdirSync, readFileSync, writeFileSync } from "node:fs";

const site = process.env.VITE_DEMO_SITE === "serverraum";
const out = `dist-demo/${site ? "ophanim-serverraum" : "ophanim-demo"}.html`;
const dir = "dist-demo/assets/";
const files = readdirSync(dir);
const css = files.filter((f) => f.endsWith(".css")).map((f) => readFileSync(dir + f, "utf8")).join("\n");
const js = files.filter((f) => f.endsWith(".js")).map((f) => readFileSync(dir + f, "utf8")).join("\n").replaceAll("</script", "<\\/script");
const html = `<meta charset="utf-8"><title>${site ? "Ophanim Serverraum" : "Ophanim Demo"}</title>
<meta name="claude:viewport-fit-sides" content="cover">
<style>
${css}
html, body, #root { height: 100%; }
</style>
<div id="root"></div>
<script type="module">
${js}
</script>
`;
writeFileSync(out, html);
console.log(out, Math.round(html.length / 1024), "kB");
