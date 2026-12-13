const assert = require("node:assert/strict");
const { createReadStream } = require("node:fs");
const { stat } = require("node:fs/promises");
const { createServer } = require("node:http");
const { join, resolve, extname } = require("node:path");
const { after, before, test } = require("node:test");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const ROOT = resolve(__dirname, "../..");
const KITCHEN = "32f749fe-d153-4918-b1ef-22802f8c67a7";
const BEDROOM = "2e479bc5-317d-4500-9db4-328f5f5189e8";
let server;
let browser;
let url;

before(async () => {
  server = createServer(async (req, res) => {
    const path = new URL(req.url, "http://localhost").pathname;
    const file = join(ROOT, path);
    if (!path.startsWith("/custom_components/sberhome/www/") && path !== "/tests/frontend/voice-fixture.html") {
      res.writeHead(404).end();
      return;
    }
    try {
      if (!(await stat(file)).isFile()) throw new Error("Not a file");
      res.setHeader("Content-Type", extname(file) === ".js" ? "text/javascript" : "text/html");
      createReadStream(file).pipe(res);
    } catch {
      res.writeHead(404).end();
    }
  });
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  url = `http://127.0.0.1:${server.address().port}/tests/frontend/voice-fixture.html`;
  browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH,
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"],
  });
});

after(async () => {
  await browser?.close();
  server?.close();
});

async function openPanel(t, options = {}) {
  const page = await browser.newPage({ permissions: ["microphone"], ...options });
  t.after(() => page.close());
  page.setDefaultTimeout(2000);
  await page.goto(url);
  await page.locator("sberhome-automations-view").waitFor();
  return page;
}

const section = (page, name = "Voice commands") => page.getByRole("tab", { name, exact: true });
const chooseHome = (page, id = "home-one") => page.getByRole("combobox", { name: "Home", exact: true }).selectOption(id);
const chooseKitchen = (page) => page.getByRole("checkbox", { name: "Kitchen" }).check();
const send = (page) => page.getByRole("button", { name: "Send command", exact: true });
const audios = (page) => page.locator("sberhome-voice-view audio");
const sends = (page) => page.evaluate(() => calls.filter(({ type }) => /^sberhome\/voice\/send_/.test(type)));
const callsOf = (page, name) => page.evaluate((type) => calls.filter((entry) => entry.type === type).length, name);

async function openVoice(page) {
  await section(page).click();
  await page.getByRole("combobox", { name: "Home", exact: true }).waitFor();
}

async function audioMode(page) {
  await page.getByRole("radio", { name: "Audio", exact: true }).check();
}

async function traceCapture(page, hold = false) {
  await page.evaluate((hold) => {
    window.getRealUserMedia ??= navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    window.capture = { calls: 0, streams: [] };
    navigator.mediaDevices.getUserMedia = async (constraints) => {
      capture.calls++;
      if (hold) await new Promise((resolve) => { capture.release = resolve; });
      const stream = await getRealUserMedia(constraints);
      capture.streams.push(stream);
      return stream;
    };
  }, hold);
}

const record = (page) => page.getByRole("button", { name: "Start recording", exact: true });

test("stereo pair onboarding uses real links and separate speech targets", async (t) => {
  const page = await openPanel(t, { viewport: { width: 390, height: 844 } });
  await page.evaluate(async () => {
    const root = "/custom_components/sberhome/www/components/";
    await import(root + "sberhome-device-modal.js?v=fixture");
    await import(root + "sberhome-device-picker.js?v=fixture");
    const members = [
      { device_id: "L", name: "Boom", channel: "left", entity_id: "media_player.left", loaded: true },
      { device_id: "R", name: "Boom", channel: "right" },
    ];
    window.rows = [
      { device_id: "P", category: "sber_stereo_pair", name: "Room pair", enabled: true,
        serial_number: "PAIR", room_name: "Kitchen", stereo: { status: "confirmed", members, ha_device_id: "registered" } },
      ...members.map((m) => ({ device_id: m.device_id, category: "sber_speaker", name: m.name,
        stereo: { channel: m.channel, parent_id: "P", parent_name: "Room pair" } })),
    ];
    window.picker = document.createElement("sberhome-device-picker");
    window.modal = document.createElement("sberhome-device-modal");
    window.soundCalls = [];
    picker.hass = modal.hass = {
      language: "en", areas: {},
      callService(...args) { soundCalls.push(args); },
      async callWS(request) {
        if (request.type === "sberhome/staros/list") {
          return {
            available: true, speaker_present: true,
            devices: [{ serial: "PAIR", product: "stereopair" }, { serial: "OTHER" }],
            settings: {
              PAIR: [
                { entity_id: "select.stereo", eq_group: "equalizer", eq_role: "preset",
                  state: "Ровный", options: ["Ровный", "Басы"] },
                ...[300, 500, 1400, 3900, 6500].map((eq_frequency, i) => ({
                  entity_id: "number.band_" + i, eq_group: "equalizer", eq_role: "band",
                  eq_band_index: i, eq_frequency, state: 0, min: -4, max: 4, step: 0.5,
                })),
              ],
              OTHER: [{ eq_group: "equalizer", eq_role: "preset", options: ["Чужая пара"] }],
            },
          };
        }
        return request.type === "sberhome/device_detail"
          ? rows.find((d) => d.device_id === request.device_id)
          : { devices: rows };
      },
    };
    picker.devices = rows;
    modal.deviceId = "P";
    document.body.append(picker, modal);
    voiceStatus.homes[0].speakers.slice(0, 2).forEach((speaker, index) => {
      Object.assign(speaker, { name: "Boom", pair_name: "Room pair", channel: members[index].channel });
    });
  });
  const modal = page.locator("sberhome-device-modal");
  await modal.getByText(/SBoom.*\+/).first().waitFor();
  const sound = modal.getByRole("tab", { name: "Sound", exact: true });
  assert.equal(await sound.count(), 1);
  await sound.click();
  const settings = modal.locator("sberhome-speaker-settings");
  assert.equal(await settings.evaluate((element) => element.serial), "PAIR");
  await settings.getByRole("button", { name: "Басы" }).click({ timeout: 3000 });
  assert.equal(await settings.getByText("Чужая пара").count(), 0);
  assert.deepEqual(await settings.locator(".eq-freq").allTextContents(), ["300", "500", "1.4k", "3.9k", "6.5k"]);
  assert.deepEqual(await page.evaluate(() => window.soundCalls), [
    ["select", "select_option", { entity_id: "select.stereo", option: "Басы" }],
  ]);
  await modal.getByRole("tab", { name: "Connection", exact: true }).click();
  assert.match(await page.locator("sberhome-device-picker .cell-cat").first().innerText(), /Stereo pair/);
  assert.equal(await modal.locator('a[href="/config/devices/device/registered"]').count(), 0);
  await page.evaluate(async () => {
    Object.assign(rows[0].stereo.members[1], { entity_id: "media_player.right", loaded: true });
    Object.assign(rows[0].stereo, { player_entity_id: "media_player.stereo", player_disabled: true, player_device_id: "local" });
    await modal._load();
  });
  await modal.locator('a[href="/config/devices/device/local"]').waitFor();
  await page.evaluate(() => {
    const original = modal.hass.callWS;
    modal.hass = { ...modal.hass, async callWS(request) {
      if (request.type === "sberhome/toggle_device") {
        return new Promise((resolve) => { window.completeToggle = resolve; });
      }
      if (request.type === "sberhome/set_device_area") window.areaChange = request;
      return original(request);
    }};
    modal._selectedAreaId = "livingroom";
    window.connecting = modal._connect();
  });
  assert.equal(await modal.getByRole("button", { name: /Right.*Boom/ }).isDisabled(), true);
  const area = await page.evaluate(async () => {
    modal._selectedAreaId = "bedroom";
    completeToggle({});
    await connecting;
    return areaChange;
  });
  assert.equal(area.device_id, "P");
  assert.equal(area.area_id, "livingroom");
  await modal.getByRole("button", { name: /Right.*Boom/ }).click();
  await modal.getByRole("button", { name: /Room pair/ }).waitFor();
  await page.evaluate(() => modal.remove());
  await openVoice(page);
  await chooseHome(page);
  await page.getByRole("checkbox", { name: /Boom.*Left.*Room pair/ }).check();
  assert.equal(await page.getByRole("checkbox", { name: /Boom.*Right.*Room pair/ }).isChecked(), false);
});
const stop = (page) => page.getByRole("button", { name: "Stop recording", exact: true });

async function assertTrackStopped(page) {
  await page.waitForFunction(() => capture.streams.length && capture.streams.every((stream) =>
    stream.getTracks().every((track) => track.readyState === "ended")));
}

async function recordSomeAudio(page) {
  await record(page).click();
  await stop(page).waitFor();
  await page.waitForFunction(() => capture.streams[0].getAudioTracks()[0].readyState === "live");
  // The fake microphone still uses Chromium's real, asynchronously sampled audio pipeline.
  await new Promise((resolve) => setTimeout(resolve, 220));
}

async function assertRevoked(page, url) {
  assert.equal(await page.evaluate(async (url) => {
    try { await fetch(url); return false; } catch { return true; }
  }, url), true);
}

test("panel upgrade uses the release dictionary even when the unversioned one is stale", async (t) => {
  const page = await browser.newPage();
  t.after(() => page.close());
  page.setDefaultTimeout(3000);
  const dictionaries = [];
  page.on("request", request => {
    const asset = new URL(request.url());
    if (asset.pathname.endsWith("/i18n/dicts.js")) dictionaries.push(asset.search);
  });
  // Simulate the cached dictionary from before the automation.* keys were added.
  await page.route("**/i18n/dicts.js", route => route.fulfill({
    contentType: "text/javascript", body: "export const DICTS = {ru: {}, en: {}};",
  }));
  await page.goto(url);
  await page.evaluate(async () => {
    await import("/custom_components/sberhome/www/sberhome-panel.js?v=fixture");
    const root = document.createElement("sberhome-panel");
    root.hass = { ...panel.hass, language: "ru", async callWS(request) {
      if (request.type === "sberhome/intents/list") return {
        intents: [{ id: "one", name: "Утро", enabled: true, phrases: ["Доброе утро"], actions: [{}] }],
      };
      return {};
    } };
    root._tab = 1;
    panel.replaceWith(root);
  });
  const row = page.locator("sberhome-intents-view .item-meta").first();
  assert.match(await row.innerText(), /Действий: 1/);
  assert.equal(await page.getByRole("button", { name: "Новый сценарий" }).count(), 1);
  assert.deepEqual(dictionaries, ["?v=fixture"]);
});

test("main navigation, filters and nested tabs work at mobile width", async (t) => {
  const page = await openPanel(t, { viewport: { width: 320, height: 740 } });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.evaluate(async () => {
    await import("/custom_components/sberhome/www/sberhome-panel.js?v=fixture");
    const root = document.createElement("sberhome-panel");
    root.hass = { ...panel.hass, connection: { subscribeMessage: async () => () => {}, subscribeEvents: async () => () => {} },
      async callWS(request) {
        if (request.type === "sberhome/get_homes") return { homes: [
          { id: "home-one", name: "Flat", device_count: 2 },
          { id: "home-two", name: "Cottage", device_count: 1 },
        ] };
        return panel.hass.callWS(request);
      } };
    panel.replaceWith(root);
  });
  const nav = page.getByRole("tablist", { name: "SberHome", exact: true });
  const top = name => nav.getByRole("tab", { name, exact: true });
  const overflow = () => page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
  await page.getByRole("searchbox", { name: /Search/ }).waitFor();
  await top("Devices").focus();
  await page.keyboard.press("ArrowRight");
  assert.equal(await top("Devices").getAttribute("aria-selected"), "true");
  await page.keyboard.press("Space");
  await page.getByRole("combobox", { name: "Select a home" }).selectOption("home-two");
  await page.getByRole("button", { name: "New scenario" }).click();
  const dialog = page.getByRole("dialog", { name: "New scenario" });
  await dialog.getByRole("textbox", { name: "Scenario name" }).fill("Доброе утро");
  await dialog.getByRole("textbox", { name: "Voice phrases" }).fill("Утро");
  await page.keyboard.press("Enter");
  await dialog.getByRole("button", { name: "Create", exact: true }).click();
  await dialog.getByRole("alert").filter({ hasText: "Add at least one action" }).waitFor();
  assert.equal(await dialog.evaluate(el => el.scrollWidth > el.clientWidth), false);
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await openVoice(page);
  await page.getByRole("checkbox", { name: "Hall" }).waitFor();
  assert.equal(await overflow(), false);
  await top("Debug").click();
  const debug = page.getByRole("tablist", { name: "Debug sections" });
  await debug.getByRole("tab").first().focus();
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  assert.equal(await debug.getByRole("tab").last().getAttribute("aria-selected"), "true");
  for (const name of ["Monitor", "Settings", "Devices"]) {
    await top(name).click();
    await page.getByRole("tabpanel", { name, exact: true }).waitFor();
    assert.equal(await overflow(), false, name);
  }
  assert.deepEqual(errors, []);
});

test("tab navigation separates focus from activation and switches change only on request", async (t) => {
  const page = await openPanel(t, { viewport: { width: 1100, height: 760 } });
  page.setDefaultTimeout(2500);
  await page.evaluate(() => {
    panel.hass = { ...panel.hass, states: {
      "switch.one_at_home": { state: "on", attributes: { friendly_name: "At home (Flat)" } },
      "switch.lights": { state: "unavailable" },
    }, callService: (...args) => calls.push({ type: "switch-service", args }) };
    panel.homes = [{ id: "home-one", name: "Flat", at_home_entity_id: "switch.one_at_home" }];
    panel._groups = [{ name: "Lights", entity_id: "switch.lights", device_count: 3 }];
  });
  const tabs = page.getByRole("tablist");
  assert.equal(await tabs.getAttribute("aria-orientation"), "vertical");
  const first = section(page, "Scenarios");
  await first.focus();
  await page.keyboard.press("ArrowDown");
  assert.equal(await section(page, "Listeners").evaluate(el => el.matches(":focus")), true);
  assert.equal(await first.getAttribute("aria-selected"), "true");
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  assert.equal(await section(page).getAttribute("aria-selected"), "true");
  assert.equal(await page.getByRole("tabpanel", { name: "Voice commands" }).count(), 1);
  assert.equal(await tabs.locator('[tabindex="0"]').count(), 1);
  assert.equal(await callsOf(page, "switch-service"), 0);
  assert.equal(await page.getByRole("switch", { name: "Lights" }).isDisabled(), true);
  await page.getByRole("switch", { name: "Flat" }).click();
  assert.deepEqual(await page.evaluate(() => calls.find(c => c.type === "switch-service").args),
    ["switch", "turn_off", { entity_id: "switch.one_at_home" }]);
  await page.setViewportSize({ width: 320, height: 740 });
  await page.locator('[role="tablist"][aria-orientation="horizontal"]').waitFor();
  const bounds = await section(page).boundingBox();
  assert.ok(bounds.x >= 0 && bounds.x + bounds.width <= 320);
  await section(page).focus();
  await page.keyboard.press("Home");
  await page.keyboard.press("ArrowLeft");
  assert.equal(await section(page).evaluate(el => el.matches(":focus")), true);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
});

for (const [label, mode] of [["Text-to-speech", "tts"], ["Command", "ttc"]]) {
  test(label + " uses the displayed recipients and never broadcasts an empty selection", async (t) => {
    const page = await openPanel(t);
    page.setDefaultTimeout(2200);
    await page.evaluate(() => {
      const original = panel.hass.callWS;
      panel.hass = { ...panel.hass, async callWS(request) {
        if (request.type.endsWith("_surrogate/status")) return {
          homes: [{...voiceStatus.homes[0], speakers: voiceStatus.homes[0].speakers.slice(0, 2)}, voiceStatus.homes[1]],
        };
        return original(request);
      } };
    });
    await section(page, label).click();
    const view = page.locator("sberhome-" + mode + "-view");
    const submit = view.locator("button.primary");
    assert.equal(await submit.isDisabled(), true);
    await view.getByRole("combobox").selectOption("home-one");
    await view.getByRole("checkbox", { name: "Kitchen" }).uncheck();
    await view.getByRole("checkbox", { name: "Bedroom" }).uncheck();
    assert.equal(await submit.isDisabled(), true);
    assert.equal(await view.locator("pre.yaml").count(), 0);
    await view.evaluate((el) => el._runTest());
    const endpoint = "sberhome/" + mode + "_surrogate/test";
    assert.equal(await callsOf(page, endpoint), 0);
    await view.getByRole("checkbox", { name: "Kitchen" }).check();
    const message = 'Quote "one"\\nLine two';
    await view.getByRole("textbox").fill(message);
    const yaml = await view.locator("pre.yaml").textContent();
    assert.ok(yaml.includes(KITCHEN) && !yaml.includes(BEDROOM) && yaml.includes(JSON.stringify(message)));
    await submit.click();
    assert.deepEqual(await page.evaluate(type => calls.filter(c => c.type === type), endpoint),
      [{ type: endpoint, message, home_id: "home-one", device_ids: [KITCHEN] }]);
    await view.getByRole("combobox").selectOption("home-two");
    assert.equal(await view.getByRole("checkbox", { name: "Hall" }).isChecked(), true);
    assert.ok(!(await view.locator("pre.yaml").textContent()).includes(KITCHEN));
  });
}

test("voice tab opens the actual view and coexists with TTS/TTC", async (t) => {
  const page = await openPanel(t);
  await openVoice(page);
  assert.equal(await section(page).getAttribute("aria-selected"), "true");
  assert.equal(await callsOf(page, "sberhome/voice/status"), 1);
  await section(page, "Text-to-speech").click();
  assert.equal(await page.locator("sberhome-voice-view").count(), 0);
  assert.equal(await page.locator("sberhome-tts-view").count(), 1);
  await section(page, "Command").click();
  assert.equal(await page.locator("sberhome-ttc-view").count(), 1);
});

test("home filter uses registered switches and isolates speech targets even with identical names", async (t) => {
  const page = await openPanel(t, { viewport: { width: 1100, height: 760 } });
  page.setDefaultTimeout(2500);
  await page.evaluate(() => {
    panel.homes = [
      { id: "home-one", name: "Flat", at_home_entity_id: "switch.home_renamed" },
      { id: "home-two", name: "Flat", at_home_entity_id: "switch.cottage" },
    ];
    panel.hass = { ...panel.hass, states: {
      "switch.home_renamed": { state: "on" },
      "switch.cottage": { state: "off" },
      "switch.unrelated_at_home": { state: "on", attributes: { friendly_name: "At home (Flat)" } },
    }, callService: (...args) => calls.push({ type: "switch-service", args }) };
    panel._groups = [{ name: "Other group", home_id: "home-two" }, { name: "Mixed", home_id: null }];
    panel.selectedHomeId = "home-one";
  });
  assert.equal(await page.getByRole("switch").count(), 1);
  await page.getByRole("switch", { name: "Flat" }).click();
  assert.deepEqual(await page.evaluate(() => calls.find(c => c.type === "switch-service").args),
    ["switch", "turn_off", { entity_id: "switch.home_renamed" }]);
  await openVoice(page);
  await chooseKitchen(page);
  await page.evaluate(() => { panel.selectedHomeId = "home-two"; });
  await page.getByRole("checkbox", { name: "Hall" }).waitFor();
  assert.equal(await page.getByRole("checkbox", { checked: true }).count(), 0);
  assert.equal(await page.getByRole("checkbox", { name: "Kitchen" }).count(), 0);
  assert.equal(await page.getByRole("switch").count(), 2);
  assert.equal((await sends(page)).length, 0);
});

test("target choices are explicit, unavailable speakers disabled and home changes clear selection", async (t) => {
  const page = await openPanel(t);
  await page.evaluate(() => { voiceStatus.homes[0].speakers[0].online = null; });
  await openVoice(page);
  await chooseHome(page);
  assert.equal(await page.getByRole("checkbox", { name: /Garage/ }).isDisabled(), true);
  await page.getByRole("textbox", { name: "Command text" }).fill("Turn on the light");
  assert.equal(await send(page).isDisabled(), true);
  await chooseKitchen(page);
  assert.equal(await send(page).isEnabled(), true);
  await chooseHome(page, "home-two");
  assert.equal(await page.getByRole("checkbox", { name: "Hall" }).isChecked(), false);
  assert.equal(await send(page).isDisabled(), true);
  await chooseHome(page);
  assert.equal(await page.getByRole("checkbox", { name: "Kitchen" }).isChecked(), false);
  assert.equal((await sends(page)).length, 0);
});

test("text mode sends engine, language and raw device IDs and renders a safely quoted automation", async (t) => {
  const page = await openPanel(t);
  await openVoice(page);
  await chooseHome(page);
  await chooseKitchen(page);
  await page.getByRole("checkbox", { name: "Bedroom" }).check();
  const message = 'Поставь "таймер": 2 минуты\nспасибо';
  await page.getByRole("textbox", { name: "Command text" }).fill(message);
  assert.equal(await page.getByRole("combobox", { name: "TTS engine", exact: true }).inputValue(), "tts.piper");
  assert.equal(await page.getByRole("combobox", { name: "Language", exact: true }).inputValue(), "en-US");
  await page.getByRole("combobox", { name: "Language", exact: true }).selectOption("ru-RU");
  await page.getByText("Automation example", { exact: true }).click();
  const yaml = await page.locator("sberhome-voice-view pre").innerText();
  assert.match(yaml, /- action: sberhome\.voice_send/);
  assert.doesNotMatch(yaml, /home_id:/);
  assert.match(yaml, /device_ids:\s*\n\s*- "32f749fe-d153-4918-b1ef-22802f8c67a7"\s*\n\s*- "2e479bc5-317d-4500-9db4-328f5f5189e8"/);
  assert.match(yaml, /message: "Поставь \\"таймер\\": 2 минуты\\nспасибо"/);
  assert.match(yaml, /language: "ru-RU"/);
  await send(page).click();
  assert.deepEqual(await sends(page), [{ type: "sberhome/voice/send_text", home_id: "home-one",
    device_ids: [KITCHEN, BEDROOM], message, tts_entity_id: "tts.piper", language: "ru-RU" }]);
  await page.getByText("Voice command delivered", { exact: true }).waitFor();
});

test("stopping a real browser recording releases its track and requires explicit send", async (t) => {
  const page = await openPanel(t);
  await traceCapture(page);
  await openVoice(page);
  await chooseHome(page);
  await chooseKitchen(page);
  await audioMode(page);
  assert.equal(await page.evaluate(() => capture.calls), 0);
  await recordSomeAudio(page);
  await stop(page).click();
  await audios(page).waitFor();
  await assertTrackStopped(page);
  assert.deepEqual(await sends(page), []);
  const preview = await audios(page).getAttribute("src");
  if (process.env.VOICE_SCREENSHOTS) await page.screenshot({ path: join(process.env.VOICE_SCREENSHOTS, "voice-audio.png"), fullPage: true });
  await send(page).click();
  await page.getByText("Voice command delivered", { exact: true }).waitFor();
  const [request] = await sends(page);
  assert.equal(request.type, "sberhome/voice/send_audio");
  assert.equal(request.home_id, "home-one");
  assert.deepEqual(request.device_ids, [KITCHEN]);
  assert.match(request.mime_type, /^audio\/webm\b/);
  const bytes = Buffer.from(request.audio_base64, "base64");
  assert.ok(bytes.length > 4 && bytes.length <= 2097152);
  assert.equal(bytes.subarray(0, 4).toString("hex"), "1a45dfa3");
  assert.equal(await audios(page).count(), 0);
  await assertRevoked(page, preview);
});

test("leaving the tab closes active and late microphone streams without sending", async (t) => {
  const page = await openPanel(t);
  await traceCapture(page, true);
  await openVoice(page);
  await audioMode(page);
  await record(page).click();
  await page.waitForFunction(() => !!capture.release);
  await section(page, "Text-to-speech").click();
  await page.evaluate(() => capture.release());
  await assertTrackStopped(page);
  assert.deepEqual(await sends(page), []);
  await traceCapture(page);
  await openVoice(page);
  await audioMode(page);
  await recordSomeAudio(page);
  await section(page, "Text-to-speech").click();
  await assertTrackStopped(page);
  assert.deepEqual(await sends(page), []);
});

test("denied microphone permission gives local guidance and still accepts audio uploads", async (t) => {
  const page = await openPanel(t);
  await page.evaluate(() => {
    navigator.mediaDevices.getUserMedia = async () => { throw new DOMException("sensitive", "NotAllowedError"); };
    voiceStatus.tts_engines = [];
    voiceStatus.default_tts_engine = null;
  });
  await openVoice(page);
  await chooseHome(page);
  await chooseKitchen(page);
  await page.getByText("Set up a Home Assistant TTS engine to send text commands.").waitFor();
  assert.equal(await send(page).isDisabled(), true);
  await audioMode(page);
  await record(page).click();
  await page.getByRole("alert").filter({ hasText: /microphone permission/i }).waitFor();
  assert.equal(await page.getByText("sensitive").count(), 0);
  await page.getByLabel("Upload audio").setInputFiles({ name: "command.wav", mimeType: "audio/wav", buffer: Buffer.from("RIFFtest") });
  await audios(page).waitFor();
  assert.equal(await send(page).isEnabled(), true);
  assert.deepEqual(await sends(page), []);
  const preview = await audios(page).getAttribute("src");
  await page.getByRole("button", { name: "Clear audio" }).click();
  assert.equal(await audios(page).count(), 0);
  assert.equal(await send(page).isDisabled(), true);
  await assertRevoked(page, preview);
});

test("recording stops at 28 seconds and keeps audio local", async (t) => {
  const page = await openPanel(t);
  await page.clock.install();
  await traceCapture(page);
  await openVoice(page);
  await audioMode(page);
  await recordSomeAudio(page);
  await page.clock.fastForward(28000);
  await audios(page).waitFor();
  await assertTrackStopped(page);
  assert.deepEqual(await sends(page), []);
});

test("oversized uploads stay local and the microphone has a secure-context fallback", async (t) => {
  const page = await openPanel(t);
  await page.evaluate(() => Object.defineProperty(window, "isSecureContext", { value: false }));
  await openVoice(page);
  await chooseHome(page);
  await chooseKitchen(page);
  await audioMode(page);
  assert.equal(await record(page).isDisabled(), true);
  await page.getByText(/HTTPS or localhost/).waitFor();
  await page.getByLabel("Upload audio").setInputFiles({ name: "big.wav", mimeType: "audio/wav", buffer: Buffer.alloc(2097153) });
  await page.getByRole("alert").filter({ hasText: /2 MiB/ }).waitFor();
  assert.equal(await audios(page).count(), 0);
  assert.equal(await send(page).isDisabled(), true);
  assert.deepEqual(await sends(page), []);
});

test("unknown backend errors never leak server text and recognized errors are translated", async (t) => {
  const page = await openPanel(t);
  await openVoice(page);
  await chooseHome(page);
  await chooseKitchen(page);
  await page.getByRole("textbox", { name: "Command text" }).fill("Tell me the time");
  await page.evaluate(() => { window.replyVoice = () => { throw { message: "internal traceback" }; }; });
  await send(page).click();
  await page.getByRole("alert").filter({ hasText: "Could not send the voice command" }).waitFor();
  assert.equal(await page.getByText("internal traceback").count(), 0);
  await page.evaluate(() => { window.replyVoice = () => { throw {
    translation_domain: "sberhome", translation_key: "voice_tts_unavailable", message: "internal traceback",
  }; }; });
  await send(page).click();
  await page.getByRole("alert").filter({ hasText: "Speech synthesis failed." }).waitFor();
});

for (const viewport of [{ width: 390, height: 844 }, { width: 1200, height: 900 }]) {
  test(`keyboard controls and responsive layout at ${viewport.width}px`, async (t) => {
    const page = await openPanel(t, { viewport });
    await section(page).focus();
    await page.keyboard.press("Enter");
    await page.getByRole("combobox", { name: "Home", exact: true }).waitFor();
    await page.keyboard.press("Tab");
    const select = page.getByRole("combobox", { name: "Home", exact: true });
    assert.equal(await select.evaluate((element) => element.matches(":focus-visible")), true);
    assert.notEqual(await select.evaluate((element) => getComputedStyle(element).outlineStyle), "none");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Tab");
    await page.keyboard.press("Space");
    assert.equal(await page.getByRole("checkbox", { name: "Kitchen" }).isChecked(), true);
    await page.getByRole("textbox", { name: "Command text" }).fill("Turn on the light in the kitchen");
    assert.equal(await send(page).isEnabled(), true);
    const overflows = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
    assert.equal(overflows, false);
    if (process.env.VOICE_SCREENSHOTS) await page.screenshot({ path: join(process.env.VOICE_SCREENSHOTS, `voice-${viewport.width}.png`), fullPage: true });
  });
}

test("partial delivery names the failed speaker and keeps its audio available for explicit retry", async (t) => {
  const page = await openPanel(t);
  await page.evaluate(() => { window.replyVoice = ({ device_ids: [first, second] }) => ({ ok: false, results: [
    { device_id: first, ok: true, status: "accepted", samples_sent: 800, packets_sent: 5 },
    { device_id: second, ok: false, error: "voice_timeout" },
  ] }); });
  await openVoice(page);
  await chooseHome(page);
  await chooseKitchen(page);
  await page.getByRole("checkbox", { name: "Bedroom" }).check();
  await audioMode(page);
  await page.getByLabel("Upload audio").setInputFiles({ name: "command.wav", mimeType: "audio/wav", buffer: Buffer.from("RIFFtest") });
  await audios(page).waitFor();
  await send(page).click();
  await page.getByRole("alert").filter({ hasText: /Bedroom.*timed out/ }).waitFor();
  await page.getByText("Voice command delivered to 1 of 2 speakers", { exact: true }).waitFor();
  assert.equal(await audios(page).count(), 1);
  assert.deepEqual(await sends(page), [{ type: "sberhome/voice/send_audio", home_id: "home-one",
    device_ids: [KITCHEN, BEDROOM], mime_type: "audio/wav", audio_base64: "UklGRnRlc3Q=" }]);
});

test("replacing audio and leaving the tab release the corresponding local previews", async (t) => {
  const page = await openPanel(t);
  await openVoice(page);
  await audioMode(page);
  const upload = page.getByLabel("Upload audio");
  await upload.setInputFiles({ name: "command.wav", mimeType: "audio/wav", buffer: Buffer.from("RIFFtest") });
  const firstUrl = await audios(page).getAttribute("src");
  await upload.setInputFiles({ name: "next.wav", mimeType: "audio/wav", buffer: Buffer.from("RIFFnext") });
  const secondUrl = await audios(page).getAttribute("src");
  assert.notEqual(firstUrl, secondUrl);
  await assertRevoked(page, firstUrl);
  await section(page, "Text-to-speech").click();
  await assertRevoked(page, secondUrl);
  assert.deepEqual(await sends(page), []);
});

test("device selection enforces the limit reported by Home Assistant", async (t) => {
  const page = await openPanel(t);
  await page.evaluate(() => { voiceStatus.limits.max_targets = 1; });
  await openVoice(page);
  await chooseHome(page);
  await chooseKitchen(page);
  await page.getByText("Limit of 1 per command.").waitFor();
  const bedroom = page.getByRole("checkbox", { name: "Bedroom" });
  assert.equal(await bedroom.isDisabled(), true);
  await page.getByRole("checkbox", { name: "Kitchen" }).uncheck();
  assert.equal(await bedroom.isEnabled(), true);
});

test("recorder discards a take and releases the microphone if recorded bytes exceed the limit", async (t) => {
  const page = await openPanel(t);
  await traceCapture(page);
  await page.evaluate(() => { voiceStatus.limits.max_audio_bytes = 512; });
  await openVoice(page);
  await audioMode(page);
  await record(page).click();
  await page.getByRole("alert").filter({ hasText: /Audio exceeds/ }).waitFor();
  await assertTrackStopped(page);
  assert.equal(await audios(page).count(), 0);
  assert.deepEqual(await sends(page), []);
});

test("an engine without a default language can decide the language in Home Assistant", async (t) => {
  const page = await openPanel(t);
  await openVoice(page);
  await chooseHome(page);
  await chooseKitchen(page);
  await page.getByRole("combobox", { name: "TTS engine", exact: true }).selectOption("tts.other");
  assert.equal(await page.getByRole("combobox", { name: "Language", exact: true }).inputValue(), "");
  await page.getByRole("textbox", { name: "Command text" }).fill("Tell me the time");
  await send(page).click();
  assert.deepEqual(await sends(page), [{ type: "sberhome/voice/send_text", home_id: "home-one",
    device_ids: [KITCHEN], message: "Tell me the time", tts_entity_id: "tts.other" }]);
});

test("the localized upload button opens the audio file chooser", async (t) => {
  const page = await openPanel(t);
  await openVoice(page);
  await audioMode(page);
  const [picker] = await Promise.all([
    page.waitForEvent("filechooser"),
    page.getByRole("button", { name: "Upload audio", exact: true }).click(),
  ]);
  assert.equal(await picker.element().getAttribute("accept"), "audio/*");
});

async function openScenarios(t) {
  const page = await openPanel(t, { viewport: { width: 320, height: 740 } });
  await page.evaluate(async () => {
    await import("/custom_components/sberhome/www/components/sberhome-intent-modal.js?v=fixture");
    window.original = {
      id: "scenario-1", home_id: "home-1", name: "Утро", enabled: true, is_ha_managed: false,
      description: "🤖 HA-managed (sberhome): slug=morning", raw_extras: {timezone: "Asia/Omsk"},
      phrases: ["Доброе утро"], triggers: [], last_fired_at: "2026-01-02T00:00:00Z",
      actions: [{type: "FUTURE", unknown: true, data: {raw: {type:"FUTURE", custom: [1, 2]}}}],
    };
    window.view = document.createElement("sberhome-intents-view");
    view.homes = [{id: "home-1", name: "Home"}, {id: "home-2", name: "Cottage"}];
    view.selectedHomeId = "home-1";
    view.hass = {
      ...panel.hass, language: "ru",
      states: {
        "light.lamp": {state: "off"},
        "scene.evening": {state: "unknown"},
        "script.bed": {state: "off"},
        "media_player.pair": {state: "playing", attributes: {friendly_name: "Музыка", pair_id: "wire-id"}},
        "media_player.left": {state: "idle", attributes: {friendly_name: "Левая"}},
        "media_player.tv": {state: "idle"},
      },
      entities: {
        "media_player.pair": {platform: "sboom_ha", device_id: "ha-pair"},
        "media_player.left": {platform: "sboom_ha", device_id: "ha-left"},
        "media_player.tv": {platform: "other", device_id: "ha-tv"},
      },
      services: {sboom_ha: {play_music: {}}},
      async callWS(request) {
        calls.push(request);
        if (request.type === "sberhome/intents/list") return {
          intents: [original, {...original, id: "broken", name: "Сбой", enabled: false, faulty: true}],
          history: [
            {home_id: "home-1", name: "Утро", trigger_type: "PHRASES", event_time: original.last_fired_at},
            {home_id: "home-2", name: "Дача", trigger_type: "TIME", event_time: original.last_fired_at},
          ],
        };
        if (request.type === "sberhome/intents/preview") return {
          conditions: [{type:"device", device:"Свет", key:"on_off", actual:false, operator:"EQUAL", expected:true, match:false}],
          listeners: [{trigger_type:"PHRASES", slugs:["morning_listener"]}],
        };
        return {};
      },
    };
    panel.replaceWith(view);
  });
  await page.getByRole("button", {name: "Управление сценарием · Утро"}).waitFor();
  return page;
}

const scenarioButton = (page, name) => page.getByRole("button", { name, exact: true });
const scenarioCalls = (page, suffix) => page.evaluate((suffix) =>
  calls.filter((entry) => entry.type === "sberhome/intents/" + suffix), suffix);

test("scenario preview, history and confirmation stay separate from cloud control", async (t) => {
  const page = await openScenarios(t);
  await page.locator("summary").click();
  assert.match(await page.locator("details").innerText(), /Голосовые фразы/);
  assert.doesNotMatch(await page.locator("details").innerText(), /Дача/);
  await page.evaluate(() => { view.selectedHomeId = "home-2"; });
  await page.getByText("Дача", { exact: true }).waitFor();
  await page.evaluate(() => { view.selectedHomeId = "home-1"; });
  await scenarioButton(page, "Управление сценарием · Утро").click();
  await scenarioButton(page, "Проверить без запуска").click();
  await page.getByText(/morning_listener/).waitFor();
  assert.match(await page.getByRole("dialog").innerText(), /Не совпадает/);
  assert.equal((await scenarioCalls(page, "preview")).length, 1);
  await page.keyboard.press("Escape");
  assert.equal(await scenarioButton(page, "Запустить в Салюте · Сбой").isDisabled(), true);
  await scenarioButton(page, "Запустить в Салюте · Утро").click();
  assert.match(await page.getByRole("dialog").innerText(), /Могут включиться устройства/);
  await scenarioButton(page, "Отмена").click();
  assert.deepEqual(await scenarioCalls(page, "control"), []);
  assert.deepEqual(await scenarioCalls(page, "test"), []);
  await scenarioButton(page, "Запустить в Салюте · Утро").click();
  await scenarioButton(page, "Запустить в Салюте").click();
  for (const label of ["Остановить выполнение", "Отменить ожидающий запуск", "Выключить автозапуск"]) {
    await scenarioButton(page, "Управление сценарием · Утро").click();
    await scenarioButton(page, label).click();
    await page.locator("dialog footer button.primary").click();
  }
  assert.deepEqual(await scenarioCalls(page, "control"), ["run","stop","cancel","disable"].map(operation => ({
    type: "sberhome/intents/control", intent_id:"scenario-1", home_id:"home-1", operation, confirmed:true,
  })));
});

test("scenario duplicate is a disabled, unowned draft with opaque actions", async (t) => {
  const page = await openScenarios(t);
  await scenarioButton(page, "Управление сценарием · Утро").click();
  await scenarioButton(page, "Дублировать в черновик").click();
  const draft = page.locator("sberhome-intent-modal");
  await draft.waitFor();
  assert.deepEqual(await scenarioCalls(page, "create"), []);
  assert.equal(await draft.locator("#enabled").isChecked(), false);
  await draft.locator("#scenario-name").fill("Копия");
  await scenarioButton(page, "Создать").click();
  const [request] = await scenarioCalls(page, "create");
  assert.deepEqual(request.spec, {
    name: "Копия", phrases:["Доброе утро"], triggers:[], enabled:false,
    home_id:"home-1", raw_extras:{timezone:"Asia/Omsk"},
    actions: await page.evaluate(() => original.actions),
  });
  assert.equal(await page.evaluate(() => original.name), "Утро");
  assert.deepEqual(await scenarioCalls(page, "update"), []);
});

test("scenario HA continuation generates one explicit target including a local stereo pair", async (t) => {
  const page = await openScenarios(t);
  await scenarioButton(page, "Управление сценарием · Утро").click();
  await scenarioButton(page, "Продолжить в Home Assistant").click();
  const wizard = page.locator("sberhome-intent-automation");
  const kind = wizard.locator("select").first();
  const target = wizard.locator("select").last();
  const yaml = () => wizard.locator("sberhome-json-block").evaluate((block) => block.text);
  for (const id of ["light.lamp", "scene.evening", "script.bed"]) {
    const domain = id.split(".")[0];
    await kind.selectOption(domain);
    await target.selectOption(id);
    const doc = await yaml();
    assert.ok(doc.includes("action: " + domain + ".turn_on"));
    assert.ok(doc.includes("entity_id: " + JSON.stringify(id)));
    assert.doesNotMatch(doc, /trigger_type/);
  }
  await wizard.getByRole("checkbox").check();
  await kind.selectOption("music");
  assert.doesNotMatch(await target.innerText(), /media_player.tv/);
  await wizard.getByRole("textbox").fill("Вальс");
  assert.equal(await wizard.locator("sberhome-json-block").count(), 0);
  await target.selectOption("media_player.pair");
  const doc = await yaml();
  assert.match(doc, /source: sber_only/);
  assert.match(doc, /scenario_id: "scenario-1"/);
  assert.match(doc, /type: SUCCESS/);
  assert.match(doc, /trigger_type: PHRASES/);
  assert.match(doc, /action: sboom_ha.play_music/);
  assert.ok(doc.includes('device_id: ["ha-pair"]'));
  assert.doesNotMatch(doc, /ha-left|wire-id/);
  assert.equal(await page.locator("dialog").evaluate(node => node.scrollWidth > node.clientWidth), false);
  await target.selectOption("media_player.left");
  assert.ok((await yaml()).includes('device_id: ["ha-left"]'));
  await wizard.getByRole("textbox").fill("{{ now() }}");
  assert.equal(await wizard.locator("sberhome-json-block").count(), 0);
  assert.deepEqual(await scenarioCalls(page, "control"), []);
});

test("template gallery uses local drafts and never runs actions", async t => {
  const page = await openPanel(t, { viewport: { width: 340, height: 800 } });
  await page.evaluate(async () => {
    await import("/custom_components/sberhome/www/components/sberhome-intent-modal.js?v=fixture");
    panel.homes = [{id:"home-1",name:"Home"}];
    panel.selectedHomeId = "home-1";
  });
  await page.getByText("Scenario templates", { exact:true }).click();
  await page.getByRole("button", { name: /Доброе утро/ }).click();
  const draft = await page.locator("sberhome-intent-modal").evaluate(el => el.intent);
  assert.equal(draft.enabled, false);
  assert.equal(draft.home_id, "home-1");
  assert.equal(await page.locator("sberhome-intent-modal #enabled").isChecked(), false);
  assert.deepEqual(draft.actions, [{type:"tts",data:{phrase:"Доброе утро",device_ids:[]}}]);
  assert.equal(await page.evaluate(() => calls.some(r => /templates|create|test|control/.test(r.type))),false);
});

test("cloud suggestions are opt-in and copy only phrases and titles", async t => {
  const page = await openPanel(t);
  await page.evaluate(() => {
    panel.hass = { ...panel.hass, async callWS(request) {
      if (request.type === "sberhome/scenario_templates") return {
        items: [{name:"Tea time",phrases:["Tea"],actions:[{type:"unsafe"}]}],
        unavailable: { group:405 },
      };
      return {};
    } };
  });
  await page.getByText("Scenario templates", {exact:true}).click();
  await page.getByRole("button", {name:"Load from Salute"}).click();
  await page.getByText("Some categories are unavailable").waitFor();
  await page.getByRole("button", {name:/Tea time/}).click();
  const draft = await page.locator("sberhome-intent-modal").evaluate(el => el.intent);
  assert.equal(draft.name,"Tea time");
  assert.deepEqual(draft.phrases,["Tea"]);
  assert.deepEqual(draft.actions,[]);
  assert.equal(draft.enabled,false);
});

test("template gallery matches one physical recipient to its home even when Salute returns 501", async t => {
  const page = await openPanel(t, { viewport: { width: 320, height: 740 } });
  await page.evaluate(async () => {
    await import("/custom_components/sberhome/www/components/sberhome-intent-modal.js?v=fixture");
    panel.selectedHomeId = "home-1";
    panel.homes = [{id:"home-1",name:"One"}, {id:"home-2",name:"Two"}];
    panel.hass = { ...panel.hass, async callWS(request) {
      if (request.type === "sberhome/tts_surrogate/status") return { homes: [
        {home_id:"home-1", name:"One", speakers:[
          {id:"l",name:"Home",channel:"left",online:true},{id:"r",name:"Home",channel:"right",online:true}]},
        {home_id:"home-2", name:"Two", speakers:[{id:"other",name:"Home",online:true}]},
      ]};
      if (request.type === "sberhome/scenario_templates") return {items:[],unavailable:{short:501}};
      return {};
    } };
  });
  await page.getByText("Scenario templates", { exact:true }).click();
  const select = page.getByRole("combobox", {name:"Speaker for announcements"});
  await select.selectOption("r");
  assert.equal(await select.locator("option").count(),3);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.getByRole("button", {name:"Load from Salute"}).click();
  await page.getByText(/HTTP 501/).waitFor();
  await page.getByRole("button", {name:/Пора спать/}).click();
  const modal = page.locator("sberhome-intent-modal");
  assert.equal(await modal.locator("#enabled").isChecked(),false);
  const draft = await modal.evaluate(el=>el.intent);
  assert.deepEqual(draft.actions[0].data.device_ids,["r"]);
  assert.equal(draft.home_id,"home-1");
});
