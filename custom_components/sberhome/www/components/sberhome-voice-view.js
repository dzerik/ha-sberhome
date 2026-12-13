import { LitElement, html, css, nothing } from "../lit-base.js";
import { mobileBase } from "../mobile-css.js";

const version = new URL(import.meta.url).search;
const [{ Localized, backendErrorMessage, speakerLabel }, { VoiceRecording, canRecordVoice, audioBase64 }] =
  await Promise.all([import(`../i18n/index.js${version}`), import(`./voice-recording.js${version}`)]);

const DEFAULT_LIMITS = {
  record_seconds: 28,
  max_audio_bytes: 2097152,
  max_message_length: 1000,
  max_targets: 10,
};
const SAFE_ERRORS = new Set([
  "voice_invalid_audio", "voice_invalid_target", "voice_invalid_message", "voice_tts_unavailable",
  "voice_unavailable", "voice_timeout", "audio_auth_required", "audio_certificate_mismatch",
  "audio_unavailable", "voice_update_required", "voice_busy", "voice_transport_busy",
]);

// JSON string escapes are valid in quoted YAML, including the additional line separators.
const yamlString = (value) => JSON.stringify(value).replace(/[\u007f-\u009f\u2028\u2029]/g,
  (character) => `\\u${character.charCodeAt(0).toString(16).padStart(4, "0")}`);
const speakerAvailable = (speaker) => speaker.available && speaker.online !== false;

export class SberhomeVoiceView extends Localized(LitElement) {
  static get properties() {
    return {
      hass: { attribute: false },
      _status: { state: true },
      _statusError: { state: true },
      _mode: { state: true },
      _homeId: { state: true },
      _targets: { state: true },
      _engineId: { state: true },
      _language: { state: true },
      _message: { state: true },
      _phase: { state: true },
      _previewUrl: { state: true },
      _busy: { state: true },
      _notice: { state: true },
      _errorKey: { state: true },
      _serverError: { state: true },
      _failures: { state: true },
    };
  }

  static get styles() {
    return [css`
      :host { display: block; color: var(--primary-text-color); }
      .panel { padding: 4px var(--sberhome-mobile-padding, 16px) 16px; max-width: 880px; }
      .layout { display: grid; grid-template-columns: minmax(210px, 2fr) minmax(0, 3fr); gap: 12px; align-items: start; }
      .card {
        background: var(--ha-card-background, var(--card-background-color, white));
        border: var(--ha-card-border-width, 1px) solid var(--ha-card-border-color, var(--divider-color, #ccc));
        border-radius: var(--ha-card-border-radius, 12px);
        padding: 16px;
        min-width: 0;
      }
      h2 { font-size: 16px; font-weight: 600; margin: 0 0 12px; }
      p { margin: 0; }
      label, legend { font-weight: 500; }
      .field { display: grid; gap: 5px; min-width: 0; }
      .stack { display: grid; gap: 12px; }
      .settings { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(150px, 100%), 1fr)); gap: 12px; }
      fieldset { border: 0; margin: 0; min-width: 0; padding: 0; }
      legend { margin-bottom: 4px; padding: 0; }
      .speaker { display: flex; align-items: baseline; gap: 8px; padding-block: 4px; min-height: 28px; font-weight: 400; }
      .speaker span { overflow-wrap: anywhere; }
      input[type="checkbox"] { accent-color: var(--primary-color, #0276a8); margin: 0; }
      select, textarea {
        box-sizing: border-box;
        width: 100%;
        min-width: 0;
        min-height: 40px;
        border: 1px solid var(--divider-color, #ccc);
        border-radius: 6px;
        padding: 8px 10px;
        background: var(--primary-background-color, #f7f7f7);
        color: inherit;
      }
      select, textarea, button, input { font: inherit; }
      textarea { resize: vertical; }
      button {
        min-height: 40px;
        padding: 6px 12px;
        border: 1px solid var(--divider-color, #ccc);
        border-radius: 8px;
        background: transparent;
        color: inherit;
        cursor: pointer;
      }
      button[aria-pressed="true"] { color: var(--primary-color, #0276a8); border-color: currentColor; }
      button.primary {
        background: var(--primary-color, #0276a8);
        border-color: transparent;
        color: var(--text-primary-color, white);
        font-weight: 600;
      }
      button:disabled, select:disabled, input:disabled { opacity: .55; cursor: default; }
      :where(button, select, textarea, input, summary, audio):focus-visible {
        outline: 2px solid var(--primary-color, #0276a8);
        outline-offset: 3px;
      }
      .actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
      .muted { color: var(--secondary-text-color, #555); font-size: 13px; }
      .error { color: var(--error-color, #b71c1c); overflow-wrap: anywhere; }
      .error ul { margin-block: 4px 0; padding-inline-start: 20px; }
      .recording { color: var(--error-color, #b71c1c); }
      audio { max-width: 100%; width: 100%; }
      summary { cursor: pointer; }
      pre {
        margin: 6px 0 0;
        border-radius: 6px;
        padding: 10px;
        background: var(--primary-background-color, #f7f7f7);
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      @media (max-width: 620px) { .layout { grid-template-columns: minmax(0, 1fr); } }
    `, mobileBase];
  }

  constructor() {
    super();
    this._generation = 0;
    this._recorder = new VoiceRecording((change) => this._recordingChanged(change));
    this._reset();
  }

  connectedCallback() {
    super.connectedCallback();
    this._loadStatus();
  }

  updated(changed) {
    if (changed.has("hass")) this._loadStatus();
  }

  disconnectedCallback() {
    this._generation++;
    this._recorder.discard();
    this._reset();
    super.disconnectedCallback();
  }

  _reset() {
    this._statusStarted = false;
    this._status = null;
    this._statusError = "";
    this._mode = "text";
    this._homeId = "";
    this._targets = [];
    this._engineId = "";
    this._language = "";
    this._message = "";
    this._phase = "idle";
    this._busy = false;
    this._clearFeedback();
    this._clearAudio();
  }

  async _loadStatus() {
    if (!this.isConnected || !this.hass || this._statusStarted) return;
    this._statusStarted = true;
    const generation = this._generation;
    try {
      const status = await this.hass.callWS({ type: "sberhome/voice/status" });
      if (generation !== this._generation) return;
      this._status = status;
      const engine = this._engines.find((entry) => entry.id === status.default_tts_engine) ?? this._engines[0];
      this._engineId = engine?.id ?? "";
      this._language = engine?.default_language ?? "";
    } catch (error) {
      const message = await this._backendError(error, "voice.status_error");
      if (generation === this._generation) this._statusError = message;
    }
  }

  get _limits() { return { ...DEFAULT_LIMITS, ...this._status?.limits }; }
  get _homes() { return this._status?.homes ?? []; }
  get _speakers() { return this._homes.find((home) => home.home_id === this._homeId)?.speakers ?? []; }
  get _engines() { return this._status?.tts_engines?.filter((engine) => engine.available) ?? []; }
  get _engine() { return this._engines.find((engine) => engine.id === this._engineId); }
  get _textLength() { return Array.from(this._message.trim()).length; }
  get _textReady() { return this._engine && this._textLength > 0 && this._textLength <= this._limits.max_message_length; }
  get _ready() {
    return this._homeId && this._targets.length > 0 && !this._busy &&
      (this._mode === "text" ? this._textReady : this._phase === "idle" && this._audio);
  }

  _changeHome(id) {
    this._homeId = id;
    this._targets = [];
    this._clearFeedback();
  }

  _toggleSpeaker(speaker, checked) {
    if (this._busy || !speakerAvailable(speaker)) return;
    if (checked && this._targets.length >= this._limits.max_targets) return;
    this._targets = checked
      ? [...this._targets, speaker.id]
      : this._targets.filter((id) => id !== speaker.id);
    this._clearFeedback();
  }

  _changeEngine(id) {
    this._engineId = id;
    this._language = this._engine?.default_language ?? "";
    this._clearFeedback();
  }

  _changeMode(mode) {
    if (mode === this._mode || this._busy) return;
    this._recorder.discard();
    this._phase = "idle";
    this._clearAudio();
    this._clearFeedback();
    this._mode = mode;
  }

  _clearFeedback() {
    this._notice = null;
    this._errorKey = "";
    this._serverError = "";
    this._failures = [];
  }

  _clearAudio() {
    if (this._previewUrl) URL.revokeObjectURL(this._previewUrl);
    this._previewUrl = "";
    this._audio = null;
  }

  _setAudio(blob) {
    this._clearAudio();
    if (!blob.size) {
      this._errorKey = "voice.audio_empty";
    } else if (blob.size > this._limits.max_audio_bytes) {
      this._errorKey = "voice.audio_too_large";
    } else {
      this._audio = blob;
      this._previewUrl = URL.createObjectURL(blob);
    }
  }

  _recordingChanged({ phase, blob, error }) {
    this._phase = phase;
    if (error) this._errorKey = error;
    if (blob) this._setAudio(blob);
  }

  _record() {
    if (this._phase === "recording") {
      this._recorder.stop();
    } else if (this._phase === "idle" && canRecordVoice() && !this._busy) {
      this._clearFeedback();
      this._clearAudio();
      this._recorder.start(this._limits.record_seconds, this._limits.max_audio_bytes);
    }
  }

  _upload(input) {
    const file = input.files[0];
    input.value = "";
    if (!file || this._busy || this._phase !== "idle") return;
    this._clearFeedback();
    this._setAudio(file);
  }

  get _textData() {
    return {
      message: this._message.trim(),
      tts_entity_id: this._engineId,
      ...(this._language && { language: this._language }),
    };
  }

  _automationYaml() {
    return [
      "- action: sberhome.voice_send",
      "  data:",
      "    device_ids:",
      ...this._targets.map((id) => `      - ${yamlString(id)}`),
      ...Object.entries(this._textData).map(([field, value]) => `    ${field}: ${yamlString(value)}`),
    ].join("\n");
  }

  async _backendError(error, fallbackKey) {
    if (error?.translation_domain === "sberhome" && SAFE_ERRORS.has(error.translation_key)) {
      const key = error.translation_key;
      // Pass only the trusted translation key and a localized fallback, never server text.
      return backendErrorMessage(this.hass, {
        translation_domain: "sberhome", translation_key: key, message: this.t(`voice.error.${key}`),
      });
    }
    return this.t(fallbackKey);
  }

  async _send() {
    if (!this._ready) return;
    const generation = this._generation;
    const audio = this._mode === "audio" ? this._audio : null;
    const request = {
      type: audio ? "sberhome/voice/send_audio" : "sberhome/voice/send_text",
      home_id: this._homeId,
      device_ids: this._targets,
      ...(audio ? {} : this._textData),
    };
    this._busy = true;
    this._clearFeedback();
    try {
      if (audio) {
        request.audio_base64 = await audioBase64(audio);
        if (generation !== this._generation) return;
        if (audio.type) request.mime_type = audio.type;
      }
      const response = await this.hass.callWS(request);
      if (generation !== this._generation) return;
      this._showResults(response, request.device_ids);
    } catch (error) {
      if (generation !== this._generation) return;
      const message = await this._backendError(error, "voice.send_error");
      if (generation === this._generation) this._serverError = message;
    } finally {
      if (generation === this._generation) this._busy = false;
    }
  }

  _showResults(response, targets) {
    const results = new Map((response?.results ?? []).map((item) => [item.device_id, item]));
    this._failures = targets.filter((id) => !results.get(id)?.ok).map((id) => ({
      name: speakerLabel(this.hass, this._speakers.find((speaker) => speaker.id === id)) ?? id,
      key: SAFE_ERRORS.has(results.get(id)?.error) ? `voice.error.${results.get(id).error}` : "voice.delivery_error",
    }));
    const delivered = targets.length - this._failures.length;
    if (response?.ok && delivered === targets.length) {
      this._notice = { key: "voice.delivered" };
      this._clearAudio();
    } else if (delivered) {
      this._notice = { key: "voice.partially_delivered", vars: { delivered, total: targets.length } };
    }
  }

  _renderTargets() {
    return html`
      <section class="card" aria-labelledby="voice-recipients">
        <h2 id="voice-recipients">${this.t("voice.recipients")}</h2>
        <div class="stack">
          <label class="field">
            ${this.t("voice.home")}
            <select ?disabled=${this._busy || !this._homes.length}
              @change=${(event) => this._changeHome(event.target.value)}>
              <option value="" .selected=${!this._homeId}>${this.t("voice.choose_home")}</option>
              ${this._homes.map((home) => html`<option value=${home.home_id}
                .selected=${home.home_id === this._homeId}>${home.name}</option>`)}
            </select>
          </label>
          ${!this._homes.length ? html`<p class="muted">${this.t("voice.no_homes")}</p>` : nothing}
          ${this._homeId ? this._renderSpeakers() : nothing}
        </div>
      </section>
    `;
  }

  _renderSpeakers() {
    if (!this._speakers.length) return html`<p class="muted">${this.t("voice.no_speakers")}</p>`;
    const atLimit = this._targets.length >= this._limits.max_targets;
    return html`
      <fieldset ?disabled=${this._busy}>
        <legend>${this.t("voice.speakers")}</legend>
        ${this._speakers.map((speaker) => {
          const checked = this._targets.includes(speaker.id);
          const available = speakerAvailable(speaker);
          return html`<label class="speaker">
            <input type="checkbox" .checked=${checked} ?disabled=${!available || (atLimit && !checked)}
              @change=${(event) => this._toggleSpeaker(speaker, event.target.checked)}>
            <span>${speakerLabel(this.hass, speaker)}${available ? nothing : html`
              <small class="muted">(${this.t(speaker.online === false ? "voice.speaker_offline" : "voice.speaker_unavailable")})</small>
            `}</span>
          </label>`;
        })}
        ${atLimit ? html`<p class="muted">${this.t("voice.target_limit", { count: this._limits.max_targets })}</p>` : nothing}
      </fieldset>
    `;
  }

  _renderText() {
    const defaultLanguage = this._engine?.default_language;
    const languages = new Set([...(this._engine?.languages ?? []), ...(defaultLanguage ? [defaultLanguage] : [])]);
    return html`
      ${this._engines.length ? html`
        <div class="settings">
          <label class="field">
            ${this.t("voice.engine")}
            <select ?disabled=${this._busy} @change=${(event) => this._changeEngine(event.target.value)}>
              ${this._engines.map((engine) => html`<option value=${engine.id}
                .selected=${engine.id === this._engineId}>${engine.name}</option>`)}
            </select>
          </label>
          ${languages.size ? html`<label class="field">
            ${this.t("voice.language")}
            <select ?disabled=${this._busy}
              @change=${(event) => { this._language = event.target.value; this._clearFeedback(); }}>
              ${defaultLanguage ? nothing : html`<option value="" .selected=${!this._language}>
                ${this.t("voice.engine_default_language")}
              </option>`}
              ${Array.from(languages, (language) => html`<option value=${language}
                .selected=${language === this._language}>${language}</option>`)}
            </select>
          </label>` : nothing}
        </div>
      ` : html`<p class="muted">${this.t("voice.no_engines")}</p>`}
      <label class="field">
        ${this.t("voice.command_text")}
        <textarea rows="3" .value=${this._message} ?disabled=${this._busy || !this._engine}
          aria-describedby="voice-message-limit"
          @input=${(event) => { this._message = event.target.value; this._clearFeedback(); }}></textarea>
      </label>
      <p id="voice-message-limit" class=${this._textLength > this._limits.max_message_length ? "error" : "muted"}>
        ${this.t("voice.message_limit", { count: this._limits.max_message_length })}
      </p>
    `;
  }

  _renderAudio() {
    const microphone = canRecordVoice();
    const inactive = this._phase === "idle";
    return html`
      <div class="actions">
        <button type="button" @click=${this._record}
          ?disabled=${this._busy || !microphone || this._phase === "requesting" || this._phase === "stopping"}>
          ${this.t(this._phase === "recording" ? "voice.stop_recording" : "voice.start_recording")}
        </button>
        ${inactive ? nothing : html`<span role="status" class=${this._phase === "recording" ? "recording" : "muted"}>
          ${this.t(`voice.phase.${this._phase}`)}
        </span>`}
      </div>
      <p class="muted">${this.t("voice.record_limit", { seconds: this._limits.record_seconds })}</p>
      ${microphone ? nothing : html`<p class="muted">${this.t(isSecureContext ? "voice.microphone_unavailable" : "voice.secure_context")}</p>`}
      <div class="field">
        <div class="actions">
          <button type="button" ?disabled=${this._busy || !inactive} aria-describedby="voice-audio-limit"
            @click=${() => this.renderRoot.querySelector("#voice-upload").click()}>${this.t("voice.upload")}</button>
          <input id="voice-upload" hidden type="file" accept="audio/*" aria-label=${this.t("voice.upload")}
            ?disabled=${this._busy || !inactive} @change=${(event) => this._upload(event.target)}>
        </div>
        <small id="voice-audio-limit" class="muted">${this.t("voice.file_limit", { size: this._limits.max_audio_bytes / 1048576 })}</small>
      </div>
      ${this._previewUrl ? html`
        <div class="field">
          <span>${this.t("voice.preview")}</span>
          <audio controls preload="metadata" src=${this._previewUrl} aria-label=${this.t("voice.preview")}></audio>
          <div class="actions"><button type="button" ?disabled=${this._busy}
            @click=${() => { this._clearAudio(); this._clearFeedback(); }}>${this.t("voice.clear_audio")}</button></div>
        </div>
      ` : nothing}
    `;
  }

  _renderFeedback() {
    return html`
      <div role="status" ?hidden=${!this._notice}>
        ${this._notice ? this.t(this._notice.key, this._notice.vars) : nothing}
      </div>
      <div class="error" role="alert" ?hidden=${!this._serverError && !this._errorKey && !this._failures.length}>
        ${this._serverError || (this._errorKey ? this.t(this._errorKey, { size: this._limits.max_audio_bytes / 1048576 }) : nothing)}
        ${this._failures.length ? html`<ul>${this._failures.map((failure) => html`
          <li>${this.t("voice.speaker_error", { name: failure.name, error: this.t(failure.key) })}</li>
        `)}</ul>` : nothing}
      </div>
    `;
  }

  render() {
    if (this._statusError) return html`<p class="panel error" role="alert">${this._statusError}</p>`;
    if (!this._status) return html`<p class="panel muted" role="status">${this.t("voice.loading")}</p>`;
    if (!this._status.loaded) return html`<p class="panel muted">${this.t("voice.not_loaded")}</p>`;
    return html`
      <div class="panel layout">
        ${this._renderTargets()}
        <section class="card" aria-labelledby="voice-compose">
          <h2 id="voice-compose">${this.t("voice.compose")}</h2>
          <div class="stack">
            <div class="actions" role="group" aria-label=${this.t("voice.source")}>
              ${["text", "audio"].map((mode) => html`<button type="button" aria-pressed=${this._mode === mode}
                ?disabled=${this._busy} @click=${() => this._changeMode(mode)}>${this.t(`voice.mode.${mode}`)}</button>`)}
            </div>
            ${this._mode === "text" ? this._renderText() : this._renderAudio()}
            <div class="actions"><button class="primary" type="button" ?disabled=${!this._ready} @click=${this._send}>
              ${this.t(this._busy ? "voice.sending" : "voice.send")}
            </button></div>
            ${this._renderFeedback()}
            ${this._mode === "text" && this._homeId && this._targets.length && this._textReady
              ? html`<details><summary>${this.t("voice.automation")}</summary><pre>${this._automationYaml()}</pre></details>`
              : nothing}
          </div>
        </section>
      </div>
    `;
  }
}

customElements.define("sberhome-voice-view", SberhomeVoiceView);
