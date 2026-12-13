/** Shared target picker and editor for native speech and assistant commands. */
import { LitElement, html, css, nothing } from "../lit-base.js";
import { icon, panelBase } from "../panel-ui.js";
const { copyText } = await import(`./sberhome-json-block.js${new URL(import.meta.url).search}`);

const { Localized, speakerLabel } = await import(`../i18n/index.js${new URL(import.meta.url).search}`);

const examples = [
  "{{ states('sensor.living_temp') }}",
  "{{ state_attr('climate.bedroom', 'current_temperature') }}",
  "{{ now().strftime('%H:%M') }}",
  "{% if is_state('binary_sensor.door', 'on') %}открыта{% else %}закрыта{% endif %}",
];

export const speechStyles = css`
  :host { display: block; container-type: inline-size; }
  .layout {
    display: grid; grid-template-columns: minmax(200px, 2fr) minmax(0, 3fr);
    gap: 16px; align-items: start;
  }
  .card {
    min-width: 0; padding: 16px; background: var(--sh-surface);
    border: 1px solid var(--sh-line); border-radius: var(--sh-radius);
  }
  .card h2 { font-size: 16px; font-weight: 600; margin: 0 0 12px; }
  .field { display: grid; gap: 6px; min-width: 0; }
  .stack { display: grid; gap: 14px; }
  fieldset { margin: 0; padding: 0; border: 0; min-width: 0; }
  legend { padding: 0; margin-bottom: 4px; }
  .field, legend { font-weight: 500; }
  .speaker { display: flex; align-items: center; gap: 10px; min-height: 36px; font-weight: 400; }
  .speaker span { overflow-wrap: anywhere; }
  input[type="checkbox"] { margin: 0; accent-color: var(--sh-accent); width: 17px; height: 17px; flex: none; }
  .muted, .error { margin: 0; color: var(--sh-muted); font-size: 13px; overflow-wrap: anywhere; }
  .error { color: var(--error-color, #b3261e); }
  .sh-field { width: 100%; font-weight: 400; }
  textarea { resize: vertical; }
  .actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  summary { color: var(--sh-accent); font-weight: 500; padding-block: 6px; }
  .examples button {
    border: 0; border-radius: 4px; text-align: start; padding: 8px; width: 100%;
    background: transparent; color: var(--sh-accent); overflow-wrap: anywhere;
  }
  .examples button:hover { background: var(--sh-tint); }
  pre, code, .template-fallback { font: 13px/1.5 var(--code-font-family, monospace); }
  pre {
    white-space: pre-wrap; overflow-wrap: anywhere; margin: 8px 0;
    background: var(--primary-background-color, #f5f7f9); border-radius: 8px; padding: 12px;
  }
  @container (max-width: 600px) {
    .layout { grid-template-columns: minmax(0, 1fr); gap: 12px; }
    .card { padding: 14px; }
    .speaker { min-height: 40px; }
  }
`;

export class SpeechForm extends Localized(LitElement) {
  static properties = {
    hass: { attribute: false },
    selectedHomeId: { attribute: false },
    _homes: { state: true },
    _homeId: { state: true },
    _selected: { state: true },
    _message: { state: true },
    _editor: { state: true },
    _busy: { state: true },
    _result: { state: true },
    _failed: { state: true },
  };

  static styles = [panelBase, speechStyles];

  constructor() {
    super();
    this._selected = [];
    this._editor = !!customElements.get("ha-code-editor");
  }

  connectedCallback() {
    super.connectedCallback();
    if (this._message === undefined) {
      this._message = this.t(this._isCommand ? "automation.command" : "automation.message");
    }
    this._loadStatus();
    if (!this._editor) this._detectEditor();
  }

  async _detectEditor() {
    // HA loads its editor lazily. Do not remove a focused textarea while typing.
    await Promise.race([
      customElements.whenDefined("ha-code-editor"),
      new Promise(resolve => setTimeout(resolve, 1500)),
    ]);
    if (this.isConnected && this.shadowRoot.activeElement?.tagName !== "TEXTAREA") {
      this._editor = !!customElements.get("ha-code-editor");
    }
  }

  get _isCommand() { return this.constructor.mode === "ttc"; }
  get _choices() {
    return this._homes?.filter(h => !this.selectedHomeId || h.home_id === this.selectedHomeId) ?? [];
  }
  get _home() { return this._choices.find(h => h.home_id === this._homeId); }
  get _defaultHome() { return this._choices.length === 1 ? this._choices[0].home_id : ""; }
  get _endpoint() { return "sberhome/" + this.constructor.mode + "_surrogate/"; }

  async _loadStatus() {
    try {
      const result = await this.hass.callWS({ type: this._endpoint + "status" });
      this._homes = result.homes || [];
      this._failed = false;
      if (!this._home) this._chooseHome(this._defaultHome);
      else this._selected = this._selected.filter(id => this._home.speakers.some(s => s.id === id));
    } catch {
      this._failed = true;
    }
  }

  willUpdate(changed) {
    if (changed.has("selectedHomeId") && this._homes && this._homeId !== this._defaultHome) {
      this._chooseHome(this._defaultHome);
    }
  }

  _chooseHome(id) {
    this._homeId = id;
    this._selected = this._home?.speakers.map(s => s.id) || [];
    this._result = null;
  }

  _toggleSpeaker(id, checked) {
    this._selected = checked ? [...this._selected, id] : this._selected.filter(value => value !== id);
    this._result = null;
  }

  _setMessage(text) {
    this._message = text || "";
    this._result = null;
  }

  async _ensureScenario() {
    if (this._busy || !this._isCommand || !this._home) return;
    this._busy = true;
    try {
      const result = await this.hass.callWS({ type: this._endpoint + "ensure", home_id: this._homeId });
      if (result?.ok === false) throw new Error();
      await this._loadStatus();
      this._result = null;
    } catch {
      this._result = { ok: false, error: this.t("automation.setupFailed") };
    } finally {
      this._busy = false;
    }
  }

  async _runTest() {
    // The service interprets omitted or empty device_ids as every speaker.
    if (!this._home || !this._selected.length || this._busy || !this._message.trim()) return;
    const home = this._homeId;
    this._busy = true;
    this._result = null;
    try {
      const result = await this.hass.callWS({
        type: this._endpoint + "test", home_id: home, message: this._message, device_ids: this._selected,
      });
      if (this._homeId === home) this._result = result;
    } catch {
      if (this._homeId === home) this._result = { ok: false };
    } finally {
      this._busy = false;
    }
  }

  _renderTargets() {
    const home = this._home;
    return html`<section class="card">
      <h2>${this.t("voice.recipients")}</h2>
      <div class="stack">
        <label class="field">${this.t("voice.home")}
          <select class="sh-field" ?disabled=${this._busy || !!this.selectedHomeId} @change=${e => this._chooseHome(e.target.value)}>
            ${!home ? html`<option value="">${this.t("voice.choose_home")}</option>` : nothing}
            ${this._choices.map(h => html`<option value=${h.home_id} .selected=${h.home_id === this._homeId}>
              ${h.name || h.home_id}
            </option>`)}
          </select>
        </label>
        ${home ? html`<fieldset ?disabled=${this._busy}>
          <legend>${this.t("voice.speakers")}</legend>
          ${home.speakers.map(s => html`<label class="speaker">
            <input type="checkbox" .checked=${this._selected.includes(s.id)}
              @change=${e => this._toggleSpeaker(s.id, e.target.checked)} />
            <span>${speakerLabel(this.hass, s)}
              ${s.online === false ? html`<small class="muted">(${this.t("voice.speaker_offline")})</small>` : nothing}
            </span>
          </label>`)}
          ${!this._selected.length ? html`<p class="muted" role="status">${this.t(
            home.speakers.length ? "automation.choose" : "voice.no_speakers")}</p>` : nothing}
        </fieldset>` : nothing}
        ${this._isCommand && home?.speakers.length ? home.scenario_id
          ? html`<small class="muted" title=${home.scenario_id}>${this.t("automation.ready")}</small>`
          : html`<button class="sh-action" ?disabled=${this._busy} @click=${this._ensureScenario}>
              ${this.t("automation.setup")}
            </button>` : nothing}
      </div>
    </section>`;
  }

  _renderYaml() {
    if (!this._selected.length || !this._message.trim()) return nothing;
    const yaml = [
      "- service: sberhome." + this.constructor.mode + "_send",
      "  data:",
      "    message: " + JSON.stringify(this._message),
      "    device_ids:",
      ...this._selected.map(id => "      - " + JSON.stringify(id)),
    ].join("\n");
    return html`<details>
      <summary>YAML</summary>
      <pre class="yaml">${yaml}</pre>
      <button class="sh-action" @click=${async () => {
        const ok = await copyText(yaml);
        const message = ok ? this.t("common.copied_named", { label: "YAML" }) : this.t("json.copy_failed");
        this.dispatchEvent(new CustomEvent("toast", {
          detail: { message, type: ok ? "success" : "error" }, bubbles: true, composed: true,
        }));
      }}>${icon("copy")}${this.t("automation.copy")}</button>
    </details>`;
  }

  render() {
    if (this._failed) return html`<p role="alert">${this.t("automation.loadFailed")}</p>`;
    if (!this._homes) return html`<p role="status">${this.t("automation.loading")}</p>`;
    if (!this._choices.length) return html`<p>${this.t(this.selectedHomeId ? "voice.no_speakers" : "voice.no_homes")}</p>`;
    const label = this.t(this._isCommand ? "automation.ttcLabel" : "automation.ttsLabel");
    return html`<div class="layout">
      ${this._renderTargets()}
      <section class="card">
        <h2>${label}</h2>
        <div class="stack">
          <p class="muted">${this.t(this._isCommand ? "automation.ttcInfo" : "automation.ttsInfo")}</p>
          ${this._editor ? html`<ha-code-editor mode="jinja2" autocomplete-entities autocomplete-icons
            aria-label=${label} .value=${this._message}
            @value-changed=${event => this._setMessage(event.detail.value)}></ha-code-editor>`
            : html`<textarea class="sh-field template-fallback" rows="4" spellcheck="false"
              aria-label=${label} .value=${this._message} @input=${e => this._setMessage(e.target.value)}></textarea>`}
          <details class="examples">
            <summary>${this.t("automation.templates")}</summary>
            ${examples.map(snippet => html`<button type="button" @click=${() =>
              this._setMessage([this._message, snippet].filter(Boolean).join(" "))}>
              <code>${snippet}</code>
            </button>`)}
          </details>
          <div class="actions">
            <button type="button" class="sh-action primary" @click=${this._runTest}
              ?disabled=${this._busy || !this._selected.length || !this._message.trim()}>
              ${icon(this.constructor.mode)}
              ${this.t(this._busy ? "common.sending" : this._isCommand ? "automation.run" : "automation.speak")}
            </button>
            ${this._result ? html`<span role="status" class=${this._result.ok ? "muted" : "error"}>
              ${this._result.ok ? this.t("automation.ack", { n: this._result.latency_ms })
                : this._result.error || this.t("voice.send_error")}
            </span>` : nothing}
          </div>
          ${this._renderYaml()}
        </div>
      </section>
    </div>`;
  }
}
