/**
 * SberHome — main SPA panel.
 *
 * Tabs: Devices | Automations | Monitor (status + log) | Debug (payload + raw command) | Settings.
 */

const _v = new URL(import.meta.url).searchParams.get("v") || "";
const _q = _v ? `?v=${_v}` : "";
await Promise.all([
  import(`./components/sberhome-toast.js${_q}`),
  import(`./components/sberhome-status-card.js${_q}`),
  import(`./components/sberhome-device-picker.js${_q}`),
  import(`./components/sberhome-log-view.js${_q}`),
  import(`./components/sberhome-state-diff-view.js${_q}`),
  import(`./components/sberhome-diagnose-view.js${_q}`),
  import(`./components/sberhome-replay-view.js${_q}`),
  import(`./components/sberhome-commands-view.js${_q}`),
  import(`./components/sberhome-validation-view.js${_q}`),
  import(`./components/sberhome-monitor-view.js${_q}`),
  import(`./components/sberhome-debug-view.js${_q}`),
  import(`./components/sberhome-device-modal.js${_q}`),
  import(`./components/sberhome-settings.js${_q}`),
  // sberhome-intents-view.js НЕ импортируем напрямую — он подтягивается
  // изнутри sberhome-automations-view.js (без `?v=` query). Двойной импорт
  // (один с querystring, один без) ESM считает разными модулями, и второй
  // `customElements.define("sberhome-intents-view")` упадёт с
  // "name already used".
  import(`./components/sberhome-automations-view.js${_q}`),
  import(`./components/sberhome-intent-modal.js${_q}`),
  import(`./components/sberhome-home-switcher.js${_q}`),
]);

import { LitElement, html, css } from "./lit-base.js";
import { icon, panelBase, tabList } from "./panel-ui.js";
const { Localized } = await import(`./i18n/index.js${_q}`);

// Inline (вместо импорта из switcher) — иначе модуль загрузится дважды:
// один раз через dynamic import с `?v=` querystring, второй раз через
// статический import без querystring, и ESM посчитает их разными
// модулями → `customElements.define` упадёт с "name already used".
const HOME_SWITCHER_STORAGE_KEY = "sberhome.selected_home_id";

class SberHomePanel extends Localized(LitElement) {
  static get properties() {
    return {
      hass: { type: Object },
      narrow: { type: Boolean },
      panel: { type: Object },
      _tab: { type: Number },
      _devices: { type: Array },
      _status: { type: Object },
      _homes: { type: Array },
      _selectedHomeId: { type: String },
      _loading: { type: Boolean },
      _error: { type: String },
      _modalDeviceId: { type: String },
    };
  }

  constructor() {
    super();
    this._tab = 0;
    this._devices = [];
    this._status = null;
    this._homes = [];
    this._selectedHomeId = this._loadSelectedHomeId();
    this._loading = false;
    this._error = "";
    this._autoRefresh = null;
    this._modalDeviceId = "";
  }

  _loadSelectedHomeId() {
    try {
      return window.localStorage.getItem(HOME_SWITCHER_STORAGE_KEY) || null;
    } catch (e) {
      return null;
    }
  }

  _persistSelectedHomeId(homeId) {
    try {
      if (homeId === null) {
        window.localStorage.removeItem(HOME_SWITCHER_STORAGE_KEY);
      } else {
        window.localStorage.setItem(HOME_SWITCHER_STORAGE_KEY, homeId);
      }
    } catch (e) {
      // ignore — приватный режим, переполнение и т.п.
    }
  }

  _onHomeSelected(e) {
    const homeId = e.detail?.homeId ?? null;
    this._selectedHomeId = homeId;
    this._persistSelectedHomeId(homeId);
  }

  /** Devices, отфильтрованные по выбранному дому (или все, если null). */
  get _visibleDevices() {
    if (!this._selectedHomeId) return this._devices;
    return this._devices.filter((d) => d.home_id === this._selectedHomeId);
  }

  connectedCallback() {
    super.connectedCallback();
    this._autoRefresh = setInterval(() => this._fetchAll(), 15000);
    this._fetchAll();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    if (this._autoRefresh) {
      clearInterval(this._autoRefresh);
      this._autoRefresh = null;
    }
  }

  updated(changed) {
    if (changed.has("hass") && this.hass && !this._devices.length) {
      this._fetchAll();
    }
  }

  async _fetchAll() {
    if (!this.hass) return;
    this._loading = true;
    try {
      const [devicesResp, status, homesResp] = await Promise.all([
        this.hass.callWS({ type: "sberhome/get_devices" }),
        this.hass.callWS({ type: "sberhome/get_status" }),
        this.hass.callWS({ type: "sberhome/get_homes" }).catch(() => ({ homes: [] })),
      ]);
      this._devices = devicesResp.devices || [];
      this._status = status;
      this._homes = homesResp?.homes || [];
      // Если выбранного дома больше нет (удалён, не загрузился) — сбрасываем.
      if (
        this._selectedHomeId &&
        !this._homes.some((h) => h.id === this._selectedHomeId)
      ) {
        this._selectedHomeId = null;
        this._persistSelectedHomeId(null);
      }
      this._error = "";
    } catch (e) {
      this._error = e.message || String(e);
    } finally {
      this._loading = false;
    }
  }

  _onTabClick(idx) {
    this._tab = idx;
  }

  _onDeviceToggled() {
    setTimeout(() => this._fetchAll(), 500);
  }

  _onToast(e) {
    const toast = this.shadowRoot.querySelector("sberhome-toast");
    if (toast) toast.show(e.detail.message, e.detail.type);
  }

  _onShowDeviceDetail(e) {
    this._modalDeviceId = e.detail.deviceId;
  }

  _onCloseModal() {
    this._modalDeviceId = "";
  }

  async _forceRefresh() {
    if (!this.hass || this._loading) return;
    this._loading = true;
    this.requestUpdate();
    try {
      await this.hass.callWS({ type: "sberhome/force_refresh" });
      await this._fetchAll();
      const toast = this.shadowRoot.querySelector("sberhome-toast");
      if (toast) toast.show(this.t("panel.refreshed"), "success");
    } catch (e) {
      const toast = this.shadowRoot.querySelector("sberhome-toast");
      if (toast) toast.show(this.t("common.error", { error: e.message || e }), "error");
    } finally {
      this._loading = false;
    }
  }

  static get styles() {
    return [panelBase, css`
      :host {
        display: block;
        min-height: 100%;
        font-family: var(--paper-font-body1_-_font-family, "Roboto", sans-serif);
        color: var(--primary-text-color);
        background: var(--primary-background-color);
        box-sizing: border-box;
      }

      .top {
        padding: 14px 20px 0; background: var(--sh-surface);
        border-block-end: 1px solid var(--sh-line);
      }
      .header, .header-actions, h1 { display: flex; align-items: center; gap: 8px; }
      .header { justify-content: space-between; flex-wrap: wrap; margin-bottom: 6px; }
      h1 { margin: 0; font-size: 22px; font-weight: 600; letter-spacing: -.5px; align-items: baseline; }
      .version { color: var(--sh-muted); font-weight: 400; font-size: 12px; letter-spacing: 0; }
      .header-actions { min-width: 0; max-width: 100%; }
      .sh-tabs { border: 0; }
      .sh-tab { font-size: 15px; }
      .sh-tab[aria-selected="true"] { font-weight: 600; }
      .refresh-btn:disabled svg { animation: spin 1s linear infinite; }
      @keyframes spin { to { transform: rotate(360deg); } }
      @media (prefers-reduced-motion: reduce) { .refresh-btn:disabled svg { animation: none; } }
      @media (max-width: 650px) {
        .top { padding: 10px 12px 0; }
        h1 { font-size: 19px; }
        .header-actions { flex: 1; justify-content: end; }
        .refresh-btn { width: 42px; padding: 0; flex: none; }
        .refresh-btn span { display: none; }
        .sh-tab { font-size: 14px; }
      }
      @media (max-width: 420px) { .version { display: none; } }

      .error {
        padding: 12px 16px;
        margin: 0 16px 16px;
        background: var(--error-color);
        color: #fff;
        border-radius: 8px;
        font-size: 13px;
      }

      .warning {
        padding: 12px 16px;
        margin: 0 16px 16px;
        background: var(--warning-color, #ff9800);
        color: #fff;
        border-radius: 8px;
        font-size: 13px;
      }

    `];
  }

  render() {
    // Настройки колонки (эквалайзер/светомузыка/LED/детские режимы) переехали
    // в модалку устройства (таб «🔊 Звук») — отдельного верхнего таба больше нет.
    const tabs = ["devices", "automations", "monitor", "debug", "settings"]
      .map((id, idx) => ({ id: idx, label: this.t(`tab.${id}`) }));
    return html`
      <div class="top">
        <div class="header">
          <h1>
            SberHome
            ${this._status?.version
              ? html`<span class="version">v${this._status.version}</span>`
              : ""}
          </h1>
          <div class="header-actions">
            <sberhome-home-switcher .hass=${this.hass}
              .homes=${this._homes}
              .selectedHomeId=${this._selectedHomeId}
              @home-selected=${this._onHomeSelected}
            ></sberhome-home-switcher>
            <button
              class="sh-action refresh-btn"
              type="button" aria-label=${this.t("action.refresh")}
              @click=${this._forceRefresh}
              ?disabled=${this._loading}
              title=${this.t("panel.force_refresh_tooltip")}
            >
              ${icon("refresh")}
              <span>${this.t("action.refresh")}</span>
            </button>
          </div>
        </div>

        ${tabList({ id: "panel", label: "SberHome", tabs, active: this._tab,
          select: (idx) => this._onTabClick(idx) })}
      </div>

      ${this._error ? html`<div class="error">${this._error}</div>` : ""}
      ${this._status?.conflict_integrations?.length
        ? html`<div class="warning">
            ${this.t("panel.warn_parallel_integration", {
              names: this._status.conflict_integrations.join(", "),
            })}
          </div>`
        : ""}
      ${this._status?.speaker_present &&
      this._status?.staros_settings_available === false
        ? html`<div class="warning">${this.t("panel.warn_speaker_sms_login")}</div>`
        : ""}
      <div class="content" id="panel" role="tabpanel" aria-labelledby=${"panel-" + this._tab}
        @toast=${this._onToast}
        @show-device-detail=${this._onShowDeviceDetail}
        @device-toggled=${this._onDeviceToggled}>
        ${this._tab === 0 ? html`
          <sberhome-device-picker .hass=${this.hass}
            .devices=${this._visibleDevices}>
          </sberhome-device-picker>` : ""}
        ${this._tab === 1 ? html`
          <sberhome-automations-view .hass=${this.hass}
            .homes=${this._homes}
            .selectedHomeId=${this._selectedHomeId}>
          </sberhome-automations-view>` : ""}
        ${this._tab === 2 ? html`
          <sberhome-monitor-view .hass=${this.hass} .status=${this._status}>
          </sberhome-monitor-view>` : ""}
        ${this._tab === 3 ? html`
          <sberhome-debug-view .hass=${this.hass} .devices=${this._visibleDevices}>
          </sberhome-debug-view>` : ""}
        ${this._tab === 4 ? html`
          <sberhome-settings .hass=${this.hass}></sberhome-settings>` : ""}
      </div>
      <sberhome-toast></sberhome-toast>
      ${this._modalDeviceId
        ? html`<sberhome-device-modal
            .hass=${this.hass}
            .deviceId=${this._modalDeviceId}
            @close-modal=${this._onCloseModal}
          ></sberhome-device-modal>`
        : ""}
    `;
  }
}

customElements.define("sberhome-panel", SberHomePanel);
