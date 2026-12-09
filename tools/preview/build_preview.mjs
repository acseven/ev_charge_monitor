// Builds one self-contained HTML preview of the card with the fake hass (no HA, no server).
//   node tools/preview/build_preview.mjs <out-dir>    # writes <out-dir>/preview.html
// Open: preview.html?mode=running|last|empty&theme=light|dark&lang=pt|en
//   &tab=sessions            show the Sessions tab
//   &open=<session id>       open the session dialog of the first card (fixture ids: s_car_1 … s_car_7)
//   &cost=<value>            type this cost in the open dialog (live €/kWh)
//   &admin=0                 a user who is not an administrator (read-only dialog)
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

// Preview-only line icons (prototype style), keyed by the mdi name the card uses.
const ICON_PATHS = {
  "mdi:tray-arrow-down": '<path d="M12 3v11M7 9l5 5 5-5M4 15v5h16v-5"/>',
  "mdi:keyboard": '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M7 10h1M11 10h1M15 10h1M8 14h8"/>',
  "mdi:alert": '<path d="M12 3l10 18H2zM12 10v5M12 18v.5"/>',
  "mdi:check": '<path d="M4 12l5 5L20 6"/>',
  "mdi:currency-eur": '<path d="M17 7a6 6 0 1 0 0 10M4 10h9M4 14h9"/>',
  "mdi:clock-outline": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  "mdi:check-circle-outline": '<circle cx="12" cy="12" r="9"/><path d="M8 12l3 3 5-6"/>',
  "mdi:check-circle": '<circle cx="12" cy="12" r="9" fill="currentColor"/><path d="M8 12l3 3 5-6" stroke="var(--card-background-color)"/>',
  "mdi:alert-circle-outline": '<circle cx="12" cy="12" r="9"/><path d="M12 7v6M12 16.5v.5"/>',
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
// Stand-in for HA's ha-icon: line icons drawn for the preview (the real card shows the mdi icons).
const PATHS = ${JSON.stringify(ICON_PATHS)};
customElements.define("ha-icon", class extends HTMLElement {
  connectedCallback() {
    const size = getComputedStyle(this).getPropertyValue("--mdc-icon-size").trim() || "24px";
    this.style.cssText = "display:inline-flex;width:" + size + ";height:" + size;
    this.innerHTML = '<svg viewBox="0 0 24 24" width="100%" height="100%" fill="none" stroke="currentColor" ' +
      'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' + (PATHS[this.getAttribute("icon")] || "") + "</svg>";
  }
});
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
// Two vehicles of one entry (Q10: one card per vehicle). Only the car runs a session.
const hass = fakeHass({ mode, language, admin: q.get("admin") !== "0" });
for (const vehicle of ["dev_car", "dev_van"]) {
  const card = document.createElement("ev-charge-monitor-card");
  card.setConfig({ type: "custom:ev-charge-monitor-card", vehicle });
  document.getElementById("grid").append(card);
  card.hass = hass;
}
await new Promise((r) => setTimeout(r, 50)); // the fake calls resolve
const cards = [...document.querySelectorAll("ev-charge-monitor-card")];
if (q.get("tab") === "sessions") for (const c of cards) c.shadowRoot.querySelectorAll("[role=tab]")[1].click();
const open = q.get("open");
if (open) {
  cards[0].shadowRoot.querySelector('[data-sid="' + CSS.escape(open) + '"]').click();
  const cost = cards[0].shadowRoot.querySelector("dialog input[name=cost]");
  if (cost && q.get("cost") !== null) {
    cost.value = q.get("cost");
    cost.dispatchEvent(new Event("input"));
  }
  document.activeElement?.blur?.();
}
</script></body></html>
`;
mkdirSync(out, { recursive: true });
writeFileSync(join(out, "preview.html"), html);
console.log(join(out, "preview.html"));
