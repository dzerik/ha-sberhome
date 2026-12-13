/**
 * Home switcher dropdown — multi-home UI filter (issue #2).
 *
 * Показывает <select> в header панели со списком домов из Sber.
 * Если у юзера один дом — компонент рендерит пусто (скрыт).
 * Состояние выбора (`selected_home_id`) хранится в localStorage.
 *
 * Properties:
 *   - homes:           Array<{id, name, room_count, device_count, is_default, at_home_entity_id}>
 *   - selectedHomeId:  string | null   (null = «Все дома»)
 *
 * Events:
 *   - `home-selected` { detail: { homeId: string | null } } — bubble + composed
 */

import { LitElement, html, css } from "../lit-base.js";
import { panelBase } from "../panel-ui.js";
const { Localized } = await import(`../i18n/index.js${new URL(import.meta.url).search}`);

export const HOME_SWITCHER_STORAGE_KEY = "sberhome.selected_home_id";

export class SberHomeHomeSwitcher extends Localized(LitElement) {
  static get properties() {
    return {
      homes: { type: Array },
      selectedHomeId: { type: String },
    };
  }

  constructor() {
    super();
    this.homes = [];
    this.selectedHomeId = null;
  }

  _onChange(e) {
    const raw = e.target.value;
    const homeId = raw === "__all__" ? null : raw;
    this.dispatchEvent(
      new CustomEvent("home-selected", {
        detail: { homeId },
        bubbles: true,
        composed: true,
      })
    );
  }

  static get styles() {
    return [panelBase, css`
      :host { display: inline-flex; min-width: 0; max-width: 220px; }
      select { max-width: 100%; text-overflow: ellipsis; }
      @media (max-width: 650px) { :host { max-width: min(46vw, 190px); } }
      @media (max-width: 360px) { select { padding-inline: 7px; } }
    `];
  }

  render() {
    if (!this.homes || this.homes.length <= 1) {
      return html``;
    }
    const value = this.selectedHomeId || "__all__";
    const totalDevices = this.homes.reduce((s, h) => s + (h.device_count || 0), 0);
    return html`
      <select class="sh-field"
        @change=${this._onChange}
        .value=${value}
        aria-label=${this.t("automation.homeFilter")}
      >
        <option value="__all__" ?selected=${value === "__all__"}>
          ${this.t("automation.all")} (${totalDevices})
        </option>
        ${this.homes.map(
          (h) => html`
            <option value=${h.id} ?selected=${value === h.id}>
              ${h.name || this.t("automation.home")} (${h.device_count || 0})
            </option>
          `
        )}
      </select>
    `;
  }
}

if (!customElements.get("sberhome-home-switcher")) {
  customElements.define("sberhome-home-switcher", SberHomeHomeSwitcher);
}
