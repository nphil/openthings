import test from "node:test";
import assert from "node:assert/strict";
import { makeCard, device, sleepData, MAC_A } from "./harness.mjs";

const snap = { in_bed: true, sleep_stage: "deep", heart_rate: 55, respiratory_rate: 13, bladder_pressure: 5000, snoring_active: false };

test("a fresh mat shows its live values", () => {
  const { card } = makeCard();
  const m = card._extractSideMetrics(device(MAC_A, { in_bed: true }), snap);
  assert.equal(m.online, true);
  assert.equal(m.inBed, true);
  assert.equal(m.hrVal, 55);
  assert.equal(m.stageMeta.label, "Deep");
});

test("a stale mat is offline: no bed state, no vitals, no pressure", () => {
  const { card } = makeCard();
  const stale = device(MAC_A, { freshness: "stale", last_seen: Math.floor(Date.now() / 1000) - 7200 });
  const m = card._extractSideMetrics(stale, snap);
  assert.equal(m.online, false);
  assert.equal(m.inBed, false);
  assert.equal(m.hrVal, null);
  assert.equal(m.rrVal, null);
  assert.equal(m.pressMmhg, null);
  assert.equal(m.stageMeta.label, "No signal");
  assert.match(m.offlineText, /^Offline, last seen /);
});

test("a mat that never reported says so", () => {
  const { card } = makeCard();
  const never = device(MAC_A, { freshness: "never_seen", last_seen: 0 });
  const m = card._extractSideMetrics(never, snap);
  assert.equal(m.stageMeta.label, "Not seen yet");
  assert.equal(m.offlineText, "Not seen yet");
  assert.equal(m.hrVal, null);
});

test("the header and the page show a mat that is not reporting as such", async () => {
  const stale = device(MAC_A, { freshness: "stale", last_seen: Math.floor(Date.now() / 1000) - 7200 });
  const { card, html } = makeCard(
    {
      get_sleep_data: () => sleepData(MAC_A, { device: stale, devices: [stale], current: snap }),
      get_sleep_history: () => ({ nights: [], history_rev: "r1" }),
    },
    { mac: MAC_A },
  );
  card._selectedMac = MAC_A;
  await card._fetchData(true);
  const out = html();
  assert.match(out, /Offline/);
  assert.doesNotMatch(out, /Live now/i);
});
