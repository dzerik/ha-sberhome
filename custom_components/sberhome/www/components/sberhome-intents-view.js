/**
 * Voice Intents tab — список Sber-сценариев + create/edit/delete/test.
 *
 * Backend: websocket_api/intents.py.  Все 8 endpoints (list, get,
 * create, update, delete, test, schema, devices_for_picker).
 *
 * UX:
 * - Список с filter по name / phrase + last_fired_at column.
 * - Бейдж «sber-only» для сценариев которые мы не можем разобрать
 *   (is_ha_managed=false) — показываем read-only.
 * - Кнопка «+ New» открывает <sberhome-intent-modal>.
 * - Кликом по строке тоже открывает edit-модалку.
 */

import { LitElement, html, css } from "../lit-base.js";
import { icon, listStyles, panelBase, searchField } from "../panel-ui.js";
const { Localized } = await import(`../i18n/index.js${new URL(import.meta.url).search}`);

/** Сколько миллисекунд «взведённая» кнопка удаления ждёт второго нажатия. */
const DELETE_CONFIRM_MS = 5000;

class SberHomeIntentsView extends Localized(LitElement) {
  static get properties() {
    return {
      hass: { type: Object },
      // Multi-home (v4.7.0): передаются из panel — для фильтрации и
      // pre-select при create. selectedHomeId=null → «все дома».
      homes: { type: Array },
      selectedHomeId: { type: String },
      _intents: { type: Array },
      _loading: { type: Boolean },
      _error: { type: String },
      _filter: { type: String },
      _editingIntent: { type: Object },
      _isCreatingNew: { type: Boolean },
      _pendingDeleteId: { type: String },
    };
  }

  constructor() {
    super();
    this._intents = [];
    this._loading = false;
    this._error = "";
    this._filter = "";
    this._editingIntent = null;
    this._isCreatingNew = false;
    this.homes = [];
    this.selectedHomeId = null;
  }

  connectedCallback() {
    super.connectedCallback();
    this._fetchAll();
    // Live-обновление last_fired_at: подписываемся на sberhome_intent
    // event-bus, чтобы по факту срабатывания фразы видеть свежий timestamp.
    // НО только когда модалка не открыта — иначе fetch'и сбрасывают
    // intent prop в parent → modal pre-fills из stale data (уже починено
    // через _draft, но shod refresh shouldn't trigger anyway).
    this._unsubIntentEvent = null;
    if (this.hass?.connection) {
      this.hass.connection
        .subscribeEvents((evt) => {
          // Skip refresh пока модалка открыта — пользователь редактирует.
          if (this._editingIntent) return;
          this._fetchAll();
        }, "sberhome_intent")
        .then((unsub) => {
          this._unsubIntentEvent = unsub;
        });
    }
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    clearTimeout(this._pendingDeleteTimer);
    if (this._unsubIntentEvent) {
      this._unsubIntentEvent();
      this._unsubIntentEvent = null;
    }
  }

  async _fetchAll() {
    if (!this.hass) return;
    this._loading = true;
    try {
      const resp = await this.hass.callWS({ type: "sberhome/intents/list" });
      this._intents = resp.intents || [];
      this._error = "";
    } catch (e) {
      this._error = e.message || String(e);
    } finally {
      this._loading = false;
    }
  }

  _filtered() {
    let list = this._intents;
    // Multi-home: фильтр по выбранному дому. selectedHomeId=null → all.
    if (this.selectedHomeId) {
      list = list.filter((it) => it.home_id === this.selectedHomeId);
    }
    if (this._filter) {
      const f = this._filter.trim().toLowerCase();
      list = list.filter((it) => {
        if ((it.name || "").toLowerCase().includes(f)) return true;
        return (it.phrases || []).some((p) => (p || "").toLowerCase().includes(f));
      });
    }
    return list;
  }

  _defaultHomeIdForNew() {
    // 1. Если в panel выбран конкретный дом — pre-select его.
    // 2. Иначе — default home (is_default=true) из списка.
    // 3. Fallback — null (single-home юзеры; modal скроет dropdown).
    if (this.selectedHomeId) return this.selectedHomeId;
    const def = (this.homes || []).find((h) => h.is_default);
    return def?.id || null;
  }

  _onCreateNew() {
    this._isCreatingNew = true;
    this._editingIntent = {
      name: "",
      phrases: [],
      actions: [],
      enabled: true,
      home_id: this._defaultHomeIdForNew(),
    };
  }

  _onEditIntent(intent) {
    this._isCreatingNew = false;
    this._editingIntent = JSON.parse(JSON.stringify(intent));
  }

  _onCloseModal() {
    this._editingIntent = null;
    this._isCreatingNew = false;
  }

  async _onSavedIntent() {
    this._editingIntent = null;
    this._isCreatingNew = false;
    await this._fetchAll();
  }

  /**
   * Удаление в два нажатия вместо нативного confirm(): первое нажатие
   * «взводит» кнопку и объясняет последствия, второе в течение
   * DELETE_CONFIRM_MS удаляет.
   */
  async _onDeleteIntent(intent) {
    if (this._pendingDeleteId !== intent.id) {
      this._pendingDeleteId = intent.id;
      clearTimeout(this._pendingDeleteTimer);
      this._pendingDeleteTimer = setTimeout(() => {
        this._pendingDeleteId = null;
      }, DELETE_CONFIRM_MS);
      this._toast(this.t("automation.deletePrompt", { name: intent.name }), "info");
      return;
    }
    clearTimeout(this._pendingDeleteTimer);
    this._pendingDeleteId = null;
    try {
      await this.hass.callWS({
        type: "sberhome/intents/delete",
        intent_id: intent.id,
      });
      this._toast(this.t("scenario.deleted", { name: intent.name }), "success");
      await this._fetchAll();
    } catch (e) {
      this._toast(this.t("common.error", { error: e.message || e }), "error");
    }
  }

  async _onTestIntent(intent, e) {
    e?.stopPropagation();
    try {
      const result = await this.hass.callWS({
        type: "sberhome/intents/test",
        intent_id: intent.id,
      });
      const note =
        result?.sber_response?.note ||
        this.t("automation.testHint");
      this._toast(note, "success");
    } catch (e) {
      this._toast(this.t("common.error", { error: e.message || e }), "error");
    }
  }

  _toast(message, type = "info") {
    this.dispatchEvent(
      new CustomEvent("toast", {
        detail: { message, type },
        bubbles: true,
        composed: true,
      })
    );
  }

  _formatLastFired(iso) {
    if (!iso) return "—";
    try {
      const d = new Date(iso);
      const lang = this.hass?.language || "ru";
      const seconds = Math.round((d.getTime() - Date.now()) / 1000);
      if (Math.abs(seconds) >= 86400) return d.toLocaleDateString(lang);
      const scale = Math.abs(seconds) < 60 ? 1 : Math.abs(seconds) < 3600 ? 60 : 3600;
      return new Intl.RelativeTimeFormat(lang, { style: "short" }).format(
        Math.round(seconds / scale), scale === 1 ? "second" : scale === 60 ? "minute" : "hour"
      );
    } catch {
      return iso;
    }
  }

  static get styles() {
    return [panelBase, listStyles, css`
      .item { cursor: pointer; }
      .item:hover { background: var(--sh-hover); }
      .item:first-child { border-start-start-radius: inherit; border-start-end-radius: inherit; }
      .item:last-child { border-end-start-radius: inherit; border-end-end-radius: inherit; }
      .actions { display: flex; align-items: center; }
      .danger:enabled:hover, .armed { color: var(--error-color, #b3261e); background: var(--sh-hover); }
      .armed { outline: 1px solid currentColor; }
      @container (max-width: 480px) {
        .toolbar .primary { padding: 0; width: 44px; flex: none; }
        .toolbar .primary span { display: none; }
        .actions .sh-icon { width: 36px; }
      }
      @container (max-width: 340px) {
        .item { align-items: start; flex-direction: column; }
        .actions { align-self: end; }
      }
    `];
  }

  render() {
    const filtered = this._filtered();
    const label = this.t("automation.new");
    return html`
      <div class="toolbar">
        ${searchField(this.t("automation.search"), this._filter,
          (value) => { this._filter = value; }, filtered.length, this._intents.length)}
        <button type="button" class="sh-action primary" aria-label=${label}
          title=${label} @click=${this._onCreateNew}>
          ${icon("plus")}<span>${label}</span>
        </button>
      </div>
      ${this._error
        ? html`<div class="empty" role="alert">${this.t("common.error", { error: this._error })}</div>`
        : filtered.length
          ? html`<div class="sh-list">${filtered.map((intent) => this._renderIntent(intent))}</div>`
          : html`<div class="empty">${this._loading ? this.t("automation.loading")
            : this._filter ? this.t("automation.noMatch") : this.t("automation.empty")}</div>`}

      ${this._editingIntent
        ? html`
            <sberhome-intent-modal
              .hass=${this.hass}
              .intent=${this._editingIntent}
              .isNew=${this._isCreatingNew}
              .homes=${this.homes}
              @close-intent-modal=${this._onCloseModal}
              @intent-saved=${this._onSavedIntent}
            ></sberhome-intent-modal>
          `
        : ""}
    `;
  }

  _homeBadge(intent) {
    // Показываем badge с именем дома только в multi-home аккаунте и
    // только когда юзер смотрит «Все дома» (selectedHomeId == null) —
    // в single-home view ярлык избыточен.
    if (!intent.home_id) return "";
    if ((this.homes || []).length <= 1) return "";
    if (this.selectedHomeId) return "";
    const home = this.homes.find((h) => h.id === intent.home_id);
    if (!home) return "";
    return html`<span>${icon("home")}${home.name}</span>`;
  }

  _renderIntent(intent) {
    const armed = this._pendingDeleteId === intent.id;
    const name = intent.name || this.t("automation.nameless");
    const action = (symbol, label, handler, modifier = "") => html`
      <button type="button" class="sh-icon ${modifier}" title=${label}
        aria-label=${label + " · " + name}
        @click=${(event) => { event.stopPropagation(); handler(); }}>
        ${icon(symbol)}
      </button>`;
    return html`
      <div class="item" @click=${() => this._onEditIntent(intent)}>
        <div class="item-body">
          <div class="item-title">${name}</div>
          ${intent.phrases?.length
            ? html`<div class="item-detail">«${intent.phrases.join("», «")}»</div>` : ""}
          <div class="item-meta">
            ${this._homeBadge(intent)}
            <span title=${(intent.actions || []).map((a) => a.type).join(", ")}>
              ${this.t("automation.actions", { n: intent.actions?.length || 0 })}
            </span>
            ${intent.last_fired_at
              ? html`<span title=${this.t("automation.last")}>${this._formatLastFired(intent.last_fired_at)}</span>`
              : ""}
            ${!intent.enabled ? html`<span class="off">${this.t("automation.disabled")}</span>` : ""}
            ${!intent.is_ha_managed ? html`<span>${this.t("automation.managed")}</span>` : ""}
          </div>
        </div>
        <div class="actions">
          ${action("play", this.t("automation.test"), () => this._onTestIntent(intent))}
          ${action("edit", this.t("automation.edit"), () => this._onEditIntent(intent))}
          ${action("trash", this.t(armed ? "automation.confirm" : "automation.remove"),
            () => this._onDeleteIntent(intent), armed ? "danger armed" : "danger")}
        </div>
      </div>
    `;
  }
}

customElements.define("sberhome-intents-view", SberHomeIntentsView);
