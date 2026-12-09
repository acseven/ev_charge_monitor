// Lovelace card (plan v0.3, S4): header and Month tab. Sessions, Chart and Contract come in S5 and S6.
// Loaded on every page: define the element only, no work at import.
//
//   type: custom:ev-charge-monitor-card
//   vehicle: <vehicle device id>   # required; getStubConfig fills it
//   entry: <config entry id>       # optional; default: the entry of the vehicle device
//
// Data text goes in with textContent only (no innerHTML with data).
import {
  DOMAIN,
  deviceEntities,
  deviceName,
  findVehicle,
  headerSession,
  lang,
  locale,
  locationMap,
  money,
  monthModel,
  monthName,
  num,
  refresher,
  shortDateTime,
  stateOf,
  t,
  time,
  unitText,
  vehicleDevices,
} from "./shared.js";
import { STRINGS } from "./strings.js";

/** Element with attributes and children (strings become text nodes). */
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "style") Object.assign(el.style, v);
    else if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v);
  }
  el.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}

class EvChargeMonitorCard extends HTMLElement {
  static getStubConfig(hass) {
    return { vehicle: vehicleDevices(hass)[0]?.id ?? "" };
  }

  setConfig(config) {
    if (!config?.vehicle) throw new Error("vehicle: a vehicle device id is required");
    this._config = config;
    this._totals = undefined; // undefined: loading; null: error
    this._refresh?.stop();
    this._refresh = refresher(() => this._fetch());
    this._sig = null;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._vehicle = findVehicle(hass, this._config);
    if (this._vehicle) this._refresh.update(hass.states[this._vehicle.ents.session]?.state);
    // hass changes on every state change in HA: render only when one of ours changed.
    const sig = this._signature();
    if (sig !== this._sig) {
      this._sig = sig;
      this._render();
    }
  }

  getCardSize() {
    return 5;
  }

  disconnectedCallback() {
    this._refresh?.stop();
  }

  connectedCallback() {
    if (this._hass && this._vehicle) this._refresh.update(this._hass.states[this._vehicle.ents.session]?.state);
  }

  _signature() {
    const v = this._vehicle;
    if (!v) return `none:${locale(this._hass)}`;
    const ids = [...Object.values(v.ents), ...Object.values(this._hass.devices).flatMap((d) =>
      d.config_entries?.includes(v.entry) ? [deviceEntities(this._hass, d.id).location_month_energy] : [])];
    return [locale(this._hass), deviceName(v.device), ...ids.map((id) => this._hass.states[id]?.last_updated)].join("|");
  }

  async _fetch() {
    const v = this._vehicle;
    if (!v) return;
    try {
      const res = await this._hass.callService(
        DOMAIN, "get_monthly_totals", { config_entry_id: v.entry, vehicle: v.device.id, months: 12 }, undefined, false, true,
      );
      this._totals = res?.response ?? null;
      this._error = null;
    } catch (err) {
      this._totals = null;
      this._error = err?.message || String(err);
    }
    this._render();
  }

  // ------------------------------------------------------------------ render
  _render() {
    if (!this._config || !this._hass) return;
    if (!this.shadowRoot) this.attachShadow({ mode: "open" }).append(h("style", {}, CSS));
    const v = this._vehicle;
    const card = h("ha-card", {}, h("div", { class: "title" }, this._config.title || deviceName(v?.device) || "EV"));
    if (!v) card.append(h("p", { class: "err" }, t(this._hass, "not_found")));
    else card.append(this._header(), this._tabs(), h("div", { role: "tabpanel" }, this._month()));
    this.shadowRoot.querySelector("ha-card")?.remove();
    this.shadowRoot.append(card);
  }

  _header() {
    const hass = this._hass, l = locale(hass), cur = hass.config?.currency;
    const s = headerSession(hass, this._vehicle.ents);
    if (!s) return h("div", { class: "now" }, h("span", { class: "muted" }, t(hass, "no_sessions_yet")));
    const big = h("div", { class: "big" },
      h("b", {}, `${num(s.kwh, 2, l)} kWh`), h("b", {}, money(s.cost, cur, l)), h("span", {}, unitText(s.cost, s.kwh, cur, l)));
    const line = s.running
      ? [s.location, `${num(s.minutes, 0, l)} min`, `SoC +${num(s.soc, 0, l)} %`, s.eta ? `${t(hass, "eta")} ${time(s.eta, l)}` : null]
      : [s.location, shortDateTime(s.end, l)];
    return h("div", { class: s.running ? "now on" : "now" },
      h("span", { class: s.running ? "chip on" : "chip" }, t(hass, s.running ? "charging" : "last_session")),
      big, h("div", { class: "muted" }, line.filter(Boolean).join(" · ")));
  }

  _tabs() {
    // ponytail: one tab until S5/S6 add Sessions, Chart and Contract.
    return h("div", { class: "tabs", role: "tablist" },
      h("button", { role: "tab", "aria-selected": "true", tabindex: "0" }, t(this._hass, "month")));
  }

  _month() {
    const hass = this._hass, l = locale(hass), v = this._vehicle;
    const cur = this._totals?.currency ?? hass.config?.currency;
    const m = monthModel(hass, v.ents, this._totals, locationMap(hass, v.entry), STRINGS[lang(hass)]);
    const tile = (label, value, cls) => h("div", { class: "tile" }, h("span", {}, label), h("b", { class: cls }, value));
    const out = [h("div", { class: "tiles" },
      tile(t(hass, "energy"), `${num(m.kwh, 1, l)} kWh`),
      tile(t(hass, "cost"), money(m.cost, cur, l)),
      tile(t(hass, "avg_price"), unitText(m.cost, m.kwh, cur, l), "sm"))];
    if (m.month) out.push(h("div", { class: "muted month" }, monthName(m.month, l)));
    if (this._totals === undefined) out.push(h("p", { class: "muted" }, t(hass, "loading")));
    else if (this._totals === null) out.push(h("p", { class: "err" }, `${t(hass, "error")}: ${this._error ?? ""}`));
    if (!m.rows.length && this._totals) out.push(h("p", { class: "muted empty" }, t(hass, "no_sessions_month")));
    const total = m.rows.reduce((a, r) => a + (Number(r.kwh) || 0), 0);
    for (const r of m.rows) {
      const swatch = r.color ? { background: r.color } : {};
      out.push(h("div", { class: r.color ? "loc" : "loc live" },
        h("div", { class: "row" },
          h("i", { style: swatch }),
          h("span", { class: "grow" }, r.name, " ", h("span", { class: "muted" }, `${r.sessions}×`)),
          h("span", { class: "nw" }, `${num(r.kwh, 1, l)} kWh`),
          h("span", { class: "nw" }, money(r.cost, cur, l))),
        h("div", { class: "bar" }, h("div", { style: { width: `${total ? (r.kwh / total) * 100 : 0}%`, ...swatch } })),
        h("div", { class: "sub" }, unitText(r.cost, r.kwh, cur, l))));
    }
    return out;
  }
}

const CSS = `
:host{display:block}
ha-card{display:block;padding:12px 16px 16px;font-size:14px;line-height:1.4}
.title{font-size:18px;font-weight:500;margin-bottom:6px}
.now{background:var(--secondary-background-color,#f5f5f5);border-radius:10px;padding:8px 10px}
.now.on{box-shadow:inset 3px 0 0 var(--success-color,#43a047)}
.big{display:flex;flex-wrap:wrap;gap:2px 14px;align-items:baseline;margin:4px 0 2px}
.big b{font-size:20px;font-weight:500;white-space:nowrap}.big span{white-space:nowrap;font-weight:500}
.chip{font-size:11px;padding:1px 8px;border-radius:10px;background:var(--divider-color,#e0e0e0);font-weight:500}
.chip.on{background:var(--success-color,#43a047);color:#fff}
.tabs{display:flex;gap:2px;margin:10px 0 8px;border-bottom:1px solid var(--divider-color,#e0e0e0);overflow-x:auto}
.tabs button{all:unset;cursor:pointer;padding:6px 10px;font-size:13px;color:var(--secondary-text-color,#727272);border-bottom:2px solid transparent;white-space:nowrap}
.tabs button[aria-selected=true]{color:var(--primary-color,#03a9f4);border-bottom-color:var(--primary-color,#03a9f4);font-weight:600}
.tabs button:focus-visible{outline:2px solid var(--primary-color,#03a9f4)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(92px,1fr));gap:6px;margin-bottom:6px}
.tile{background:var(--secondary-background-color,#f5f5f5);border-radius:8px;padding:6px 8px;display:flex;flex-direction:column;min-width:0}
.tile span{font-size:11px;color:var(--secondary-text-color,#727272)}.tile b{font-size:16px;font-weight:500;white-space:nowrap}.tile b.sm{font-size:13px}
.month{font-size:12px;margin:2px 0 0}.month::first-letter{text-transform:uppercase}
.row{display:flex;gap:8px;align-items:center}.grow{flex:1;min-width:0}.nw{white-space:nowrap}
.muted,.sub{color:var(--secondary-text-color,#727272)}.sub{font-size:12px;margin-top:2px}
.row i{width:10px;height:10px;border-radius:2px;display:inline-block;flex:none}
.live .row i{box-sizing:border-box;border:2px solid var(--success-color,#43a047)}
.loc{margin-top:8px}
.bar{height:4px;background:var(--divider-color,#e0e0e0);border-radius:2px;overflow:hidden;margin-top:3px}
.bar div{height:100%}.live .bar div{background:var(--success-color,#43a047)}
.err{color:var(--error-color,#d93f2f)}
`;

if (!customElements.get("ev-charge-monitor-card")) {
  customElements.define("ev-charge-monitor-card", EvChargeMonitorCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "ev-charge-monitor-card",
    name: "EV Charge Monitor",
    description: "Current or last session, and the totals of the month per location.",
  });
}
