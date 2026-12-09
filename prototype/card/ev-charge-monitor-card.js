// EV Charge Monitor Card: prototype (R37). One plain JS file: no build, no npm, no Lit.
// ponytail: vanilla custom element with full re-render; move to Lit if the card ships.
//
// Config:
//   type: custom:ev-charge-monitor-card
//   device_id: <vehicle device id>      # required; the editor and getStubConfig fill it
//   layout: detailed | compact | sessions   (choice 1)
//   actions: inline | dialog                (choice 2)
//   chart: energy | location | cost         (choice 3)
//   sessions: 5                              # rows in "Last sessions"
//
// Entities are found by device and translation_key (hass.entities), never by entity id,
// so a renamed entity still works. The config entry id comes from the vehicle device.

const DOMAIN = "ev_charge_monitor";

const T = {
  en: {
    current: "Current session", charging: "Charging", idle: "Not charging",
    energy: "Energy", cost: "Cost", duration: "Duration", soc: "SoC gained", eta: "ETA",
    lastEnd: "Last session end", month: "This month", sessions: "Sessions",
    toComplete: "To complete", divergent: "Divergent", losses: "Losses", meter: "Meter",
    contract: "Contract", kmUsed: "Km used", kmLeft: "Km left", forecast: "Forecast (90-day pace)",
    excess: "Excess km", excessCost: "Excess cost", maxDay: "Max km/day", expected: "expected today",
    last: "Last sessions", monthly: "Monthly energy", loading: "Loading…", none: "No sessions",
    imported: "Imported", manual: "Manual", implausible: "Implausible", confirmed: "Confirmed",
    cost_corrected: "Cost corrected", setCost: "Set cost", accept: "Accept", readings: "Readings",
    start: "Start", end: "End", save: "Save", cancel: "Cancel", noDevice: "Select a vehicle",
    all: "All", source: "Source",
  },
  pt: {
    current: "Sessão atual", charging: "A carregar", idle: "Sem carregamento",
    energy: "Energia", cost: "Custo", duration: "Duração", soc: "SoC ganho", eta: "Fim previsto",
    lastEnd: "Fim da última sessão", month: "Este mês", sessions: "Sessões",
    toComplete: "Por completar", divergent: "Divergentes", losses: "Perdas", meter: "Contador",
    contract: "Contrato", kmUsed: "Km usados", kmLeft: "Km restantes",
    forecast: "Previsão (ritmo de 90 dias)", excess: "Km em excesso", excessCost: "Custo do excesso",
    maxDay: "Máx. km/dia", expected: "esperado hoje", last: "Últimas sessões",
    monthly: "Energia mensal", loading: "A obter…", none: "Sem sessões", imported: "Importada",
    manual: "Manual", implausible: "Implausível", confirmed: "Confirmada",
    cost_corrected: "Custo corrigido", setCost: "Definir custo", accept: "Aceitar",
    readings: "Leituras", start: "Início", end: "Fim", save: "Guardar", cancel: "Cancelar",
    noDevice: "Escolha um veículo", all: "Todos", source: "Origem",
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
    const v = vehicleDevices(hass)[0];
    return { device_id: v?.id ?? "", layout: "detailed", actions: "inline", chart: "energy", sessions: 5 };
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
    this._config = { layout: "detailed", actions: "inline", chart: "energy", sessions: 5, ...config };
    this._open = null; // session id with its action form open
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
    return { compact: 3, detailed: 9, sessions: 7 }[this._config?.layout] ?? 6;
  }

  _t(k) {
    const lang = (this._hass?.locale?.language || this._hass?.language || "en").slice(0, 2);
    return (T[lang] || T.en)[k] ?? T.en[k] ?? k;
  }

  _lang() {
    return this._hass?.locale?.language || this._hass?.language || "en";
  }

  _num(v, digits = 1) {
    if (v === null || v === undefined || v === "" || isNaN(v)) return "–";
    return Number(v).toLocaleString(this._lang(), { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }

  _money(v) {
    if (v === null || v === undefined || v === "" || isNaN(v)) return "–";
    return Number(v).toLocaleString(this._lang(), { style: "currency", currency: this._hass.config.currency || "EUR" });
  }

  _state(id) {
    const s = id && this._hass.states[id];
    return s && !["unknown", "unavailable"].includes(s.state) ? s : null;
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
    // ponytail: client-side month grouping; a long history wants statistics instead (NOTES.md, need N2).
    const from = new Date();
    from.setMonth(from.getMonth() - 11, 1);
    try {
      this._data = await this._call("get_sessions", { vehicle: this._config.device_id, start: `${from.getFullYear()}-${String(from.getMonth() + 1).padStart(2, "0")}-01` }, true);
      this._error = null;
    } catch (err) {
      this._error = err?.message || String(err);
    }
    this._render();
  }

  // ------------------------------------------------------------------ sections
  _current(ents) {
    const charging = this._state(ents.charging)?.state === "on";
    const tiles = charging
      ? [
          [this._t("energy"), `${this._num(this._state(ents.session_energy)?.state, 2)} kWh`],
          [this._t("cost"), this._money(this._state(ents.session_cost)?.state)],
          [this._t("duration"), `${this._num(this._state(ents.session_duration)?.state, 0)} min`],
          [this._t("soc"), `${this._num(this._state(ents.session_soc_gained)?.state, 0)} %`],
          [this._t("eta"), this._time(this._state(ents.charge_eta)?.state)],
        ]
      : [[this._t("lastEnd"), this._time(this._state(ents.last_session_end)?.state, true)]];
    return `<section><h3>${this._t("current")} <span class="chip ${charging ? "on" : ""}">${this._t(charging ? "charging" : "idle")}</span></h3>
      <div class="tiles">${tiles.map(([l, v]) => `<div class="tile"><span>${l}</span><b>${v}</b></div>`).join("")}</div></section>`;
  }

  _time(iso, withDate = false) {
    if (!iso) return "–";
    const d = new Date(iso);
    const opts = withDate ? { dateStyle: "medium", timeStyle: "short" } : { timeStyle: "short" };
    return d.toLocaleString(this._lang(), opts);
  }

  _month(ents, locs) {
    const total = Number(this._state(ents.month_energy)?.state) || 0;
    const rows = locs.map((l, i) => {
      const e = Number(this._state(l.ents.location_month_energy)?.state) || 0;
      const meter = l.ents.meter_to_complete
        ? `<div class="meter">${this._t("meter")}: ${this._t("toComplete")} <b>${this._state(l.ents.meter_to_complete)?.state ?? "–"}</b> ·
           ${this._t("divergent")} <b>${this._state(l.ents.meter_divergent)?.state ?? "–"}</b> ·
           ${this._t("losses")} <b>${this._num(this._state(l.ents.meter_month_losses)?.state)} %</b></div>`
        : "";
      return `<div class="loc"><div class="row"><i style="background:${PALETTE[i % PALETTE.length]}"></i>
        <span class="grow">${esc(l.device.name)}</span><span>${this._num(e)} kWh</span>
        <span class="muted">${this._money(this._state(l.ents.location_month_cost)?.state)}</span>
        <span class="muted">${this._state(l.ents.location_month_sessions)?.state ?? "–"}×</span></div>
        <div class="bar"><div style="width:${total ? Math.min(100, (e / total) * 100) : 0}%;background:${PALETTE[i % PALETTE.length]}"></div></div>${meter}</div>`;
    });
    return `<section><h3>${this._t("month")}</h3>
      <div class="tiles"><div class="tile"><span>${this._t("energy")}</span><b>${this._num(total)} kWh</b></div>
      <div class="tile"><span>${this._t("cost")}</span><b>${this._money(this._state(ents.month_cost)?.state)}</b></div></div>
      ${rows.join("")}</section>`;
  }

  _monthStrip(ents, locs) {
    const toComplete = locs.reduce((n, l) => n + (Number(this._state(l.ents.meter_to_complete)?.state) || 0), 0);
    return `<div class="strip"><span>${this._t("month")}: <b>${this._num(this._state(ents.month_energy)?.state)} kWh</b></span>
      <span><b>${this._money(this._state(ents.month_cost)?.state)}</b></span>
      ${toComplete ? `<span class="warn">${this._t("toComplete")}: <b>${toComplete}</b></span>` : ""}</div>`;
  }

  _contract(ents, short = false) {
    const used = this._state(ents.contract_km_used);
    if (!used) return "";
    const left = Number(this._state(ents.contract_km_left)?.state);
    const u = Number(used.state);
    const limit = u + left; // ponytail: the km limit is not a sensor; used + left (need N4)
    const ps = Date.parse(used.attributes.period_start), pe = Date.parse(used.attributes.period_end);
    const elapsed = Math.min(1, Math.max(0, (Date.now() - ps) / (pe - ps)));
    const excess = Number(this._state(ents.contract_excess_km)?.state) || 0;
    const pct = limit ? Math.min(100, (u / limit) * 100) : 0;
    const bar = `<div class="bar big"><div style="width:${pct}%" class="${excess > 0 ? "over" : ""}"></div>
      <em style="left:${elapsed * 100}%" title="${this._t("expected")}"></em></div>`;
    if (short) {
      return `<div class="strip"><span>${this._t("contract")}: <b>${this._num(u, 0)}</b> / ${this._num(limit, 0)} km</span>
        ${excess > 0 ? `<span class="warn">${this._t("excess")}: <b>${this._num(excess, 0)}</b></span>` : ""}</div>${bar}`;
    }
    return `<section><h3>${this._t("contract")}</h3>
      <div class="row"><span class="grow">${this._t("kmUsed")} <b>${this._num(u, 0)}</b> / ${this._num(limit, 0)} km</span>
      <span class="muted">▲ ${this._t("expected")} ${this._num(limit * elapsed, 0)}</span></div>${bar}
      <div class="tiles">
        <div class="tile"><span>${this._t("kmLeft")}</span><b>${this._num(left, 0)}</b></div>
        <div class="tile"><span>${this._t("forecast")}</span><b>${this._num(this._state(ents.contract_km_forecast_90d)?.state, 0)}</b></div>
        <div class="tile ${excess > 0 ? "warn" : ""}"><span>${this._t("excess")}</span><b>${this._num(excess, 0)}</b></div>
        <div class="tile"><span>${this._t("excessCost")}</span><b>${this._money(this._state(ents.contract_excess_cost)?.state)}</b></div>
        <div class="tile"><span>${this._t("maxDay")}</span><b>${this._num(this._state(ents.contract_max_km_day)?.state, 0)}</b></div>
      </div></section>`;
  }

  _toCompleteIds(locs) {
    const ids = new Set();
    for (const l of locs) for (const id of this._state(l.ents.meter_to_complete)?.attributes.session_ids || []) ids.add(id);
    return ids;
  }

  _sessions(locs, n) {
    if (this._error) return `<section><h3>${this._t("last")}</h3><p class="err">${esc(this._error)}</p></section>`;
    if (!this._data) return `<section><h3>${this._t("last")}</h3><p class="muted">${this._t("loading")}</p></section>`;
    const todo = this._toCompleteIds(locs);
    const rows = this._data.sessions.slice(-n).reverse();
    if (!rows.length) return `<section><h3>${this._t("last")}</h3><p class="muted">${this._t("none")}</p></section>`;
    const inline = this._config.actions === "inline";
    return `<section><h3>${this._t("last")}</h3><ul class="sessions">${rows
      .map((s) => {
        const badges = ["imported", "manual", "implausible", "confirmed", "cost_corrected"]
          .filter((f) => (f === "imported" || f === "manual" ? s.source === f : s.flags.includes(f)))
          .map((f) => `<span class="badge ${f}">${this._t(f)}</span>`);
        if (todo.has(s.session_id)) badges.push(`<span class="badge todo">${this._t("toComplete")}</span>`);
        const open = this._open === s.session_id;
        return `<li class="${open ? "open" : ""}"><button class="srow" data-open="${esc(s.session_id)}">
          <span class="date">${new Date(s.start).toLocaleDateString(this._lang(), { day: "2-digit", month: "short" })}
          ${this._time(s.start)}</span><span class="grow">${esc(s.location)} ${badges.join("")}</span>
          <span>${this._num(s.energy_kwh)} kWh</span><span class="muted">${this._money(s.cost)}</span></button>
          ${open && inline ? this._form(s, todo.has(s.session_id)) : ""}</li>`;
      })
      .join("")}</ul></section>`;
  }

  _form(s, todo) {
    const implausible = s.flags.includes("implausible");
    return `<form class="act" data-sid="${esc(s.session_id)}">
      <label>${this._t("setCost")} <input name="cost" type="number" step="any" min="0" value="${s.cost ?? ""}"></label>
      ${todo ? `<label>${this._t("readings")} ${this._t("start")} <input name="start_reading" type="number" step="any" min="0"></label>
        <label>${this._t("end")} <input name="end_reading" type="number" step="any" min="0"></label>` : ""}
      <div class="btns">${implausible ? `<button type="button" data-accept="${esc(s.session_id)}">${this._t("accept")}</button>` : ""}
      <button type="button" data-cancel>${this._t("cancel")}</button><button type="submit" class="primary">${this._t("save")}</button></div></form>`;
  }

  _dialog(locs) {
    if (this._config.actions !== "dialog" || !this._open || !this._data) return "";
    const s = this._data.sessions.find((x) => x.session_id === this._open);
    if (!s) return "";
    return `<div class="scrim" data-cancel><div class="dialog" data-stop>
      <h3>${new Date(s.start).toLocaleString(this._lang(), { dateStyle: "medium", timeStyle: "short" })} · ${esc(s.location)}</h3>
      <p class="muted">${this._num(s.energy_kwh, 2)} kWh · ${this._money(s.cost)} · SoC ${s.soc_start ?? "–"} → ${s.soc_end ?? "–"} %</p>
      ${this._form(s, this._toCompleteIds(locs).has(s.session_id))}</div></div>`;
  }

  _chart(locs) {
    if (!this._data) return "";
    const months = [];
    const now = new Date();
    for (let i = 11; i >= 0; i--) {
      const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
      months.push({ key: `${d.getFullYear()}-${d.getMonth()}`, label: d.toLocaleDateString(this._lang(), { month: "narrow" }), e: 0, c: 0, by: {} });
    }
    const idx = Object.fromEntries(months.map((m, i) => [m.key, i]));
    for (const s of this._data.sessions) {
      if (s.flags.includes("implausible")) continue; // not counted, as in the totals
      const d = new Date(s.start);
      const m = months[idx[`${d.getFullYear()}-${d.getMonth()}`]];
      if (!m) continue;
      m.e += s.energy_kwh;
      m.c += s.cost || 0;
      m.by[s.location] = (m.by[s.location] || 0) + s.energy_kwh;
    }
    const mode = this._config.chart;
    const W = 300, H = 110, pad = 16, bw = (W - pad) / 12;
    const max = Math.max(1, ...months.map((m) => m.e));
    const maxC = Math.max(0.01, ...months.map((m) => m.c));
    // Location colours follow the month section: location devices in order, then other places.
    // ponytail: matched by name; a location id on the device would be exact (NOTES.md, need N6).
    const order = [...new Set([...locs.map((l) => l.device.name), ...this._data.sessions.map((s) => s.location)])];
    let bars = "";
    months.forEach((m, i) => {
      const x = pad + i * bw + 2;
      if (mode === "location") {
        let y = H;
        order.forEach((id, k) => {
          const h = ((m.by[id] || 0) / max) * (H - 10);
          if (!h) return;
          y -= h;
          bars += `<rect x="${x}" y="${y}" width="${bw - 4}" height="${h}" fill="${PALETTE[k % PALETTE.length]}"><title>${esc(id)}: ${this._num(m.by[id])} kWh</title></rect>`;
        });
      } else {
        const h = (m.e / max) * (H - 10);
        bars += `<rect x="${x}" y="${H - h}" width="${bw - 4}" height="${h}" rx="2" class="b"><title>${this._num(m.e)} kWh · ${this._money(m.c)}</title></rect>`;
      }
      bars += `<text x="${x + (bw - 4) / 2}" y="${H + 11}" text-anchor="middle">${esc(m.label)}</text>`;
    });
    if (mode === "cost") {
      const pts = months.map((m, i) => `${pad + i * bw + bw / 2},${H - (m.c / maxC) * (H - 10)}`).join(" ");
      bars += `<polyline points="${pts}" class="line"/>` + months.map((m, i) => `<circle cx="${pad + i * bw + bw / 2}" cy="${H - (m.c / maxC) * (H - 10)}" r="2.5" class="dot"><title>${this._money(m.c)}</title></circle>`).join("");
    }
    const legend =
      mode === "location"
        ? order.map((id, k) => `<span><i style="background:${PALETTE[k % PALETTE.length]}"></i>${esc(id)}</span>`).join("")
        : mode === "cost"
          ? `<span><i class="b"></i>kWh</span><span><i class="line"></i>${this._t("cost")}</span>`
          : "";
    return `<section><h3>${this._t("monthly")}</h3>
      <svg viewBox="0 0 ${W} ${H + 14}" role="img" aria-label="${this._t("monthly")}">
        <text x="0" y="8" class="axis">${this._num(max, 0)}</text>${bars}</svg>
      <div class="legend">${legend}</div></section>`;
  }

  // ------------------------------------------------------------------ render
  _render() {
    if (!this._config || !this._hass) return;
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      this.shadowRoot.addEventListener("click", (e) => this._onClick(e));
      this.shadowRoot.addEventListener("submit", (e) => this._onSubmit(e));
    }
    const dev = this._hass.devices?.[this._config.device_id];
    let body;
    if (!dev) {
      body = `<p class="muted">${this._t("noDevice")}</p>`;
    } else {
      const ents = deviceEntities(this._hass, dev.id);
      const locs = locationDevices(this._hass, this._entryId());
      const n = this._config.sessions;
      body = {
        compact: () => this._currentCompact(ents) + this._monthStrip(ents, locs) + this._contract(ents, true) + this._sessions(locs, Math.min(3, n)),
        detailed: () => this._current(ents) + this._month(ents, locs) + this._contract(ents) + this._chart(locs) + this._sessions(locs, n),
        sessions: () => this._currentCompact(ents) + this._monthStrip(ents, locs) + this._sessions(locs, n * 2) + this._chart(locs),
      }[this._config.layout]?.() ?? "";
      body += this._dialog(locs);
    }
    this.shadowRoot.innerHTML = `<style>${CSS}</style><ha-card>
      <div class="head"><span class="title">${esc(this._config.title ?? dev?.name ?? "EV")}</span></div>${body}</ha-card>`;
  }

  _currentCompact(ents) {
    const charging = this._state(ents.charging)?.state === "on";
    if (!charging) return `<div class="strip"><span class="chip">${this._t("idle")}</span><span class="muted">${this._t("lastEnd")}: ${this._time(this._state(ents.last_session_end)?.state, true)}</span></div>`;
    return `<div class="strip"><span class="chip on">${this._t("charging")}</span>
      <span><b>${this._num(this._state(ents.session_energy)?.state, 2)} kWh</b></span>
      <span>${this._money(this._state(ents.session_cost)?.state)}</span>
      <span class="muted">${this._t("eta")} ${this._time(this._state(ents.charge_eta)?.state)}</span></div>`;
  }

  _onClick(e) {
    const t = e.target.closest("[data-open],[data-cancel],[data-accept],[data-stop]");
    if (!t || t.hasAttribute("data-stop")) return;
    if (t.dataset.open !== undefined) this._open = this._open === t.dataset.open ? null : t.dataset.open;
    else if (t.hasAttribute("data-cancel")) this._open = null;
    else if (t.dataset.accept) return this._run("accept_session", { session_id: t.dataset.accept });
    this._render();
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
    this._run(...(jobs.shift() || []), jobs);
  }

  async _run(service, data, more = []) {
    try {
      if (service) await this._call(service, data);
      for (const [s, d] of more) await this._call(s, d);
      this._open = null;
    } catch (err) {
      this._error = err?.message || String(err);
    }
    await this._fetch();
  }
}

// Editor stub: vehicle and the three choice items. HA renders it in the card dialog.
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
    const sel = (name, opts) =>
      `<label>${name} <select name="${name}">${opts.map((o) => `<option ${o === this._config[name] ? "selected" : ""}>${esc(o)}</option>`).join("")}</select></label>`;
    const vehicles = vehicleDevices(this._hass);
    this.innerHTML = `<div style="display:grid;gap:8px">
      <label>Vehicle / Veículo <select name="device_id">${vehicles.map((d) => `<option value="${esc(d.id)}" ${d.id === this._config.device_id ? "selected" : ""}>${esc(d.name)}</option>`).join("")}</select></label>
      ${sel("layout", ["detailed", "compact", "sessions"])}${sel("actions", ["inline", "dialog"])}${sel("chart", ["energy", "location", "cost"])}</div>`;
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
.head{display:flex;align-items:center;margin-bottom:4px}.title{font-size:18px;font-weight:500}
section{margin-top:12px}h3{margin:0 0 6px;font-size:13px;font-weight:600;text-transform:uppercase;letter-spacing:.04em;
  color:var(--secondary-text-color,#727272);display:flex;gap:8px;align-items:center}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(88px,1fr));gap:6px}
.tile{background:var(--secondary-background-color,#f5f5f5);border-radius:8px;padding:6px 8px;display:flex;flex-direction:column}
.tile span{font-size:11px;color:var(--secondary-text-color,#727272)}.tile b{font-size:16px;font-weight:500}
.tile.warn b,.warn b{color:var(--error-color,#d93f2f)}
.chip{font-size:11px;padding:1px 8px;border-radius:10px;background:var(--secondary-background-color,#eee);text-transform:none;letter-spacing:0;font-weight:500}
.chip.on{background:var(--success-color,#43a047);color:#fff}
.row{display:flex;gap:8px;align-items:center}.grow{flex:1}.muted{color:var(--secondary-text-color,#727272)}
.row i,.legend i{width:10px;height:10px;border-radius:2px;display:inline-block}
.loc{margin-top:6px}.meter{font-size:12px;color:var(--secondary-text-color,#727272);margin-top:2px}
.bar{height:4px;background:var(--divider-color,#e0e0e0);border-radius:2px;overflow:hidden;margin-top:3px;position:relative}
.bar div{height:100%}.bar.big{height:10px;overflow:visible;margin:4px 0 8px}.bar.big div{background:var(--primary-color,#03a9f4);border-radius:5px}
.bar.big div.over{background:var(--error-color,#d93f2f)}.bar em{position:absolute;top:-3px;width:2px;height:16px;background:var(--primary-text-color,#212121)}
.strip{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:center;margin-top:8px}
svg{width:100%;height:auto;display:block}svg text{font-size:8px;fill:var(--secondary-text-color,#727272)}
svg .b,.legend i.b{fill:var(--primary-color,#03a9f4);background:var(--primary-color,#03a9f4)}
svg .line{fill:none;stroke:var(--accent-color,#f90);stroke-width:1.5}svg .dot{fill:var(--accent-color,#f90)}
.legend i.line{height:2px;background:var(--accent-color,#f90)}.legend{display:flex;gap:12px;font-size:12px;margin-top:4px}
.legend span{display:flex;gap:4px;align-items:center}
.sessions{list-style:none;margin:0;padding:0}.sessions li{border-bottom:1px solid var(--divider-color,#e0e0e0)}
.srow{all:unset;box-sizing:border-box;width:100%;display:flex;gap:8px;align-items:center;padding:6px 0;cursor:pointer}
.srow>span{white-space:nowrap}.srow>.grow{white-space:normal}
.srow:focus-visible{outline:2px solid var(--primary-color,#03a9f4)}.date{width:112px;font-size:12px;color:var(--secondary-text-color,#727272)}
.badge{font-size:10px;padding:0 5px;border-radius:6px;margin-left:4px;background:var(--secondary-background-color,#eee);white-space:nowrap}
.badge.implausible,.badge.todo{background:var(--warning-color,#fa0);color:#000}.badge.cost_corrected{background:var(--info-color,#039be5);color:#fff}
.act{display:flex;flex-wrap:wrap;gap:6px 12px;padding:6px 0 10px;font-size:12px}.act label{display:flex;flex-direction:column}
.act input{width:96px;padding:4px;border:1px solid var(--divider-color,#ccc);border-radius:4px;background:var(--card-background-color,#fff);color:inherit}
.btns{display:flex;gap:6px;align-items:flex-end;margin-left:auto}
button{font:inherit}.btns button{border:1px solid var(--divider-color,#ccc);background:none;color:inherit;border-radius:6px;padding:4px 10px;cursor:pointer}
.btns .primary{background:var(--primary-color,#03a9f4);color:#fff;border-color:transparent}
.scrim{position:absolute;inset:0;background:rgba(0,0,0,.4);display:flex;align-items:center;justify-content:center;border-radius:inherit}
.dialog{background:var(--card-background-color,#fff);border-radius:12px;padding:16px;width:85%;box-shadow:0 4px 20px rgba(0,0,0,.3)}
.dialog h3{text-transform:none;font-size:15px;color:inherit}.err{color:var(--error-color,#d93f2f)}
`;

customElements.define("ev-charge-monitor-card", EvChargeMonitorCard);
customElements.define("ev-charge-monitor-card-editor", EvChargeMonitorCardEditor);
window.customCards = window.customCards || [];
window.customCards.push({
  type: "ev-charge-monitor-card",
  name: "EV Charge Monitor Card",
  description: "Current session, this month, contract, last sessions and a monthly chart.",
  preview: true,
});
