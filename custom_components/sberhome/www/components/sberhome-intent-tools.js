/** Scenario operations use a fresh, single-use dialog. Preview is always read-only. */
import { LitElement, html, css } from "../lit-base.js";
import { icon, panelBase } from "../panel-ui.js";
const query = new URL(import.meta.url).search;
const { Localized } = await import(`../i18n/index.js${query}`);
await import(`./sberhome-intent-automation.js${query}`);

const comparison = {
  EQUAL: "=", NOT_EQUAL: "≠", GREATER: ">", LESS: "<",
  GREATER_OR_EQUAL: "≥", LESS_OR_EQUAL: "≤",
};

export function reasonLabel(type, t) {
  const keys = {
    PHRASES: "scenario.phrases", TIME: "scenario.time", DEVICE: "scenario.device",
    CONDITIONS: "conditions.title", CHECK_DEVICE: "conditions.check_device",
    CHECK_SCENARIO: "conditions.check_scenario",
  };
  return !type ? t("runs.noReason") : Object.hasOwn(keys, type) ? t(keys[type]) : type;
}

class SberHomeIntentTools extends Localized(LitElement) {
  static get properties() {
    return {
      hass: { attribute: false }, intent: { attribute: false }, screen: { type: String },
      _busy: { state: true }, _error: { state: true }, _preview: { state: true },
    };
  }

  firstUpdated() {
    this.shadowRoot.querySelector("dialog").showModal();
  }

  _close() {
    if (!this._busy) this.shadowRoot.querySelector("dialog").close();
  }

  _change(screen) {
    this._error = "";
    this.screen = screen;
    this.updateComplete.then(() => this.shadowRoot.querySelector("h2")?.focus());
  }

  async _check() {
    if (this._busy) return;
    this._busy = true;
    this._preview = null;
    this._change("preview");
    const { id, name, home_id, triggers, phrases } = this.intent;
    try {
      this._preview = await this.hass.callWS({
        type: "sberhome/intents/preview",
        spec: { id, name, home_id: home_id || null, triggers: triggers || [], phrases: phrases || [] },
      });
    } catch (e) {
      this._error = e.message || String(e);
    } finally {
      this._busy = false;
    }
  }

  async _execute() {
    if (this._busy) return;
    this._busy = true;
    this._error = "";
    try {
      await this.hass.callWS({
        type: "sberhome/intents/control",
        intent_id: this.intent.id, home_id: this.intent.home_id || null,
        operation: this.screen, confirmed: true,
      });
      this.dispatchEvent(new CustomEvent("intent-controlled", { detail: this.screen }));
      this.shadowRoot.querySelector("dialog").close();
    } catch (e) {
      this._error = e.code === "unavailable" ? this.t("runs.unavailable") : e.message || String(e);
    } finally {
      this._busy = false;
    }
  }

  static get styles() {
    return [panelBase, css`
      dialog {
        color: var(--sh-ink); background: var(--sh-surface); border: 1px solid var(--sh-line);
        border-radius: var(--sh-radius); width: min(500px, calc(100vw - 24px));
        max-height: 90dvh; padding: 18px; overflow-wrap: anywhere;
      }
      dialog::backdrop { background: rgb(0 0 0 / 45%); }
      header, footer { display: flex; align-items: center; gap: 8px; }
      header { justify-content: space-between; margin-bottom: 12px; }
      header .sh-icon { flex: none; font-size: 24px; }
      footer { justify-content: flex-end; flex-wrap: wrap; margin-top: 16px; }
      h2, h3 { margin: 0; font-size: 17px; }
      h2:focus { outline: none; }
      h3 { font-size: 14px; margin-top: 16px; }
      .menu { display: grid; gap: 8px; }
      .menu .sh-action { text-align: start; justify-content: flex-start; }
      .hint { margin: 6px 0 14px; color: var(--sh-muted); }
      .identity { color: var(--sh-muted); margin-bottom: 12px; }
      ul { padding-inline-start: 18px; margin: 6px 0; }
      li { margin-block: 4px; }
      [role="alert"] { color: var(--error-color, #b3261e); }
      .sh-action { white-space: normal; }
    `];
  }

  _menu() {
    const { enabled, faulty } = this.intent;
    const command = (key, disabled = false) => html`
      <button type="button" class="sh-action" ?disabled=${disabled}
        @click=${() => this._change(key)}>${this.t(`runs.${key}`)}</button>`;
    return html`
      <div class="menu">
        <button type="button" class="sh-action" @click=${this._check}>
          ${icon("search")}${this.t("runs.preview")}
        </button>
        ${command("automation")}
        <button type="button" class="sh-action" @click=${() =>
          this.dispatchEvent(new CustomEvent("intent-duplicate"))}>
          ${icon("copy")}${this.t("runs.duplicate")}
        </button>
      </div>
      <h3>${this.t("runs.salute")}</h3>
      <p class="hint">${this.t(faulty ? "runs.unavailable" : enabled ? "runs.active" : "runs.inactive")}</p>
      <div class="menu">
        ${command("run", faulty)}
        ${command("stop")}
        ${command("cancel", !enabled)}
        ${command(enabled ? "disable" : "enable", !enabled && faulty)}
      </div>`;
  }

  _condition(item) {
    const label = {
      AND: "conditions.and", OR: "conditions.or", time: "scenario.time",
      check_scenario: "conditions.check_scenario",
    }[item.type];
    const state = item.match === null ? "unknown" : item.match ? "match" : "mismatch";
    return html`<li>
      ${label ? this.t(label) : [item.device, item.key].filter(Boolean).join(" · ") || item.type}
      ${item.operator ? html`<code>${JSON.stringify(item.actual)} ${comparison[item.operator]} ${JSON.stringify(item.expected)}</code>` : ""}
      · <strong>${this.t(`runs.${state}`)}</strong>
      ${item.children ? html`<ul>${item.children.map((c) => this._condition(c))}</ul>` : ""}
    </li>`;
  }

  _checks() {
    return html`
      <p class="hint">${this.t("runs.previewHint")}</p>
      ${this._busy ? html`<span role="status">${this.t("automation.loading")}</span>` : ""}
      ${this._preview ? html`
        ${this._preview.conditions.length ? html`
          <h3>${this.t("scenario.when")}</h3>
          <ul>${this._preview.conditions.map((c) => this._condition(c))}</ul>` : ""}
        <h3>${this.t("runs.listeners")}</h3>
        <ul>${this._preview.listeners.map((row) => html`<li>
          ${reasonLabel(row.trigger_type, (key) => this.t(key))} ·
          ${row.slugs.length ? row.slugs.join(", ") : this.t("runs.none")}
        </li>`)}</ul>
      ` : ""}
    `;
  }

  render() {
    const menu = this.screen === "menu";
    const preview = this.screen === "preview";
    const automation = this.screen === "automation";
    const control = !menu && !preview && !automation;
    const title = this.t(`runs.${this.screen}`);
    return html`
      <dialog aria-labelledby="heading" aria-describedby="subject"
        @cancel=${(e) => { if (this._busy) e.preventDefault(); }}
        @close=${() => this.dispatchEvent(new CustomEvent("intent-close"))}>
        <header>
          <h2 tabindex="-1" id="heading">${title}</h2>
          <button type="button" class="sh-icon" ?disabled=${this._busy} autofocus
            aria-label=${this.t("scenario.close")} @click=${this._close}>×</button>
        </header>
        <div class="identity" id="subject">
          <strong>${this.intent.name}</strong> · ${this.intent.id}
        </div>
        ${menu ? this._menu() : preview ? this._checks()
          : automation ? html`<sberhome-intent-automation
              .hass=${this.hass} .intent=${this.intent}></sberhome-intent-automation>`
          : html`<p>${this.t(`runs.${this.screen}Hint`)}</p>`}
        ${this._error ? html`<p role="alert">${this._error}</p>` : ""}
        ${!menu ? html`<footer>
          <button type="button" class="sh-action" ?disabled=${this._busy}
            @click=${() => control ? this._close() : this._change("menu")}>
            ${this.t(control ? "common.cancel" : "runs.back")}
          </button>
          ${control ? html`<button type="button" class="sh-action primary"
            ?disabled=${this._busy} @click=${this._execute}>
            ${this._busy ? this.t("common.sending") : title}</button>` : ""}
        </footer>` : ""}
      </dialog>
    `;
  }
}

customElements.define("sberhome-intent-tools", SberHomeIntentTools);
