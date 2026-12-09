// Side panel "Carregamentos" (plan v0.3, S7). Loaded only when the user opens the panel (module_url).
// History of all sessions: filters, the session dialog of the card (edit, delete), export.
// Data text goes in with textContent only (no innerHTML with data).
import {
  DOMAIN,
  NO_FILTER,
  periodRange,
  PERIODS,
  SOURCES,
  STATUSES,
  SessionDialog,
  canEdit,
  deviceEntities,
  exportTable,
  filterRows,
  h,
  icon,
  lang,
  locale,
  locationMap,
  deviceName,
  ensureHaForm,
  locationOf,
  mergeRows,
  money,
  num,
  panelEntries,
  panelRowActions,
  panelTotals,
  refresher,
  shortDate,
  statusKeys,
  t,
  time,
  toCsv,
  toMarkdown,
  toTsv,
  unitText,
  vehicleDevices,
  ICONS,
} from "./shared.js";
import { STRINGS } from "./strings.js";

const ALL = "all"; // the "no filter" value of a select

class EvChargeMonitorPanel extends HTMLElement {
  constructor() {
    super();
    this._filter = { ...NO_FILTER };
    this._rows = undefined; // undefined: loading; null: error
    this._exported = null; // { text, note }
    this._open = false; // filters open (phone)
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._built) {
      // HA loads ha-form on demand: build (and set properties on the forms) only when it is defined.
      this._ready ??= ensureHaForm().then(() => {
        this._build();
        this._apply();
      });
      return;
    }
    this._apply();
  }

  _apply() {
    const hass = this._hass;
    this._refresh ??= refresher(() => this._fetch());
    // Refresh when a Session event entity changes, as the card does.
    this._key = vehicleDevices(hass).map((d) => hass.states[deviceEntities(hass, d.id).session]?.state).join("|");
    this._menu.hass = hass;
    this._refresh.update(this._key);
    const sig = [locale(hass), canEdit(hass)].join("|");
    for (const form of Object.values(this._forms)) form.hass = hass;
    // Rebuild the form when the language, the rights or the set of locations change.
    const sig2 = `${sig}|${panelEntries(hass).flatMap((e) => Object.keys(locationMap(hass, e))).join(",")}`;
    if (sig2 !== this._sig) {
      this._sig = sig2;
      this._setupForm();
      this._render();
    }
  }

  set narrow(narrow) {
    this._narrow = narrow;
    if (this._menu) this._menu.narrow = narrow;
  }

  disconnectedCallback() {
    this._refresh?.stop();
  }

  connectedCallback() {
    if (this._hass) this._refresh?.update(this._key);
  }

  async _fetch() {
    const hass = this._hass;
    const entries = panelEntries(hass);
    // Only the chosen period is fetched (a cold open loads this month, not the history).
    const range = periodRange(this._filter.period);
    const seq = (this._seq = (this._seq ?? 0) + 1);
    const results = await Promise.allSettled(entries.map(async (entry) => ({
      entry,
      response: (await hass.callService(DOMAIN, "get_sessions", { config_entry_id: entry, ...range }, undefined, false, true))?.response ?? null,
    })));
    if (seq !== this._seq) return; // a newer fetch is on its way
    const ok = results.filter((r) => r.status === "fulfilled").map((r) => r.value);
    this._rows = results.length && !ok.length ? null : mergeRows(ok);
    this._error = results.find((r) => r.status === "rejected")?.reason?.message;
    this._render();
  }

  // ------------------------------------------------------------------ build (once)
  _build() {
    this._built = true;
    this.attachShadow({ mode: "open" });
    // One ha-form for each filter, so the filters sit in a row on a wide screen.
    this._forms = Object.fromEntries(Object.keys(NO_FILTER).map((name) => {
      const form = h("ha-form");
      form.computeLabel = (s) => t(this._hass, s.name);
      form.addEventListener("value-changed", (e) => {
        const v = e.detail.value[name];
        this._filter = { ...this._filter, [name]: v === ALL ? "" : v };
        this._render();
        if (name === "period") this._fetch();
      });
      return [name, form];
    }));
    this._menu = h("ha-menu-button");
    this._menu.narrow = this._narrow;
    this._menu.hass = this._hass;
    this._title = h("div", { class: "title" });
    this._toggle = h("button", { class: "toggle", type: "button", "aria-expanded": "false", onclick: () => {
      this._open = !this._open;
      this._box.classList.toggle("open", this._open);
      this._toggle.setAttribute("aria-expanded", String(this._open));
    } });
    this._box = h("div", { class: "filters" }, ...Object.values(this._forms));
    this._summary = h("div", { class: "summary", "aria-live": "polite" });
    this._list = h("div", { class: "list" });
    this._legend = h("div", { class: "legend" });
    this._exportBox = h("div", { class: "export" });
    this.shadowRoot.append(
      h("style", {}, CSS),
      h("div", { class: "page" },
        h("div", { class: "bar" }, this._menu, this._title, this._toggle),
        this._box, this._summary, this._list, this._legend, this._exportBox));
  }

  /** Vehicle names: the devices, and any name in the rows (the rows carry the name, not the id). */
  _vehicles() {
    const names = vehicleDevices(this._hass).map(deviceName);
    for (const r of this._rows ?? []) if (r.vehicle && !names.includes(r.vehicle)) names.push(r.vehicle);
    return names;
  }

  _setupForm() {
    const hass = this._hass;
    const opt = (value, label) => ({ value, label });
    const select = (name, options) => ({ name, selector: { select: { mode: "dropdown", options } } });
    const locs = [];
    for (const entry of panelEntries(hass)) {
      for (const [id, l] of Object.entries(locationMap(hass, entry))) locs.push(opt(id, l.name));
    }
    const labels = STRINGS[lang(hass)];
    this._vehSig = this._vehicles().join("|");
    this._locs = Object.assign({}, ...panelEntries(hass).map((e) => locationMap(hass, e)));
    const schemas = {
      vehicle: [opt(ALL, t(hass, "all")), ...this._vehicles().map((v) => opt(v, v))],
      period: PERIODS.map((p) => opt(p, p === "all" ? t(hass, "all") : t(hass, `period_${p}`))),
      location: [opt(ALL, t(hass, "all")), ...locs, opt("other", labels.other), opt("unknown", labels.unknown)],
      source: [opt(ALL, t(hass, "all")), ...SOURCES.map((s) => opt(s, t(hass, s)))],
      status: [opt(ALL, t(hass, "all")), ...STATUSES.map((s) => opt(s, t(hass, s)))],
    };
    for (const [name, form] of Object.entries(this._forms)) {
      form.schema = [select(name, schemas[name])];
      form.data = { [name]: this._filter[name] || (name === "period" ? "all" : ALL) };
    }
  }

  // ------------------------------------------------------------------ render
  _render() {
    const hass = this._hass;
    if (!this._built || !hass) return;
    const l = locale(hass), edit = canEdit(hass), cur = hass.config?.currency;
    this._title.textContent = t(hass, "panel_title");
    const active = Object.entries(this._filter).filter(([k, v]) => v !== NO_FILTER[k]).length;
    this._toggle.replaceChildren(icon2("mdi:filter-variant"), `${t(hass, "filters")}${active ? ` (${active})` : ""}`);
    if (!panelEntries(hass).length) return this._message("muted", "no_vehicle");
    if (this._rows === undefined) return this._message("muted", "loading");
    if (this._rows === null) return this._message("err", "error_sessions", this._error);
    if (this._vehicles().join("|") !== this._vehSig) this._setupForm();
    const rows = filterRows(this._rows, this._filter);
    const totals = panelTotals(rows);
    this._summary.replaceChildren(
      `${totals.sessions} ${t(hass, "sessions").toLowerCase()} · ${num(totals.kwh, 1, l)} kWh · ${money(totals.cost, cur, l)} · ${unitText(totals.unit, 1, cur, l)}`);
    this._list.replaceChildren(...(rows.length ? [this._header(), ...rows.map((r) => this._row(r, edit))]
      : [h("p", { class: "muted empty" }, t(hass, this._rows.length ? "no_match" : "no_sessions"))]));
    this._legend.replaceChildren(h("b", {}, t(hass, "legend")), ...Object.keys(ICONS).map((k) => h("span", {}, icon(hass, k), t(hass, k))));
    this._renderExport(rows);
  }

  _message(cls, key, extra) {
    this._summary.replaceChildren();
    this._list.replaceChildren(h("p", { class: cls }, [t(this._hass, key), extra].filter(Boolean).join(": ")));
    this._legend.replaceChildren();
    this._exportBox.replaceChildren();
  }

  _header() {
    const hass = this._hass;
    return h("div", { class: "row head", "aria-hidden": "true" },
      ...["date", "location", "vehicle", "energy", "cost", "unit_price", "status"].map((k) => h("span", { class: `c-${k}` }, t(hass, k))), h("span", { class: "c-edit" }));
  }

  _row(r, edit) {
    const hass = this._hass, l = locale(hass), cur = r.currency || hass.config?.currency;
    const loc = locationOf(r, this._locs, STRINGS[lang(hass)]);
    const what = panelRowActions(r, edit);
    // The whole row is one button: it opens the dialog, read-only for a non-administrator.
    return h("button", { class: "row", type: "button", "data-sid": r.session_id, onclick: () => this._openDialog(r) },
      h("span", { class: "c-date" }, shortDate(r.start, l), " ", time(r.start, l)),
      h("span", { class: "c-location", title: loc.name }, h("ha-icon", { icon: loc.icon, title: loc.name, "aria-label": loc.name, role: "img", style: { color: loc.color } })),
      h("span", { class: "c-vehicle", title: r.vehicle }, r.vehicle ?? ""),
      h("span", { class: "c-energy" }, `${num(r.energy_kwh, 1, l)} kWh`),
      h("span", { class: "c-cost" }, money(r.cost, cur, l)),
      h("span", { class: "c-unit_price" }, unitText(r.cost, r.energy_kwh, cur, l)),
      h("span", { class: "c-status" }, statusKeys(r).map((k) => icon(hass, k))),
      h("span", { class: "c-edit" }, what.edit && icon2("mdi:pencil", t(hass, "edit"))));
  }

  _openDialog(row) {
    this._dialog?.close();
    this._dialog = new SessionDialog({
      hass: this._hass, entry: row.entry, row, locs: this._locs, onDone: () => this._fetch(), allowDelete: true,
    }).open(this.shadowRoot);
  }

  // ------------------------------------------------------------------ export (Q7)
  _renderExport(rows) {
    const hass = this._hass;
    const table = () => exportTable(hass, rows);
    const show = (text, note) => {
      this._exported = { text, note };
      this._renderExport(rows);
    };
    const copy = async (text) => {
      try {
        await navigator.clipboard.writeText(text);
        show(text, t(hass, "copied"));
      } catch {
        show(text, t(hass, "copy_failed"));
      }
    };
    const csv = () => {
      const text = toCsv(table(), locale(hass));
      const url = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
      const a = h("a", { href: url, download: "ev-charge-monitor.csv" });
      this.shadowRoot.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      show(text, null);
    };
    const btn = (key, ic, fn) => h("button", { type: "button", onclick: fn }, icon2(ic), t(hass, key));
    this._exportBox.replaceChildren(
      h("b", {}, t(hass, "export")),
      h("div", { class: "btns" },
        btn("copy_tsv", "mdi:content-copy", () => copy(toTsv(table()))),
        btn("copy_md", "mdi:language-markdown", () => copy(toMarkdown(table()))),
        btn("download_csv", "mdi:download", csv)),
      ...(this._exported ? [
        h("p", { class: "note", role: "status" }, this._exported.note ?? ""),
        h("textarea", { readonly: "", rows: "8", "aria-label": t(hass, "export") }, this._exported.text)] : []));
  }
}

/** A plain mdi icon (a control icon, not a status): its own label when given. */
function icon2(name, label) {
  return h("ha-icon", { icon: name, ...(label ? { title: label, "aria-label": label, role: "img" } : { "aria-hidden": "true" }) });
}

const CSS = `
:host{display:block;background:var(--primary-background-color);color:var(--primary-text-color);min-height:100%;font-size:14px;line-height:1.4}
.page{max-width:70rem;margin:0 auto;padding:0 12px 24px;box-sizing:border-box}
.bar{display:flex;align-items:center;gap:8px;min-height:56px}.title{font-size:20px;font-weight:500;flex:1}
button{font:inherit;color:inherit;cursor:pointer}
.toggle{display:none;align-items:center;gap:4px;border:1px solid var(--divider-color,#ccc);background:none;border-radius:8px;padding:6px 10px;--mdc-icon-size:18px}
.filters{margin-bottom:8px;display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px}
.summary{color:var(--secondary-text-color);margin:4px 2px 8px;font-size:13px}
.muted{color:var(--secondary-text-color)}.err{color:var(--error-color,#d93f2f)}
.list{background:var(--card-background-color);border:1px solid var(--divider-color);border-radius:12px;overflow:hidden}
.row{all:unset;box-sizing:border-box;width:100%;display:grid;align-items:center;gap:8px;padding:8px 12px;border-bottom:1px solid var(--divider-color);
  grid-template-columns:128px 72px 104px 1fr 1fr 1.2fr 1.4fr 32px;white-space:nowrap}
button.row{cursor:pointer}button.row:hover{background:var(--secondary-background-color)}
.row:focus-visible{outline:2px solid var(--primary-color);outline-offset:-2px}
.row:last-child{border-bottom:none}
.head{font-size:12px;color:var(--secondary-text-color);background:var(--secondary-background-color)}
.c-energy,.c-cost,.c-unit_price{text-align:right}.c-unit_price{color:var(--secondary-text-color)}
.c-status{display:flex;gap:4px;color:var(--secondary-text-color);--mdc-icon-size:18px}
.c-vehicle{overflow:hidden;text-overflow:ellipsis}.c-location{--mdc-icon-size:22px;display:flex}.c-edit{color:var(--secondary-text-color);--mdc-icon-size:20px;display:flex;justify-content:center}
.empty{padding:16px;margin:0}.list>p{padding:16px;margin:0}
.legend{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12px;color:var(--secondary-text-color);margin:10px 2px;--mdc-icon-size:16px}
.legend span{display:inline-flex;align-items:center;gap:4px}.legend b{font-weight:500}
.export{margin-top:16px;display:grid;gap:8px}.export b{font-weight:500}
.btns{display:flex;flex-wrap:wrap;gap:8px}
.btns button{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--divider-color,#ccc);background:var(--card-background-color);border-radius:8px;padding:7px 12px;--mdc-icon-size:18px}
.btns button:focus-visible,.toggle:focus-visible{outline:2px solid var(--primary-color)}
.note{margin:0;font-size:12px;color:var(--secondary-text-color)}
textarea{width:100%;box-sizing:border-box;font:12px/1.4 ui-monospace,monospace;background:var(--card-background-color);color:inherit;border:1px solid var(--divider-color);border-radius:8px;padding:8px}
@media (max-width:700px){
  .toggle{display:inline-flex}.filters{display:none}.filters.open{display:grid;grid-template-columns:1fr 1fr}
  .head{display:none}
  /* A phone row: date and place on top, numbers below. The row is still one button. */
  .row{column-gap:12px;grid-template-columns:auto 28px auto 1fr auto;grid-template-areas:"date loc veh status edit" "energy cost unit unit unit";row-gap:2px;padding:10px 12px}
  .c-date{grid-area:date;color:var(--secondary-text-color)}.c-location{grid-area:loc}.c-vehicle{grid-area:veh;color:var(--secondary-text-color)}.c-status{grid-area:status}.c-edit{grid-area:edit}
  .c-energy{grid-area:energy;text-align:left}.c-cost{grid-area:cost;text-align:left}.c-unit_price{grid-area:unit}
}
`;

if (!customElements.get("ev-charge-monitor-panel")) {
  customElements.define("ev-charge-monitor-panel", EvChargeMonitorPanel);
}
