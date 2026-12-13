// Run real Lit components in Chromium against a local, intercepted HA panel.
const assert = require("node:assert/strict");
const { resolve } = require("node:path");
const { after, before, test } = require("node:test");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const root = resolve(__dirname, "../../custom_components/sberhome/www");
let browser;

before(async () => { browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH }); });
after(async () => { await browser?.close(); });

async function open(t, width = 360) {
  const page = await browser.newPage({ viewport: { width, height: 800 } });
  page.setDefaultTimeout(2500);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  await page.route("**/*", route => {
    const { pathname } = new URL(route.request().url());
    if (pathname === "/") {
      return route.fulfill({ contentType: "text/html", body:
        '<!doctype html><meta charset="utf-8"><style>body{margin:0;font:14px Arial;--primary-color:#047fa8;--divider-color:#d0d5da;--card-background-color:white}</style>' });
    }
    const path = resolve(root, "." + pathname);
    if (!path.startsWith(root + "/") || !path.endsWith(".js")) return route.abort();
    return route.fulfill({ contentType: "text/javascript", path });
  });
  await page.goto("http://panel.test/");
  await page.evaluate(async () => {
    await import("/components/sberhome-device-picker.js?v=fixture");
    await import("/components/sberhome-speaker-settings.js?v=fixture");
    window.calls = [];
    window.settings = { available: true, speaker_present: true, devices: [], settings: {} };
    window.picker = document.createElement("sberhome-device-picker");
    picker.hass = {
      language: "en", user: { id: "one" }, states: {},
      areas: { kitchen: { area_id: "kitchen", name: "Kitchen" } },
      async callWS(request) {
        if (request.type === "sberhome/get_devices") return { devices: picker.devices };
        if (request.type === "sberhome/staros/list") return settings;
        if (request.type === "sberhome/audio/status") return { devices: [] };
        calls.push(request);
        return { success: true };
      },
      async callService(...args) {
        calls.push(args);
        if (args[2].entity_id === "switch.lamp") throw new Error("private details");
      },
    };
    document.body.append(picker);
  });
  return page;
}

const button = (page, name) => page.getByRole("button", { name, exact: true });
const select = (page, name) => page.getByRole("combobox", { name, exact: true });

test("room preview skips imported assignments, requires explicit targets and ignores stale choices", async t => {
  const page = await open(t, 320);
  await page.evaluate(() => {
    const base = { category: "light", enabled: true, room_id: "k", room_name: " Kitchen ", home_id: "h" };
    picker.devices = [
      { ...base, device_id: "a", name: "Pendant" },
      { ...base, device_id: "b", name: "Wall", room_id: "w", room_name: "Hall" },
      { ...base, device_id: "c", name: "Table", ha_area_id: "other" },
      { ...base, device_id: "d", name: "Ceiling", enabled: false },
      { ...base, device_id: "e", name: "Desk", room_id: null },
    ];
  });
  await button(page, "Rooms → HA").click();
  assert.equal(await page.getByRole("checkbox").count(), 2);
  assert.equal(await button(page, "Apply (0)").isDisabled(), true);
  assert.equal(await select(page, "HA area · Pendant · Kitchen").inputValue(), "kitchen");
  await page.getByRole("checkbox", { name: /Pendant/ }).check();
  await select(page, "HA area · Wall · Hall").selectOption({ label: "Create «Hall»" });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
  assert.deepEqual(await page.evaluate(() => calls), []);
  await button(page, "Apply (2)").click();
  await page.getByRole("status").getByText("Done").first().waitFor();
  assert.deepEqual(await page.evaluate(() => calls), [
    { type: "sberhome/set_device_area", device_id: "a", area_id: "kitchen",
      sync_room: { home_id: "h", room_id: "k", room_name: " Kitchen ", create: false } },
    { type: "sberhome/set_device_area", device_id: "b", area_id: null,
      sync_room: { home_id: "h", room_id: "w", room_name: "Hall", create: true } },
  ]);
  await button(page, "Rooms → HA").click();
  await button(page, "Rooms → HA").click();
  await page.getByRole("checkbox", { name: /Pendant/ }).check();
  await page.evaluate(() => { picker.devices = picker.devices.map(d => ({ ...d, home_id: "other" })); });
  await page.getByRole("checkbox").first().waitFor({ state: "hidden" });
  await button(page, "Rooms → HA").click();
  assert.equal(await button(page, "Apply (0)").isDisabled(), true);
});

test("the all-homes view requires a single home even for identical room names", async t => {
  const page = await open(t, 940);
  await page.evaluate(() => {
    picker.devices = ["One", "Two"].map(home => ({
      category: "light", enabled: true, room_id: home + "-k", room_name: "Kitchen",
      home_id: home, home_name: home, device_id: home + "-lamp", name: "Lamp",
    }));
  });
  await button(page, "Rooms → HA").click();
  assert.equal(await page.getByRole("checkbox").count(), 0);
  await select(page, "Home").selectOption("One");
  await button(page, "Select available").click();
  await select(page, "Home").selectOption("Two");
  assert.equal(await button(page, "Apply (0)").isDisabled(), true);
  await button(page, "Select available").click();
  await button(page, "Apply (1)").click();
  await page.getByRole("status").getByText("Done").waitFor();
  assert.deepEqual(await page.evaluate(() => calls.map(c => c.device_id)), ["Two-lamp"]);
});

test("speaker batch checks individual capabilities, ignores a stereo member EQ, reports each result", async t => {
  const page = await open(t);
  await page.evaluate(() => {
    picker.devices = ["pair", "channel", "lamp", "offline"].map(serial => ({
      device_id: serial, serial_number: serial, name: serial,
      category: serial === "pair" ? "sber_stereo_pair" : "sber_speaker",
      stereo: serial === "pair" ? { status: "confirmed" }
        : serial === "channel" ? { channel: "left", parent_id: "pair" } : undefined,
    }));
    for (const { serial_number: serial } of picker.devices) {
      settings.devices.push({ serial, product: serial === "pair" ? "stereopair" : "sberboom" });
      settings.settings[serial] = [
        { entity_id: "switch." + serial, node_id: "eq__enabled", eq_group: "eq",
          eq_role: "enabled", name: "EQ", platform: "switch" },
        { entity_id: "select." + serial, node_id: "sound", name: "Sound",
          platform: "select", options: serial === "lamp" ? ["red", "green"] : ["green"] },
        { entity_id: "number." + serial, node_id: "vol", name: "Volume", platform: "number",
          min: 0, max: serial === "lamp" ? 5 : 10, step: 0.5 },
      ];
      for (const s of settings.settings[serial]) {
        picker.hass.states[s.entity_id] = { state: serial === "offline" ? "unavailable" : "off" };
      }
    }
  });
  await button(page, "Configure speakers").click();
  await select(page, "Setting").selectOption({ label: "Sound" });
  await select(page, "Value").selectOption("red");
  await button(page, "Select available").click();
  assert.equal(await page.getByRole("checkbox", { checked: true }).count(), 1);
  await select(page, "Setting").selectOption({ label: "Volume" });
  await page.getByRole("spinbutton").fill("5.1");
  assert.equal(await button(page, "Select available").isDisabled(), true);
  await page.getByRole("spinbutton").fill("6");
  await button(page, "Select available").click();
  assert.equal(await page.getByRole("checkbox", { checked: true }).count(), 2);
  await select(page, "Setting").selectOption({ label: "EQ" });
  await select(page, "Value").selectOption("on");
  assert.equal(await button(page, "Apply (0)").isDisabled(), true);
  await button(page, "Select available").click();
  assert.deepEqual(await page.evaluate(() => calls), []);
  await button(page, "Apply (2)").click();
  const results = page.getByRole("status");
  await results.getByText("Could not apply").waitFor();
  assert.equal(await results.getByText("Done").count(), 1);
  assert.doesNotMatch(await results.innerText(), /private/);
  assert.deepEqual(await page.evaluate(() => calls), [
    ["switch", "turn_on", { entity_id: "switch.pair" }],
    ["switch", "turn_on", { entity_id: "switch.lamp" }],
  ]);
  await button(page, "Configure speakers").click();
  await button(page, "Configure speakers").click();
  await select(page, "Setting").selectOption({ label: "Sound" });
  await select(page, "Value").selectOption("red");
  await button(page, "Select available").click();
  await page.evaluate(() => {
    const updated = structuredClone(settings);
    updated.settings.lamp[1].options = ["green"];
    window.settings = updated;
  });
  await button(page, "Apply (1)").click();
  await results.getByText(/Settings changed/).waitFor();
  assert.equal(await page.evaluate(() => calls.length), 2);
});

test("saving the hidden personal curve is local, scoped, confirmed and restored in one write", async t => {
  const page = await open(t);
  await page.evaluate(() => {
    window.sound = document.createElement("sberhome-speaker-settings");
    sound.hass = picker.hass;
    sound.serial = "PAIR";
    settings.devices = [{ serial: "PAIR", product: "stereopair" }];
    settings.settings.PAIR = [
      { eq_group: "eq", eq_role: "preset", eq_user_bands: [2, -1.5], state: "Flat", options: ["Flat"] },
      ...[300, 500].map((eq_frequency, eq_band_index) => ({
        eq_group: "eq", eq_role: "band", eq_frequency, eq_band_index, state: 0, min: -4, max: 4, step: 0.5,
      })),
    ];
    document.body.replaceChildren(sound);
  });
  const profiles = page.locator("sberhome-eq-profiles");
  await profiles.locator("summary").click();
  await profiles.getByRole("textbox").fill("Night");
  await button(page, "Save").click();
  await profiles.getByText("Profile saved").waitFor();
  await profiles.getByRole("textbox").fill("Night");
  await button(page, "Save").click();
  await profiles.getByText(/already in use/).waitFor();
  await page.evaluate(async () => {
    settings.settings.PAIR[0].eq_user_bands = [4, -1];
    await sound._load();
  });
  await button(page, "Restore · Night").click();
  await button(page, "Cancel").click();
  assert.deepEqual(await page.evaluate(() => calls), []);
  await button(page, "Restore · Night").click();
  await button(page, "Apply").click();
  await profiles.getByText("Done").waitFor();
  assert.deepEqual(await page.evaluate(() => calls), [
    { type: "sberhome/staros/restore_equalizer", serial: "PAIR", group: "eq",
      frequencies: [300, 500], levels: [2, -1.5], expected: [4, -1] },
  ]);
  await page.evaluate(() => { sound.hass = { ...sound.hass, user: { id: "two" } }; });
  await profiles.getByText("My profiles (0)").waitFor();
  await page.evaluate(() => { sound.hass = picker.hass; });
  await profiles.getByText("My profiles (1)").waitFor();
  await button(page, "Delete · Night").click();
  await button(page, "Apply").click();
  await profiles.getByText("My profiles (0)").waitFor();
  assert.equal(await page.evaluate(() => calls.length), 1);
});

test("all five dictionaries supply the same labels and handle regional language tags", async t => {
  const page = await open(t);
  const { labels, match } = await page.evaluate(async () => {
    const { DEVICE_LABELS: labels, deviceLabels } = await import("/i18n/device-tools.js?v=fixture");
    return { labels, match: deviceLabels({ language: "kk-KZ" }) === labels.kk };
  });
  assert.ok(match);
  for (const language of ["ru", "en", "kk", "be", "uz"]) {
    assert.deepEqual(Object.keys(labels[language]).sort(), Object.keys(labels.ru).sort());
    assert.ok(Object.values(labels[language]).every(text => text.trim()));
  }
});
