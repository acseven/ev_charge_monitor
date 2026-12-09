// Lovelace card (plan v0.3, S4 to S6): header, tabs Month, Sessions, Chart and Contract, and the editor.
// Loaded on every page: define the element only, no work at import.
//
//   type: custom:ev-charge-monitor-card
//   vehicle: <vehicle device id>   # required; getStubConfig fills it
//   entry: <config entry id>       # optional; default: the entry of the vehicle device
//   tab: month | sessions | chart | contract   # optional; the tab shown first (default: month)
//
// Data text goes in with textContent only (no innerHTML with data).
import {
  CHART,
  DOMAIN,
  SessionDialog,
  chartModel,
  chartText,
  contractModel,
  deviceEntities,
  deviceName,
  entitySuggestion,
  findVehicle,
  h,
  headerSession,
  icon,
  lang,
  locale,
  locationMap,
  locationOf,
  money,
  monthModel,
  monthName,
  num,
  refresher,
  sessionsRequest,
  shortDate,
  shortDateTime,
  statusKeys,
  svg,
  t,
  time,
  totalsRequest,
  unitText,
  vehicleDevices,
} from "./shared.js";
import { STRINGS } from "./strings.js";

class EvChargeMonitorCard extends HTMLElement {
  static getStubConfig(hass) {
    return { vehicle: vehicleDevices(hass)[0]?.id ?? "" };
  }

  static getConfigElement() {
    return document.createElement("ev-charge-monitor-card-editor");
  }

  setConfig(config) {
    if (!config?.vehicle) throw new Error("vehicle: a vehicle device id is required");
    if (this._tab === undefined || config.tab !== this._config?.tab) this._tab = config.tab ?? "month";
    this._config = config;
    this._totals = undefined; // undefined: loading; null: error
    this._sessions = undefined; // get_sessions response, same states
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
    const call = async (service, data) =>
      (await this._hass.callService(DOMAIN, service, data, undefined, false, true))?.response ?? null;
    const [totals, sessions] = await Promise.allSettled([
      call("get_monthly_totals", totalsRequest(v)),
      call("get_sessions", sessionsRequest(v)),
    ]);
    this._totals = totals.value ?? null;
    this._error = totals.reason?.message ?? (totals.reason && String(totals.reason));
    this._sessions = sessions.value ?? null;
    this._sessionsError = sessions.reason?.message ?? (sessions.reason && String(sessions.reason));
    this._render();
  }

  // ------------------------------------------------------------------ render
  _render() {
    if (!this._config || !this._hass) return;
    if (!this.shadowRoot) this.attachShadow({ mode: "open" }).append(h("style", {}, CSS));
    const v = this._vehicle;
    const card = h("ha-card", {}, h("div", { class: "title" }, this._config.title || deviceName(v?.device) || "EV"));
    if (!v) card.append(h("p", { class: "err" }, t(this._hass, "not_found")));
    else {
      const panel = { sessions: () => this._sessionList(), chart: () => this._chart(), contract: () => this._contract() }[this._active()]?.() ?? this._month();
      card.append(this._header(), this._tabs(), h("div", { role: "tabpanel", id: "panel" }, panel));
    }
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
    return h("div", { class: "now" },
      h("span", { class: s.running ? "chip on" : "chip" }, t(hass, s.running ? "charging" : "last_session")),
      big, h("div", { class: "muted" }, line.filter(Boolean).join(" · ")));
  }

  // The Contract tab shows only for a vehicle with a contract sensor; a saved "contract" tab falls back to Month.
  _tabKeys() {
    return ["month", "sessions", "chart", ...(contractModel(this._hass, this._vehicle.ents) ? ["contract"] : [])];
  }

  _active() {
    return this._tabKeys().includes(this._tab) ? this._tab : "month";
  }

  _tabs() {
    const tab = (key) => h("button", {
      role: "tab", "aria-selected": String(this._active() === key), "aria-controls": "panel",
      onclick: () => { this._tab = key; this._render(); },
    }, t(this._hass, key));
    return h("div", { class: "tabs", role: "tablist" }, this._tabKeys().map(tab));
  }

  _chart() {
    const hass = this._hass, l = locale(hass);
    if (this._totals === undefined) return h("p", { class: "muted" }, t(hass, "loading"));
    if (this._totals === null) return h("p", { class: "err" }, `${t(hass, "error")}: ${this._error ?? ""}`);
    const m = chartModel(this._totals, locationMap(hass, this._vehicle.entry), STRINGS[lang(hass)], l);
    if (m.empty) return h("p", { class: "muted empty" }, t(hass, "no_chart_data"));
    const title = t(hass, "chart_title");
    const bars = m.bars.flatMap((b) => [
      ...b.segments.map((g) => svg("rect", { x: b.x, y: g.y, width: b.width, height: g.height, fill: g.color },
        svg("title", {}, `${monthName(b.month, l)} · ${g.name}: ${num(g.kwh, 1, l)} kWh`))),
      svg("text", { x: b.x + b.width / 2, y: CHART.height + 11, "text-anchor": "middle" }, b.label),
    ]);
    const chart = svg("svg", { viewBox: `0 0 ${CHART.width} ${CHART.height + CHART.bottom}`, role: "img", "aria-label": chartText(m, title, l) },
      svg("title", {}, title), svg("text", { x: 0, y: 8 }, `${num(m.max, 0, l)} kWh`),
      svg("line", { x1: CHART.left, x2: CHART.width, y1: CHART.height, y2: CHART.height, class: "axis" }), bars);
    return [chart, h("div", { class: "legend" }, m.legend.map((g) => h("span", {}, h("i", { style: { background: g.color } }), g.name)))];
  }

  _contract() {
    const hass = this._hass, l = locale(hass), cur = hass.config?.currency;
    const c = contractModel(hass, this._vehicle.ents);
    const tile = (label, value, cls) => h("div", { class: cls ? `tile ${cls}` : "tile" }, h("span", {}, label), h("b", {}, value));
    const km = (v) => num(v, 0, l);
    return [
      h("div", { class: "row" },
        h("span", { class: "grow" }, `${t(hass, "km_used")} `, h("b", {}, km(c.used)), ` / ${km(c.limit)} km (${t(hass, "km_limit")})`),
        c.expected === null ? null : h("span", { class: "muted nw" }, `▲ ${t(hass, "expected_today")} ${km(c.expected)}`)),
      h("div", { class: "bar big" },
        h("div", { style: { width: `${c.pct}%` }, class: c.excess > 0 ? "over" : "" }),
        c.elapsed === null ? null : h("em", { style: { left: `${c.elapsed * 100}%` } })),
      h("div", { class: "tiles" },
        tile(t(hass, "km_left"), km(c.left)),
        tile(t(hass, "forecast_90d"), km(c.forecast90)),
        tile(t(hass, "forecast_avg"), km(c.forecastAvg)),
        tile(t(hass, "excess_km"), km(c.excess), c.excess > 0 ? "warn" : ""),
        tile(t(hass, "excess_cost"), money(c.excessCost, cur, l)),
        tile(t(hass, "max_km_day"), km(c.maxPerDay))),
    ];
  }

  _sessionList() {
    const hass = this._hass, l = locale(hass);
    if (this._sessions === undefined) return h("p", { class: "muted" }, t(hass, "loading"));
    if (this._sessions === null) return h("p", { class: "err" }, `${t(hass, "error_sessions")}: ${this._sessionsError ?? ""}`);
    const rows = [...(this._sessions.sessions ?? [])].reverse(); // newest first
    if (!rows.length) return h("p", { class: "muted empty" }, t(hass, "no_sessions"));
    const locs = locationMap(hass, this._vehicle.entry), labels = STRINGS[lang(hass)];
    return h("ul", { class: "sessions" }, rows.map((r) => {
      const cur = r.currency || hass.config?.currency, loc = locationOf(r, locs, labels);
      return h("li", {}, h("button", { class: "srow", "data-sid": r.session_id, onclick: () => this._open(r) },
        h("span", { class: "date" }, shortDate(r.start, l), h("br"), time(r.start, l)),
        h("span", { class: "grow" },
          h("span", { class: "where" }, h("i", { style: { background: loc.color } }), loc.name),
          h("span", { class: "icons" }, statusKeys(r).map((k) => icon(hass, k)))),
        h("span", { class: "num" }, `${num(r.energy_kwh, 1, l)} kWh`, h("br"), h("small", {}, money(r.cost, cur, l))),
        h("span", { class: "num unit" }, unitText(r.cost, r.energy_kwh, cur, l))));
    }));
  }

  _open(row) {
    this._dialog?.close();
    this._dialog = new SessionDialog({
      hass: this._hass, entry: this._vehicle.entry, row,
      locs: locationMap(this._hass, this._vehicle.entry), onDone: () => this._fetch(),
    }).open(this.shadowRoot);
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

// The visual editor: the vehicle and the tab shown first. HA shows it in the card dialog.
class EvChargeMonitorCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = config;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  _change(name, value) {
    const config = { ...this._config, [name]: value };
    if (name === "vehicle") {
      delete config.entry; // the entry of the old vehicle does not fit the new one
      if (config.tab === "contract" && !this._hasContract(value)) delete config.tab;
    }
    if (name === "tab" && value === "month") delete config.tab; // month is the default
    this._config = config;
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config }, bubbles: true, composed: true }));
  }

  _hasContract(vehicle) {
    const v = findVehicle(this._hass, { vehicle });
    return !!v && contractModel(this._hass, v.ents) !== null;
  }

  _render() {
    if (!this._hass || !this._config) return;
    if (!this.shadowRoot) this.attachShadow({ mode: "open" }).append(h("style", {}, EDITOR_CSS));
    const hass = this._hass;
    const select = (name, label, options, current) =>
      h("label", {}, label, h("select", { name, onchange: (e) => this._change(name, e.target.value) },
        options.map(([value, text]) => h("option", { value, selected: value === current, disabled: value === "" }, text))));
    const vehicles = vehicleDevices(hass).map((d) => [d.id, deviceName(d)]);
    // hass changes on every state change in HA: rebuild the form only when its content changes (an open list stays open).
    const withContract = this._hasContract(this._config.vehicle);
    const sig = JSON.stringify([locale(hass), vehicles, this._config, withContract]);
    if (sig === this._sig) return;
    this._sig = sig;
    const known = vehicles.some(([id]) => id === this._config.vehicle);
    this.shadowRoot.querySelector("form")?.remove();
    this.shadowRoot.append(h("form", {},
      select("vehicle", t(hass, "vehicle"), known ? vehicles : [["", "–"], ...vehicles], known ? this._config.vehicle : ""),
      select("tab", t(hass, "first_tab"), ["month", "sessions", "chart", ...(withContract ? ["contract"] : [])].map((k) => [k, t(hass, k)]), this._config.tab ?? "month")));
  }
}

const EDITOR_CSS = `
form{display:grid;gap:12px;font-size:14px;color:var(--primary-text-color)}
label{display:grid;gap:4px;font-size:12px;color:var(--secondary-text-color)}
select{font:inherit;font-size:15px;padding:8px;border:1px solid var(--divider-color,#ccc);border-radius:6px;background:var(--card-background-color,#fff);color:var(--primary-text-color)}
select:focus-visible{outline:2px solid var(--primary-color,#03a9f4)}
`;

const CSS = `
:host{display:block}
ha-card{display:block;padding:12px 16px 16px;font-size:14px;line-height:1.4}
.title{font-size:18px;font-weight:500;margin-bottom:6px}
.now{background:var(--secondary-background-color,#f5f5f5);border-radius:10px;padding:8px 10px}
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
.sessions{list-style:none;margin:0;padding:0}.sessions li{border-bottom:1px solid var(--divider-color,#e0e0e0)}
.sessions li:last-child{border-bottom:none}
.srow{all:unset;box-sizing:border-box;width:100%;display:flex;gap:10px;align-items:center;padding:7px 0;cursor:pointer}
.srow:focus-visible{outline:2px solid var(--primary-color,#03a9f4);outline-offset:-2px}
.date{width:42px;flex:none;font-size:12px;color:var(--secondary-text-color,#727272);white-space:nowrap}
.where{display:flex;align-items:center;gap:6px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.where i{width:10px;height:10px;border-radius:2px;flex:none}
.icons{display:flex;gap:4px;color:var(--secondary-text-color,#727272);--mdc-icon-size:16px;min-height:4px}
.num{text-align:right;white-space:nowrap}.num small{font-size:12px;color:var(--secondary-text-color,#727272)}
.tile.warn b{color:var(--error-color,#d93f2f)}
.bar.big{height:10px;overflow:visible;margin:4px 0 10px;position:relative}
.bar.big div{background:var(--primary-color,#03a9f4);border-radius:5px}.bar.big div.over{background:var(--error-color,#d93f2f)}
.bar em{position:absolute;top:-3px;width:2px;height:16px;background:var(--primary-text-color,#212121)}
svg{width:100%;height:auto;display:block}svg text{font-size:8px;fill:var(--secondary-text-color,#727272)}
svg .axis{stroke:var(--divider-color,#e0e0e0);stroke-width:1}
.legend{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:12px;margin-top:4px}.legend span{display:flex;gap:4px;align-items:center}
.legend i{width:10px;height:10px;border-radius:2px;display:inline-block;flex:none}
.num.unit{font-size:12px;width:84px;flex:none;color:var(--secondary-text-color,#727272)}
`;

if (!customElements.get("ev-charge-monitor-card")) {
  customElements.define("ev-charge-monitor-card", EvChargeMonitorCard);
  customElements.define("ev-charge-monitor-card-editor", EvChargeMonitorCardEditor);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "ev-charge-monitor-card",
    name: "EV Charge Monitor",
    description: "Current or last session, then tabs: month, sessions, monthly chart and contract.",
    // HA reads this from the customCards entry and passes one entity id (Q8).
    getEntitySuggestion: (hass, entityId) => entitySuggestion(hass, entityId),
  });
}
