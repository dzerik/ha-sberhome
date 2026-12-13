"""Audio beta controls keep standard HA navigation and safe request handling."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1] / "custom_components" / "sberhome"
LANGS = ("en", "ru", "be", "kk", "uz")
ERRORS = (
    "disabled",
    "auth_required",
    "unavailable",
    "unsupported_model",
    "codec_unavailable",
    "certificate_mismatch",
    "invalid_source",
    "playback_failed",
)


@pytest.mark.parametrize("language", ("strings", *LANGS))
def test_audio_entities_and_errors_are_localized(language: str) -> None:
    """Missing names/errors must never leak untranslated keys in native HA controls."""
    path = BASE / ("strings.json" if language == "strings" else f"translations/{language}.json")
    content = json.loads(path.read_text(encoding="utf-8"))
    for domain, key in (
        ("media_player", "audio_output"),
        ("switch", "audio_output_enabled"),
        ("button", "audio_test"),
        ("sensor", "audio_status"),
    ):
        assert content["entity"][domain][key]["name"].strip()
    for error in ERRORS:
        assert content["exceptions"][f"audio_{error}"]["message"].strip()
    states = content["entity"]["sensor"]["audio_status"]["state"]
    for state in ("disabled", "idle", "buffering", "playing", "error"):
        assert states[state].strip()


def _prepare_speaker_script(tmp_path: Path) -> None:
    """Run the actual handlers with only the DOM rendering boundary replaced."""
    (tmp_path / "components").mkdir()
    (tmp_path / "i18n").mkdir()
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    shutil.copyfile(
        BASE / "www/components/sberhome-speaker-settings.js", tmp_path / "components/speaker.js"
    )
    shutil.copyfile(
        BASE / "www/components/sberhome-eq-profiles.js",
        tmp_path / "components/sberhome-eq-profiles.js",
    )
    shutil.copyfile(BASE / "www/panel-ui.js", tmp_path / "panel-ui.js")
    for name in ("index.js", "dicts.js", "device-tools.js"):
        shutil.copyfile(BASE / "www/i18n" / name, tmp_path / "i18n" / name)
    (tmp_path / "lit-base.js").write_text(
        "export class LitElement { connectedCallback() {} disconnectedCallback() {} dispatchEvent(e) { this.event = e; } }\n"
        "export const html = (strings, ...values) => ({strings, values});\nexport const css = html;\n",
        encoding="utf-8",
    )
    (tmp_path / "mobile-css.js").write_text("export const mobileBase = '';", encoding="utf-8")


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_audio_controls_handle_errors_lifecycle_and_native_navigation(tmp_path: Path) -> None:
    """A failed enable cannot change state; stale results cannot target another speaker."""
    _prepare_speaker_script(tmp_path)
    driver = tmp_path / "test.js"
    driver.write_text(
        """
import assert from 'node:assert/strict';
globalThis.customElements = {define() {}, get() {}};
globalThis.CustomEvent = class {constructor(type, options) {this.type = type; Object.assign(this, options);}};
const { SberhomeSpeakerSettings } = await import('./components/speaker.js');
const { DICTS } = await import('./i18n/dicts.js');
const audioKeys = Object.keys(DICTS.en).filter(k => k.startsWith('audio.'));
assert.ok(audioKeys.length > 10);
for (const lang of ['ru', 'be', 'kk', 'uz']) {
  for (const key of audioKeys) assert.ok(DICTS[lang][key], `${lang}.${key}`);
}
const device = {serial: 'speaker-one', enabled: false, available: false, state: 'disabled',
  error: null, error_message: null, entity_id: 'media_player.speaker_audio',
  model_supported: true, auth_available: true};
const panel = new SberhomeSpeakerSettings();
panel.serial = device.serial;
const requests = [];
panel.hass = {language: 'en', callWS: async request => {
  requests.push(request);
  if (request.type === 'sberhome/audio/configure') throw {code: 'audio_unavailable'};
  return request.type === 'sberhome/staros/list' ? {speaker_present: false} : {devices: [device]};
}};
panel.connectedCallback();
await new Promise(resolve => setImmediate(resolve));
assert.equal(panel._audioData[0].enabled, false);
assert.equal(requests.filter(r => r.type === 'sberhome/audio/test').length, 0);
await panel._testAudio(device);
assert.equal(requests.filter(r => r.type === 'sberhome/audio/test').length, 0);
await panel._testAudio({...device, enabled: true, available: false});
assert.equal(requests.filter(r => r.type === 'sberhome/audio/test').length, 0);
await panel._configureAudio(device);
assert.equal(panel._audioData[0].enabled, false);
assert.ok(panel._audioError);
assert.equal(panel._audioBusy, false);
panel._openAudioPlayer(device);
assert.equal(panel.event.type, 'hass-more-info');
assert.deepEqual(panel.event.detail, {entityId: 'media_player.speaker_audio'});
assert.equal(panel.event.bubbles, true);
assert.equal(panel.event.composed, true);
// Test errors remain visible after a successful status refresh.
const ready = {...device, enabled: true, available: true, state: 'idle'};
panel.hass.callWS = async request => {
  if (request.type === 'sberhome/audio/test') throw {code: 'audio_playback_failed'};
  return {devices: [ready]};
};
await panel._testAudio(ready);
assert.equal(panel._audioError, panel.t('audio.playback_failed'));
// Duplicate test/enable and manual refresh cannot supersede an in-flight action.
let resolveTest;
let tests = 0;
panel.hass.callWS = async request => {
  if (request.type === 'sberhome/audio/test') {
    tests++;
    return new Promise(resolve => {resolveTest = resolve;});
  }
  return {devices: [ready]};
};
const testing = panel._testAudio(ready);
await panel._testAudio(ready);
await panel._loadAudio();
assert.equal(tests, 1);
resolveTest({success: true});
await testing;
assert.equal(panel._audioBusy, false);
assert.ok(panel._audioNotice);
const resolvers = [];
panel.hass.callWS = request => {
  requests.push(request);
  return new Promise(resolve => {resolvers.push(resolve);});
};
const pending = panel._loadAudio();
panel.serial = 'speaker-two';
panel.updated(new Map([['serial', 'speaker-one']]));
resolvers[0]({devices: [ready]});
await pending;
assert.equal(panel._audioData.length, 0);
panel.disconnectedCallback();
resolvers[1]({devices: [{...device, serial: 'speaker-two', enabled: true}]});
await new Promise(resolve => setImmediate(resolve));
assert.equal(panel._audioData.length, 0);
assert.equal(requests.filter(r => r.type === 'sberhome/audio/test').length, 0);
// Unsupported endpoints remain separate from working cloud settings.
panel.hass.callWS = async () => {throw {code: 'unknown_command', message: 'private details'};};
panel.connectedCallback();
await new Promise(resolve => setImmediate(resolve));
assert.ok(panel._audioError);
assert.ok(!panel._audioError.includes('private details'));
panel._data = {speaker_present: true, available: true, devices: [{serial: 'speaker-two'}],
  settings: {'speaker-two': [{name: 'Existing cloud setting', platform: 'switch', state: 'on'}]}};
panel._loading = false;
const text = value => {
  if (Array.isArray(value)) return value.map(text).join('');
  if (value?.strings) return value.strings.map((s, i) => s + text(value.values[i])).join('');
  return typeof value === 'string' ? value : '';
};
assert.ok(text(panel.render()).includes('Existing cloud setting'));
assert.ok(text(panel.render()).includes(panel.t('audio.request_failed')));
panel._audioData = [{...ready, state: 'buffering'}];
assert.ok(text(panel._renderAudioOutputs()).includes('Preparing audio…'));
panel._audioData = [{...device, model_supported: false}];
panel._audioError = '';
assert.equal(panel._renderAudioOutputs(), '');
panel.disconnectedCallback();
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [shutil.which("node"), str(driver)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_audio_panel_refreshes_only_meaningful_ha_states(tmp_path: Path) -> None:
    """Native controls and EOF update status without polling or stale refresh bursts."""
    _prepare_speaker_script(tmp_path)
    driver = tmp_path / "states.js"
    driver.write_text(
        """
import assert from 'node:assert/strict';
globalThis.customElements = {define() {}, get() {}};
const { SberhomeSpeakerSettings } = await import('./components/speaker.js');
const flush = () => new Promise(resolve => setImmediate(resolve));
const player = 'media_player.renamed_audio';
const toggle = 'switch.user_named_output';
const diagnostic = 'sensor.user_named_status';
const entity = (entity_id, translation_key, device_id = 'ha-one') =>
  ({entity_id, device_id, platform: 'sberhome', translation_key});
const registry = {
  [player]: entity(player, 'audio_output'),
  [toggle]: entity(toggle, 'audio_output_enabled'),
  [diagnostic]: entity(diagnostic, 'audio_status'),
  'switch.other_speaker': entity('switch.other_speaker', 'audio_output_enabled', 'ha-two'),
  'switch.cloud_setting': entity('switch.cloud_setting', 'staros_child_lock'),
};
let state = {serial: 'speaker-one', enabled: true, available: true, state: 'playing',
  error: null, error_message: null, entity_id: player, model_supported: true, auth_available: true};
let calls = 0;
let delayed = null;
const panel = new SberhomeSpeakerSettings();
panel.serial = 'speaker-one';
panel.hass = {language: 'en', entities: registry,
  devices: {'ha-one': {identifiers: [['sberhome', 'speaker-one']]},
    'ha-two': {identifiers: [['sberhome', 'speaker-two']]}},
  states: {[player]: {state: 'playing', attributes: {media_position: 1}},
    [toggle]: {state: 'on', attributes: {}}, [diagnostic]: {state: 'playing', attributes: {error_code: null}}},
  callWS: async request => {
    if (request.type === 'sberhome/staros/list') return {speaker_present: false};
    assert.equal(request.type, 'sberhome/audio/status');
    calls++;
    if (delayed) return new Promise(resolve => delayed.push(resolve));
    return {devices: [{...state}]};
  }};
const change = states => {
  const previous = panel.hass;
  panel.hass = {...previous, states: {...previous.states, ...states}};
  panel.updated(new Map([['hass', previous]]));
};
panel.connectedCallback();
await flush();
const initial = calls;
change({'sensor.temperature': {state: '25'}});
change({[player]: {state: 'playing', attributes: {media_position: 99}, last_updated: 'new'}});
change({'switch.cloud_setting': {state: 'on'}, 'switch.other_speaker': {state: 'on'}});
await flush();
assert.equal(calls, initial, 'irrelevant HA updates must not refresh audio');
// EOF from standard HA player refreshes the status shown by the panel.
state = {...state, state: 'idle'};
change({[player]: {state: 'idle', attributes: {}}, [diagnostic]: {state: 'idle', attributes: {}}});
await flush();
assert.equal(calls, initial + 1);
assert.equal(panel._audioData[0].state, 'idle');
panel.updated(new Map([['_audioData', []]]));
await flush();
assert.equal(calls, initial + 1, 'status rendering must not cause another status request');
// A diagnostic error attribute can change without its state string changing.
state = {...state, error: 'audio_unavailable'};
change({[diagnostic]: {state: 'idle', attributes: {error_code: 'audio_unavailable'}}});
await flush();
assert.equal(panel._audioData[0].error, 'audio_unavailable');
// Coalesce a burst while a response is in flight; never publish its stale snapshot.
delayed = [];
state = {...state, error: null, state: 'playing'};
change({[player]: {state: 'playing', attributes: {}}});
assert.equal(delayed.length, 1);
change({[player]: {state: 'idle', attributes: {}}});
state = {...state, enabled: false, available: false, state: 'idle'};
change({[toggle]: {state: 'off', attributes: {}}});
assert.equal(delayed.length, 1);
delayed[0]({devices: [{...state, enabled: true, available: true, state: 'playing'}]});
await flush();
assert.equal(panel._audioData[0].state, 'idle');
assert.equal(delayed.length, 2, 'one follow-up refresh should cover the burst');
delayed[1]({devices: [{...state}]});
await flush();
assert.equal(panel._audioData[0].enabled, false);
assert.equal(panel._audioLoading, false);
assert.equal(delayed.length, 2);
// A native first enable is visible even before status supplies a player entity_id.
delayed = null;
panel._audioData = [{...state, entity_id: null}];
state = {...state, enabled: true, available: true};
change({[toggle]: {state: 'on', attributes: {}}});
await flush();
assert.equal(panel._audioData[0].enabled, true);
// Native changes during a panel action survive a stale configure acknowledgement.
let resolveConfigure;
const statusRequest = panel.hass.callWS;
panel.hass = {...panel.hass, callWS: request => request.type === 'sberhome/audio/configure'
  ? new Promise(resolve => {resolveConfigure = resolve;}) : statusRequest(request)};
const configuring = panel._configureAudio(state);
const beforeActionRefresh = calls;
state = {...state, enabled: false, available: false};
change({[toggle]: {state: 'off', attributes: {}}});
assert.equal(calls, beforeActionRefresh);
resolveConfigure({devices: [{...state, enabled: true, available: true}]});
await configuring;
assert.equal(calls, beforeActionRefresh + 1);
assert.equal(panel._audioData[0].enabled, false);
assert.equal(panel._audioBusy, false);
// An entity removal invalidates an in-flight status; disconnect cancels its follow-up.
delayed = [];
change({[player]: {state: 'playing', attributes: {}}});
const previous = panel.hass;
panel.hass = {...previous, states: {...previous.states}};
delete panel.hass.states[player];
panel.updated(new Map([['hass', previous]]));
panel.disconnectedCallback();
const beforeDisconnect = panel._audioData;
delayed[0]({devices: [{...state, state: 'playing'}]});
await flush();
assert.equal(panel._audioData, beforeDisconnect);
assert.equal(delayed.length, 1);
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [shutil.which("node"), str(driver)], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
