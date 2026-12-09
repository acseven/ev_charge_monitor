// EV Charge Monitor Card: prototype (R37). One plain JS file: no build, no npm, no Lit.
// ponytail: vanilla custom element with full re-render; move to Lit if the card ships.
//
// Founder picks (R37): detailed card in tabs, session actions in a dialog, monthly chart
// stacked per location, card served by the integration.
//
// Config:
//   type: custom:ev-charge-monitor-card
//   device_id: <vehicle device id>   # required; the editor and getStubConfig fill it
//   tab: month | sessions | chart | contract   # tab shown first (pick 7)
//   sessions: 10                      # rows in the Sessions tab
//
// Entities are found by device and translation_key (hass.entities), never by entity id,
// so a renamed entity still works. The config entry id comes from the vehicle device.

const DOMAIN = "ev_charge_monitor";

const T = {
  en: {
    charging: "Charging", lastSession: "Last session", energy: "Energy", cost: "Cost",
    unitPrice: "Price", avgPrice: "Average price", eta: "ETA",
    month: "Month", sessions: "Sessions", chart: "Chart", contract: "Contract",
    toComplete: "To complete", divergent: "Divergent", losses: "Losses", meter: "Meter",
    kmUsed: "Km used", kmLeft: "Km left", forecast: "Forecast (90-day pace)",
    excess: "Excess km", excessCost: "Excess cost", maxDay: "Max km/day", expected: "expected today",
    monthly: "Energy per month", loading: "Loading…", none: "No sessions",
    imported: "Imported", manual: "Manual", implausible: "Implausible", confirmed: "Confirmed",
    cost_corrected: "Cost corrected", setCost: "Cost", accept: "Accept session",
    start: "Start reading", end: "End reading", save: "Save", cancel: "Cancel",
    noDevice: "Select a vehicle",
  },
  pt: {
    charging: "A carregar", lastSession: "Última sessão", energy: "Energia", cost: "Custo",
    unitPrice: "Preço", avgPrice: "Preço médio", eta: "Fim previsto",
    month: "Mês", sessions: "Sessões", chart: "Gráfico", contract: "Contrato",
    toComplete: "Por completar", divergent: "Divergentes", losses: "Perdas", meter: "Contador",
    kmUsed: "Km usados", kmLeft: "Km restantes", forecast: "Previsão (ritmo de 90 dias)",
    excess: "Km em excesso", excessCost: "Custo do excesso", maxDay: "Máx. km/dia",
    expected: "esperado hoje", monthly: "Energia por mês", loading: "A obter…", none: "Sem sessões",
    imported: "Importada", manual: "Manual", implausible: "Implausível", confirmed: "Confirmada",
    cost_corrected: "Custo corrigido", setCost: "Custo", accept: "Aceitar sessão",
    start: "Leitura inicial", end: "Leitura final", save: "Guardar", cancel: "Cancelar",
    noDevice: "Escolha um veículo",
  },
};

const PALETTE = ["#2f80ed", "#2e9e5b", "#f2994a", "#9b51e0", "#828282"]; // per location, stable order

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

/** Entities of one device, keyed by translation_key. */
function deviceEntities(hass, deviceId) {
  const out = {};
  for (const e of Object.values(hass.entities || {})) {
    if (e.device_id === deviceId && e.platform === DOMAIN && e.translation_key) out[e.translation_key] = e.entity_id;
  }
  return out;
}

/** Location devices of the same config entry: those with a location_month_energy sensor. */
function locationDevices(hass, entryId) {
  return Object.values(hass.devices || {})
    .filter((d) => d.config_entries?.includes(entryId))
    .map((d) => ({ device: d, ents: deviceEntities(hass, d.id) }))
    .filter((x) => x.ents.location_month_energy);
}

function vehicleDevices(hass) {
  return Object.values(hass.devices || {}).filter((d) => deviceEntities(hass, d.id).month_energy);
}

class EvChargeMonitorCard extends HTMLElement {
  static getStubConfig(hass) {
    return { device_id: vehicleDevices(hass)[0]?.id ?? "", tab: "month", sessions: 10 };
  }

  // Card picker suggestion: offer the card when one of the entities is ours.
  static getEntitySuggestion(hass, entityIds) {
    for (const id of entityIds || []) {
      const e = hass.entities?.[id];
      if (e?.platform === DOMAIN && e.device_id && deviceEntities(hass, e.device_id).month_energy) {
        return { config: { type: "custom:ev-charge-monitor-card", device_id: e.device_id } };
      }
    }
    return null;
  }

  static getConfigElement() {
    return document.createElement("ev-charge-monitor-card-editor");
  }

  setConfig(config) {
    this._config = { tab: "month", sessions: 10, ...config };
    this._tab = this._config.tab;
    this._open = null; // session id with its dialog open
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const ents = this._config?.device_id ? deviceEntities(hass, this._config.device_id) : {};
    // Re-fetch the sessions when the Session event fires (its state is the last event time).
    const key = hass.states[ents.session]?.state;
    if (this._config?.device_id && key !== this._eventKey) {
      this._eventKey = key;
      this._fetch();
    }
    if (!this._editing()) this._render();
  }

  getCardSize() {
    return 7;
  }

  // ------------------------------------------------------------------ formatting
  _lang() {
    return this._hass?.locale?.language || this._hass?.language || "en";
  }

  _t(k) {
    return (T[this._lang().slice(0, 2)] || T.en)[k] ?? T.en[k] ?? k;
  }

  _num(v, digits = 1) {
    if (v === null || v === undefined || v === "" || isNaN(v)) return "–";
    return Number(v).toLocaleString(this._lang(), { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }

  _cur() {
    return this._hass.config.currency || "EUR";
  }

  _money(v) {
    if (v === null || v === undefined || v === "" || isNaN(v)) return "–";
    return Number(v).toLocaleString(this._lang(), { style: "currency", currency: this._cur() });
  }

  /** Unit price: cost ÷ energy, for example "0,161 €/kWh". */
  _unit(cost, kwh) {
    if (cost === null || cost === undefined || cost === "" || isNaN(cost) || !(Number(kwh) > 0)) return "–";
    const sym = new Intl.NumberFormat(this._lang(), { style: "currency", currency: this._cur() })
      .formatToParts(0).find((p) => p.type === "currency")?.value ?? this._cur();
    return `${this._num(Number(cost) / Number(kwh), 3)} ${sym}/kWh`;
  }

  _time(iso, withDate = false) {
    if (!iso || isNaN(Date.parse(iso))) return "–";
    const opts = withDate ? { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" } : { hour: "2-digit", minute: "2-digit" };
    return new Date(iso).toLocaleString(this._lang(), opts);
  }

  _state(id) {
    const s = id && this._hass.states[id];
    return s && !["unknown", "unavailable"].includes(s.state) ? s : null;
  }

  _val(id) {
    return this._state(id)?.state;
  }

  _entryId() {
    return this._hass.devices?.[this._config.device_id]?.config_entries?.[0];
  }

  _editing() {
    // Do not wipe a form the user is typing in.
    return this.shadowRoot?.activeElement?.tagName === "INPUT";
  }

  async _call(service, data, returnResponse = false) {
    const res = await this._hass.callService(DOMAIN, service, { config_entry_id: this._entryId(), ...data }, undefined, true, returnResponse);
    return res?.response;
  }

  async _fetch() {
    // One call: 12 months of sessions feed both the list and the chart.
    // ponytail: client-side month grouping; N2 (month totals) replaces it for a long history.
    const from = new Date();
    from.setMonth(from.getMonth() - 11, 1);
    try {
      const start = `${from.getFullYear()}-${String(from.getMonth() + 1).padStart(2, "0")}-01`;
      this._data = await this._call("get_sessions", { vehicle: this._config.device_id, start }, true);
      this._error = null;
    } catch (err) {
      this._error = err?.message || String(err);
    }
    this._render();
  }

  // ------------------------------------------------------------------ header: always above the tabs
  _header(ents) {
    if (this._val(ents.charging) === "on") {
      const kwh = this._val(ents.session_energy), cost = this._val(ents.session_cost);
      return `<div class="now on"><span class="chip on">${this._t("charging")}</span>
        <div class="big"><b>${this._num(kwh, 2)} kWh</b><b>${this._money(cost)}</b><span>${this._unit(cost, kwh)}</span></div>
        <div class="muted">${this._num(this._val(ents.session_duration), 0)} min · SoC +${this._num(this._val(ents.session_soc_gained), 0)} % · ${this._t("eta")} ${this._time(this._val(ents.charge_eta))}</div></div>`;
    }
    // Last session: the Session event keeps the attributes of the last session_ended.
    const a = this._state(ents.session)?.attributes || {};
    return `<div class="now"><span class="chip">${this._t("lastSession")}</span>
      <div class="big"><b>${this._num(a.energy_kwh, 1)} kWh</b><b>${this._money(a.cost)}</b><span>${this._unit(a.cost, a.energy_kwh)}</span></div>
      <div class="muted">${esc(a.location ?? "–")} · ${this._time(this._val(ents.last_session_end), true)}</div></div>`;
  }

  // ------------------------------------------------------------------ tabs
  _month(ents, locs) {
    const total = Number(this._val(ents.month_energy)) || 0;
    const cost = this._val(ents.month_cost);
    const rows = locs.map((l, i) => {
      const e = Number(this._val(l.ents.location_month_energy)) || 0;
      const c = this._val(l.ents.location_month_cost);
      const meter = l.ents.meter_to_complete
        ? `<div class="meter">${this._t("meter")}: ${this._t("toComplete")} <b>${this._val(l.ents.meter_to_complete) ?? "–"}</b> ·
           ${this._t("divergent")} <b>${this._val(l.ents.meter_divergent) ?? "–"}</b> ·
           ${this._t("losses")} <b>${this._num(this._val(l.ents.meter_month_losses))} %</b></div>`
        : "";
      return `<div class="loc"><div class="row"><i style="background:${PALETTE[i % PALETTE.length]}"></i>
        <span class="grow">${esc(l.device.name)} <span class="muted">${this._val(l.ents.location_month_sessions) ?? "–"}×</span></span>
        <span class="nw">${this._num(e)} kWh</span><span class="nw">${this._money(c)}</span></div>
        <div class="bar"><div style="width:${total ? Math.min(100, (e / total) * 100) : 0}%;background:${PALETTE[i % PALETTE.length]}"></div></div>
        <div class="meter">${this._unit(c, e)}</div>${meter}</div>`;
    });
    return `<div class="tiles"><div class="tile"><span>${this._t("energy")}</span><b>${this._num(total)} kWh</b></div>
      <div class="tile"><span>${this._t("cost")}</span><b>${this._money(cost)}</b></div>
      <div class="tile"><span>${this._t("avgPrice")}</span><b class="sm">${this._unit(cost, total)}</b></div></div>${rows.join("")}`;
  }

  _contract(ents) {
    const used = this._state(ents.contract_km_used);
    const left = Number(this._val(ents.contract_km_left));
    const u = Number(used.state);
    const limit = u + left; // ponytail: the km limit is not a sensor; used + left until N4
    const ps = Date.parse(used.attributes.period_start), pe = Date.parse(used.attributes.period_end);
    const elapsed = Math.min(1, Math.max(0, (Date.now() - ps) / (pe - ps)));
    const excess = Number(this._val(ents.contract_excess_km)) || 0;
    const pct = limit ? Math.min(100, (u / limit) * 100) : 0;
    return `<div class="row"><span class="grow">${this._t("kmUsed")} <b>${this._num(u, 0)}</b> / ${this._num(limit, 0)} km</span>
      <span class="muted nw">▲ ${this._t("expected")} ${this._num(limit * elapsed, 0)}</span></div>
      <div class="bar big"><div style="width:${pct}%" class="${excess > 0 ? "over" : ""}"></div><em style="left:${elapsed * 100}%"></em></div>
      <div class="tiles">
        <div class="tile"><span>${this._t("kmLeft")}</span><b>${this._num(left, 0)}</b></div>
        <div class="tile"><span>${this._t("forecast")}</span><b>${this._num(this._val(ents.contract_km_forecast_90d), 0)}</b></div>
        <div class="tile ${excess > 0 ? "warn" : ""}"><span>${this._t("excess")}</span><b>${this._num(excess, 0)}</b></div>
        <div class="tile"><span>${this._t("excessCost")}</span><b>${this._money(this._val(ents.contract_excess_cost))}</b></div>
        <div class="tile"><span>${this._t("maxDay")}</span><b>${this._num(this._val(ents.contract_max_km_day), 0)}</b></div></div>`;
  }

  _toCompleteIds(locs) {
    const ids = new Set();
    for (const l of locs) for (const id of this._state(l.ents.meter_to_complete)?.attributes.session_ids || []) ids.add(id);
    return ids;
  }

  _badges(s, todo) {
    const out = ["imported", "manual", "implausible", "confirmed", "cost_corrected"]
      .filter((f) => (f === "imported" || f === "manual" ? s.source === f : s.flags.includes(f)))
      .map((f) => `<span class="badge ${f}">${this._t(f)}</span>`);
    if (todo) out.push(`<span class="badge todo">${this._t("toComplete")}</span>`);
    return out.join("");
  }

  _sessions(locs) {
    if (this._error) return `<p class="err">${esc(this._error)}</p>`;
    if (!this._data) return `<p class="muted">${this._t("loading")}</p>`;
    const todo = this._toCompleteIds(locs);
    const rows = this._data.sessions.slice(-this._config.sessions).reverse();
    if (!rows.length) return `<p class="muted">${this._t("none")}</p>`;
    return `<ul class="sessions">${rows
      .map((s) => `<li><button class="srow" data-open="${esc(s.session_id)}">
        <span class="date">${new Date(s.start).toLocaleDateString(this._lang(), { day: "numeric", month: "short" })}<br>${this._time(s.start)}</span>
        <span class="grow">${esc(s.location)}<br>${this._badges(s, todo.has(s.session_id))}</span>
        <span class="num">${this._num(s.energy_kwh)} kWh<br><small>${this._money(s.cost)}</small></span>
        <span class="num unit">${this._unit(s.cost, s.energy_kwh)}</span></button></li>`)
      .join("")}</ul>`;
  }

  _chart(locs) {
    if (!this._data) return `<p class="muted">${this._t("loading")}</p>`;
    const months = [];
    const now = new Date();
    for (let i = 11; i >= 0; i--) {
      const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
      months.push({ key: `${d.getFullYear()}-${d.getMonth()}`, label: d.toLocaleDateString(this._lang(), { month: "narrow" }), e: 0, by: {} });
    }
    const idx = Object.fromEntries(months.map((m, i) => [m.key, i]));
    for (const s of this._data.sessions) {
      if (s.flags.includes("implausible")) continue; // not counted, as in the totals
      const d = new Date(s.start);
      const m = months[idx[`${d.getFullYear()}-${d.getMonth()}`]];
      if (!m) continue;
      m.e += s.energy_kwh;
      m.by[s.location] = (m.by[s.location] || 0) + s.energy_kwh;
    }
    const W = 300, H = 120, pad = 18, bw = (W - pad) / 12;
    const max = Math.max(1, ...months.map((m) => m.e));
    // Colours follow the Month tab: location devices in order, then other places.
    // ponytail: matched by name; exact with location_id on the location device (N6).
    const order = [...new Set([...locs.map((l) => l.device.name), ...this._data.sessions.map((s) => s.location)])];
    let bars = "";
    months.forEach((m, i) => {
      const x = pad + i * bw + 2;
      let y = H;
      order.forEach((name, k) => {
        const h = ((m.by[name] || 0) / max) * (H - 10);
        if (!h) return;
        y -= h;
        bars += `<rect x="${x}" y="${y}" width="${bw - 4}" height="${h}" fill="${PALETTE[k % PALETTE.length]}"><title>${esc(name)}: ${this._num(m.by[name])} kWh</title></rect>`;
      });
      bars += `<text x="${x + (bw - 4) / 2}" y="${H + 11}" text-anchor="middle">${esc(m.label)}</text>`;
    });
    return `<svg viewBox="0 0 ${W} ${H + 14}" role="img" aria-label="${this._t("monthly")}">
        <text x="0" y="8">${this._num(max, 0)} kWh</text>${bars}</svg>
      <div class="legend">${order.map((n, k) => `<span><i style="background:${PALETTE[k % PALETTE.length]}"></i>${esc(n)}</span>`).join("")}</div>`;
  }

  // ------------------------------------------------------------------ dialog
  _dialog(locs) {
    if (!this._open || !this._data) return "";
    const s = this._data.sessions.find((x) => x.session_id === this._open);
    if (!s) return "";
    const todo = this._toCompleteIds(locs).has(s.session_id);
    // ponytail: in-card overlay; use ha-dialog when the card ships.
    return `<div class="scrim" data-cancel><div class="dialog" role="dialog" aria-modal="true" data-stop>
      <h3>${new Date(s.start).toLocaleString(this._lang(), { dateStyle: "medium", timeStyle: "short" })} · ${esc(s.location)}</h3>
      <div class="badges">${this._badges(s, todo)}</div>
      <div class="tiles">
        <div class="tile"><span>${this._t("energy")}</span><b>${this._num(s.energy_kwh, 2)} kWh</b></div>
        <div class="tile"><span>${this._t("cost")}</span><b>${this._money(s.cost)}</b></div>
        <div class="tile"><span>${this._t("unitPrice")}</span><b class="sm" id="unit">${this._unit(s.cost, s.energy_kwh)}</b></div>
        <div class="tile"><span>SoC</span><b>${s.soc_start ?? "–"} → ${s.soc_end ?? "–"} %</b></div></div>
      <form class="act" data-sid="${esc(s.session_id)}" data-kwh="${s.energy_kwh}">
        <label>${this._t("setCost")} (${esc(this._cur())}) <input name="cost" type="number" step="any" min="0" inputmode="decimal" value="${s.cost ?? ""}"></label>
        ${todo ? `<label>${this._t("start")} (kWh) <input name="start_reading" type="number" step="any" min="0" inputmode="decimal"></label>
          <label>${this._t("end")} (kWh) <input name="end_reading" type="number" step="any" min="0" inputmode="decimal"></label>` : ""}
        <div class="btns">${s.flags.includes("implausible") ? `<button type="button" data-accept="${esc(s.session_id)}">${this._t("accept")}</button>` : ""}
          <span class="grow"></span><button type="button" data-cancel>${this._t("cancel")}</button><button type="submit" class="primary">${this._t("save")}</button></div>
      </form></div></div>`;
  }

  // ------------------------------------------------------------------ render
  _render() {
    if (!this._config || !this._hass) return;
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      this.shadowRoot.addEventListener("click", (e) => this._onClick(e));
      this.shadowRoot.addEventListener("submit", (e) => this._onSubmit(e));
      this.shadowRoot.addEventListener("input", (e) => this._onInput(e));
      this.shadowRoot.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && this._open) {
          this._open = null;
          this._render();
        }
      });
    }
    const dev = this._hass.devices?.[this._config.device_id];
    let body = `<p class="muted">${this._t("noDevice")}</p>`;
    if (dev) {
      const ents = deviceEntities(this._hass, dev.id);
      const locs = locationDevices(this._hass, this._entryId());
      const tabs = { month: () => this._month(ents, locs), sessions: () => this._sessions(locs), chart: () => this._chart(locs) };
      if (this._state(ents.contract_km_used)) tabs.contract = () => this._contract(ents);
      const tab = tabs[this._tab] ? this._tab : "month";
      body = `${this._header(ents)}
        <div class="tabs" role="tablist">${Object.keys(tabs).map((k) => `<button role="tab" aria-selected="${k === tab}" data-tab="${k}">${this._t(k)}</button>`).join("")}</div>
        <div role="tabpanel">${tabs[tab]()}</div>${this._dialog(locs)}`;
    }
    this.shadowRoot.innerHTML = `<style>${CSS}</style><ha-card class="${this._open ? "modal" : ""}">
      <div class="title">${esc(this._config.title ?? dev?.name ?? "EV")}</div>${body}</ha-card>`;
  }

  _onClick(e) {
    const t = e.target.closest("[data-open],[data-cancel],[data-accept],[data-stop],[data-tab]");
    if (!t || t.hasAttribute("data-stop")) return;
    if (t.dataset.tab) this._tab = t.dataset.tab;
    else if (t.dataset.open !== undefined) this._open = t.dataset.open;
    else if (t.hasAttribute("data-cancel")) this._open = null;
    else if (t.dataset.accept) return this._run([["accept_session", { session_id: t.dataset.accept }]]);
    this._render();
    this.shadowRoot.querySelector(".dialog input")?.focus();
  }

  _onInput(e) {
    // Live unit price while the cost is typed.
    const f = e.target.form;
    if (e.target.name === "cost" && f) this.shadowRoot.getElementById("unit").textContent = this._unit(e.target.value, f.dataset.kwh);
  }

  _onSubmit(e) {
    e.preventDefault();
    const f = new FormData(e.target);
    const sid = e.target.dataset.sid;
    const s = this._data.sessions.find((x) => x.session_id === sid);
    const jobs = [];
    const cost = f.get("cost");
    if (cost !== "" && Number(cost) !== s.cost) jobs.push(["set_session_cost", { session_id: sid, cost: Number(cost) }]);
    const meter = {};
    for (const k of ["start_reading", "end_reading"]) if (f.get(k)) meter[k] = Number(f.get(k));
    if (Object.keys(meter).length) jobs.push(["set_session_meter", { session_id: sid, ...meter }]);
    this._run(jobs);
  }

  async _run(jobs) {
    try {
      for (const [s, d] of jobs) await this._call(s, d);
      this._open = null;
    } catch (err) {
      this._error = err?.message || String(err);
    }
    await this._fetch();
  }
}

// Editor stub: vehicle and the first tab. HA renders it in the card dialog.
class EvChargeMonitorCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = config;
    this._render();
  }
  set hass(hass) {
    this._hass = hass;
    this._render();
  }
  _render() {
    if (!this._hass || !this._config) return;
    const opt = (v, label, cur) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(label)}</option>`;
    this.innerHTML = `<div style="display:grid;gap:8px">
      <label>Vehicle / Veículo <select name="device_id">${vehicleDevices(this._hass).map((d) => opt(d.id, d.name, this._config.device_id)).join("")}</select></label>
      <label>First tab / Separador inicial <select name="tab">${["month", "sessions", "chart", "contract"].map((t) => opt(t, t, this._config.tab)).join("")}</select></label></div>`;
    this.querySelectorAll("select").forEach((s) =>
      s.addEventListener("change", () => {
        this._config = { ...this._config, [s.name]: s.value };
        this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: this._config }, bubbles: true, composed: true }));
      }),
    );
  }
}

const CSS = `
:host{display:block}
ha-card{display:block;padding:12px 16px 16px;background:var(--ha-card-background,var(--card-background-color,#fff));
  color:var(--primary-text-color,#212121);border-radius:var(--ha-card-border-radius,12px);
  border:1px solid var(--divider-color,#e0e0e0);font:14px/1.4 var(--paper-font-body1_-_font-family,system-ui,sans-serif);position:relative}
ha-card.modal{min-height:440px}
.title{font-size:18px;font-weight:500;margin-bottom:6px}
.now{background:var(--secondary-background-color,#f5f5f5);border-radius:10px;padding:8px 10px}
.now.on{box-shadow:inset 3px 0 0 var(--success-color,#43a047)}
.big{display:flex;flex-wrap:wrap;gap:2px 14px;align-items:baseline;margin:4px 0 2px}.big b{font-size:20px;font-weight:500;white-space:nowrap}
.big span{white-space:nowrap;font-weight:500}
.tabs{display:flex;gap:2px;margin:10px 0 8px;border-bottom:1px solid var(--divider-color,#e0e0e0);overflow-x:auto}
.tabs button{all:unset;cursor:pointer;padding:6px 10px;font-size:13px;color:var(--secondary-text-color,#727272);border-bottom:2px solid transparent;white-space:nowrap}
.tabs button[aria-selected=true]{color:var(--primary-color,#03a9f4);border-bottom-color:var(--primary-color,#03a9f4);font-weight:600}
.tabs button:focus-visible{outline:2px solid var(--primary-color,#03a9f4)}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(88px,1fr));gap:6px;margin-bottom:6px}
.tile{background:var(--secondary-background-color,#f5f5f5);border-radius:8px;padding:6px 8px;display:flex;flex-direction:column}
.tile span{font-size:11px;color:var(--secondary-text-color,#727272)}.tile b{font-size:16px;font-weight:500}.tile b.sm{font-size:13px}
.tile.warn b{color:var(--error-color,#d93f2f)}
.chip{font-size:11px;padding:1px 8px;border-radius:10px;background:var(--divider-color,#e0e0e0);font-weight:500}
.chip.on{background:var(--success-color,#43a047);color:#fff}
.row{display:flex;gap:8px;align-items:center}.grow{flex:1;min-width:0}.muted{color:var(--secondary-text-color,#727272)}.nw{white-space:nowrap}
.row i,.legend i{width:10px;height:10px;border-radius:2px;display:inline-block;flex:none}
.loc{margin-top:8px}.meter{font-size:12px;color:var(--secondary-text-color,#727272);margin-top:2px}
.bar{height:4px;background:var(--divider-color,#e0e0e0);border-radius:2px;overflow:hidden;margin-top:3px;position:relative}
.bar div{height:100%}.bar.big{height:10px;overflow:visible;margin:4px 0 10px}.bar.big div{background:var(--primary-color,#03a9f4);border-radius:5px}
.bar.big div.over{background:var(--error-color,#d93f2f)}.bar em{position:absolute;top:-3px;width:2px;height:16px;background:var(--primary-text-color,#212121)}
svg{width:100%;height:auto;display:block}svg text{font-size:8px;fill:var(--secondary-text-color,#727272)}
.legend{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:12px;margin-top:4px}.legend span{display:flex;gap:4px;align-items:center}
.sessions{list-style:none;margin:0;padding:0}.sessions li{border-bottom:1px solid var(--divider-color,#e0e0e0)}
.srow{all:unset;box-sizing:border-box;width:100%;display:flex;gap:8px;align-items:center;padding:6px 0;cursor:pointer}
.srow:focus-visible{outline:2px solid var(--primary-color,#03a9f4)}
.date{width:60px;flex:none;font-size:12px;color:var(--secondary-text-color,#727272);white-space:nowrap}
.dialog .tiles{grid-template-columns:repeat(2,minmax(0,1fr))}
.num{text-align:right;white-space:nowrap}.num small{font-size:12px;color:var(--secondary-text-color,#727272)}
.num.unit{font-size:12px;width:78px;flex:none}
.badge{font-size:10px;padding:0 5px;border-radius:6px;margin-right:4px;background:var(--secondary-background-color,#eee);white-space:nowrap}
.badge.implausible,.badge.todo{background:var(--warning-color,#fa0);color:#000}.badge.cost_corrected{background:var(--info-color,#039be5);color:#fff}
.scrim{position:absolute;inset:0;background:rgba(0,0,0,.45);display:flex;align-items:center;justify-content:center;border-radius:inherit;padding:10px}
.dialog{background:var(--card-background-color,#fff);border-radius:12px;padding:14px;width:100%;max-width:380px;box-shadow:0 4px 20px rgba(0,0,0,.3)}
.dialog h3{margin:0 0 4px;font-size:15px;font-weight:600}.badges{margin-bottom:8px}
.act{display:flex;flex-wrap:wrap;gap:8px 12px;font-size:12px}.act label{display:flex;flex-direction:column;gap:2px}
.act input{width:120px;padding:6px;font-size:16px;border:1px solid var(--divider-color,#ccc);border-radius:6px;background:var(--card-background-color,#fff);color:inherit}
.btns{display:flex;gap:6px;width:100%;margin-top:4px}
button{font:inherit}.btns button{border:1px solid var(--divider-color,#ccc);background:none;color:inherit;border-radius:6px;padding:6px 12px;cursor:pointer}
.btns .primary{background:var(--primary-color,#03a9f4);color:#fff;border-color:transparent}.err{color:var(--error-color,#d93f2f)}
`;

customElements.define("ev-charge-monitor-card", EvChargeMonitorCard);
customElements.define("ev-charge-monitor-card-editor", EvChargeMonitorCardEditor);
window.customCards = window.customCards || [];
window.customCards.push({
  type: "ev-charge-monitor-card",
  name: "EV Charge Monitor Card",
  description: "Current or last session, then tabs: month, sessions, monthly chart and contract.",
  preview: true,
});
