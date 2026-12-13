/** Build a single HA editor document. No services, config writes or event calls. */
import { LitElement, html, css } from "../lit-base.js";
import { panelBase } from "../panel-ui.js";
const query = new URL(import.meta.url).search;
const { Localized } = await import(`../i18n/index.js${query}`);
await import(`./sberhome-json-block.js${query}`);

const ACTIONS = {
  light: "light.turn_on",
  scene: "scene.turn_on",
  script: "script.turn_on",
  music: "sboom_ha.play_music",
};

function targets(hass, kind) {
  const music = kind === "music";
  if (music && !hass.services?.sboom_ha?.play_music) return [];
  const options = [];
  for (const [id, state] of Object.entries(hass.states || {})) {
    if (!id.startsWith(music ? "media_player." : kind + ".")) continue;
    const entity = hass.entities?.[id];
    // HA may have separate SberHome and SBoom devices with the same identifier.
    // Use the device of the actual local player, including the stereo player.
    if (music && (entity?.platform !== "sboom_ha" || !entity.device_id || entity.disabled_by)) continue;
    options.push({
      id, device: entity?.device_id,
      pair: music && !!state.attributes?.pair_id,
      name: state.attributes?.friendly_name || id,
      unavailable: state.state === "unavailable",
    });
  }
  return options.sort((a, b) => a.name.localeCompare(b.name));
}

// All user-provided scalars are quoted. HA would still evaluate a template in data.
const hasTemplate = (value) => /\{[{%#]/.test(value);
const quoted = (value) => JSON.stringify(value).replace(/[\u0085\u2028\u2029]/g,
  (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));

export function automationYaml(intent, kind, target, voice, search) {
  if (!intent.id || !target?.id || target.unavailable || !Object.hasOwn(ACTIONS, kind)) return "";
  const music = kind === "music";
  if (music && (!target.device?.trim() || !search.trim() || hasTemplate(search))) return "";
  const title = intent.name || intent.id;
  return [
    `alias: ${quoted(title + " · " + target.name)}`,
    "triggers:",
    "  - trigger: event",
    "    event_type: sberhome_intent",
    "    event_data:",
    "      source: sber_only",
    `      scenario_id: ${quoted(intent.id)}`,
    "      type: SUCCESS",
    ...(voice ? ["      trigger_type: PHRASES"] : []),
    "actions:",
    `  - action: ${ACTIONS[kind]}`,
    ...(music ? [
      "    data:",
      `      device_id: ${quoted([target.device])}`,
      `      query: ${quoted(search.trim())}`,
    ] : [
      "    target:",
      `      entity_id: ${quoted(target.id)}`,
    ]),
    "mode: single",
  ].join("\n");
}

class SberHomeIntentAutomation extends Localized(LitElement) {
  static get properties() {
    return {
      hass: { attribute: false }, intent: { attribute: false },
      _kind: { state: true }, _target: { state: true },
      _voice: { state: true }, _search: { state: true },
    };
  }

  constructor() {
    super();
    this._kind = "light";
    this._target = "";
    this._voice = false;
    this._search = "";
  }

  static get styles() {
    return [panelBase, css`
      :host { display: grid; gap: 12px; }
      label { display: grid; gap: 4px; min-width: 0; }
      .voice { display: flex; align-items: center; gap: 8px; }
      .sh-field, sberhome-json-block { width: 100%; min-width: 0; }
      p { color: var(--sh-muted); margin: 0; overflow-wrap: anywhere; }
      a { color: var(--sh-accent); }
    `];
  }

  render() {
    const options = targets(this.hass, this._kind);
    const target = options.find((option) => option.id === this._target);
    const music = this._kind === "music";
    const yaml = automationYaml(this.intent, this._kind, target, this._voice, this._search);
    return html`
      <label class="voice">
        <input type="checkbox" .checked=${this._voice}
          @change=${(e) => { this._voice = e.target.checked; }}>
        ${this.t("runs.voiceOnly")}
      </label>
      <label>${this.t("runs.action")}
        <select class="sh-field" @change=${(e) => {
          this._kind = e.target.value;
          this._target = "";
        }}>
          ${Object.keys(ACTIONS).map((kind) => html`
            <option value=${kind} ?selected=${kind === this._kind}>${this.t(`runs.${kind}`)}</option>
          `)}
        </select>
      </label>
      <label>${this.t(music ? "runs.player" : "runs.target")}
        <select class="sh-field" ?disabled=${!options.length}
          @change=${(e) => { this._target = e.target.value; }}>
          <option value="" ?selected=${!target}>${this.t("runs.choose")}</option>
          ${options.map((option) => html`
            <option value=${option.id} ?selected=${option.id === this._target}
              ?disabled=${option.unavailable}>
              ${option.pair ? this.t("stereo.title") + " · " : ""}${option.name} · ${option.id}
              ${option.unavailable ? " · " + this.t("automation.offline") : ""}
            </option>`)}
        </select>
      </label>
      ${!options.length ? html`<p>${this.t(music ? "runs.noPlayer" : "runs.noTarget")}</p>` : ""}
      ${music ? html`
        <label>${this.t("runs.query")}
          <input class="sh-field" type="text" .value=${this._search}
            @input=${(e) => { this._search = e.target.value; }}>
        </label>
        ${hasTemplate(this._search) ? html`<p role="alert">${this.t("runs.plain")}</p>` : ""}
      ` : ""}
      ${yaml ? html`
        <p>${this.t("runs.copyHint")}</p>
        <sberhome-json-block .hass=${this.hass} .value=${yaml} label="YAML"></sberhome-json-block>
        <a href="/config/automation/edit/new" target="_blank" rel="noopener">
          ${this.t("runs.editor")} ↗
        </a>
      ` : ""}
    `;
  }
}

customElements.define("sberhome-intent-automation", SberHomeIntentAutomation);
