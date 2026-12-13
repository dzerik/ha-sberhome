/** Panel sections share navigation, but only the active view owns resources. */

import { LitElement, html, css } from "../lit-base.js";
import { icon, panelBase, tabList } from "../panel-ui.js";

// Subviews импортируются ДИНАМИЧЕСКИ с тем же cache-buster `?v=…`, что
// у самого этого модуля. Иначе браузер навсегда кэширует подмодули
// (статический `import "./sberhome-tts-view.js"` идёт по URL без query
// string — другой кэш-ключ, который не инвалидируется бампом версии).
// Top-level await блокирует завершение этого модуля до подгрузки
// подкомпонентов, поэтому к моменту первого render'а они уже
// зарегистрированы в customElements.
const _v = new URL(import.meta.url).searchParams.get("v") || "";
const _q = _v ? `?v=${_v}` : "";
const { Localized } = await import(`../i18n/index.js${_q}`);
await Promise.all([
  import(`./sberhome-intents-view.js${_q}`),
  import(`./sberhome-listeners-view.js${_q}`),
  import(`./sberhome-tts-view.js${_q}`),
  import(`./sberhome-ttc-view.js${_q}`),
  import(`./sberhome-voice-view.js${_q}`),
]);

export class SberhomeAutomationsView extends Localized(LitElement) {
  static get properties() {
    return {
      hass: { attribute: false },
      homes: { attribute: false },
      selectedHomeId: { attribute: false },
      _section: { state: true },
      _compact: { state: true },
      _expanded: { state: true },
      _listenersCount: { state: true },
      _groups: { state: true },
    };
  }

  static get styles() {
    return [panelBase, css`
      :host { display: block; }
      .workspace {
        display: grid; grid-template-columns: 230px minmax(0, 1fr);
        align-items: start; gap: 28px; padding: 22px 20px;
        max-width: 1440px;
      }
      aside, [role="tabpanel"] { min-width: 0; }
      .quick { margin-block-start: 24px; border-block-start: 1px solid var(--sh-line); padding-top: 16px; }
      .quick-title, .disclosure, .state-row {
        display: flex; align-items: center; gap: 10px; text-align: start;
      }
      .quick-title, .disclosure { font-size: 13px; font-weight: 600; color: var(--sh-muted); }
      .quick-title { margin: 0 0 6px; }
      .disclosure, .state-row {
        width: 100%; padding: 6px 0; border: 0; min-height: 44px; background: none;
      }
      .disclosure svg:last-child, .state-row .track { margin-inline-start: auto; }
      .disclosure[aria-expanded="true"] svg:last-child { transform: rotate(180deg); }
      .state-row span { overflow-wrap: anywhere; }
      .state-row small { display: block; color: var(--sh-muted); font-size: 12px; }
      .state-row:enabled:hover { color: var(--sh-accent); }
      .track {
        flex: none; width: 34px; height: 20px; padding: 3px; border-radius: 12px;
        background: var(--sh-muted);
      }
      .track::before {
        content: ""; display: block; width: 14px; height: 14px;
        border-radius: 50%; background: var(--sh-surface);
      }
      .state-row[aria-checked="true"] .track { background: var(--sh-accent); }
      .state-row[aria-checked="true"] .track::before { margin-inline-start: auto; }
      @media (prefers-reduced-motion: no-preference) {
        .track { transition: background .15s; }
      }
      @media (forced-colors: active) {
        .track { border: 1px solid; }
        .track::before { background: ButtonText; }
      }
      .compact { display: block; padding: 0 12px 16px; }
      .compact .sh-tabs { gap: 18px; }
      .compact .sh-tab { font-size: 13px; gap: 6px; }
      .compact .quick { margin: 0; padding: 0; border: 0; border-bottom: 1px solid var(--sh-line); }
      .compact aside { margin-bottom: 14px; }
      .compact .state-row { padding-inline: 4px; }
    `];
  }

  connectedCallback() {
    super.connectedCallback();
    this._resize = new ResizeObserver(([entry]) => {
      this._compact = entry.contentRect.width < 820;
    });
    this._resize.observe(this);
  }

  disconnectedCallback() {
    this._resize?.disconnect();
    super.disconnectedCallback();
  }

  constructor() {
    super();
    this._section = "intents";
    this._compact = false;
    this._expanded = false;
    this._listenersCount = 0;
    this.homes = [];
    this.selectedHomeId = null;
    this._groups = [];
    this._groupsFetched = false;
  }

  updated(changed) {
    if (changed.has("hass") && this.hass && !this._groupsFetched) {
      this._groupsFetched = true;
      this._fetchGroups();
    }
  }

  async _fetchGroups() {
    try {
      const r = await this.hass.callWS({ type: "sberhome/get_groups" });
      this._groups = r?.groups || [];
    } catch (_e) {
      this._groups = [];
    }
  }

  _groupState(entityId) {
    const st = entityId ? this.hass?.states?.[entityId] : null;
    if (!st) return null;
    return { on: st.state === "on", available: st.state !== "unavailable" && st.state !== "unknown" };
  }

  _toggleGroup(group) {
    const s = this._groupState(group.entity_id);
    if (!s?.available) return;
    this.hass.callService("switch", s.on ? "turn_off" : "turn_on", {
      entity_id: group.entity_id,
    });
  }

  _onListenersCount(ev) {
    this._listenersCount = ev.detail?.count ?? 0;
  }

  // Все HA-сущности переменной «я дома» (switch.…at_home) по домам аккаунта.
  _atHomes() {
    const states = this.hass?.states || {};
    const out = [];
    for (const [id, st] of Object.entries(states)) {
      if (id.startsWith("switch.") && id.includes("at_home")) {
        const fn = st.attributes?.friendly_name || id;
        // Имя дома — в скобках («At home (Мой дом)»). Сущности без скобок —
        // легаси-глобальный свитч (до 5.24.2) — пропускаем.
        const m = fn.match(/\(([^)]+)\)/);
        if (!m) continue;
        out.push({
          id,
          label: m[1],
          on: st.state === "on",
          available: st.state !== "unavailable" && st.state !== "unknown",
        });
      }
    }
    out.sort((a, b) => a.label.localeCompare(b.label));
    return out;
  }

  _toggleAtHome(entity) {
    if (!entity?.available) return;
    this.hass.callService("switch", entity.on ? "turn_off" : "turn_on", {
      entity_id: entity.id,
    });
  }

  _renderSwitch(label, detail, state, toggle) {
    return html`<button type="button" class="state-row" role="switch"
      aria-label=${label} aria-checked=${Boolean(state?.on)} ?disabled=${!state?.available}
      @click=${toggle}>
      <span>${label}<small>${state?.available ? detail : this.t("automation.offline")}</small></span>
      <span class="track" aria-hidden="true"></span>
    </button>`;
  }

  _quickControls(homes) {
    if (!homes.length && !this._groups.length) return "";
    const title = this.t("automation.controls");
    return html`<section class="quick">
      ${this._compact
        ? html`<button type="button" class="disclosure" aria-expanded=${this._expanded}
            aria-controls="quick-settings" @click=${() => { this._expanded = !this._expanded; }}>
            ${icon("home")}${title}${icon("down")}
          </button>`
        : html`<h2 class="quick-title">${icon("home")}${title}</h2>`}
      <div id="quick-settings" ?hidden=${this._compact && !this._expanded}>
        ${homes.map((home) => this._renderSwitch(home.label,
          this.t(home.on ? "automations.at_home" : "automations.away"), home,
          () => this._toggleAtHome(home)))}
        ${this._groups.map((group) => this._renderSwitch(group.name,
          this.t("automation.devices", { n: group.device_count }), this._groupState(group.entity_id),
          () => this._toggleGroup(group)))}
      </div>
    </section>`;
  }

  render() {
    const tabs = [
      { id: "intents", label: this.t("tab.scenarios"), icon: "scenarios" },
      { id: "listeners", label: this.t("tab.listeners"), icon: "listeners", count: this._listenersCount },
      { id: "tts", label: this.t("tab.tts"), icon: "tts" },
      { id: "ttc", label: this.t("tab.ttc"), icon: "ttc" },
      { id: "voice", label: this.t("voice.chip"), icon: "voice" },
    ];
    return html`<div class="workspace ${this._compact ? "compact" : ""}">
      <aside>
        ${tabList({ id: "automation", label: this.t("tab.automations"), tabs,
          active: this._section, vertical: !this._compact,
          select: (id) => { this._section = id; } })}
        ${this._quickControls(this._atHomes())}
      </aside>
      <div id="automation" role="tabpanel" aria-labelledby=${"automation-" + this._section}>
        ${this._renderSection()}
      </div>
    </div>`;
  }

  _renderSection() {
    return html`
      ${this._section === "intents"
        ? html`<sberhome-intents-view
            .hass=${this.hass}
            .homes=${this.homes}
            .selectedHomeId=${this.selectedHomeId}
          ></sberhome-intents-view>`
        : this._section === "listeners"
        ? html`<sberhome-listeners-view
            .hass=${this.hass}
            @listeners-count=${this._onListenersCount}
          ></sberhome-listeners-view>`
        : this._section === "tts"
        ? html`<sberhome-tts-view .hass=${this.hass}></sberhome-tts-view>`
        : this._section === "ttc"
        ? html`<sberhome-ttc-view .hass=${this.hass}></sberhome-ttc-view>`
        : html`<sberhome-voice-view .hass=${this.hass}></sberhome-voice-view>`}
    `;
  }
}

customElements.define("sberhome-automations-view", SberhomeAutomationsView);
