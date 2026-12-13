/**
 * SberHome — Device detail modal.
 *
 * Открывается по клику на устройство в Devices tab. Показывает:
 *  - Photo из Sber CDN (img.iot.sberdevices.ru)
 *  - Manufacturer, model, sw_version, serial, MAC, IP, connection type
 *  - Attributes с диапазонами / enum values / текущими reported values
 *  - Raw JSON (для багрепортов)
 */

import { LitElement, html, css } from "../lit-base.js";
import "./sberhome-json-block.js";

// Настройки колонки (таб «🔊 Звук») — грузим с тем же cache-buster `?v=`.
const _v = new URL(import.meta.url).searchParams.get("v") || "";
const { Localized } = await import(`../i18n/index.js${new URL(import.meta.url).search}`);
await import(`./sberhome-speaker-settings.js${_v ? `?v=${_v}` : ""}`);

const IMG_BASE = "https://img.iot.sberdevices.ru";

function imgUrl(path) {
  if (!path) return null;
  return path.startsWith("http") ? path : `${IMG_BASE}${path}`;
}

function pickPhotoUrl(raw) {
  const images = raw?.images || {};
  return imgUrl(
    images.photo ||
      images.cards_3d_on ||
      images.launcher_extra_large_on ||
      images.list_on ||
      images.launcher_small_box_on
  );
}

// Фирменная подложка Сбера под карточку устройства: у каждого типа своя,
// приглушённая, с прозрачностью. Нужна только в открытой модалке, поэтому
// грузится лениво и отсутствие её ничего не ломает.
function pickBackgroundUrl(raw) {
  return imgUrl(raw?.images?.salute_background);
}

function attrCurrentValue(raw, key) {
  const entry = (raw?.reported_state || []).find((s) => s.key === key);
  if (!entry) return null;
  const type = entry.type;
  if (type === "BOOL") return entry.bool_value;
  if (type === "INTEGER") return entry.integer_value;
  if (type === "FLOAT") return entry.float_value;
  if (type === "STRING") return entry.string_value;
  if (type === "ENUM") return entry.enum_value;
  if (type === "COLOR" && entry.color_value) {
    const { h, s, v } = entry.color_value;
    return `h=${h} s=${s} v=${v}`;
  }
  return null;
}

function attrRangeOrOptions(attr) {
  if (attr.int_values?.range) {
    const r = attr.int_values.range;
    const unit = attr.int_values.unit ? ` ${attr.int_values.unit}` : "";
    return `${r.min}..${r.max}${r.step ? ` step ${r.step}` : ""}${unit}`;
  }
  if (attr.float_values?.range) {
    const r = attr.float_values.range;
    return `${r.min}..${r.max}`;
  }
  if (attr.enum_values?.values?.length) {
    return attr.enum_values.values.join(" | ");
  }
  if (attr.color_values) {
    const c = attr.color_values;
    const h = c.h ? `h=${c.h.min}..${c.h.max}` : "";
    const s = c.s ? `s=${c.s.min}..${c.s.max}` : "";
    const v = c.v ? `v=${c.v.min}..${c.v.max}` : "";
    return [h, s, v].filter(Boolean).join(" ");
  }
  return "—";
}

class SberHomeDeviceModal extends Localized(LitElement) {
  static get properties() {
    return {
      hass: { type: Object },
      deviceId: { type: String },
      _detail: { type: Object },
      _deviceSummary: { type: Object },
      _error: { type: String },
      _tab: { type: String },
      _toast: { type: String },
      _busy: { type: Boolean },
      _confirmDisconnect: { type: Boolean },
      _selectedAreaId: { type: String },
    };
  }

  constructor() {
    super();
    this._detail = null;
    this._deviceSummary = null;
    this._error = "";
    this._tab = "connection";
    this._toast = "";
    this._busy = false;
    this._confirmDisconnect = false;
    this._selectedAreaId = "";
  }

  updated(changed) {
    if (changed.has("deviceId") && this.deviceId && this.hass) {
      this._load();
    }
  }

  async _load() {
    const requested = this.deviceId;
    const token = this._loadToken = Symbol();
    this._detail = null;
    this._deviceSummary = null;
    this._error = "";
    this._confirmDisconnect = false;
    try {
      const [detail, devicesResp] = await Promise.all([
        this.hass.callWS({
          type: "sberhome/device_detail",
          device_id: this.deviceId,
        }),
        this.hass.callWS({ type: "sberhome/get_devices" }),
      ]);
      if (requested !== this.deviceId || token !== this._loadToken) return;
      this._detail = detail;
      this._deviceSummary =
        (devicesResp.devices || []).find((d) => d.device_id === this.deviceId) || null;
      // Приоритет: уже назначенный HA area (не трогаем если был) →
      // автоматический match по имени Sber-комнаты → пусто.
      this._selectedAreaId =
        this._deviceSummary?.ha_area_id ||
        this._matchAreaByRoomName(this._deviceSummary?.room_name) ||
        "";
    } catch (e) {
      if (requested !== this.deviceId || token !== this._loadToken) return;
      this._error = e.message || String(e);
    }
  }

  _autoMatchHint(summary) {
    if (!summary?.room_name || !this._selectedAreaId) return "";
    // Hint показываем только если selected area == auto-matched (а не
    // руками выбрали); проверка простая — тот ли ID нам бы выдал матчер.
    const matched = this._matchAreaByRoomName(summary.room_name);
    if (matched !== this._selectedAreaId) return "";
    const areaName =
      this.hass.areas?.[this._selectedAreaId]?.name || this._selectedAreaId;
    return html`
      <div class="hint-auto">
        ↺ Подобрано автоматически: Sber-комната
        <b>«${summary.room_name}»</b> → HA <b>«${areaName}»</b>
      </div>
    `;
  }

  _matchAreaByRoomName(roomName) {
    if (!roomName) return "";
    const needle = roomName.trim().toLowerCase();
    if (!needle) return "";
    const areas = Object.values(this.hass?.areas || {});
    // 1. Exact match (case-insensitive).
    const exact = areas.find(
      (a) => (a.name || "").trim().toLowerCase() === needle
    );
    if (exact) return exact.area_id;
    // 2. Substring match (HA area содержит Sber room name или наоборот).
    const partial = areas.find((a) => {
      const n = (a.name || "").trim().toLowerCase();
      return n && (n.includes(needle) || needle.includes(n));
    });
    return partial?.area_id || "";
  }

  get _areas() {
    return Object.values(this.hass?.areas || {}).sort((a, b) =>
      (a.name || "").localeCompare(b.name || "")
    );
  }

  async _connect() {
    if (!this.deviceId || this._busy) return;
    const { deviceId, _selectedAreaId: areaId } = this;
    const topology = this._deviceSummary?.stereo?.status;
    this._busy = true;
    try {
      await this.hass.callWS({
        type: "sberhome/toggle_device",
        device_id: deviceId,
        enabled: true,
      });
      // Ждём пока HA зарегистрирует девайс (entity forward is sync через coord,
      // но для device_registry нужен ~short delay).
      await new Promise((r) => setTimeout(r, 800));
      if (deviceId !== this.deviceId) return;
      if (areaId && (!topology || topology === "confirmed")) {
        try {
          await this.hass.callWS({
            type: "sberhome/set_device_area",
            device_id: deviceId,
            area_id: areaId,
          });
        } catch (err) {
          // Не критично — покажем предупреждение, но девайс всё-таки подключён.
          this._toast = `Подключено, но area не назначен: ${err.message || err}`;
          setTimeout(() => (this._toast = ""), 3500);
          await this._load();
          this.dispatchEvent(
            new CustomEvent("device-toggled", { bubbles: true, composed: true })
          );
          return;
        }
      }
      this._toast = "Подключено";
      setTimeout(() => (this._toast = ""), 2000);
      await this._load();
      this.dispatchEvent(
        new CustomEvent("device-toggled", { bubbles: true, composed: true })
      );
    } catch (e) {
      this._toast = `Ошибка: ${e.message || e}`;
      setTimeout(() => (this._toast = ""), 3000);
    } finally {
      this._busy = false;
    }
  }

  async _disconnect() {
    if (!this.deviceId || this._busy) return;
    this._busy = true;
    try {
      await this.hass.callWS({
        type: "sberhome/toggle_device",
        device_id: this.deviceId,
        enabled: false,
      });
      this._toast = "Отключено";
      setTimeout(() => (this._toast = ""), 2000);
      this._confirmDisconnect = false;
      await this._load();
      this.dispatchEvent(
        new CustomEvent("device-toggled", { bubbles: true, composed: true })
      );
    } catch (e) {
      this._toast = `Ошибка: ${e.message || e}`;
      setTimeout(() => (this._toast = ""), 3000);
    } finally {
      this._busy = false;
    }
  }

  async _changeArea() {
    if (!this.deviceId || this._busy) return;
    this._busy = true;
    try {
      await this.hass.callWS({
        type: "sberhome/set_device_area",
        device_id: this.deviceId,
        area_id: this._selectedAreaId || null,
      });
      this._toast = "Пространство обновлено";
      setTimeout(() => (this._toast = ""), 2000);
      await this._load();
    } catch (e) {
      this._toast = `Ошибка: ${e.message || e}`;
      setTimeout(() => (this._toast = ""), 3000);
    } finally {
      this._busy = false;
    }
  }

  _close() {
    this.dispatchEvent(
      new CustomEvent("close-modal", { bubbles: true, composed: true })
    );
  }

  _onBackdropClick(e) {
    if (e.target === e.currentTarget) this._close();
  }

  async _refetchIndividual() {
    if (!this.hass || !this.deviceId) return;
    const { deviceId, _loadToken: token } = this;
    this._toast = "GET /devices/{id}…";
    try {
      const resp = await this.hass.callWS({
        type: "sberhome/refetch_device",
        device_id: deviceId,
      });
      if (deviceId !== this.deviceId || token !== this._loadToken) return;
      this._detail = { ...this._detail, raw_payload: resp.raw_payload };
      this._tab = "raw";
      this._toast = "Получен свежий payload";
    } catch (e) {
      if (deviceId !== this.deviceId || token !== this._loadToken) return;
      this._toast = `Ошибка: ${e.message || e}`;
    }
    setTimeout(() => {
      this._toast = "";
    }, 3000);
  }

  _renderStereo(summary) {
    const s = summary.stereo;
    if (!s) return "";
    if (s.channel) {
      return html`<div class="stereo">
        <button ?disabled=${this._busy} @click=${() => { this.deviceId = s.parent_id; }}>
          ${this.t(`stereo.${s.channel}`)} · ${s.parent_name || this.t("stereo.title")}
        </button>
      </div>`;
    }
    const members = s.members || [];
    const ready = members.length === 2 && members.every((m) => m.loaded);
    const playerDevice = s.player_device_id || s.ha_device_id;
    return html`<section class="stereo">
      <h3>${this.t("stereo.title")}${summary.room_name ? ` · ${summary.room_name}` : ""}</h3>
      ${s.status !== "confirmed" ? html`<p>${this.t(`stereo.${s.status}`)}</p>` : ""}
      ${members.map((m) => html`
        <div>
          <button ?disabled=${this._busy} @click=${() => { this.deviceId = m.device_id; }}>
            ${this.t(`stereo.${m.channel}`)} · ${m.name}
          </button>
          <span>${this.t(!m.entity_id ? "stereo.add" : m.loaded ? "stereo.linked" : "stereo.offline")}</span>
        </div>
      `)}
      ${ready && playerDevice && s.player_entity_id ? html`
        <a href=${`/config/devices/device/${encodeURIComponent(playerDevice)}`}>
          ${this.t(s.player_disabled ? "stereo.enable" : "stereo.open")}
        </a>
      ` : ""}
      ${s.status === "confirmed" && !s.player_entity_id ? html`<p>${this.t("stereo.player")}</p>` : ""}
    </section>`;
  }

  _renderConnection(raw) {
    const summary = this._deviceSummary || {};
    const isEnabled = !!summary.enabled;
    const unsupported = !summary.category;
    const areas = this._areas;
    const currentAreaName = isEnabled && summary.ha_area_id
      ? (this.hass.areas?.[summary.ha_area_id]?.name || summary.ha_area_id)
      : null;
    return html`
      <div class="conn-card">
        ${this._renderStereo(summary)}
        <div class="status-row">
          <span
            class="status-pill ${isEnabled ? "on" : "off"}"
            title="Статус в Home Assistant"
          >
            ${isEnabled ? "● Подключено" : "○ Отключено"}
          </span>
          ${isEnabled && currentAreaName
            ? html`<span class="badge-area">Пространство: ${currentAreaName}</span>`
            : ""}
          ${summary.entity_count
            ? html`<span class="meta">${summary.entity_count} entities</span>`
            : ""}
        </div>

        ${!isEnabled && unsupported
          ? html`
              <div class="section">
                <div class="section-header"><h3>Устройство не поддерживается</h3></div>
                <p class="muted">
                  Категория устройства <code>${summary.image_set_type || "—"}</code>
                  пока не распознаётся интеграцией, поэтому подключение к
                  Home Assistant недоступно — соответствующих entity для него
                  не создастся. Если считаешь, что устройство должно работать,
                  приложи этот <b>raw payload</b> к issue в репозитории
                  интеграции.
                </p>
                <div style="margin-top:16px">
                  <button class="btn-primary" disabled>
                    Подключение недоступно
                  </button>
                </div>
              </div>
            `
          : !isEnabled
          ? html`
              <div class="section">
                <div class="section-header"><h3>Подключить в Home Assistant</h3></div>
                <p class="muted">
                  После подключения ${summary.entity_count || "все"} entities
                  этого устройства появятся в HA и их можно будет использовать в
                  автоматизациях, dashboard'ах и сценариях.
                </p>
                <label class="field-label">Пространство (опционально)</label>
                <select
                  @change=${(e) => (this._selectedAreaId = e.target.value)}
                  ?disabled=${this._busy}
                >
                  <option value="" ?selected=${!this._selectedAreaId}>
                    — без пространства —
                  </option>
                  ${areas.map(
                    (a) => html`
                      <option
                        value=${a.area_id}
                        ?selected=${a.area_id === this._selectedAreaId}
                      >
                        ${a.name}
                      </option>
                    `
                  )}
                </select>
                ${this._autoMatchHint(summary)}
                <div style="margin-top:16px">
                  <button
                    class="btn-primary"
                    @click=${this._connect}
                    ?disabled=${this._busy}
                  >
                    ${this._busy ? "Подключение…" : "Подключить"}
                  </button>
                </div>
              </div>
            `
          : html`
              <div class="section">
                <div class="section-header"><h3>Пространство в Home Assistant</h3></div>
                <select
                  @change=${(e) => (this._selectedAreaId = e.target.value)}
                  ?disabled=${this._busy}
                >
                  <option value="" ?selected=${!this._selectedAreaId}>
                    — без пространства —
                  </option>
                  ${areas.map(
                    (a) => html`
                      <option
                        value=${a.area_id}
                        ?selected=${a.area_id === this._selectedAreaId}
                      >
                        ${a.name}
                      </option>
                    `
                  )}
                </select>
                <div style="margin-top:12px">
                  <button
                    @click=${this._changeArea}
                    ?disabled=${this._busy ||
                      this._selectedAreaId === (summary.ha_area_id || "")}
                  >
                    Применить пространство
                  </button>
                </div>
              </div>

              <div class="section danger-zone">
                <div class="section-header">
                  <h3>Отключение устройства</h3>
                </div>
                ${!this._confirmDisconnect
                  ? html`
                      <button
                        class="btn-danger"
                        @click=${() => (this._confirmDisconnect = true)}
                      >
                        Отключить от Home Assistant
                      </button>
                    `
                  : html`
                      <div class="warning">
                        <strong>⚠ Внимание.</strong>
                        После отключения все entities этого устройства будут
                        <b>удалены из Home Assistant</b>, а <b>автоматизации,
                        скрипты и dashboard'ы</b>, ссылающиеся на эти entities,
                        могут перестать работать. Sber-устройство не
                        пострадает — это только разрыв интеграции с HA.
                      </div>
                      <div style="display:flex; gap:8px; margin-top:12px">
                        <button
                          class="btn-danger"
                          @click=${this._disconnect}
                          ?disabled=${this._busy}
                        >
                          ${this._busy ? "Отключение…" : "Да, отключить"}
                        </button>
                        <button
                          @click=${() => (this._confirmDisconnect = false)}
                          ?disabled=${this._busy}
                        >
                          Отмена
                        </button>
                      </div>
                    `}
              </div>
            `}
      </div>
    `;
  }

  _renderInfo(raw) {
    const info = raw.device_info || {};
    const owner = raw.owner_info || {};
    const rows = [
      ["Имя", raw.name?.name || this._detail.name],
      ["Категория", this._detail.category === "sber_stereo_pair" ? this.t("stereo.title") : this._detail.category],
      ["Комната", this._deviceSummary?.room_name],
      ["Группы", (this._deviceSummary?.groups || []).map((g) => g.name).join(", ")],
      ["Тип устройства", raw.device_type_name],
      ["image_set_type", raw.image_set_type],
      ["Производитель", info.manufacturer],
      ["Модель", info.model || info.product_id],
      ["Описание", info.description],
      ["HW версия", info.hw_version || raw.hw_version],
      ["SW версия", info.sw_version || raw.sw_version],
      ["Serial", raw.serial_number],
      ["MAC", raw.mac_address],
      ["IP", raw.ip_address],
      ["Connection", raw.connection_type],
      ["External ID", raw.external_id],
      ["Correction", raw.correction?.formula_type],
      ["Хозяин", owner.is_owner ? "Да" : "Нет"],
    ].filter(([, v]) => v !== null && v !== undefined && v !== "");

    return html`
      <table class="info-table">
        ${rows.map(
          ([k, v]) => html`<tr><th>${k}</th><td>${v}</td></tr>`
        )}
      </table>
    `;
  }

  _renderAttrs(raw) {
    const attrs = raw.attributes || [];
    if (!attrs.length) return html`<div class="empty">Нет атрибутов</div>`;
    return html`
      <table class="attr-table">
        <thead>
          <tr>
            <th>Key</th>
            <th>Type</th>
            <th>Range / Values</th>
            <th>Current (reported)</th>
          </tr>
        </thead>
        <tbody>
          ${attrs.map((a) => {
            const current = attrCurrentValue(raw, a.key);
            return html`
              <tr>
                <td><code>${a.key}</code></td>
                <td><span class="pill">${a.type}</span></td>
                <td class="range">${attrRangeOrOptions(a)}</td>
                <td class="current">
                  ${current === null || current === ""
                    ? html`<span class="muted">—</span>`
                    : html`<code>${String(current)}</code>`}
                </td>
              </tr>
            `;
          })}
        </tbody>
      </table>
    `;
  }

  _renderRaw(raw) {
    /* Сворачиваемый блок с копированием в начале вместо <pre> и кнопки
     * «Copy JSON» в подвале окна. */
    return html`
      <sberhome-json-block .hass=${this.hass} .value=${raw} label="Raw JSON"></sberhome-json-block>
    `;
  }

  _renderImages(raw) {
    const images = raw.images || {};
    const entries = Object.entries(images).filter(([, v]) => v);
    if (!entries.length) return html`<div class="empty">Нет изображений</div>`;
    return html`
      <div class="gallery">
        ${entries.map(
          ([k, v]) => html`
            <figure>
              <img src=${imgUrl(v)} alt=${k} loading="lazy" />
              <figcaption>${k}</figcaption>
            </figure>
          `
        )}
      </div>
    `;
  }

  static get styles() {
    return css`
      .backdrop {
        position: fixed;
        inset: 0;
        background: rgba(0, 0, 0, 0.55);
        display: flex;
        align-items: flex-start;
        justify-content: center;
        z-index: 20;
        padding: 32px 16px;
        overflow-y: auto;
      }
      .dialog {
        background: var(--card-background-color);
        color: var(--primary-text-color);
        border-radius: 12px;
        max-width: 960px;
        width: 100%;
        box-shadow: 0 8px 32px rgba(0, 0, 0, 0.4);
        overflow: hidden;
      }
      header {
        position: relative;
        display: flex;
        align-items: center;
        gap: 16px;
        padding: 16px 20px;
        background: var(--secondary-background-color);
        border-bottom: 1px solid var(--divider-color);
      }
      /* Подложка тонирует шапку, а не заменяет её фон. Картинка сама по себе
         тёмно-серая: на полной непрозрачности тёмный текст светлой темы стал бы
         нечитаемым, поэтому она приглушена и работает одинаково в обеих темах. */
      header .hero-bg {
        position: absolute;
        inset: 0;
        background-position: center;
        background-size: cover;
        opacity: 0.32;
        pointer-events: none;
      }
      header > *:not(.hero-bg) {
        position: relative;
      }
      header img.photo {
        width: 72px;
        height: 72px;
        border-radius: 8px;
        object-fit: cover;
        background: var(--primary-background-color);
      }
      header .title {
        flex: 1;
        min-width: 0;
      }
      header h2 {
        margin: 0;
        font-size: 18px;
      }
      header .subtitle {
        font-size: 13px;
        color: var(--secondary-text-color);
        margin-top: 2px;
      }
      header .close {
        background: transparent;
        border: none;
        font-size: 24px;
        cursor: pointer;
        color: var(--primary-text-color);
        width: 36px;
        height: 36px;
        border-radius: 50%;
      }
      header .close:hover {
        background: var(--primary-background-color);
      }
      nav {
        display: flex;
        border-bottom: 1px solid var(--divider-color);
        padding: 0 12px;
      }
      nav .tab {
        padding: 12px 16px;
        cursor: pointer;
        border-bottom: 3px solid transparent;
        font-size: 13px;
        text-transform: uppercase;
        font-weight: 500;
        opacity: 0.7;
      }
      nav .tab.active {
        border-color: var(--primary-color);
        opacity: 1;
      }
      .body {
        padding: 20px;
        max-height: calc(100vh - 260px);
        overflow-y: auto;
      }
      table {
        width: 100%;
        border-collapse: collapse;
        font-size: 13px;
      }
      table.info-table th {
        text-align: left;
        padding: 6px 12px 6px 0;
        color: var(--secondary-text-color);
        font-weight: 500;
        width: 160px;
        white-space: nowrap;
      }
      table.info-table td {
        padding: 6px 0;
      }
      table.attr-table {
        border: 1px solid var(--divider-color);
        border-radius: 8px;
        overflow: hidden;
      }
      table.attr-table th, table.attr-table td {
        padding: 8px 12px;
        text-align: left;
        border-bottom: 1px solid var(--divider-color);
      }
      table.attr-table thead th {
        background: var(--secondary-background-color);
        font-weight: 600;
        font-size: 12px;
        text-transform: uppercase;
      }
      table.attr-table tr:last-child td {
        border-bottom: none;
      }
      .pill {
        display: inline-block;
        padding: 2px 8px;
        border-radius: 10px;
        background: var(--primary-background-color);
        font-size: 11px;
      }
      code {
        background: var(--primary-background-color);
        padding: 2px 6px;
        border-radius: 4px;
        font-size: 12px;
      }
      .range {
        color: var(--secondary-text-color);
        font-family: var(--code-font-family, monospace);
        font-size: 12px;
      }
      .muted {
        color: var(--secondary-text-color);
      }
      pre {
        background: var(--code-editor-background-color, #1e1e1e);
        color: var(--code-editor-text-color, #d4d4d4);
        padding: 12px;
        border-radius: 6px;
        overflow: auto;
        font-size: 11px;
        white-space: pre-wrap;
        margin: 0;
      }
      .gallery {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
        gap: 12px;
      }
      .gallery figure {
        margin: 0;
        padding: 8px;
        background: var(--secondary-background-color);
        border-radius: 6px;
        text-align: center;
      }
      .gallery img {
        width: 100%;
        height: 110px;
        object-fit: contain;
        background: var(--primary-background-color);
        border-radius: 4px;
      }
      .gallery figcaption {
        font-size: 10px;
        color: var(--secondary-text-color);
        margin-top: 6px;
        word-break: break-word;
      }
      .empty {
        padding: 24px;
        text-align: center;
        color: var(--secondary-text-color);
      }
      .actions {
        padding: 12px 20px;
        border-top: 1px solid var(--divider-color);
        display: flex;
        justify-content: flex-end;
        gap: 8px;
      }
      .actions button {
        padding: 6px 14px;
        border-radius: 6px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color);
        color: var(--primary-text-color);
        cursor: pointer;
      }
      .actions button:hover {
        background: var(--secondary-background-color);
      }
      .toast {
        position: fixed;
        top: 24px;
        right: 24px;
        background: var(--primary-color);
        color: var(--text-primary-color, white);
        padding: 10px 16px;
        border-radius: 6px;
        z-index: 30;
      }
      .error {
        padding: 16px;
        background: var(--error-color);
        color: #fff;
        border-radius: 6px;
        margin: 20px;
      }
      /* Connection tab */
      .status-row {
        display: flex;
        align-items: center;
        gap: 10px;
        margin-bottom: 8px;
        flex-wrap: wrap;
      }
      .stereo { margin-block: 0 16px; overflow-wrap: anywhere; }
      .stereo h3 { margin: 0 0 8px; }
      .stereo div { display: flex; flex-wrap: wrap; gap: 6px 12px; align-items: center; margin-block: 8px; }
      .stereo button, .stereo a {
        color: var(--primary-color); cursor: pointer; text-decoration: underline;
        background: none; border: 0; padding: 6px 0; font: inherit; text-align: left;
      }
      .stereo span, .stereo p { color: var(--secondary-text-color); font-size: 13px; }
      .stereo button:disabled { opacity: .6; cursor: wait; }
      .status-pill {
        padding: 4px 10px;
        border-radius: 12px;
        font-size: 13px;
        font-weight: 500;
      }
      .status-pill.on {
        background: color-mix(in srgb, var(--success-color, #2e7d32) 20%, transparent);
        color: var(--success-color, #2e7d32);
      }
      .status-pill.off {
        background: color-mix(in srgb, var(--secondary-text-color) 20%, transparent);
        color: var(--secondary-text-color);
      }
      .badge-area {
        padding: 2px 10px;
        border-radius: 10px;
        background: var(--primary-color);
        color: var(--text-primary-color, white);
        font-size: 12px;
      }
      .meta {
        font-size: 12px;
        color: var(--secondary-text-color);
      }
      .field-label {
        display: block;
        font-size: 12px;
        color: var(--secondary-text-color);
        margin-bottom: 4px;
      }
      .conn-card select {
        width: 100%;
        padding: 8px 12px;
        border-radius: 6px;
        background: var(--card-background-color);
        color: var(--primary-text-color);
        border: 1px solid var(--divider-color);
        font-size: 14px;
      }
      .btn-primary {
        padding: 10px 20px;
        border-radius: 6px;
        border: 1px solid var(--primary-color);
        background: var(--primary-color);
        color: var(--text-primary-color, white);
        cursor: pointer;
        font-size: 14px;
        font-weight: 500;
      }
      .btn-primary:hover:not([disabled]) {
        opacity: 0.9;
      }
      .btn-danger {
        padding: 10px 18px;
        border-radius: 6px;
        border: 1px solid var(--error-color);
        background: var(--error-color);
        color: #fff;
        cursor: pointer;
        font-size: 14px;
      }
      .btn-danger:hover:not([disabled]) {
        opacity: 0.9;
      }
      .btn-primary[disabled], .btn-danger[disabled] {
        opacity: 0.5;
        cursor: not-allowed;
      }
      .danger-zone {
        border: 1px dashed var(--error-color);
        border-radius: 8px;
        padding: 14px;
        margin-top: 20px;
      }
      .warning {
        background: color-mix(in srgb, var(--warning-color, #ffa726) 15%, transparent);
        border-left: 3px solid var(--warning-color, #ffa726);
        padding: 10px 14px;
        border-radius: 4px;
        font-size: 13px;
        line-height: 1.5;
      }
      p.muted {
        color: var(--secondary-text-color);
        font-size: 13px;
        line-height: 1.5;
        margin: 0 0 12px;
      }

      /* ── Mobile (≤768px) — full-screen-ish modal + cards-вместо-таблиц ── */
      @media (max-width: 768px) {
        :host {
          padding: 0;
          align-items: stretch;
        }
        .dialog {
          border-radius: 0;
          min-height: 100vh;
          max-height: 100vh;
          width: 100%;
        }
        header {
          padding: 12px 14px;
          gap: 12px;
        }
        header img.photo {
          width: 56px;
          height: 56px;
        }
        header h2 {
          font-size: 16px;
        }
        header .subtitle {
          font-size: 12px;
        }
        nav {
          padding: 0 6px;
          overflow-x: auto;
          -webkit-overflow-scrolling: touch;
          scrollbar-width: none;
        }
        nav::-webkit-scrollbar {
          display: none;
        }
        nav .tab {
          padding: 10px 12px;
          font-size: 12px;
          white-space: nowrap;
          flex-shrink: 0;
        }
        .body {
          padding: 14px;
          max-height: calc(100vh - 200px);
        }
        /* Info-table: пары th/td становятся вертикальными блоками */
        table.info-table tr {
          display: block;
          margin-bottom: 10px;
          padding-bottom: 8px;
          border-bottom: 1px solid var(--divider-color);
        }
        table.info-table tr:last-child {
          border-bottom: none;
          margin-bottom: 0;
        }
        table.info-table th,
        table.info-table td {
          display: block;
          width: auto;
          padding: 2px 0;
          white-space: normal;
        }
        table.info-table th {
          font-size: 11px;
          text-transform: uppercase;
          letter-spacing: 0.3px;
        }
        table.info-table td {
          font-size: 14px;
        }
        /* Attr-table: горизонтальный scroll-wrapper родного table */
        table.attr-table {
          font-size: 12px;
        }
        table.attr-table th,
        table.attr-table td {
          padding: 6px 8px;
        }
        .actions {
          padding: 10px 14px;
          flex-wrap: wrap;
        }
        .gallery {
          grid-template-columns: repeat(auto-fill, minmax(110px, 1fr));
          gap: 8px;
        }
        .gallery img {
          height: 88px;
        }
      }
    `;
  }

  render() {
    if (!this.deviceId) return html``;
    if (this._error) {
      return html`
        <div class="backdrop" @click=${this._onBackdropClick}>
          <div class="dialog">
            <header>
              <div class="title"><h2>Ошибка</h2></div>
              <button class="close" @click=${this._close}>×</button>
            </header>
            <div class="error">${this._error}</div>
          </div>
        </div>
      `;
    }
    if (!this._detail) {
      return html`
        <div class="backdrop" @click=${this._onBackdropClick}>
          <div class="dialog">
            <div class="body">Загрузка…</div>
          </div>
        </div>
      `;
    }
    const raw = this._detail.raw_payload || {};
    const photo = pickPhotoUrl(raw);
    const background = pickBackgroundUrl(raw);
    const model =
      raw.device_info?.model ||
      raw.device_info?.product_id ||
      this._detail.model;
    const categories = (raw.full_categories || [])
      .map((c) => c.name)
      .filter(Boolean)
      .join(", ");

    const category = this._deviceSummary?.category;
    const soundSerial = raw.serial_number || this._deviceSummary?.serial_number;
    const isSpeaker = category === "sber_speaker" ||
      (category === "sber_stereo_pair" && !!soundSerial);
    const tabs = [
      ["connection", "Подключение"],
      ...(isSpeaker ? [["speaker", "🔊 Звук"]] : []),
      ["info", "Info"],
      ["attrs", "Attributes"],
      ["images", "Images"],
      ["raw", "Raw JSON"],
    ];

    return html`
      <div class="backdrop" @click=${this._onBackdropClick}>
        <div class="dialog" @click=${(e) => e.stopPropagation()}>
          <header>
            ${background
              ? html`<div
                  class="hero-bg"
                  style=${`background-image:url(${background})`}
                ></div>`
              : ""}
            ${photo
              ? html`<img class="photo" src=${photo} alt="" loading="lazy" />`
              : ""}
            <div class="title">
              <h2>${raw.name?.name || this._detail.name}</h2>
              <div class="subtitle">
                ${[model, categories, raw.sw_version && `v${raw.sw_version}`]
                  .filter(Boolean)
                  .join(" · ")}
              </div>
            </div>
            <button class="close" @click=${this._close} title="Закрыть">×</button>
          </header>

          <nav>
            ${tabs.map(
              ([id, label]) => html`
                <div
                  class="tab ${this._tab === id ? "active" : ""}"
                  @click=${() => (this._tab = id)}
                >
                  ${label}
                </div>
              `
            )}
          </nav>

          <div class="body">
            ${this._tab === "connection" ? this._renderConnection(raw) : ""}
            ${this._tab === "speaker" && isSpeaker
              ? html`<sberhome-speaker-settings
                  .hass=${this.hass}
                  .serial=${soundSerial}
                ></sberhome-speaker-settings>`
              : ""}
            ${this._tab === "info" ? this._renderInfo(raw) : ""}
            ${this._tab === "attrs" ? this._renderAttrs(raw) : ""}
            ${this._tab === "images" ? this._renderImages(raw) : ""}
            ${this._tab === "raw" ? this._renderRaw(raw) : ""}
          </div>

          <div class="actions">
            <button
              @click=${this._refetchIndividual}
              title="GET /devices/{id} — индивидуальный fetch, bypass batch tree"
            >
              Refetch single
            </button>
            <button @click=${this._close}>Закрыть</button>
          </div>
        </div>
        ${this._toast ? html`<div class="toast">${this._toast}</div>` : ""}
      </div>
    `;
  }
}

customElements.define("sberhome-device-modal", SberHomeDeviceModal);
