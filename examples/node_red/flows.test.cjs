const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const files = ["01-tts.json", "02-play-file.json", "03-sensor-notification.json", "04-sequential-tts.json"];

function load(file) {
  const filename = path.join(__dirname, file);
  assert.ok(fs.existsSync(filename), `Missing importable flow: ${file}`);
  return JSON.parse(fs.readFileSync(filename, "utf8"));
}

function batchRuntime() {
  const nodes = load("04-sequential-tts.json");
  const values = new Map();
  const flow = { get: key => values.get(key), set: (key, value) => values.set(key, value) };
  const node = { status() {}, warn() {} };
  function run(name, msg, field = "func") {
    const config = nodes.find(item => item.name === name);
    assert.ok(config, `Missing Function node: ${name}`);
    return vm.runInNewContext(`(function () { ${config[field] || ""}\n})()`, { msg, flow, node });
  }
  run("Пакет: начать", {}, "initialize");
  return { run, flow };
}

test("examples import without dangling wires, credentials or automatic audio", () => {
  const allIds = new Set();
  for (const file of files) {
    const nodes = load(file);
    const ids = new Set(nodes.map(item => item.id));
    assert.equal(ids.size, nodes.length);
    for (const item of nodes) {
      assert.ok(!allIds.has(item.id), "Examples must be importable together");
      allIds.add(item.id);
      for (const target of (item.wires || []).flat()) assert.ok(ids.has(target));
      if (item.z) assert.ok(ids.has(item.z));
      if (item.server) assert.ok(ids.has(item.server));
      assert.ok(!item.credentials, "Configure authentication in Node-RED, never in the export");
      if (item.type === "tab") assert.equal(item.disabled, true);
      if (item.type === "inject") {
        assert.equal(item.once, false);
        assert.equal(item.repeat, "");
        assert.equal(item.crontab, "");
      }
      if (item.type === "api-call-service") assert.equal(item.queue, "none");
      if (item.type === "ha-wait-until") {
        assert.equal(item.checkCurrentState, true);
        assert.ok(Number(item.timeout) > 0);
        assert.ok(item.wires[1]?.length, "Timeout must end the batch visibly");
      }
      if (item.type === "server-state-changed") {
        assert.equal(item.outputInitially, false);
        assert.equal(item.ignorePrevStateUnknown, true);
        assert.equal(item.ignorePrevStateUnavailable, true);
      }
    }
  }
});

test("batch rejects overlap and releases only after the last completion", () => {
  const { run, flow } = batchRuntime();
  const [first] = run("Пакет: начать", { _msgid: "batch-a", payload: ["one", "two"] });
  assert.equal(first.sberhomeBatch.index, 0);
  assert.equal(run("Пакет: перед отправкой", first).sberhomeText, "one");
  assert.equal(flow.get("sberhome_batch_active"), "batch-a");
  const [rejected, warning] = run("Пакет: начать", { _msgid: "batch-b", payload: ["other"] });
  assert.equal(rejected, null);
  assert.equal(warning.payload.status, "busy");
  const [second] = run("Пакет: следующая фраза", first);
  assert.equal(second.sberhomeBatch.index, 1);
  assert.equal(run("Пакет: перед отправкой", second).sberhomeText, "two");
  assert.equal(flow.get("sberhome_batch_active"), "batch-a");
  const [next, finished] = run("Пакет: следующая фраза", second);
  assert.equal(next, null);
  assert.equal(finished.payload.status, "complete");
  assert.equal(flow.get("sberhome_batch_active"), null);
});

test("timeout drops remaining phrases, resets waits and never retries speech", () => {
  const { run, flow } = batchRuntime();
  const [message] = run("Пакет: начать", { _msgid: "batch-a", payload: ["one", "two"] });
  const [report, reset, stop] = run("Пакет: отменить", message);
  assert.equal(report.payload.status, "timeout");
  assert.equal(reset.reset, true);
  assert.equal(stop, null, "Timeout must not stop unrelated playback");
  assert.equal(flow.get("sberhome_batch_active"), null);
  assert.equal(run("Пакет: следующая фраза", message), null);
});

test("late completion or error cannot advance or cancel a newer batch", () => {
  const { run, flow } = batchRuntime();
  const [old] = run("Пакет: начать", { _msgid: "old", payload: ["old one", "old two"] });
  const [, reset, stop] = run("Пакет: отменить", { topic: "cancel", _msgid: "cancel-request" });
  assert.equal(reset.reset, true);
  assert.ok(stop, "Explicit cancellation also requests media_stop");
  run("Пакет: остановка завершена", stop);
  run("Пакет: начать", { _msgid: "new", payload: ["new one"] });
  assert.equal(run("Пакет: следующая фраза", old), null);
  old.error = { message: "private error text" };
  assert.equal(run("Пакет: отменить", old), null);
  assert.equal(flow.get("sberhome_batch_active"), "new");
});

test("cancellation blocks new speech until media_stop has returned", () => {
  const { run, flow } = batchRuntime();
  run("Пакет: начать", { _msgid: "playing", payload: ["one", "two"] });
  const [, , stop] = run("Пакет: отменить", { topic: "cancel", _msgid: "cancel-request" });
  const [next] = run("Пакет: начать", { _msgid: "too-soon", payload: ["new"] });
  assert.equal(next, null, "A pending Stop must not race with a newer TTS call");
  const report = run("Пакет: остановка завершена", stop);
  assert.equal(report.payload.status, "cancelled");
  assert.equal(flow.get("sberhome_batch_active"), null);
  const [accepted] = run("Пакет: начать", { _msgid: "after-stop", payload: ["new"] });
  assert.ok(accepted);
  assert.equal(run("Пакет: остановка завершена", stop), null);
  assert.equal(flow.get("sberhome_batch_active"), "after-stop");
});

test("cancel during TTS waits for its response before Stop and never enters a newer wait", () => {
  const { run, flow } = batchRuntime();
  const [message] = run("Пакет: начать", { _msgid: "slow-tts", payload: ["one", "two"] });
  run("Пакет: перед отправкой", message);
  const [, reset, earlyStop] = run("Пакет: отменить", { topic: "cancel", _msgid: "cancel-slow" });
  assert.equal(reset.reset, true);
  assert.equal(earlyStop, null, "Stop before synthesis completes could allow late speech");
  assert.equal(run("Пакет: начать", { _msgid: "too-soon", payload: ["new"] })[0], null);
  const [wait, stop] = run("Пакет: ответ TTS", message);
  assert.equal(wait, null, "Cancelled TTS must not replace the message in Wait Until");
  assert.ok(stop);
  run("Пакет: остановка завершена", stop);
  const [newMessage] = run("Пакет: начать", { _msgid: "new", payload: ["new"] });
  run("Пакет: перед отправкой", newMessage);
  assert.equal(run("Пакет: ответ TTS", message), null);
  assert.equal(flow.get("sberhome_batch_inflight"), "new");
});

test("invalid input never acquires the batch lock", () => {
  for (const payload of [[], [""], [42], Array(11).fill("text"), ["x".repeat(501)]]) {
    const { run, flow } = batchRuntime();
    const [next, report] = run("Пакет: начать", { _msgid: "invalid", payload });
    assert.equal(next, null);
    assert.equal(report.payload.status, "invalid_input");
    assert.equal(flow.get("sberhome_batch_active"), null);
  }
});

test("action error releases the batch and reports no raw error or message", () => {
  const { run, flow } = batchRuntime();
  const [message] = run("Пакет: начать", { _msgid: "failed", payload: ["private text"] });
  message.error = { message: "private backend error" };
  const result = run("Пакет: отменить", message);
  assert.equal(result[0].payload.status, "action_failed");
  assert.ok(!JSON.stringify(result).includes("private"));
  assert.equal(flow.get("sberhome_batch_active"), null);
});
