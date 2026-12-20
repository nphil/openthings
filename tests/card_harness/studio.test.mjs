import test from "node:test";
import assert from "node:assert/strict";
import { makeCard, device, sleepData, MAC_A, MAC_B } from "./harness.mjs";

function studioCard() {
  const a = device(MAC_A, { calibration_profile: { base_mmhg: 31 } });
  const b = device(MAC_B);
  const ctx = makeCard({ calibration_command: () => ({ ok: true }) }, { mac: MAC_A });
  const { card } = ctx;
  card._selectedMac = MAC_A;
  card._data = sleepData(MAC_A, { device: a, devices: [a, b] });
  card._deviceList = { devices: [a, b] };
  return ctx;
}

test("opening the studio for another mat starts its calibration over", () => {
  const { card } = studioCard();
  card.openStudio(MAC_A);
  card._calibSpot.spots.push({ id: "s1", label: "Spot 1", score: 80 });
  card._calibSpot.emptyMmhg = 31;
  card.openStudio(MAC_B);
  assert.deepEqual(card._calibSpot.spots, []);
  assert.equal(card._calibSpot.emptyMmhg, null);
  assert.equal(card._studioMac, MAC_B);
  // coming back to the same mat keeps what was recorded for it
  card._calibSpot.spots.push({ id: "s2", label: "Spot 2", score: 70 });
  card.openStudio(MAC_B);
  assert.equal(card._calibSpot.spots.length, 1);
});

test("a recording with no live stream is refused, not scored from the last frame", async () => {
  const { card, calls } = studioCard();
  card.openStudio(MAC_A);
  card._calibMeta.supportsLive = true;
  card._calibLatest = { press_mmhg: 40, delta_mmhg: 9, bcg_amp: 1, ml_pct: 80, t: Date.now() };
  card._calibSpot.recordStartedAt = Date.now() - 10_000;
  card._calibSpot.recordEndsAt = Date.now();
  card._calibSpot.samples = [];
  await card._finishSpotRecording();
  assert.match(card._calibMeta.error, /nothing was scored/);
  assert.equal(card._calibSpot.spots.length, 0);
  assert.equal(calls.filter((c) => c.type.endsWith("calibration_command")).length, 0);
});

test("the hub's cached last frame is stamped with when it arrived and ignored once old", () => {
  const { card } = studioCard();
  card.openStudio(MAC_A);
  card._calibLatest = null;
  const old = { press_mmhg: 40, received_at: Date.now() / 1000 - 600 };
  card._onCalibEvent({ event: "status", last_frame: old });
  assert.equal(card._calibLatest, null);
  const recent = { press_mmhg: 41, received_at: Date.now() / 1000 - 1 };
  card._onCalibEvent({ event: "status", last_frame: recent });
  assert.equal(card._calibLatest?.cached, true);
  assert.ok(Date.now() - card._calibLatest.t < 3000);
});
