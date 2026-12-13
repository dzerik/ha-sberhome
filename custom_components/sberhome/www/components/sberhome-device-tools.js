/** Batch actions are scoped to the current picker view, including its home and filters. */
import { LitElement, html, css } from "../lit-base.js";
import { panelBase } from "../panel-ui.js";

const query = new URL(import.meta.url).search;
const { deviceLabels } = await import(`../i18n/device-tools.js${query}`);
const { localize, speakerLabel } = await import(`../i18n/index.js${query}`);

const NEW_AREA = "@new";
const normalize = name => name.trim().toLowerCase();
const isSpeaker = d => ["sber_speaker", "sber_stereo_pair"].includes(d.category);
const isPair = d => d.category === "sber_stereo_pair";
const homeKey = d => d.home_id || "@unknown";
const featureKey = s => JSON.stringify([s.platform, s.node_id, s.unit, s.eq_role]);
const identity = d => JSON.stringify([d.device_id, d.home_id, d.room_id, d.room_name,
  d.serial_number, d.stereo?.parent_id, d.stereo?.status, d.stereo?.pair_id]);
const scope = devices => devices.map(identity).join(",");

function roomTargets(devices, areas, choices) {
  return devices.filter(d => d.enabled && d.category && d.room_id && d.room_name?.trim() &&
    !d.ha_area_id && (!isPair(d) || d.stereo?.status === "confirmed")).map(device => {
    const matches = areas.filter(a => normalize(a.name) === normalize(device.room_name));
    const area = choices.get(device.device_id) ?? (matches.length === 1 ? matches[0].area_id : "");
    const valid = area === NEW_AREA || areas.some(a => a.area_id === area);
    return { device, area, valid, canCreate: !matches.length };
  });
}

// Use the actual StarOS nodes and HA entity IDs. Never infer support from a model name.
function speakerTargets(devices, data, hass) {
  if (!data?.available) return [];
  const targets = [];
  const seen = new Set();
  for (const device of devices) {
    const serial = device.serial_number;
    if (!isSpeaker(device) || !serial || seen.has(serial)) continue;
    if (isPair(device) && device.stereo?.status !== "confirmed") continue;
    const source = data.devices?.find(d => d.serial === serial);
    if (!source || (source.product?.toLowerCase() === "stereopair") !== isPair(device)) continue;
    const specs = (data.settings?.[serial] || []).filter(s => {
      if (!s.node_id || !s.entity_id?.startsWith(s.platform + ".")) return false;
      const state = hass.states?.[s.entity_id]?.state;
      if (!state || ["unavailable", "unknown"].includes(state)) return false;
      // Changing an individual band implicitly writes the personal curve.
      // Shared EQ is controlled on the parent only, never on a physical channel.
      if (s.eq_group && (s.eq_role === "band" || device.stereo?.parent_id)) return false;
      return s.platform === "switch" || (s.platform === "select" && s.options?.length) ||
        (s.platform === "number" && Number.isFinite(s.min) && Number.isFinite(s.max) && s.step > 0);
    });
    if (specs.length) targets.push({ device, specs });
    seen.add(serial);
  }
  return targets;
}

function supports(spec, value) {
  if (!spec || value === "") return false;
  if (spec.platform === "select") return spec.options.includes(value);
  if (spec.platform === "switch") return ["on", "off"].includes(value);
  const position = (Number(value) - spec.min) / spec.step;
  return Number(value) >= spec.min && Number(value) <= spec.max &&
    Math.abs(Math.round(position) - position) < 1e-7;
}

function setSpeaker(hass, spec, value) {
  const target = { entity_id: spec.entity_id };
  if (spec.platform === "switch") return hass.callService("switch", "turn_" + value, target);
  if (spec.platform === "select") {
    return hass.callService("select", "select_option", { ...target, option: value });
  }
  return hass.callService("number", "set_value", { ...target, value: Number(value) });
}

class SberHomeDeviceTools extends LitElement {
  static properties = {
    hass: { attribute: false }, devices: { attribute: false },
    _mode: { state: true }, _home: { state: true }, _busy: { state: true }, _data: { state: true },
    _feature: { state: true }, _value: { state: true }, _choices: { state: true },
    _selected: { state: true }, _results: { state: true },
  };

  constructor() {
    super();
    this.devices = [];
    this._mode = "";
    this._epoch = 0;
    this._reset();
  }

  _reset() {
    this._epoch++;
    this._busy = false;
    this._home = "";
    this._data = null;
    this._results = [];
    this._selected = new Set();
    this._choices = new Map();
    this._feature = "";
    this._value = "";
  }

  willUpdate(changed) {
    if (this._mode && changed.has("devices") && scope(changed.get("devices") || []) !== scope(this.devices)) {
      this._mode = "";
      this._reset();
    }
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._mode = "";
    this._reset();
  }

  async _open(mode) {
    if (this._busy) return;
    this._reset();
    this._mode = mode;
    if (mode === "rooms") {
      // Keep the preview stable if another panel updates the area registry.
      this._areas = Object.values(this.hass?.areas || {}).sort((a, b) => a.name.localeCompare(b.name));
    }
    if (mode !== "speakers") return;
    const epoch = this._epoch;
    this._busy = true;
    try {
      const data = await this.hass.callWS({ type: "sberhome/staros/list" });
      if (epoch === this._epoch) this._data = data;
    } catch {
      // The empty state offers retry without sending settings.
    } finally {
      if (epoch === this._epoch) this._busy = false;
    }
  }

  _name(d) {
    const name = speakerLabel(this.hass, {
      name: d.name, channel: d.stereo?.channel, pair_name: d.stereo?.parent_name,
    });
    return [name, d.home_name, d.room_name].filter(Boolean).join(" · ");
  }

  _toggle(id, checked) {
    const selected = new Set(this._selected);
    if (checked) selected.add(id);
    else selected.delete(id);
    this._selected = selected;
  }

  async _apply(rows) {
    const jobs = rows.filter(r => r.valid && this._selected.has(r.device.device_id));
    if (!jobs.length || this._busy) return;
    this._busy = true;
    const epoch = this._epoch;
    const rooms = this._mode === "rooms";
    const results = [];
    const sent = new Set();
    let fresh;
    if (!rooms) {
      // Topology, capabilities and entity IDs can change while the preview is open.
      try {
        const [inventory, data] = await Promise.all([
          this.hass.callWS({ type: "sberhome/get_devices" }),
          this.hass.callWS({ type: "sberhome/staros/list" }),
        ]);
        fresh = speakerTargets(inventory.devices, data, this.hass);
      } catch {
        fresh = [];
      }
    }
    for (const { device: d, area, spec } of jobs) {
      if (epoch !== this._epoch) return;
      let status = "done";
      try {
        if (rooms) {
          await this.hass.callWS({
            type: "sberhome/set_device_area",
            device_id: d.device_id, area_id: area === NEW_AREA ? null : area,
            sync_room: { home_id: d.home_id ?? null, room_id: d.room_id,
              room_name: d.room_name, create: area === NEW_AREA },
          });
        } else {
          const current = fresh.find(row => identity(row.device) === identity(d))?.specs.find(
            s => featureKey(s) === this._feature && s.entity_id === spec.entity_id);
          if (!supports(current, this._value) || sent.has(current.entity_id)) {
            status = "changed";
          } else {
            sent.add(current.entity_id);
            await setSpeaker(this.hass, current, this._value);
          }
        }
      } catch (error) {
        status = error?.code === "area_changed" ? "changed" : "failed";
      }
      results.push({ name: this._name(d), status });
    }
    if (epoch !== this._epoch) return;
    this._results = results;
    this._selected = new Set();
    this._busy = false;
    if (rooms) this.dispatchEvent(new CustomEvent("device-toggled", { bubbles: true, composed: true }));
  }

  _renderRows(rows, extra) {
    const t = deviceLabels(this.hass);
    const available = rows.filter(r => r.valid).map(r => r.device.device_id);
    const count = available.filter(id => this._selected.has(id)).length;
    const all = available.length && count === available.length;
    return html`
      <div class="rows">
        ${rows.map(row => {
          const id = row.device.device_id;
          return html`<div class="line">
            <label>
              <input type="checkbox" .checked=${row.valid && this._selected.has(id)}
                ?disabled=${!row.valid || this._busy}
                @change=${e => this._toggle(id, e.target.checked)} />
              <span>${this._name(row.device)}</span>
            </label>
            ${extra(row)}
          </div>`;
        })}
      </div>
      <div class="actions">
        <button class="sh-action" ?disabled=${this._busy || !available.length}
          @click=${() => { this._selected = new Set(all ? [] : available); }}>
          ${all ? t.clear : t.selectAll}
        </button>
        <button class="sh-action primary" ?disabled=${this._busy || !count}
          @click=${() => this._apply(rows)}>${t.apply} (${count})</button>
      </div>`;
  }

  _rooms(devices) {
    const t = deviceLabels(this.hass);
    const areas = this._areas;
    const rows = roomTargets(devices, areas, this._choices);
    if (!rows.length) return html`<p>${t.noRooms}</p>`;
    return html`<p>${t.syncHint}</p>
      ${this._renderRows(rows, ({ device: d, area, canCreate }) => html`
        <select class="sh-field" ?disabled=${this._busy} aria-label=${t.area + " · " + this._name(d)}
          @change=${e => {
            this._choices = new Map(this._choices).set(d.device_id, e.target.value);
            this._toggle(d.device_id, !!e.target.value);
          }}>
          <option value="" .selected=${!area}>${t.pick} · ${t.area}</option>
          ${areas.map(a => html`<option value=${a.area_id}
            .selected=${a.area_id === area}>${a.name}</option>`)}
          ${canCreate || area === NEW_AREA ? html`<option value=${NEW_AREA}
            .selected=${area === NEW_AREA}>${t.create} «${d.room_name}»</option>` : ""}
        </select>`)}`;
  }

  _speakers(devices) {
    const t = deviceLabels(this.hass);
    if (!this._data && this._busy) return html`<p role="status">${t.loading}</p>`;
    const targets = speakerTargets(devices, this._data, this.hass);
    const features = new Map(targets.flatMap(r => r.specs.map(s => [featureKey(s), s])));
    if (!features.size) return html`<p>${t.noSettings}</p>
      <button class="sh-action" @click=${() => this._open("speakers")}>${t.retry}</button>`;
    const active = features.get(this._feature);
    const options = new Map();
    if (active?.platform === "switch") {
      options.set("on", t.on);
      options.set("off", t.off);
    }
    const rows = targets.map(({ device, specs }) => {
      const spec = specs.find(s => featureKey(s) === this._feature);
      if (spec?.platform === "select") {
        for (const opt of spec.options) options.set(opt, spec.option_titles?.[opt] || opt);
      }
      return { device, spec, valid: supports(spec, this._value) };
    });
    const setValue = e => {
      this._value = e.target.value;
      this._selected = new Set();
    };
    return html`<p>${t.speakerHint}</p>
      <div class="controls">
        <select class="sh-field" ?disabled=${this._busy} aria-label=${t.feature}
          @change=${e => {
            this._feature = e.target.value;
            this._value = "";
            this._selected = new Set();
          }}>
          <option value="" .selected=${!active}>${t.feature}</option>
          ${[...features].map(([key, spec]) => html`<option value=${key}
            .selected=${key === this._feature}>${spec.name} ${spec.unit || ""}</option>`)}
        </select>
        ${active?.platform === "number" ? html`<input type="number" step="any"
            class="sh-field" placeholder=${t.value} aria-label=${t.value}
            ?disabled=${this._busy} .value=${this._value} @input=${setValue}>`
          : html`<select class="sh-field" ?disabled=${this._busy || !active}
            aria-label=${t.value} @change=${setValue}>
            <option value="" .selected=${!this._value}>${t.value}</option>
            ${[...options].map(([key, name]) => html`<option value=${key}
              .selected=${key === this._value}>${name}</option>`)}
          </select>`}
      </div>
      ${active ? this._renderRows(rows, ({ spec, valid }) => {
        if (!spec || (this._value && !valid)) return html`<small>${t.unavailable}</small>`;
        if (spec.platform === "number") return html`<small>${spec.min} … ${spec.max} ${spec.unit}</small>`;
        const state = this.hass.states[spec.entity_id].state;
        return html`<small>${options.get(state) || state}</small>`;
      }) : ""}`;
  }

  _preview() {
    const homes = new Map(this.devices.map(d => [homeKey(d), d.home_name || d.home_id ||
      deviceLabels(this.hass).unavailable]));
    const devices = homes.size < 2 ? this.devices : this.devices.filter(d => homeKey(d) === this._home);
    return html`
      ${homes.size > 1 ? html`<select class="sh-field homes" ?disabled=${this._busy}
        aria-label=${localize(this.hass.language, "voice.home")}
        @change=${e => {
          this._home = e.target.value;
          this._selected = new Set();
          this._choices = new Map();
          this._feature = "";
          this._value = "";
        }}>
        <option value="">${localize(this.hass.language, "voice.choose_home")}</option>
        ${[...homes].map(([key, name]) => html`<option value=${key}>${name}</option>`)}
      </select>` : ""}
      ${devices.length ? (this._mode === "rooms" ? this._rooms(devices) : this._speakers(devices)) : ""}
    `;
  }

  render() {
    const t = deviceLabels(this.hass);
    const modes = [];
    if (this.devices.some(d => d.enabled && d.room_id)) modes.push("rooms");
    if (this.devices.some(isSpeaker)) modes.push("speakers");
    if (!modes.length) return html``;
    return html`
      <div class="actions">
        ${modes.map(mode => html`<button class="sh-action" aria-expanded=${String(this._mode === mode)}
          ?disabled=${this._busy} @click=${() => this._open(this._mode === mode ? "" : mode)}>
          ${t[mode]}
        </button>`)}
      </div>
      ${this._mode ? html`<section aria-label=${t[this._mode]} aria-busy=${String(this._busy)}>
        ${this._results.length ? html`<div role="status">
          ${this._results.map(r => html`<div class="line"><span>${r.name}</span>
            <strong class=${r.status}>${t[r.status]}</strong></div>`)}
        </div>` : this._preview()}
      </section>` : ""}`;
  }

  static styles = [panelBase, css`
    :host { display: block; container-type: inline-size; }
    .actions, .controls, .line, label { display: flex; align-items: center; gap: 8px; }
    .actions, .controls { flex-wrap: wrap; }
    .homes { max-width: 100%; margin-bottom: 8px; }
    .actions { margin-block-end: 14px; }
    [aria-expanded="true"] { background: var(--sh-tint); color: var(--sh-accent); border-color: currentColor; }
    section {
      border: 1px solid var(--sh-line); border-radius: var(--sh-radius);
      background: var(--sh-surface); padding: 14px; margin-bottom: 16px;
      overflow-wrap: anywhere;
    }
    p { margin: 0 0 10px; color: var(--sh-muted); }
    section .actions { justify-content: flex-end; margin: 10px 0 0; }
    .controls .sh-field { flex: 1 1 170px; }
    .rows { max-height: 45vh; overflow-y: auto; padding: 4px; }
    .line { justify-content: space-between; padding-block: 6px; }
    .line + .line { border-top: 1px solid var(--sh-line); }
    .line select { width: 42%; }
    label { cursor: pointer; flex: 1; min-height: 40px; }
    input[type=checkbox] { width: 18px; height: 18px; flex: none; accent-color: var(--sh-accent); }
    small { color: var(--sh-muted); font-size: 13px; }
    strong { font-weight: 500; color: var(--error-color, #b3261e); }
    .done { color: var(--sh-accent); }
    @container (max-width: 470px) {
      .line { flex-wrap: wrap; gap: 0 8px; }
      .line select { width: 100%; }
      .actions button { flex: 1 1 auto; }
    }
  `];
}

customElements.define("sberhome-device-tools", SberHomeDeviceTools);
