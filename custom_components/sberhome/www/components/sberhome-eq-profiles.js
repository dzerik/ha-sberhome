/** Named, browser-local backups of the personal (not necessarily active) EQ curve. */
import { LitElement, html, css } from "../lit-base.js";
import { panelBase } from "../panel-ui.js";

const { deviceLabels } = await import(`../i18n/device-tools.js${new URL(import.meta.url).search}`);

class SberHomeEqProfiles extends LitElement {
  static properties = {
    hass: { attribute: false }, serial: { attribute: false },
    preset: { attribute: false }, bands: { attribute: false }, disabled: { type: Boolean },
    _profiles: { state: true }, _name: { state: true }, _notice: { state: true },
    _pending: { state: true }, _busy: { state: true },
  };

  get _key() {
    return "sberhome.eq.v1." + JSON.stringify([this.hass?.user?.id, this.serial, this.preset?.eq_group]);
  }

  get _curve() {
    return {
      frequencies: this.bands.map(b => b.eq_frequency ?? null),
      levels: this.preset.eq_user_bands ?? this.bands.map(b => b.state),
    };
  }

  willUpdate() {
    if (this._key === this._loadedKey) return;
    this._loadedKey = this._key;
    this._pending = null;
    this._busy = false;
    this._name = "";
    this._notice = "";
    this._profiles = [];
    this._read();
  }

  _read() {
    try {
      const profiles = JSON.parse(localStorage.getItem(this._key) ?? "[]");
      if (!Array.isArray(profiles) || !profiles.every(p => typeof p?.name === "string" &&
          Array.isArray(p.frequencies) && Array.isArray(p.levels) && p.levels.every(Number.isFinite))) {
        throw new Error();
      }
      this._profiles = profiles;
      return true;
    } catch {
      this._notice = "storageError";
      return false;
    }
  }

  _write(profiles, notice) {
    try {
      localStorage.setItem(this._key, JSON.stringify(profiles));
      this._profiles = profiles;
      this._notice = notice;
      this._name = "";
    } catch {
      this._notice = "storageError";
    }
  }

  _compatible(profile) {
    return profile.levels.length === this.bands.length &&
      JSON.stringify(profile.frequencies) === JSON.stringify(this._curve.frequencies) &&
      this.bands.every((b, i) => {
        const level = profile.levels[i];
        const ticks = (level - b.min) / b.step;
        return b.eq_band_index === i && b.eq_group === this.preset.eq_group &&
          Number.isFinite(level) && Number.isFinite(b.min) && Number.isFinite(b.max) &&
          b.step > 0 && level >= b.min && level <= b.max &&
          Math.abs(Math.round(ticks) - ticks) < 1e-7;
      });
  }

  _save(event) {
    event.preventDefault();
    const name = this._name.trim();
    if (!name || this.disabled || this._busy || !this._read()) return;
    if (!this._compatible(this._curve)) {
      this._notice = "invalid";
      return;
    }
    if (this._profiles.some(p => p.name === name)) {
      this._notice = "duplicate";
      return;
    }
    this._write([...this._profiles, { name, ...this._curve }], "stored");
  }

  async _apply() {
    if (this._busy || this.disabled || !this._pending) return;
    const { profile, action, expected } = this._pending;
    const key = this._key;
    this._pending = null;
    if (action === "remove") {
      if (this._read()) {
        this._write(this._profiles.filter(p => JSON.stringify(p) !== JSON.stringify(profile)), "done");
      }
      return;
    }
    if (!this._compatible(profile) || JSON.stringify(this._curve.levels) !== JSON.stringify(expected)) {
      this._notice = "changed";
      return;
    }
    this._busy = true;
    try {
      await this.hass.callWS({
        type: "sberhome/staros/restore_equalizer",
        serial: this.serial, group: this.preset.eq_group,
        frequencies: profile.frequencies, levels: profile.levels, expected,
      });
      if (this._key !== key) return;
      this._notice = "done";
      this.dispatchEvent(new CustomEvent("eq-restored"));
    } catch (error) {
      if (this._key === key) this._notice = error?.code === "invalid_curve" ? "changed" : "failed";
    } finally {
      if (this._key === key) this._busy = false;
    }
  }

  render() {
    const t = deviceLabels(this.hass);
    const locked = this._busy || this.disabled;
    const format = levels => levels.join(" · ") + " dB";
    return html`<details>
      <summary>${t.profiles} (${this._profiles.length})</summary>
      <p>${t.local}</p>
      <div>${t.manual} · ${format(this._curve.levels)}</div>
      <form @submit=${this._save}>
        <input class="sh-field" maxlength="48" aria-label=${t.profileName} placeholder=${t.profileName}
          .value=${this._name} @input=${e => { this._name = e.target.value; this._notice = ""; }}>
        <button class="sh-action" ?disabled=${locked || !this._name.trim()}>${t.save}</button>
      </form>
      ${this._profiles.map(profile => html`<div class="profile">
        <div><strong>${profile.name}</strong><br>${format(profile.levels)}</div>
        ${this._pending?.profile === profile ? html`
          <div class="ask">${this._pending.action === "restore" ? t.replace : t.remove + "?"}</div>
          <button class="sh-action" @click=${() => { this._pending = null; }}>${t.cancel}</button>
          <button class="sh-action primary" ?disabled=${locked} @click=${this._apply}>${t.apply}</button>
        ` : ["restore", "remove"].map(action => html`
          <button class="sh-action" aria-label=${t[action] + " · " + profile.name}
            ?disabled=${locked || (action === "restore" && !this._compatible(profile))}
            @click=${() => {
              this._notice = "";
              this._pending = { profile, action, expected: this._curve.levels };
            }}>${t[action]}</button>`)}
        ${!this._compatible(profile) ? html`<p>${t.invalid}</p>` : ""}
      </div>`)}
      <div role="status">${this._notice ? t[this._notice] : ""}</div>
    </details>`;
  }

  static styles = [panelBase, css`
    :host { display: block; margin-top: 12px; }
    summary { font-weight: 500; color: var(--sh-accent); padding: 10px 0; }
    p { margin: 0 0 8px; color: var(--sh-muted); }
    form, .profile { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 10px 0; }
    input, .profile div { flex: 1 1 150px; overflow-wrap: anywhere; }
    .profile .ask { flex-basis: 100%; }
    .profile { border-top: 1px solid var(--sh-line); }
  `];
}

if (!customElements.get("sberhome-eq-profiles")) {
  customElements.define("sberhome-eq-profiles", SberHomeEqProfiles);
}
