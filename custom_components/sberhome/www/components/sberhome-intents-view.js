/** Cloud scenarios, home history and local HA tools. */
import { LitElement, html, css } from "../lit-base.js";
import { icon, listStyles, panelBase, searchField } from "../panel-ui.js";
const { Localized } = await import(`../i18n/index.js${new URL(import.meta.url).search}`);

const { reasonLabel } = await import(`./sberhome-intent-tools.js${new URL(import.meta.url).search}`);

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
      _history: { state: true },
      _historyUnavailable: { state: true },
      _tools: { state: true },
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
    this._history = [];
    this._historyUnavailable = [];
    this._request = 0;
    this._tools = null;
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
          if (this._editingIntent || evt.data?.source === "listener") return;
          this._fetchAll();
        }, "sberhome_intent")
        .then((unsub) => {
          if (this.isConnected) this._unsubIntentEvent = unsub;
          else unsub();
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
    const request = ++this._request;
    this._loading = true;
    try {
      const resp = await this.hass.callWS({ type: "sberhome/intents/list", include_history: true });
      if (request !== this._request) return;
      this._history = resp.history || [];
      this._historyUnavailable = resp.history_unavailable || [];
      this._intents = resp.intents || [];
      this._error = "";
    } catch (e) {
      if (request === this._request) this._error = e.message || String(e);
    } finally {
      if (request === this._request) this._loading = false;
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
    this.openDraft({});
  }

  openDraft(spec) {
    const { name, phrases, triggers, actions, home_id, enabled, raw_extras } = structuredClone(spec);
    this._tools = null;
    this._isCreatingNew = true;
    this._editingIntent = {
      name: name || "",
      phrases: phrases || [],
      triggers: triggers || [],
      actions: actions || [],
      enabled: enabled !== false,
      home_id: home_id || this._defaultHomeIdForNew(),
      raw_extras: raw_extras || {},
    };
  }

  _duplicate(intent) {
    // Drop cloud identity, timestamps and ownership markers from YAML-managed scenarios.
    this.openDraft({ ...intent, name: (intent.name || "").slice(0, 124) + " (2)", enabled: false });
  }

  _onControlled(event) {
    this._toast(this.t(event.detail === "run" ? "runs.started" : "runs.sent"), "success");
    this._fetchAll();
  }

  willUpdate(changed) {
    if (changed.has("selectedHomeId")) this._tools = null;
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
    await this._refreshAfterSave();
  }

  async _refreshAfterSave() {
    // The scenario poll owns discovery of HA buttons, switches and event entities.
    // A failed refresh must never turn a completed create into a second POST.
    try {
      await this.hass.callWS({ type: "sberhome/refresh_scenarios" });
    } catch (e) {
      this._toast(this.t("common.error", { error: e.message || String(e) }), "error");
    }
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
      await this._refreshAfterSave();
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
      details { border: 1px solid var(--sh-line); border-radius: var(--sh-radius);
        margin: 0 0 12px; background: var(--sh-surface); }
      summary { font-weight: 500; padding: 11px 14px; }
      .log-entry { display: flex; flex-wrap: wrap; align-items: baseline; gap: 5px 12px;
        padding: 10px 14px; overflow-wrap: anywhere; border-top: 1px solid var(--sh-line); }
      .log-entry strong { flex: 1 1 130px; }
      .log-entry time, .log-entry span { color: var(--sh-muted); font-size: 13px; }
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
      ${this._renderHistory()}
      ${this._error
        ? html`<div class="empty" role="alert">${this.t("common.error", { error: this._error })}</div>`
        : filtered.length
          ? html`<div class="sh-list">${filtered.map((intent) => this._renderIntent(intent))}</div>`
          : html`<div class="empty">${this._loading ? this.t("automation.loading")
            : this._filter ? this.t("automation.noMatch") : this.t("automation.empty")}</div>`}

      ${this._tools ? html`
        <sberhome-intent-tools .hass=${this.hass}
          .intent=${this._tools.intent} .screen=${this._tools.screen}
          @intent-close=${() => { this._tools = null; }}
          @intent-controlled=${this._onControlled}
          @intent-duplicate=${() => this._duplicate(this._tools.intent)}
        ></sberhome-intent-tools>` : ""}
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

  _renderHistory() {
    const rows = this._history.filter((row) =>
      !this.selectedHomeId || row.home_id === this.selectedHomeId).slice(0, 20);
    const failed = this._historyUnavailable.some((id) =>
      !this.selectedHomeId || id === this.selectedHomeId);
    return html`
      <details>
        <summary>${this.t("runs.history")} · ${rows.length}</summary>
        <div class="log-entry">
          <button type="button" class="sh-action" ?disabled=${this._loading} @click=${this._fetchAll}>
            ${icon("refresh")}${this.t("runs.refresh")}
          </button>
          ${failed ? html`<span role="alert">${this.t("runs.historyFailed")}</span>`
            : !rows.length ? html`<span>${this.t("runs.empty")}</span>` : ""}
        </div>
        ${rows.map((row) => html`
          <div class="log-entry">
            <time datetime=${row.event_time}>
              ${new Date(row.event_time).toLocaleString(this.hass?.language || "ru")}
            </time>
            <strong>${row.name || row.scenario_id}</strong>
            ${this._homeBadge(row)}
            <span>${reasonLabel(row.trigger_type, (key) => this.t(key))}</span>
            <span>${row.type || "—"}</span>
          </div>`)}
      </details>`;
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
    const tools = (screen) => { this._tools = { intent, screen }; };
    const action = (symbol, label, handler, modifier = "", disabled = false) => html`
      <button type="button" class="sh-icon ${modifier}" title=${label}
        aria-label=${label + " · " + name} ?disabled=${disabled || !intent.id}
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
            ${intent.faulty ? html`<span class="off">${this.t("automation.offline")}</span>` : ""}
            ${!intent.enabled ? html`<span class="off">${this.t("automation.disabled")}</span>` : ""}
            ${!intent.is_ha_managed ? html`<span>${this.t("automation.managed")}</span>` : ""}
          </div>
        </div>
        <div class="actions">
          ${action("play", this.t("runs.run"), () => tools("run"), "", intent.faulty)}
          ${action("down", this.t("runs.menu"), () => tools("menu"))}
          ${action("edit", this.t("automation.edit"), () => this._onEditIntent(intent))}
          ${action("trash", this.t(armed ? "automation.confirm" : "automation.remove"),
            () => this._onDeleteIntent(intent), armed ? "danger armed" : "danger")}
        </div>
      </div>
    `;
  }
}

customElements.define("sberhome-intents-view", SberHomeIntentsView);
