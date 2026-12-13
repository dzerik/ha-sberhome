/**
 * Listeners view — read-only список YAML-описанных триггеров.
 *
 * Источник данных: WS endpoint `sberhome/listeners/list`.
 * Управление через `configuration.yaml` → секция `sberhome.listeners`.
 *
 * Эмитит CustomEvent("listeners-count", {detail: {count}}) для бейджа в wrapper.
 */

import { LitElement, html } from "../lit-base.js";
import { listStyles, panelBase, searchField } from "../panel-ui.js";
const { Localized } = await import(`../i18n/index.js${new URL(import.meta.url).search}`);

export class SberhomeListenersView extends Localized(LitElement) {
  static get properties() {
    return {
      hass: { attribute: false },
      _listeners: { state: true },
      _loading: { state: true },
      _filterQuery: { state: true },
      _error: { state: true },
    };
  }

  static get styles() {
    return [panelBase, listStyles];
  }

  constructor() {
    super();
    this._listeners = [];
    this._loading = true;
    this._filterQuery = "";
  }

  connectedCallback() {
    super.connectedCallback();
    this._load();
  }

  async _load() {
    this._loading = true;
    this._error = false;
    try {
      const result = await this.hass.callWS({ type: "sberhome/listeners/list" });
      this._listeners = result.listeners || [];
      this.dispatchEvent(
        new CustomEvent("listeners-count", {
          detail: { count: this._listeners.length },
        })
      );
    } catch (err) {
      this._error = true;
      console.error("Failed to load sberhome listeners", err);
      this._listeners = [];
    } finally {
      this._loading = false;
    }
  }

  _filterText(l) {
    const q = this._filterQuery.trim().toLowerCase();
    if (!q) return true;
    return l.slug.toLowerCase().includes(q) || l.name.toLowerCase().includes(q);
  }

  _summarize(filter = {}) {
    const parts = [];
    if (filter.trigger_types?.length) parts.push(`trigger=${filter.trigger_types.join("/")}`);
    if (filter.scenario_name) parts.push(`name="${filter.scenario_name}"`);
    if (filter.scenario_id) parts.push(`id=${filter.scenario_id.slice(0, 8)}…`);
    if (filter.home_id) parts.push(`home=${filter.home_id.slice(0, 8)}…`);
    return parts.join(" · ") || this.t("automation.noFilter");
  }

  render() {
    if (this._loading) return html`<p role="status">${this.t("automation.loading")}</p>`;
    if (this._error) return html`<div role="alert" class="empty">${this.t("automation.loadFailed")}</div>`;
    if (!this._listeners.length) {
      return html`
        <div class="empty">
          <strong>${this.t("automation.emptyListener")}</strong>
          <p>${this.t("automation.yaml")} · configuration.yaml</p>
          <pre>sberhome:
  listeners:
    - slug: morning_time
      name: "Morning"
      filter:
        trigger_type: TIME</pre>
        </div>`;
    }
    const visible = this._listeners.filter((listener) => this._filterText(listener));
    return html`
      <div class="toolbar">
        ${searchField(this.t("automation.searchListener"), this._filterQuery,
          (value) => { this._filterQuery = value; }, visible.length, this._listeners.length)}
        <span class="status">${this.t("automation.yaml")}</span>
      </div>
      ${visible.length ? html`<div class="sh-list">
        ${visible.map((listener) => html`
          <div class="item">
            <div class="item-body">
              <div class="item-title">${listener.name}</div>
              ${listener.description ? html`<div class="item-detail">${listener.description}</div>` : ""}
              <div class="item-meta">
                <code>${listener.slug}</code>
                <span>${this._summarize(listener.filter)}</span>
                ${listener.last_fired_at ? html`<span>${this.t("automation.last")} · ${listener.last_fired_at}</span>` : ""}
              </div>
            </div>
            <span class="status ${listener.enabled ? "" : "off"}">
              ${this.t(listener.enabled ? "automation.enabled" : "automation.disabled")}
            </span>
          </div>`)}
      </div>` : html`<div class="empty">${this.t("automation.noMatch")}</div>`}
    `;
  }
}

customElements.define("sberhome-listeners-view", SberhomeListenersView);
