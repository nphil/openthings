import test from "node:test";
import assert from "node:assert/strict";
import { makeCard, device, sleepData, deferred, tick, MAC_A, MAC_B } from "./harness.mjs";

const { OpenThingsCalibrationWizard, calibrationWasRunning } = await import(
  "../../custom_components/openthings/www/openthings-calibration-wizard.js?v=0.12.0"
);

const mat = (mac, name, extra = {}) => ({ mac, name, side: "single", firmware: 125, online: true, in_bed: false, ...extra });
const TWO = [mat(MAC_A, "Alex", { side: "left" }), mat(MAC_B, "Sam", { side: "right" })];
const ONE = [mat(MAC_A, "Alex")];

const state = (phase, extra = {}) => ({
  phase,
  part: "solo",
  session_id: phase === "idle" ? "" : "s2",
  rev: phase === "idle" ? 0 : 1,
  apply: null,
  started_at: phase === "idle" ? null : 2000,
  error: null,
  mats: [{ mac: MAC_A, name: "Alex", side: "single", link: "streaming", in_bed: false }],
  people: [{ mac: MAC_A, name: "Alex" }],
  step: null,
  steps: [],
  result: null,
  check: [],
  parts_done: { solo: [], together: false },
  calibrated_at: null,
  needs_recalibration: {},
  ...extra,
});
const BOTH = [
  { mac: MAC_A, name: "Alex", side: "left", link: "streaming", in_bed: false },
  { mac: MAC_B, name: "Sam", side: "right", link: "streaming", in_bed: false },
];
const step = (id, extra = {}) => ({
  index: 1, total: 5, id, who: [MAC_A], title: "Lie in your normal spot", instruction: "On your back.",
  seconds_left: 31, hold_s: 45, quality: "good", hint: "", ...extra,
});
const holding = (id = "normal", extra = {}) => state("hold", { step: step(id), steps: [{ id, title: "x", state: "active" }], ...extra });

function setup({ mats = ONE, callWS } = {}) {
  const wiz = new OpenThingsCalibrationWizard();
  const calls = [];
  const subs = [];
  wiz.hass = {
    callWS: async (msg) => {
      calls.push(msg);
      return callWS ? callWS(msg) : {};
    },
    connection: {
      subscribeMessage(cb, msg) {
        const sub = { cb, msg, closed: false };
        subs.push(sub);
        return Promise.resolve(() => {
          sub.closed = true;
        });
      },
    },
  };
  wiz.context = { mats: () => mats, refresh: async () => {}, isAdmin: () => true };
  wiz.open({ mac: MAC_A });
  return {
    wiz,
    calls,
    subs,
    push: (s, sub = subs.at(-1)) => sub.cb({ event: "state", state: s }),
    html: () => wiz.shadowRoot.root.innerHTML,
    tap(act, value) {
      assert.ok(wiz.shadowRoot.root.click(act, value), `no ${act} button on screen`);
      return tick();
    },
  };
}
const sent = (calls) => calls.map((c) => c.action || c.type.replace("openthings/calibration_session_", ""));

test("a screen is drawn from the state object alone", () => {
  const { wiz, push, html, subs, tap } = setup({ mats: [] });
  assert.equal(subs[0].msg.type, "openthings/calibration_session_subscribe");
  assert.equal(subs[0].msg.mac, MAC_A);
  push(holding());
  assert.match(html(), /Lie in your normal spot/);
  assert.match(html(), /data-live="secs">31</);
  assert.match(html(), /Good, hold still/);
  assert.match(html(), /Stop calibration/);
  push(state("failed_step", { step: step("edge", { hint: "You did not reach the edge." }) }));
  assert.match(html(), /You did not reach the edge/);
  assert.match(html(), /data-act="redo"/);
  assert.match(html(), /data-act="skip"/);
  push(state("result", { result: { accepted: true, reason: "Exits are noticed sooner.", mats: [{ mac: MAC_A, name: "Alex", limits: { ratio: 40 }, right_before: 3, right_after: 6, checked: 6, nights_checked: 4, nights_worse: 0 }] } }));
  assert.match(html(), /3 of 6/);
  assert.match(html(), /6 of 6/);
  assert.match(html(), /data-act="apply"/);
  wiz.close();
});

test("closing does not stop a session and reopening shows it again", async () => {
  const { wiz, push, html, subs, calls, tap } = setup();
  push(holding());
  assert.equal(calibrationWasRunning(), true);
  wiz.close();
  await tick();
  assert.equal(subs[0].closed, true);
  assert.equal(html(), "");
  wiz.open({ mac: MAC_A });
  push(holding("edge"));
  assert.match(html(), /Lie in your normal spot/);
  assert.doesNotMatch(html(), /data-act="start"/);
  assert.deepEqual(calls, []);
  push(state("done"));
  assert.equal(calibrationWasRunning(), false);
  wiz.close();
});

test("each action is sent once, and stop asks for a second tap", async () => {
  const gate = deferred();
  const { wiz, push, calls, tap } = setup({ callWS: () => gate.promise });
  push(state("idle"));
  tap("start");
  tap("start");
  assert.deepEqual(sent(calls), ["start"]);
  assert.deepEqual([calls[0].part, calls[0].mac, calls[0].placement], ["solo", MAC_A, "mattress"]);
  push(state("ready", { step: step("empty") }));
  tap("begin");
  tap("begin");
  push(holding());
  tap("cancel");
  assert.equal(calls.length, 2, "the first tap only asks");
  tap("cancel");
  tap("cancel");
  tap("cancel");
  assert.deepEqual(sent(calls), ["start", "begin", "cancel"]);
  push(state("failed_step", { step: step("edge") }));
  tap("redo");
  tap("redo");
  assert.equal(calls.at(-1).action, "redo");
  assert.equal(calls.length, 4);
  gate.resolve({});
  wiz.close();
});

test("an answer about an older session is ignored", async () => {
  const gate = deferred();
  const { wiz, push, html, subs, tap } = setup({ callWS: () => gate.promise });
  push(state("failed_step", { session_id: "s1", started_at: 1000, step: step("edge") }));
  const pending = tap("redo");
  push(holding());
  push(state("error", { session_id: "s1", started_at: 1000, error: { code: "x", message: "old trouble" } }));
  assert.match(html(), /Lie in your normal spot/);
  gate.reject({ code: "unknown", message: "old trouble" });
  await pending;
  assert.doesNotMatch(html(), /old trouble/);
  const old = subs[0];
  wiz.close();
  wiz.open({ mac: MAC_A });
  push(holding());
  push(state("error", { session_id: "s3", started_at: 3000, error: { code: "x", message: "stale feed" } }), old);
  assert.doesNotMatch(html(), /stale feed/);
  wiz.close();
});

test("the sound switch silences the chime and is remembered", () => {
  let tones = 0;
  let buzzes = 0;
  let closed = 0;
  const param = { setValueAtTime() {}, exponentialRampToValueAtTime() {}, value: 0 };
  window.AudioContext = class {
    currentTime = 0;
    resume() {}
    async close() {
      closed += 1;
    }
    createOscillator() {
      tones += 1;
      return { frequency: param, connect() {}, start() {}, stop() {} };
    }
    createGain() {
      return { gain: param, connect() {} };
    }
  };
  Object.defineProperty(window, "navigator", { configurable: true, value: { vibrate: () => (buzzes += 1) } });
  const { wiz, push, html, tap } = setup();
  push(state("ready", { step: step("empty") }));
  assert.equal(tones, 0, "nothing sounds just because the screen was opened");
  push(holding());
  assert.ok(tones > 0);
  const before = tones;
  push(holding("normal", { step: step("normal", { seconds_left: 30 }) }));
  assert.equal(tones, before, "one chime per instruction, not per update");
  tap("sound");
  assert.match(html(), /Sound off/);
  push(holding("edge"));
  assert.equal(tones, before);
  assert.equal(buzzes, 2, "vibration stays");
  wiz.close();
  const again = setup();
  again.push(state("idle"));
  assert.match(again.html(), /Sound off/);
  again.tap("sound");
  again.wiz.close();
  assert.equal(closed, 2, "closing the screen closes its audio");
  delete window.AudioContext;
});

test("reduced motion turns the moving indicators off", () => {
  const moving = () => state("move", { step: step("edge", { seconds_left: null, quality: "waiting" }) });
  for (const reduce of [false, true]) {
    window.matchMedia = () => ({ matches: reduce });
    const { wiz, push, html, tap } = setup();
    push(state("analysing"));
    assert.equal(/class="cw-spinner cw-spin"/.test(html()), !reduce);
    push(moving());
    assert.equal(/class="cw-ring cw-pulse"/.test(html()), !reduce);
    wiz.close();
  }
  delete window.matchMedia;
});

test("the last check is drawn, and each sleeper's turn can be skipped once", () => {
  const { wiz, push, html, calls, tap } = setup({ mats: TWO });
  const turn = (mac, title) =>
    state("checking", {
      step: step("check_out", { who: [mac], title }),
      check: [
        { mac: MAC_A, name: "Alex", seconds: mac === MAC_A ? null : 14, state: mac === MAC_A ? "waiting" : "passed" },
        { mac: MAC_B, name: "Sam", seconds: null, state: "waiting" },
      ],
    });
  push(turn(MAC_A, "Alex, get out of bed"));
  assert.match(html(), /Alex, get out of bed/);
  tap("skip");
  tap("skip");
  push(turn(MAC_B, "Sam, get out of bed"));
  assert.match(html(), /Noticed in 14 seconds/);
  tap("skip");
  assert.deepEqual(sent(calls), ["skip", "skip"]);
  wiz.close();
});

test("after a mat restart the last check counts down the empty-bed wait, and it can be skipped", () => {
  const { wiz, push, html, calls, tap } = setup({ mats: TWO });
  push(
    state("checking", {
      step: step("check_wait", { who: [], title: "Get out of bed", seconds_left: 432, hold_s: 600, quality: "good" }),
    }),
  );
  assert.match(html(), /data-live="secs">7:12</);
  assert.match(html(), /Skip the wait/);
  tap("skip");
  assert.deepEqual(sent(calls), ["skip"]);
  wiz.close();
});

test("bringing a session back shows nothing when none is running", () => {
  const { wiz, push, html, tap } = setup();
  wiz.close();
  wiz.open({ mac: MAC_A, restore: true });
  assert.equal(html(), "");
  push(state("idle"));
  assert.equal(wiz.isOpen, false);
  wiz.open({ mac: MAC_A, restore: true });
  push(holding());
  assert.match(html(), /Lie in your normal spot/);
  wiz.close();
});

test("a one-mat bed has no partner parts and draws one person", () => {
  const one = setup();
  one.push(state("idle"));
  assert.match(one.html(), /data-act="start"/);
  assert.doesNotMatch(one.html(), /Both together|Which part|Sam/);
  one.push(holding());
  assert.equal(one.html().match(/class="cw-key"/g).length, 1);
  one.wiz.close();

  const two = setup({ mats: TWO });
  two.push(state("idle"));
  assert.match(two.html(), /data-value="together"[^>]*disabled/);
  two.push(state("idle", { parts_done: { solo: [MAC_A, MAC_B], together: false } }));
  assert.match(two.html(), /data-value="together" aria-pressed="true"/);
  two.wiz.close();
});

test("what the nights taught is offered first, and nobody has to lie down for it", async () => {
  const nights = { nights: 14, nights_needed: 7, wrong_before: 182, wrong_after: 66, ready: true, in_use: false };
  const { wiz, push, html, calls, tap } = setup({ mats: TWO });
  push(state("idle", { mats: BOTH, nights }));
  assert.match(html(), /Learned from 14 nights/);
  assert.match(html(), /182 min[^]*66 min/);
  assert.match(html(), /Which part now/, "the guided parts stay");
  await tap("nights");
  assert.deepEqual([calls[0].type, calls[0].part, calls[0].mac], ["openthings/calibration_session_start", "nights", MAC_A]);

  push(state("result", { part: "nights", mats: BOTH, nights, result: { accepted: true, reason: "", mats: [
    { mac: MAC_A, name: "Alex", nights: 14, better_nights: 3, wrong_before: 113, wrong_after: 41 },
    { mac: MAC_B, name: "Sam", nights: 14, better_nights: 0, wrong_before: 3, wrong_after: 3 },
  ] } }));
  assert.match(html(), /113 min[^]*41 min[^]*better on 3 of 14 nights, worse on none[^]*Sam[^]*Stays as it is/);
  await tap("apply");
  assert.equal(calls[1].action, "apply");
  push(state("done", { rev: 3, part: "nights", mats: BOTH, nights: { ...nights, ready: false, in_use: true } }));
  assert.match(html(), /All done/);
  assert.doesNotMatch(html(), /Still to do|This part is saved/);
  // One mat uses it; later the other has something to gain as well.
  push(state("idle", { rev: 4, mats: BOTH, nights: { ...nights, in_use: true } }));
  assert.match(html(), /data-act="nights"/);
  wiz.close();
});

test("nights that prove nothing yet offer nothing", () => {
  const nights = { nights: 4, nights_needed: 7, wrong_before: 9, wrong_after: 9, ready: false, in_use: false };
  for (const [extra, text] of [
    [{}, /4 of 7 nights so far/],
    [{ nights: 9 }, /not shown better settings yet/],
    [{ in_use: true }, /checked again after every night[^]*Start by hand/],
  ]) {
    const { wiz, push, html } = setup({ mats: TWO });
    push(state("idle", { mats: BOTH, nights: { ...nights, ...extra } }));
    assert.match(html(), text);
    assert.doesNotMatch(html(), /data-act="nights"/);
    wiz.close();
  }
});

test("the settings say what the watch did for the night, and how to link one", () => {
  for (const [linked, watch, text] of [
    [[], null, /Optional: checks and corrects[^]*Link a watch/],
    [["sensor.watch"], null, /Linked: sensor\.watch\.[^]*Nothing for this night yet/],
    [["sensor.watch"], { compared: 581, agreed: 568, corrected: 13, awake_min: 5 }, /581 min compared, 98 % agreed, 13 corrected, 5 min proven awake/],
  ]) {
    const { card, html } = makeCard({}, { mac: MAC_A });
    const dev = { ...device(MAC_A), model: 63, watch_entities: linked };
    card._data = sleepData(MAC_A, { device: dev });
    card._data.night_detail = { ...(card._data.night_detail || {}), watch };
    card._selectedMac = MAC_A;
    card._drawerOpen = true;
    card._drawerTab = "bed";
    card._render();
    assert.match(html().replace(/\s+/g, " "), text);
  }
});

test("when it cannot start it says the one thing to do and offers no start", () => {
  for (const [extra, title] of [
    [{ firmware: 124 }, /Update the mat first/],
    [{ online: false }, /A mat is not reporting/],
    [{ in_bed: true }, /Get out of bed first/],
  ]) {
    const { wiz, push, html, calls, tap } = setup({ mats: [mat(MAC_A, "Alex", extra)] });
    push(state("idle", { mats: [] }));
    assert.match(html(), title);
    assert.doesNotMatch(html(), /data-act="start"/);
    assert.equal(wiz.shadowRoot.root.click("start"), false);
    assert.deepEqual(calls, []);
    wiz.close();
  }
});

test("the Placement tab offers the calibration and keeps the very firm note", () => {
  const { card, html } = makeCard({}, { mac: MAC_A });
  card._data = sleepData(MAC_A, {
    device: device(MAC_A),
    current: { in_bed: false, empty_pressure_high: true, bladder_pressure_mmhg: 74, idle_baseline_pressure: 7400 },
  });
  card._selectedMac = MAC_A;
  card._drawerOpen = true;
  card._drawerTab = "placement";
  card._render();
  assert.match(html(), /data-action="open-calibration">Calibrate this bed</);
  assert.match(html(), /This mat is very firm: 74 mmHg/);
});

test("every action names the screen it was tapped on, and a stale answer is silent", async () => {
  let fail = true;
  const { wiz, push, html, calls, tap } = setup({
    callWS: () => (fail ? Promise.reject({ code: "stale", message: "Out of date" }) : {}),
  });
  push(state("failed_step", { rev: 4, step: step("edge", { can_skip: true }) }));
  await tap("skip");
  assert.deepEqual([calls[0].session_id, calls[0].rev], ["s2", 4]);
  assert.doesNotMatch(html(), /Out of date/);
  assert.doesNotMatch(html(), /data-act="skip"[^>]*disabled/);
  fail = false;
  push(state("hold", { rev: 6, step: step("middle", { title: "Lie in the middle" }) }));
  push(state("failed_step", { rev: 5, step: step("edge") }));
  assert.match(html(), /Lie in the middle/, "an earlier step of the same session is ignored");
  wiz.close();
});

test("a step that may not be skipped offers no skip, while running or after it failed", () => {
  const { wiz, push, html, tap } = setup();
  for (const phase of ["failed_step", "checking"]) {
    push(state(phase, { rev: 2, step: step("check_out", { can_skip: false }) }));
    assert.doesNotMatch(html(), /data-act="skip"/);
  }
  wiz.close();
});

test("the last check ends by asking who stays in bed", async () => {
  const { wiz, push, html, calls, tap } = setup({ mats: TWO });
  const end = (extra) =>
    state("checking", {
      mats: BOTH,
      step: step("check_end", { who: [MAC_A, MAC_B], title: "Are you getting up?", can_skip: false, seconds_left: null, chosen: null, ...extra }),
    });
  push(end());
  assert.match(html(), /We are both out of bed/);
  assert.match(html(), /We stay in bed/);
  assert.doesNotMatch(html(), /data-act="skip"/);
  await tap("choose", "out");
  assert.deepEqual([calls[0].action, calls[0].value, calls[0].rev], ["finish", "out", 1]);
  push(end({ chosen: "out", hint: "Waiting for the bed to be empty." }));
  assert.match(html(), /Waiting for the bed to be empty/);
  assert.match(html(), /data-value="out" aria-pressed="true" disabled/);
  await tap("choose", "stay");
  assert.equal(calls.at(-1).value, "stay");
  wiz.close();
  const one = setup();
  one.push(state("checking", { step: step("check_end", { can_skip: false }) }));
  assert.match(one.html(), /I am out of bed/);
  assert.match(one.html(), /I stay in bed/);
  one.wiz.close();
});

test("settings that did not all arrive are shown per mat, with Try again", async () => {
  const { wiz, push, html, calls, tap } = setup({ mats: TWO });
  const apply = (name, settings) => ({
    state: name,
    mats: [
      { mac: MAC_A, name: "Alex", settings, text: "Has the new settings." },
      { mac: MAC_B, name: "Sam", settings: "old", text: "Still has the old settings." },
    ],
  });
  push(state("result", { result: { accepted: true, mats: [] }, apply: apply("sending", "unknown") }));
  assert.match(html(), /Sending the new settings/);
  assert.doesNotMatch(html(), /data-act="(apply|discard)"/);
  push(state("result", { result: { accepted: true, mats: [] }, apply: apply("failed", "new"), error: { code: "apply_partial", message: "Only one mat answered." } }));
  assert.doesNotMatch(html(), /Only one mat answered/, "the per-mat lines already say it");
  assert.match(html(), /Has the new settings/);
  assert.match(html(), /Still has the old settings/);
  assert.doesNotMatch(html(), /Keep the old ones|Nothing was changed/);
  await tap("apply");
  assert.equal(calls.at(-1).action, "apply");
  push(state("result", { rev: 2, result: { accepted: true, mats: [] }, apply: apply("failed", "old"), error: { code: "apply_failed", message: "Nothing stuck." } }));
  assert.match(html(), /Keep the old ones/);
  wiz.close();
});

test("when the hub unloads, the screen says so and drops its instructions", async () => {
  const { wiz, push, html, subs, tap } = setup();
  push(holding());
  subs[0].cb({ event: "ended" });
  await tick();
  assert.equal(subs[0].closed, true);
  assert.doesNotMatch(html(), /Lie in your normal spot/);
  assert.match(html(), /restarted/);
  assert.equal(calibrationWasRunning(), false);
  wiz.close();
});

const lose = () => {
  const events = {};
  const subscriptions = [];
  return {
    connected: true,
    subscriptions,
    addEventListener: (type, fn) => (events[type] = fn),
    removeEventListener: (type) => delete events[type],
    fire: (type) => events[type]?.(),
    events,
    subscribeMessage(cb, msg, options) {
      const sub = { cb, msg, options, closed: false };
      subscriptions.push(sub);
      return Promise.resolve(() => (sub.closed = true));
    },
  };
};

test("without a connection there is no countdown and no button, until a fresh state arrives", async () => {
  const connection = lose();
  const calls = [];
  const wiz = new OpenThingsCalibrationWizard();
  const hass = (conn) => ({ connection: conn, callWS: async (msg) => (calls.push(msg), {}) });
  wiz.hass = hass(connection);
  wiz.context = { mats: () => ONE, refresh: async () => {}, isAdmin: () => true };
  wiz.open({ mac: MAC_A });
  const html = () => wiz.shadowRoot.root.innerHTML;
  const [first] = connection.subscriptions;
  assert.deepEqual(first.options, { resubscribe: false });
  first.cb({ event: "state", state: holding() });
  connection.fire("disconnected");
  assert.match(html(), /Connection lost/);
  assert.match(html(), /stay where you are/);
  assert.doesNotMatch(html(), /data-live="secs"|Lie in your normal spot|data-act="(cancel|begin|skip|redo)"/);
  first.cb({ event: "state", state: holding() });
  assert.match(html(), /Connection lost/, "the dead subscription is not believed");
  connection.fire("ready");
  assert.equal(connection.subscriptions.length, 2);
  assert.match(html(), /Connection lost/);
  connection.subscriptions[1].cb({ event: "state", state: holding("edge", { rev: 9 }) });
  assert.match(html(), /data-live="secs">31</);

  const next = lose();
  wiz.hass = hass(next);
  await tick();
  assert.equal(connection.subscriptions[1].closed, true);
  assert.deepEqual(connection.events, {});
  assert.match(html(), /Connection lost/);
  next.subscriptions[0].cb({ event: "state", state: state("idle") });
  assert.match(html(), /data-act="start"/);

  // No connection at all for a moment, then one that is already up (its "ready" has been and gone).
  wiz.hass = hass(null);
  assert.match(html(), /Connection lost/);
  const later = lose();
  wiz.hass = hass(later);
  assert.equal(later.subscriptions.length, 1);
  later.subscriptions[0].cb({ event: "state", state: holding() });
  assert.match(html(), /data-live="secs">31</);
  wiz.close();
  assert.deepEqual(later.events, {});
});

test("a countdown tick patches the ring and line in place, and a new step starts at the top", () => {
  const { wiz, push, html } = setup();
  push(holding());
  const root = wiz.shadowRoot.root;
  const renders = root.renders;
  root.querySelector(".cw-body").scrollTop = 80;
  push(holding("normal", { step: step("normal", { seconds_left: 12, quality: "poor", hint: "Move over." }) }));
  assert.equal(root.renders, renders, "the buttons under the finger are not replaced");
  assert.match(html(), /data-live="secs">12</);
  assert.match(html(), /aria-label="12 seconds left"/);
  assert.match(html(), /class="cw-status cw-bad" data-live="status" role="status">Move over\.</);
  wiz.onAct("sound");
  assert.equal(root.querySelector(".cw-body").scrollTop, 80, "same instruction keeps its place");
  push(holding("edge", { step: step("edge", { title: "Move to the edge" }) }));
  assert.equal(root.querySelector(".cw-body").scrollTop, 0);
  wiz.onAct("sound");
  wiz.close();
});

test("the session says who is in it, whatever bed this phone shows", () => {
  const { wiz, push, html, tap } = setup({ mats: [mat("aa:bb:cc:dd:ee:09", "Guest")] });
  push(state("checking", { mats: BOTH, step: step("check_end", { can_skip: false }) }));
  assert.match(html(), /We are both out of bed/);
  push(state("hold", { rev: 2, mats: BOTH, step: step("normal", { who: [MAC_B] }) }));
  assert.match(html(), /class="cw-who">Sam</);
  assert.doesNotMatch(html(), /Guest/);
  wiz.close();
});

test("an idle push that says the bed is empty lifts the block", () => {
  const { wiz, push, html } = setup({ mats: [mat(MAC_A, "Alex", { in_bed: true })] });
  push(state("idle", { mats: [{ mac: MAC_A, name: "Alex", in_bed: true }] }));
  assert.match(html(), /Get out of bed first/);
  push(state("idle", { mats: [{ mac: MAC_A, name: "Alex", in_bed: false }] }));
  assert.match(html(), /data-act="start"/);
  wiz.close();
});

test("an answer that arrives after the hub has said more is dropped, also across idle", async () => {
  const gate = deferred();
  const { wiz, push, html, tap } = setup({ callWS: () => gate.promise });
  push(state("idle"));
  tap("start");
  push(holding());
  push(state("idle"));
  gate.resolve(holding());
  await tick();
  assert.match(html(), /data-act="start"/);
  assert.equal(calibrationWasRunning(), false);
  wiz.close();
});

test("a late refusal does not unlock the same button pressed again", async () => {
  const gates = [deferred(), deferred()];
  let n = 0;
  const { wiz, push, html, calls, tap } = setup({ callWS: () => gates[n++].promise });
  push(state("failed_step", { step: step("edge") }));
  tap("redo");
  push(holding("edge", { rev: 2 }));
  push(state("failed_step", { rev: 3, step: step("edge") }));
  tap("redo");
  gates[0].reject({ code: "unknown", message: "old trouble" });
  await tick();
  assert.doesNotMatch(html(), /old trouble/);
  tap("redo");
  assert.equal(calls.length, 2, "the second request still holds the button");
  wiz.close();
});

test("Close only closes; leaving an unfinished application is its own button that waits", async () => {
  const gate = deferred();
  const { wiz, push, html, calls, tap } = setup({ mats: TWO, callWS: () => gate.promise });
  const stuck = state("result", {
    mats: BOTH,
    result: { accepted: true, mats: [] },
    apply: { state: "failed", mats: [{ mac: MAC_A, name: "Alex", settings: "new", text: "Has the new settings." }] },
    error: { code: "apply_partial", message: "x" },
  });
  push(stuck);
  assert.match(html(), />Leave it like this</);
  await tap("close");
  assert.equal(wiz.isOpen, false);
  assert.deepEqual(calls, []);
  wiz.open({ mac: MAC_A });
  push(stuck);
  await tap("discard");
  assert.deepEqual(sent(calls), ["discard"]);
  assert.equal(wiz.isOpen, true);
  assert.match(html(), /data-act="discard" disabled/);
  gate.resolve({});
  wiz.close();
});

test("figures are called proposed until the mats have them", () => {
  const { wiz, push, html } = setup();
  push(state("result", { result: { accepted: true, mats: [{ mac: MAC_A, name: "Alex", limits: {}, right_before: 3, right_after: 6, checked: 6 }] } }));
  assert.match(html(), /Current settings[^]*New settings/);
  assert.doesNotMatch(html(), />Before<|>Now</);
  wiz.close();
});

test("a wake lock granted after the screen closed is given back", async () => {
  const gate = deferred();
  let released = 0;
  Object.defineProperty(window, "navigator", { configurable: true, value: { wakeLock: { request: () => gate.promise } } });
  const { wiz, push } = setup();
  push(holding());
  wiz.close();
  gate.resolve({ release: async () => (released += 1) });
  await tick();
  assert.equal(released, 1);
  delete window.navigator;
});

test("Open firmware settings goes to the mat that needs the update", async () => {
  const asked = [];
  const { wiz, push, tap } = setup({ mats: [mat(MAC_A, "Alex"), mat(MAC_B, "Sam", { firmware: 124 })] });
  wiz.context.openFirmware = (mac) => asked.push(mac);
  push(state("idle", { mats: [] }));
  await tap("firmware");
  assert.deepEqual(asked, [MAC_B]);

  const { card } = makeCard({ get_sleep_data: (m) => sleepData(m.mac, { device: device(m.mac) }) }, { mac: MAC_A });
  card._data = sleepData(MAC_A, { device: device(MAC_A) });
  card._selectedMac = MAC_A;
  card._fetchDevicesAndAreas = () => {};
  await card._openFirmwareOf(MAC_B);
  assert.equal(card._data.device.mac, MAC_B);
  assert.deepEqual([card._drawerOpen, card._drawerTab], [true, "device"]);

  // The selection moved on (a linked selector) while the old mat's details are still on screen.
  card._drawerOpen = false;
  card._data = sleepData(MAC_A, { device: device(MAC_A) });
  card._selectedMac = MAC_B;
  await card._openFirmwareOf(MAC_A);
  assert.deepEqual([card._selectedMac, card._data.device.mac, card._drawerOpen], [MAC_A, MAC_A, true]);

  const failing = makeCard({ get_sleep_data: () => Promise.reject(new Error("mat lookup failed")) }, { mac: MAC_A });
  failing.card._data = sleepData(MAC_A, { device: device(MAC_A) });
  failing.card._selectedMac = MAC_A;
  await failing.card._openFirmwareOf(MAC_B);
  assert.equal(failing.card._drawerOpen, false, "no drawer for one mat that would command another");
  assert.equal(failing.card._selectedMac, MAC_A);
  assert.match(failing.html(), /mat lookup failed/);
});

test("a detached card does not bring a calibration back until it is attached again", () => {
  localStorage.setItem("openthings_calib_active", "1");
  const { card } = makeCard({}, { mac: MAC_A });
  const opened = [];
  card._openCalibration = (how) => opened.push(how);
  card._data = sleepData(MAC_A, { device: device(MAC_A) });
  card._calibrationRestored = false;
  card.isConnected = false;
  card._render();
  assert.deepEqual(opened, []);
  card.isConnected = true;
  card.connectedCallback();
  assert.deepEqual(opened, [{ restore: true }]);
  localStorage.setItem("openthings_calib_active", "");
});

test("why a mat should be calibrated again is shown in the hub's words", () => {
  const { wiz, push, html } = setup();
  push(state("idle", { needs_recalibration: { [MAC_A]: "Alex's mat still has to get its old settings back." } }));
  assert.match(html(), /mat still has to get its old settings back/);
  assert.doesNotMatch(html(), /seems to have moved/);
  wiz.close();
});
