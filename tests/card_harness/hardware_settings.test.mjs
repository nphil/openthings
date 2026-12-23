import test from "node:test";
import assert from "node:assert/strict";
import { makeCard, device, sleepData, deferred, tick, MAC_A, MAC_B } from "./harness.mjs";

const SW = (html, key) => {
  const m = html.match(new RegExp(`<button[^>]*data-hw-toggle="${key}"[^>]*>`));
  return m ? m[0] : "";
};

function setup(handlers) {
  const ctx = makeCard(
    {
      get_sleep_data: () => sleepData(MAC_A),
      get_sleep_history: () => ({ nights: [], history_rev: "r1" }),
      ...handlers,
    },
    { mac: MAC_A },
  );
  ctx.card._selectedMac = MAC_A;
  return ctx;
}

test("a mat with too much air says so on Placement and next to Reboot Mat, a normal one does not", async () => {
  const at = (mmhg, high) => ({
    in_bed: false,
    sleep_stage: "not_in_bed",
    bladder_pressure: mmhg * 100,
    bladder_pressure_mmhg: mmhg,
    idle_baseline_pressure: mmhg * 100,
    empty_pressure_high: high,
  });
  const offline = device(MAC_A, { freshness: "stale", last_seen: Math.floor(Date.now() / 1000) - 7200 });
  for (const [current, firm, dev] of [
    [at(74, true), true, device(MAC_A)],
    [at(41, false), false, device(MAC_A)],
    [at(74, true), false, offline], // an old reading is not presented as the current one
  ]) {
    const { card, html } = setup({ get_sleep_data: () => sleepData(MAC_A, { current, device: dev, devices: [dev] }) });
    await card._fetchData(true);
    card._drawerOpen = true;
    for (const tab of ["placement", "device"]) {
      card._drawerTab = tab;
      card._render();
      assert.equal(/This mat is very firm: 74 mmHg/.test(html()), firm, tab);
    }
    card._drawerTab = "placement";
    card._render();
    assert.match(html(), dev === offline ? /tone-muted">Offline</ : firm ? /tone-warn">Very Firm</ : /tone-ok">Optimal</);
  }
});

test("two quick taps send one command and the switch is locked meanwhile", async () => {
  const gate = deferred();
  const { card, calls, html } = setup({ set_hardware_setting: () => gate.promise });
  await card._fetchData(true);
  card._drawerOpen = true;
  card._render();
  assert.match(SW(html(), "microphone_snoring"), /aria-checked="false"/);

  const first = card._toggleHardwareSetting("microphone_snoring", true);
  card._toggleHardwareSetting("microphone_snoring", false); // second tap while the first is in flight
  assert.equal(calls.filter((c) => c.type.endsWith("set_hardware_setting")).length, 1);
  card._render();
  const sw = SW(html(), "microphone_snoring");
  assert.match(sw, /aria-checked="true"/);
  assert.match(sw, /disabled/);

  gate.resolve({ hardware_settings: { microphone_snoring: true, sensitive_presence: true, high_frequency_sync: true } });
  await first;
  card._render();
  assert.match(SW(html(), "microphone_snoring"), /aria-checked="true"/);
  assert.doesNotMatch(SW(html(), "microphone_snoring"), /disabled/);
});

test("a failed save puts the saved value back", async () => {
  const { card, html } = setup({
    set_hardware_setting: () => {
      throw new Error("mat refused");
    },
  });
  await card._fetchData(true);
  card._drawerOpen = true;
  await card._toggleHardwareSetting("microphone_snoring", true);
  card._render();
  assert.match(SW(html(), "microphone_snoring"), /aria-checked="false"/);
  assert.equal(card._hwNotice, "mat refused");
});

test("a refresh that started before the tap cannot undo it", async () => {
  const slowFetch = deferred();
  const save = deferred();
  let n = 0;
  const { card } = setup({
    get_sleep_data: () => (++n === 1 ? slowFetch.promise : sleepData(MAC_A)),
    set_hardware_setting: () => save.promise,
  });
  const fetching = card._fetchData(true); // asks while the saved value is still "off"
  const tapping = card._toggleHardwareSetting("microphone_snoring", true);
  slowFetch.resolve(sleepData(MAC_A)); // the stale reply still says "off"
  await fetching;
  assert.equal(card._hwFor(MAC_A).microphone_snoring, true);
  save.resolve({ hardware_settings: { microphone_snoring: true } });
  await tapping;
  assert.equal(card._hwFor(MAC_A).microphone_snoring, true);
});

test("each mat keeps its own settings and its own lock", async () => {
  const gate = deferred();
  const { card, calls } = setup({ set_hardware_setting: () => gate.promise });
  card._hwSettings[MAC_A] = { microphone_snoring: false };
  card._hwSettings[MAC_B] = { microphone_snoring: false };
  const a = card._toggleHardwareSetting("microphone_snoring", true, MAC_A);
  const b = card._toggleHardwareSetting("microphone_snoring", true, MAC_B);
  assert.equal(calls.length, 2);
  gate.resolve({ hardware_settings: { microphone_snoring: true } });
  await Promise.all([a, b]);
  assert.equal(card._hwFor(MAC_B).microphone_snoring, true);
});
