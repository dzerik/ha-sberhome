/**
 * Speaker settings — настройки одной колонки Сбер (/v18): эквалайзер,
 * светомузыка, LED, детские режимы. Переиспользуется в модалке устройства
 * (таб «🔊 Звук»).
 *
 * Источник — WS `sberhome/staros/list` (список колонок + specs по serial).
 * Управление — через штатные HA-сущности (в specs есть `entity_id`).
 *
 * Контракт: <sberhome-speaker-settings .hass=${hass} .serial=${serial}>
 * Если serial не задан — показывает все колонки (обзор).
 */

import { LitElement, css, html } from "../lit-base.js";
import { mobileBase } from "../mobile-css.js";
const { Localized } = await import(`../i18n/index.js${new URL(import.meta.url).search}`);
const { deviceLabels } = await import(`../i18n/device-tools.js${new URL(import.meta.url).search}`);
await import(`./sberhome-eq-profiles.js${new URL(import.meta.url).search}`);

export class SberhomeSpeakerSettings extends Localized(LitElement) {
  static get properties() {
    return {
      hass: { attribute: false },
      serial: { attribute: false }, // фильтр по одной колонке; null = все
      _data: { state: true },
      _loading: { state: true },
      _writing: { state: true },
      _error: { state: true },
      _audioData: { state: true },
      _audioLoading: { state: true },
      _audioBusy: { state: true },
      _audioError: { state: true },
      _audioNotice: { state: true },
    };
  }

  constructor() {
    super();
    this.serial = null;
    this._data = null;
    this._loading = true;
    this._error = "";
    this._audioData = [];
    this._audioLoading = false;
    this._audioBusy = false;
    this._audioError = "";
    this._audioNotice = "";
    this._audioEpoch = 0;
    this._audioConnected = false;
    this._audioRefreshPending = false;
  }

  connectedCallback() {
    super.connectedCallback();
    this._audioConnected = true;
    this._load();
    this._loadAudio();
  }

  disconnectedCallback() {
    this._audioConnected = false;
    this._audioRefreshPending = false;
    this._audioEpoch++;
    super.disconnectedCallback();
  }

  updated(changed) {
    if (changed.has("serial") || (changed.has("hass") && !changed.get("hass"))) {
      this._audioData = [];
      this._audioError = "";
      this._audioNotice = "";
      this._audioBusy = false;
      this._audioRefreshPending = false;
      this._loadAudio();
      return;
    }
    if (changed.has("hass") && this._audioConnected &&
        this._audioStateSignature(changed.get("hass")) !== this._audioStateSignature(this.hass)) {
      if (this._audioBusy || this._audioLoading) this._audioRefreshPending = true;
      else this._loadAudio();
    }
  }

  _audioStateSignature(hass) {
    const entities = hass?.entities || {};
    const ids = new Set(this._audioData.map(device => device.entity_id).filter(Boolean));
    const deviceIds = new Set([...ids].map(id => entities[id]?.device_id).filter(Boolean));
    if (this.serial) {
      for (const [id, device] of Object.entries(hass?.devices || {})) {
        if (device.serial_number === this.serial ||
            device.identifiers?.some(([domain, serial]) => domain === "sberhome" && serial === this.serial)) {
          deviceIds.add(id);
        }
      }
    }
    // Registry keys survive user renames, and find the config switch before a player exists.
    for (const [id, entity] of Object.entries(entities)) {
      if (entity.platform === "sberhome" &&
          ["audio_output", "audio_output_enabled", "audio_status"].includes(entity.translation_key) &&
          (!this.serial || deviceIds.has(entity.device_id))) ids.add(id);
    }
    return JSON.stringify([...ids].sort().map(id => {
      const state = hass?.states?.[id];
      // Ignore media position, metadata and HA timestamps: only readiness/errors matter here.
      return [id, state?.state ?? null, state?.attributes?.error_code ?? null];
    }));
  }

  _audioCurrent(epoch, serial) {
    return this._audioConnected && this._audioEpoch === epoch && this.serial === serial;
  }

  _audioErrorText(error) {
    const code = String(error?.translation_key || error?.code || error || "").replace(/^audio_/, "");
    const known = ["disabled", "auth_required", "unavailable", "unsupported_model",
      "codec_unavailable", "certificate_mismatch", "invalid_source", "playback_failed"];
    return this.t(known.includes(code) ? `audio.${code}` : "audio.request_failed");
  }

  async _loadAudio(clearError = true) {
    if (this._audioBusy) return;
    const epoch = ++this._audioEpoch;
    const serial = this.serial;
    if (!this._audioConnected || !this.hass) return;
    this._audioRefreshPending = false;
    this._audioLoading = true;
    try {
      const result = await this.hass.callWS({
        type: "sberhome/audio/status", ...(serial ? { serial } : {}),
      });
      if (!this._audioCurrent(epoch, serial) || this._audioRefreshPending) return;
      this._audioData = (result.devices || []).filter(d => !serial || d.serial === serial);
      if (clearError) this._audioError = "";
    } catch (error) {
      if (this._audioCurrent(epoch, serial) && !this._audioRefreshPending) this._audioError = this._audioErrorText(error);
    } finally {
      if (this._audioCurrent(epoch, serial)) {
        this._audioLoading = false;
        if (this._audioRefreshPending) await this._loadAudio(clearError);
      }
    }
  }

  async _configureAudio(device, event) {
    // Keep the switch on its confirmed value until the server accepts the change.
    if (event?.target) event.target.checked = !!device.enabled;
    if (this._audioBusy || this._audioLoading || !device.model_supported) return;
    const epoch = this._audioEpoch;
    const serial = this.serial;
    this._audioBusy = true;
    this._audioError = "";
    this._audioNotice = "";
    try {
      const result = await this.hass.callWS({
        type: "sberhome/audio/configure", serial: device.serial, enabled: !device.enabled,
      });
      if (!this._audioCurrent(epoch, serial) || this._audioRefreshPending) return;
      this._audioData = (result.devices || []).filter(d => !serial || d.serial === serial);
    } catch (error) {
      if (this._audioCurrent(epoch, serial)) this._audioError = this._audioErrorText(error);
    } finally {
      if (this._audioCurrent(epoch, serial)) {
        this._audioBusy = false;
        if (this._audioRefreshPending) await this._loadAudio(!this._audioError);
      }
    }
  }

  async _testAudio(device) {
    if (this._audioBusy || this._audioLoading || !device.enabled || !device.available) return;
    const epoch = this._audioEpoch;
    const serial = this.serial;
    this._audioBusy = true;
    this._audioError = "";
    this._audioNotice = "";
    try {
      await this.hass.callWS({ type: "sberhome/audio/test", serial: device.serial });
      if (this._audioCurrent(epoch, serial)) this._audioNotice = this.t("audio.test_sent");
    } catch (error) {
      if (this._audioCurrent(epoch, serial)) this._audioError = this._audioErrorText(error);
    } finally {
      if (this._audioCurrent(epoch, serial)) {
        this._audioBusy = false;
        await this._loadAudio(!this._audioError);
      }
    }
  }

  _openAudioPlayer(device) {
    if (!device.entity_id) return;
    this.dispatchEvent(new CustomEvent("hass-more-info", {
      detail: { entityId: device.entity_id }, bubbles: true, composed: true,
    }));
  }

  _renderAudioOutputs() {
    const devices = this._audioData.filter(d => d.model_supported);
    if (!devices.length && !this._audioError && !(this.serial && this._audioLoading)) return "";
    const busy = this._audioBusy || this._audioLoading;
    return html`<div class="audio-output" aria-busy=${busy ? "true" : "false"}>
      ${devices.map(device => html`<section class="audio-device">
        <div class="audio-heading">
          <div>
            <div class="audio-title">${this.t("audio.title")} <span class="audio-beta">${this.t("audio.beta")}</span></div>
            <div class="audio-description">${this.t("audio.description")}</div>
          </div>
          <ha-switch .checked=${!!device.enabled} ?disabled=${busy}
            aria-label=${this.t("audio.enable")}
            @change=${event => this._configureAudio(device, event)}></ha-switch>
        </div>
        <div class="audio-status ${device.error ? "audio-failure" : ""}" role="status">
          ${device.error ? this._audioErrorText(device.error) :
            !device.auth_available ? this.t("audio.auth_required") :
            !device.enabled ? this.t("audio.disabled") :
            !device.available ? this.t("audio.unavailable") :
            this.t(["preparing", "buffering", "playing"].includes(device.state) ? `audio.${device.state}` : "audio.ready")}
        </div>
        <div class="audio-actions">
          <button class="audio-action" ?disabled=${busy || !device.enabled || !device.available}
            @click=${() => this._testAudio(device)}>${this.t("audio.test")}</button>
          <button class="audio-action" ?disabled=${busy || !device.entity_id}
            @click=${() => this._openAudioPlayer(device)}>${this.t("audio.open_player")}</button>
        </div>
      </section>`)}
      ${this._audioLoading && !devices.length ? html`<p role="status">${this.t("audio.loading")}</p>` : ""}
      ${this._audioError ? html`<p class="audio-failure" role="alert">${this._audioError}</p>` : ""}
      ${this._audioNotice ? html`<p role="status">${this._audioNotice}</p>` : ""}
    </div>`;
  }

  async _load() {
    this._loading = true;
    const request = this._request = Symbol();
    try {
      const data = await this.hass.callWS({ type: "sberhome/staros/list" });
      if (request === this._request) this._data = data;
    } catch (err) {
      console.error("Failed to load sberhome staros settings", err);
      if (request === this._request) this._data = null;
    } finally {
      if (request === this._request) this._loading = false;
    }
  }

  async _refresh() {
    this._loadAudio();
    this._loading = true;
    try {
      await this.hass.callWS({ type: "sberhome/force_refresh" });
    } catch (err) {
      console.error("Failed to force refresh", err);
    }
    await this._load();
  }

  async _downloadDump() {
    // Сырой дамп дерева настроек колонки (/v18) — для диагностики и добавления
    // поддержки новых моделей. Скачивается файлом, чтобы приложить к issue.
    this._error = "";
    try {
      const res = await this.hass.callWS({
        type: "sberhome/staros/dump",
        ...(this.serial ? { serial: this.serial } : {}),
      });
      const json = JSON.stringify(res.dump ?? res, null, 2);
      const blob = new Blob([json], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `sberhome-staros-dump-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      console.error("Failed to dump staros settings", err);
      this._error = deviceLabels(this.hass).unavailable;
    }
  }

  async _write(platform, action, entityId, args = {}) {
    if (!entityId) return;
    this._writing = (this._writing || 0) + 1;
    this._error = "";
    try {
      await this.hass.callService(platform, action, { entity_id: entityId, ...args });
    } catch {
      this._error = deviceLabels(this.hass).failed;
    } finally {
      // Saving a profile must use the acknowledged curve, including quick edits.
      this._writing--;
      if (!this._writing) await this._load();
    }
  }

  _toggle(entityId, state) {
    return this._write("switch", state === "on" ? "turn_off" : "turn_on", entityId);
  }

  _select(entityId, option) {
    return this._write("select", "select_option", entityId, { option });
  }

  _setNumber(entityId, value) {
    return this._write("number", "set_value", entityId, { value });
  }

  _fmtFreq(hz) {
    if (hz == null) return "";
    return hz >= 1000 ? `${(hz / 1000).toFixed(hz % 1000 ? 1 : 0)}k` : `${hz}`;
  }

  render() {
    const t = deviceLabels(this.hass);
    const toolbar = html`
      ${this._renderAudioOutputs()}
      <div class="toolbar">
        <button class="refresh" @click=${this._refresh} ?disabled=${this._loading}>
          ↻ ${this.t("action.refresh")}
        </button>
        <button
          class="refresh"
          @click=${this._downloadDump}
          ?disabled=${this._loading}
          title=${t.dump}
        >
          ⬇ ${t.dump}
        </button>
        <span class="hint-inline">${t.refreshHint}</span>
        ${this._error ? html`<div class="dump-error">${this._error}</div>` : ""}
      </div>
    `;
    if (this._loading && !this._data) return html`${toolbar}<p>${t.loading}</p>`;
    const data = this._data;
    if (!data?.speaker_present || !data.available) {
      return html`${toolbar}<div class="empty warn"><p>${t.noSettings}</p></div>`;
    }
    let devices = data.devices || [];
    if (this.serial) devices = devices.filter((d) => d.serial === this.serial);
    if (!devices.length) {
      return html`${toolbar}<div class="empty"><p>${t.noSettings}</p></div>`;
    }
    return html`
      ${toolbar}
      <div class="wrap">
        ${devices.map((d) => this._renderDevice(d, data.settings?.[d.serial] || []))}
      </div>
    `;
  }

  _renderDevice(device, specs) {
    const t = deviceLabels(this.hass);
    const eq = specs.filter((s) => s.eq_group);
    const enabled = eq.find((s) => s.eq_role === "enabled");
    const preset = eq.find((s) => s.eq_role === "preset");
    const bands = eq
      .filter((s) => s.eq_role === "band")
      .sort((a, b) => (a.eq_band_index ?? 0) - (b.eq_band_index ?? 0));
    const others = specs.filter(
      (s) =>
        !s.eq_group &&
        !(s.platform === "select" && (!s.options || s.options.length === 0)),
    );
    return html`
      <div class="card">
        ${this.serial
          ? ""
          : html`<div class="card-header">
              <span class="name">${device.name || device.product || this.t("voice.speakers")}</span>
              <span class="slug">${device.serial}</span>
            </div>`}

        ${eq.length
          ? html`
              <div class="section">
                <div class="section-title">${t.equalizer}</div>
                ${enabled
                  ? html`<div class="row">
                      <span>${this.t("automation.enabled")}</span>
                      <button
                        aria-label=${t.equalizer} aria-pressed=${String(enabled.state === "on")}
                        class="pill ${enabled.state === "on" ? "on" : ""}"
                        @click=${() => this._toggle(enabled.entity_id, enabled.state)}
                      >
                        ${enabled.state === "on" ? t.on : t.off}
                      </button>
                    </div>`
                  : ""}
                ${preset
                  ? html`<div class="chips">
                      ${(preset.options || []).map(
                        (opt) => html`<button
                          class="chip ${opt === preset.state ? "active" : ""}"
                          aria-pressed=${String(opt === preset.state)}
                          @click=${() => this._select(preset.entity_id, opt)}
                        >
                          ${opt}
                        </button>`,
                      )}
                    </div>`
                  : ""}
                ${bands.length ? this._renderEq(bands) : ""}
                ${preset && bands.length && device.serial ? html`
                  <sberhome-eq-profiles .hass=${this.hass} .serial=${device.serial}
                    .preset=${preset} .bands=${bands} .disabled=${!!this._writing || this._loading}
                    @eq-restored=${this._load}></sberhome-eq-profiles>` : ""}
              </div>
            `
          : ""}

        ${others.length
          ? html`<div class="section">
              <div class="section-title">${t.settings}</div>
              ${others.map((s) => this._renderOther(s))}
            </div>`
          : ""}
      </div>
    `;
  }

  // Визуальный эквалайзер: вертикальные ползунки по полосам, нулевая линия
  // по центру. Интерактивны, если у полосы есть number-сущность.
  _renderEq(bands) {
    const min = bands[0]?.min ?? -6;
    const max = bands[0]?.max ?? 6;
    return html`
      <div class="eq">
        <div class="eq-axis"><span>+${max}</span><span>0</span><span>${min}</span></div>
        <div class="eq-lanes">
          <div class="eq-zero"></div>
          ${bands.map((b) => {
            const editable = b.entity_id && b.platform === "number";
            const cls = b.state > 0 ? "pos" : b.state < 0 ? "neg" : "";
            return html`<div class="eq-col">
              <span class="eq-gain ${cls}">${b.state > 0 ? "+" : ""}${b.state}</span>
              <input
                class="eq-slider"
                type="range"
                aria-label=${b.name || this._fmtFreq(b.eq_frequency)}
                .min=${min}
                .max=${max}
                .step=${b.step ?? 1}
                .value=${String(b.state)}
                ?disabled=${!editable}
                @change=${(e) => this._setNumber(b.entity_id, Number(e.target.value))}
              />
              <span class="eq-freq">${this._fmtFreq(b.eq_frequency)}</span>
            </div>`;
          })}
        </div>
      </div>
    `;
  }

  _renderOther(spec) {
    const t = deviceLabels(this.hass);
    if (spec.platform === "switch") {
      return html`<div class="row">
        <span>${spec.name}</span>
        <button
          class="pill ${spec.state === "on" ? "on" : ""}"
          aria-label=${spec.name} aria-pressed=${String(spec.state === "on")}
          @click=${() => this._toggle(spec.entity_id, spec.state)}
        >
          ${spec.state === "on" ? t.on : t.off}
        </button>
      </div>`;
    }
    if (spec.platform === "select") {
      const titles = spec.option_titles || {};
      return html`<div class="row">
        <span>${spec.name}</span>
        <select aria-label=${spec.name} @change=${(e) => this._select(spec.entity_id, e.target.value)}>
          ${(spec.options || []).map(
            (opt) => html`<option value=${opt} ?selected=${opt === spec.state}>
              ${titles[opt] || opt}
            </option>`,
          )}
        </select>
      </div>`;
    }
    if (spec.platform === "number") {
      return html`<div class="row">
        <span>${spec.name}</span>
        <div class="numctl">
          <input
            type="range"
            aria-label=${spec.name}
            .min=${spec.min ?? 0}
            .max=${spec.max ?? 100}
            .step=${spec.step ?? 1}
            .value=${String(spec.state)}
            @change=${(e) => this._setNumber(spec.entity_id, Number(e.target.value))}
          />
          <span class="val">${spec.state}${spec.unit ? " " + spec.unit : ""}</span>
        </div>
      </div>`;
    }
    return html`<div class="row">
      <span>${spec.name}</span>
      <span class="val">${spec.state}${spec.unit ? " " + spec.unit : ""}</span>
    </div>`;
  }

  static get styles() {
    return [
      css`
        :host { display: block; }
        .audio-output { margin-bottom: 20px; color: var(--primary-text-color); }
        .audio-device { padding: 16px; border: 1px solid var(--divider-color, #ddd); border-radius: 12px; margin-bottom: 10px; }
        .audio-heading { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
        .audio-title { font-size: 16px; font-weight: 500; }
        .audio-beta { font-size: 11px; font-weight: 500; color: var(--secondary-text-color); border: 1px solid var(--divider-color, #ddd); border-radius: 4px; padding: 1px 5px; vertical-align: middle; margin-inline-start: 4px; }
        .audio-description, .audio-status, .audio-output p { font-size: 13px; line-height: 1.5; color: var(--secondary-text-color); }
        .audio-description { margin-top: 4px; max-width: 60ch; }
        .audio-status { margin-top: 12px; }
        .audio-output .audio-failure { color: var(--error-color, #db4437); }
        .audio-actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 12px; }
        .audio-action { padding: 8px 12px; min-height: 40px; border: 0; border-radius: 8px; background: var(--secondary-background-color, #f0f0f0); color: var(--primary-color, #03a9f4); font: inherit; font-size: 14px; cursor: pointer; }
        .audio-action:disabled { color: var(--disabled-text-color, #888); cursor: default; opacity: 0.65; }
        .audio-action:focus-visible { outline: 2px solid var(--primary-color, #03a9f4); outline-offset: 2px; }
        .wrap { display: flex; flex-direction: column; gap: 12px; }
        .toolbar { display: flex; align-items: center; gap: 12px; margin-bottom: 12px; flex-wrap: wrap; }
        .refresh {
          padding: 6px 14px; font-size: 13px; border: 1px solid var(--divider-color, #ccc);
          border-radius: 6px; background: var(--card-background-color, white);
          color: var(--primary-text-color); cursor: pointer;
        }
        .refresh:disabled { opacity: 0.5; cursor: default; }
        .hint-inline { font-size: 11px; color: var(--secondary-text-color, #888); }
        .dump-error { flex-basis: 100%; font-size: 12px; color: var(--error-color, #db4437); }
        .card {
          padding: 14px; border: 1px solid var(--divider-color, #ddd);
          border-radius: 8px; background: var(--card-background-color, white);
        }
        .card-header { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; margin-bottom: 8px; }
        .name { font-weight: 600; font-size: 15px; }
        .slug { font-family: ui-monospace, "Cascadia Code", monospace; font-size: 11px; color: var(--secondary-text-color, #666); }
        .section { margin-top: 12px; }
        .section:first-of-type { margin-top: 0; }
        .section-title { font-size: 12px; text-transform: uppercase; letter-spacing: 0.4px; color: var(--secondary-text-color, #888); margin-bottom: 6px; }
        .row { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 6px 0; font-size: 14px; border-top: 1px solid var(--divider-color, #eee); }
        .row:first-of-type { border-top: none; }
        .val { color: var(--secondary-text-color, #666); font-variant-numeric: tabular-nums; }
        .numctl { display: flex; align-items: center; gap: 10px; }
        .numctl input[type="range"] { width: 130px; accent-color: var(--primary-color, #03a9f4); }
        .pill { border: 1px solid var(--divider-color, #ccc); background: var(--secondary-background-color, #f0f0f0); color: var(--secondary-text-color, #666); border-radius: 999px; padding: 4px 14px; font-size: 12px; cursor: pointer; }
        .pill.on { background: var(--primary-color, #03a9f4); border-color: var(--primary-color, #03a9f4); color: #fff; }
        .chips { display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0; }
        .chip { border: 1px solid var(--divider-color, #ccc); background: transparent; color: var(--secondary-text-color, #666); border-radius: 999px; padding: 5px 12px; font-size: 12px; cursor: pointer; }
        .chip.active { background: var(--primary-color, #03a9f4); border-color: var(--primary-color, #03a9f4); color: #fff; }
        /* Визуальный эквалайзер */
        .eq { display: flex; gap: 8px; margin-top: 12px; }
        .eq-axis {
          display: flex; flex-direction: column; justify-content: space-between;
          font-size: 9px; color: var(--secondary-text-color, #999);
          padding: 16px 0 14px; text-align: right; min-width: 20px;
        }
        .eq-lanes {
          position: relative; flex: 1; display: flex; justify-content: space-between;
          gap: 4px; align-items: stretch;
        }
        /* Нулевая линия по центру полос (симметричный ±диапазон) */
        .eq-zero {
          position: absolute; left: 0; right: 0; top: 50%;
          border-top: 1px dashed var(--divider-color, #ccc); pointer-events: none;
        }
        .eq-col { display: flex; flex-direction: column; align-items: center; gap: 4px; flex: 1; min-width: 0; }
        .eq-gain { font-size: 11px; font-variant-numeric: tabular-nums; height: 12px; }
        .eq-gain.pos { color: var(--success-color, #2e7d32); }
        .eq-gain.neg { color: var(--error-color, #c62828); }
        .eq-slider {
          writing-mode: vertical-lr; direction: rtl;   /* стандартный вертикальный слайдер */
          width: 10px; height: 96px; accent-color: var(--primary-color, #03a9f4);
          cursor: pointer;
        }
        .eq-slider:disabled { cursor: default; opacity: 0.7; }
        .eq-freq { font-size: 9px; color: var(--secondary-text-color, #999); white-space: nowrap; }
        select { padding: 5px 8px; font-size: 13px; border: 1px solid var(--divider-color, #ccc); border-radius: 6px; background: var(--card-background-color, white); color: var(--primary-text-color); }
        .empty { padding: 24px; text-align: center; color: var(--secondary-text-color, #888); border: 1px dashed var(--divider-color, #ddd); border-radius: 8px; }
        .empty.warn { border-color: var(--warning-color, #e5a000); color: var(--primary-text-color); }
      `,
      mobileBase,
    ];
  }
}

if (!customElements.get("sberhome-speaker-settings")) {
  customElements.define("sberhome-speaker-settings", SberhomeSpeakerSettings);
}
