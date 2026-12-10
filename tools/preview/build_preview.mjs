// Builds one self-contained HTML preview of the card with the fake hass (no HA, no server).
//   node tools/preview/build_preview.mjs <out-dir>    # writes <out-dir>/preview.html
// Open: preview.html?mode=running|last|empty&theme=light|dark&lang=pt|en
//   &tab=sessions|chart|contract   show that tab (the car has a contract; the van has none: three tabs)
//   &editor=1                the visual editor in a box, with the car vehicle
//   &picker=1                a fake card picker: the suggestion for a car entity
// body[data-rects] holds the rectangles of the cards (screenshot crops).
//   &open=<session id>       open the session dialog of the first card (fixture ids: s_car_1 … s_car_7)
//   &cost=<value>            type this cost in the open dialog (live €/kWh)
//   &admin=0                 a user who is not an administrator (read-only dialog)
//   &view=panel              the side panel instead of the cards. With: &filters=1 (open the filters), &open=<session id>
//                            (the dialog), &period=all|30d|year (default: month), &delete=1 (step 1 of delete in that dialog), &export=tsv|md|csv (click that export).
// body[data-dialog] holds the rectangle of the open dialog.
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
for (const name of ["strings.js", "shared.js", "ev-charge-monitor-card.js", "ev-charge-monitor-panel.js"]) {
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
  "mdi:home": '<path d="M3 11l9-8 9 8M5 10v10h14V10M10 20v-6h4v6"/>',
  "mdi:office-building": '<path d="M4 21V4h10v17M14 9h6v12M4 21h16M7 8h4M7 12h4M7 16h4"/>',
  "mdi:ev-station": '<path d="M5 21V5a2 2 0 0 1 2-2h5a2 2 0 0 1 2 2v16M4 21h12M14 10h2a2 2 0 0 1 2 2v4a1.5 1.5 0 0 0 3 0V8l-3-3M9 7l-2 4h4l-2 4"/>',
  "mdi:map-marker": '<path d="M12 21s-7-6.5-7-12a7 7 0 0 1 14 0c0 5.500-7 12-7 12z"/><circle cx="12" cy="9" r="2.500"/>',
  "mdi:help-circle-outline": '<circle cx="12" cy="12" r="9"/><path d="M9.500 9.500a2.500 2.500 0 1 1 3.500 2.300c-.7.400-1 1-1 1.700M12 17v.5"/>',
  "mdi:pencil": '<path d="M4 20l1-4L16 5l3 3L8 19z M14 7l3 3"/>',
  "mdi:filter-variant": '<path d="M3 6h18M6 12h12M10 18h4"/>',
  "mdi:content-copy": '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>',
  "mdi:language-markdown": '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 15V9l3 3 3-3v6M17 9v6M15 13l2 2 2-2"/>',
  "mdi:download": '<path d="M12 4v11M7 11l5 5 5-5M5 20h14"/>',
  "mdi:menu": '<path d="M4 6h16M4 12h16M4 18h16"/>',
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
// Stand-in for HA's ha-form with select selectors: a labelled dropdown for each schema item (preview only;
// the real form is HA's own). It sets the same properties and fires the same value-changed event.
customElements.define("ha-form", class extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._p = {};
  }
  set schema(v) { this._p.schema = v; this._draw(); }
  get schema() { return this._p.schema; }
  set data(v) { this._p.data = v; this._draw(); }
  get data() { return this._p.data; }
  set computeLabel(v) { this._p.computeLabel = v; this._draw(); }
  set hass(v) { this._p.hass = v; }
  _draw() {
    const { schema, data, computeLabel } = this._p;
    if (!schema || !data || !computeLabel) return;
    const style = document.createElement("style");
    style.textContent = ":host{display:grid;gap:12px}.f{display:block;position:relative;background:var(--secondary-background-color);" +
      "border-radius:4px 4px 0 0;border-bottom:1px solid var(--secondary-text-color);padding:6px 12px 4px;height:36px}" +
      "span{display:block;font-size:12px;color:var(--secondary-text-color)}select{position:absolute;inset:18px 8px 0 8px;width:calc(100% - 16px);" +
      "border:none;background:none;font:inherit;font-size:16px;color:var(--primary-text-color);outline:none;appearance:none}" +
      ".f::after{content:'▾';position:absolute;right:12px;top:14px;color:var(--secondary-text-color)}";
    this.shadowRoot.replaceChildren(style, ...schema.map((item) => {
      const select = document.createElement("select");
      for (const o of item.selector.select.options) {
        const opt = document.createElement("option");
        Object.assign(opt, { value: o.value, textContent: o.label, selected: o.value === data[item.name] });
        select.append(opt);
      }
      select.addEventListener("change", () => {
        this._p.data = { ...this._p.data, [item.name]: select.value };
        this.dispatchEvent(new CustomEvent("value-changed", { detail: { value: this._p.data }, bubbles: true, composed: true }));
      });
      const label = document.createElement("label");
      label.className = "f";
      const text = document.createElement("span");
      text.textContent = computeLabel(item);
      label.append(text, select);
      return label;
    }));
  }
});
customElements.define("ha-menu-button", class extends HTMLElement {
  connectedCallback() {
    this.style.cssText = "display:inline-flex;width:24px;height:24px;color:var(--primary-text-color);padding:8px";
    this.innerHTML = '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">' + PATHS["mdi:menu"] + "</svg>";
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
await import("${urls["ev-charge-monitor-panel.js"]}");
// Two vehicles of one entry (Q10: one card per vehicle). Only the car runs a session.
const hass = fakeHass({ mode, language, admin: q.get("admin") !== "0", history: true });
const card0 = customElements.get("ev-charge-monitor-card");
const click = (root, sel) => root.querySelector(sel)?.click();
const settle = () => new Promise((r) => setTimeout(r, 80));
if (q.get("view") === "panel") {
  // The panel as HA mounts it: full width, with hass and narrow (under 870 px).
  document.body.style.padding = "0";
  document.getElementById("note").remove();
  const grid = document.getElementById("grid");
  grid.style.display = "block";
  const panel = document.createElement("ev-charge-monitor-panel");
  panel.style.display = "block";
  grid.append(panel);
  panel.narrow = innerWidth < 870;
  panel.hass = hass;
  await settle();
  const root = panel.shadowRoot;
  if (q.get("period")) {
    // Choose another period in the first filter (the stand-in select), as a user would.
    const sel = root.querySelector("ha-form").shadowRoot.querySelector("select");
    sel.value = q.get("period");
    sel.dispatchEvent(new Event("change"));
    await settle();
  }
  if (q.get("filters")) click(root, ".toggle");
  const exp = { tsv: 0, md: 1, csv: 2 }[q.get("export")];
  if (exp !== undefined) { root.querySelectorAll(".btns button")[exp].click(); await settle(); }
  if (q.get("open")) {
    click(root, '[data-sid="' + CSS.escape(q.get("open")) + '"]');
    if (q.get("delete")) { click(root, "dialog [data-act=delete]"); await settle(); }
    document.activeElement?.blur?.();
    const d = root.querySelector("dialog")?.getBoundingClientRect();
    if (d) document.body.dataset.dialog = JSON.stringify([d.x, d.y + scrollY, d.width, d.height].map(Math.round));
  }
  document.body.dataset.rects = JSON.stringify([panel.getBoundingClientRect()].map((r) => [r.x, r.y + scrollY, r.width, r.height].map(Math.round)));
} else if (q.get("editor") || q.get("picker")) {
  // Editor and picker are shown alone, in a box that stands in for the HA dialog.
  const box = document.createElement("div");
  box.id = "box";
  box.style.cssText = "max-width:380px;background:var(--card-background-color);border:1px solid var(--divider-color);border-radius:12px;padding:12px 16px";
  const title = (text) => Object.assign(document.createElement("div"), { textContent: text, style: "font-weight:500;margin-bottom:10px" });
  document.getElementById("grid").style.display = "block";
  document.getElementById("grid").append(box);
  if (q.get("editor")) {
    const editor = card0.getConfigElement();
    editor.setConfig({ type: "custom:ev-charge-monitor-card", vehicle: "dev_car" });
    editor.hass = hass;
    box.append(title("EV Charge Monitor"), editor);
  } else {
    // What the picker does: ask the customCards entry for a suggestion for one entity id, then show that card.
    const entityId = Object.keys(hass.entities).find((id) => hass.entities[id].device_id === "dev_car" && id.endsWith("_month_energy"));
    const info = (window.customCards || []).find((c) => c.type === "ev-charge-monitor-card");
    const hit = info.getEntitySuggestion(hass, entityId);
    box.append(title("Suggested cards for " + entityId));
    const card = document.createElement("ev-charge-monitor-card");
    card.setConfig(hit.config);
    box.append(card, Object.assign(document.createElement("p"), { textContent: info.name + ": " + info.description, className: "note" }));
    card.hass = hass;
  }
  await new Promise((r) => setTimeout(r, 50));
} else for (const vehicle of ["dev_car", "dev_van"]) {
  const card = document.createElement("ev-charge-monitor-card");
  card.setConfig({ type: "custom:ev-charge-monitor-card", vehicle });
  document.getElementById("grid").append(card);
  card.hass = hass;
}
if (q.get("view") !== "panel") {
await new Promise((r) => setTimeout(r, 50)); // the fake calls resolve
const cards = [...document.querySelectorAll("ev-charge-monitor-card")];
const tabIndex = { sessions: 1, chart: 2, contract: 3 }[q.get("tab")];
if (tabIndex) for (const c of cards) c.shadowRoot.querySelectorAll("[role=tab]")[tabIndex]?.click();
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
// For the screenshot script: the rectangles (CSS px) of the cards and of the box, in document order.
document.body.dataset.rects = JSON.stringify([...document.querySelectorAll("ev-charge-monitor-card,#box")].map((e) => {
  const r = e.getBoundingClientRect();
  return [r.x, r.y + scrollY, r.width, r.height].map(Math.round);
}));
const dlg = cards[0]?.shadowRoot.querySelector("dialog")?.getBoundingClientRect();
if (dlg) document.body.dataset.dialog = JSON.stringify([dlg.x, dlg.y + scrollY, dlg.width, dlg.height].map(Math.round));
}
</script></body></html>
`;
mkdirSync(out, { recursive: true });
writeFileSync(join(out, "preview.html"), html);
console.log(join(out, "preview.html"));
