import test from "node:test";
import assert from "node:assert/strict";
import {
  makeCard, device, sleepData, nightSeries, tick, afibRuns, normalizeMac, MAC_A,
} from "./harness.mjs";

test("a mat configured in any MAC spelling gets its replies adopted", async () => {
  for (const cfg of ["AA:BB:CC:DD:EE:01", "aabbccddee01", "aa:bb:cc:dd:ee:01", "AA-BB-CC-DD-EE-01"]) {
    const { card, calls } = makeCard(
      {
        get_sleep_data: () => sleepData(MAC_A),
        get_sleep_history: () => ({ nights: [], history_rev: "r1", skip: 14 }),
      },
      {},
    );
    card.setConfig({ mac: cfg });
    assert.equal(card._selectedMac, MAC_A, cfg);
    await card._fetchData(true);
    assert.equal(calls[0].mac, MAC_A, cfg);
    assert.equal(card._data?.device?.mac, MAC_A, `reply adopted for ${cfg}`);
  }
  assert.equal(normalizeMac("not a mac"), "not a mac");
  assert.equal(normalizeMac(""), "");
});

test("a history page built from another revision than asked for is not adopted", async () => {
  let rev = "r0";
  const { card, calls } = makeCard(
    { get_sleep_history: () => ({ nights: [{ night_id: "n1" }], history_rev: rev, skip: 14 }) },
    {},
  );
  card._syncHistory(sleepData(MAC_A));
  await tick();
  await tick();
  assert.equal(card._history, null, "mismatched revision left out");
  assert.equal(card._historyAsk, null, "and asked for again on the next refresh");
  rev = "r1";
  card._syncHistory(sleepData(MAC_A));
  await tick();
  await tick();
  assert.equal(card._history.rev, "r1");
  assert.deepEqual(card._history.nights.map((n) => n.night_id), ["n1"]);
  assert.equal(calls.length, 2);
});

test("Last Night is the backend's main night, never a trailing nap", () => {
  const { card } = makeCard({}, {});
  card._data = sleepData(MAC_A, {
    main_night_id: "main",
    overview: { nights: [{ night_id: "nap" }, { night_id: "main" }] },
  });
  assert.equal(card._mainNightId(), "main");
  card._data = sleepData(MAC_A, { overview: { nights: [{ night_id: "x" }] } });
  assert.equal(card._mainNightId(), "x");
});

test("AFib warning bands end at a gap in the recording", () => {
  const t0 = 1_800_000_000;
  const series = {
    t: [t0, t0 + 60, t0 + 120, t0 + 7320, t0 + 7380, t0 + 7440],
    stage: [2, 2, 2, 2, 2, 0],
    afib: [90, 90, 10, 90, 90, 90],
  };
  assert.deepEqual(afibRuns(series), [[0, 2], [3, 5]]);
  const contiguous = { t: [0, 60, 120], stage: [2, 2, 2], afib: [90, 90, 90] };
  assert.deepEqual(afibRuns(contiguous), [[0, 3]]);
  const split = { t: [0, 60, 7200, 7260], stage: [2, 2, 2, 2], afib: [90, 90, 90, 90] };
  assert.deepEqual(afibRuns(split), [[0, 2], [2, 4]]);
});

test("the placement view follows the newest response, not the stale device list", () => {
  const now = Math.floor(Date.now() / 1000);
  const staleReg = device(MAC_A, { freshness: "fresh", last_seen: now - 5 });
  const { card, html } = makeCard({ list_devices: () => ({ devices: [] }) }, { mac: MAC_A });
  card._selectedMac = MAC_A;
  card._deviceList = { devices: [staleReg], areas: [] };
  card._data = sleepData(MAC_A, {
    device: device(MAC_A, { freshness: "stale", last_seen: now - 3 * 3600 }),
    current: { in_bed: true, sleep_stage: "deep", heart_rate: 61, bladder_pressure_mmhg: 50 },
  });
  card._drawerOpen = true;
  card._drawerTab = "placement";
  card._render();
  const out = html();
  assert.match(out, /Offline/);
  assert.doesNotMatch(out, /In Bed/);
  assert.doesNotMatch(out, /61 bpm/);

  // and the other way round: a mat that has just reported is no longer marked offline
  card._deviceList = { devices: [device(MAC_A, { freshness: "stale", last_seen: now - 3 * 3600 })], areas: [] };
  card._data = sleepData(MAC_A, {
    device: device(MAC_A, { freshness: "fresh", last_seen: now - 2 }),
    current: { in_bed: true, sleep_stage: "deep", heart_rate: 61, bladder_pressure_mmhg: 50 },
  });
  card._render();
  assert.match(html(), /In Bed/);
});
