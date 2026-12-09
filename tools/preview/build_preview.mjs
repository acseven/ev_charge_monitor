// Builds one self-contained HTML preview of the card with the fake hass (no HA, no server).
//   node tools/preview/build_preview.mjs <out-dir>    # writes <out-dir>/preview.html
// Open: preview.html?mode=running|last|empty&theme=light|dark&lang=pt|en
// The modules are inlined as data: URLs, so file:// works. Write into a scratch folder, not the repo.
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const frontend = resolve(here, "../../custom_components/ev_charge_monitor/frontend");
const out = process.argv[2];
if (!out) throw new Error("usage: node tools/preview/build_preview.mjs <out-dir>");

const urls = {};
const dataUrl = (src) => `data:text/javascript;base64,${Buffer.from(src).toString("base64")}`;
// Dependency order: each module's relative imports point at the data: URLs built before it.
for (const name of ["strings.js", "shared.js", "ev-charge-monitor-card.js"]) {
  const src = readFileSync(join(frontend, name), "utf8").replace(/from "\.\/([\w.-]+)"/g, (_, dep) => `from "${urls[dep]}"`);
  urls[name] = dataUrl(src);
}
urls["fake_hass.js"] = dataUrl(readFileSync(join(here, "fake_hass.js"), "utf8"));

const THEMES = {
  light: {
    "--primary-background-color": "#fafafa", "--card-background-color": "#ffffff",
    "--secondary-background-color": "#f0f0f0", "--primary-text-color": "#212121",
    "--secondary-text-color": "#727272", "--divider-color": "#e0e0e0", "--primary-color": "#03a9f4",
  },
  dark: {
    "--primary-background-color": "#111111", "--card-background-color": "#1c1c1c",
    "--secondary-background-color": "#2a2a2a", "--primary-text-color": "#e1e1e1",
    "--secondary-text-color": "#9b9b9b", "--divider-color": "#3a3a3a", "--primary-color": "#03a9f4",
  },
};

const html = `<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>EV Charge Monitor card: preview</title>
<style>
body{margin:0;padding:12px;background:var(--primary-background-color);color:var(--primary-text-color);
  font-family:system-ui,-apple-system,sans-serif}
.note{font-size:12px;color:var(--secondary-text-color);margin:0 4px 8px}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fill,minmax(min(100%,360px),1fr))}
</style></head><body>
<p class="note" id="note"></p><div class="grid" id="grid"></div>
<script type="module">
import { fakeHass } from "${urls["fake_hass.js"]}";
const q = new URLSearchParams(location.search);
const mode = q.get("mode") || "running", theme = q.get("theme") || "light", language = q.get("lang") || "pt";
const vars = ${JSON.stringify(THEMES)}[theme];
for (const [k, v] of Object.entries(vars)) document.documentElement.style.setProperty(k, v);
document.getElementById("note").textContent = "Preview (fake hass): " + [mode, theme, language].join(" · ");
// Stand-in for HA's ha-card.
customElements.define("ha-card", class extends HTMLElement {
  constructor() {
    super();
    const s = document.createElement("style");
    s.textContent = ":host{display:block;background:var(--card-background-color);color:var(--primary-text-color);" +
      "border-radius:12px;border:1px solid var(--divider-color)}";
    this.attachShadow({ mode: "open" }).append(s, document.createElement("slot"));
  }
});
await import("${urls["ev-charge-monitor-card.js"]}");
// Two vehicles: the running session (if any) is on the car; the van shows its last session.
for (const vehicle of ["dev_car", "dev_van"]) {
  const hass = fakeHass({ mode: vehicle === "dev_van" && mode === "running" ? "last" : mode, language });
  const card = document.createElement("ev-charge-monitor-card");
  card.setConfig({ type: "custom:ev-charge-monitor-card", vehicle });
  document.getElementById("grid").append(card);
  card.hass = hass;
}
</script></body></html>
`;
mkdirSync(out, { recursive: true });
writeFileSync(join(out, "preview.html"), html);
console.log(join(out, "preview.html"));
