import test from "node:test";
import assert from "node:assert/strict";
import { makeCard, device, sleepData, nightSeries, deferred, tick, MAC_A, MAC_B } from "./harness.mjs";

const history = () => ({ nights: [], history_rev: "r1", skip: 14 });

function detailFor(nightId, mac) {
  return { night_id: nightId, mac, series: nightSeries(30), available: true };
}

test("a slow reply for the previous night does not replace the one on screen", async () => {
  const slow = deferred();
  let call = 0;
  const { card } = makeCard(
    {
      get_sleep_data: (msg) =>
        ++call === 1
          ? slow.promise
          : sleepData(MAC_A, { night_detail: detailFor(msg.night_id, MAC_A) }),
      get_sleep_history: history,
    },
    { mac: MAC_A },
  );
  card._selectedMac = MAC_A;
  card._selectedNightId = "night-old";
  const first = card._fetchData(true);
  card._selectedNightId = "night-new";
  await card._fetchData(true);
  assert.equal(card._data.night_detail.night_id, "night-new");
  slow.resolve(sleepData(MAC_A, { night_detail: detailFor("night-old", MAC_A) }));
  await first;
  assert.equal(card._data.night_detail.night_id, "night-new");
  assert.equal(card._loading, false);
});

test("a reply for another mat is ignored even when it arrives last", async () => {
  const slow = deferred();
  let call = 0;
  const { card } = makeCard(
    {
      get_sleep_data: (msg) => (++call === 1 ? slow.promise : sleepData(msg.mac)),
      get_sleep_history: history,
    },
    {},
  );
  card._selectedMac = MAC_A;
  const first = card._fetchData(true);
  card._selectedMac = MAC_B;
  await card._fetchData(true);
  slow.resolve(sleepData(MAC_A));
  await first;
  assert.equal(card._data.device.mac, MAC_B);
});

test("the chart never draws a night other than the selected one", async () => {
  const { card, html } = makeCard(
    {
      get_sleep_data: () => sleepData(MAC_A, { night_detail: detailFor("night-old", MAC_A) }),
      get_sleep_history: history,
    },
    { mac: MAC_A },
  );
  card._selectedMac = MAC_A;
  card._selectedNightId = "night-old";
  await card._fetchData(true);
  assert.ok(card._activeDetail());
  card._selectedNightId = "night-other"; // the user picked another night; its data is on the way
  assert.equal(card._activeDetail(), null);
  card._loading = true;
  assert.match(card._renderHypnogramSvg(card._activeDetail()), /Loading this night/);
});

test("history is fetched once per revision, not on every refresh", async () => {
  const { card, calls } = makeCard(
    {
      get_sleep_data: () => sleepData(MAC_A, { history_rev: "r1", recent_nights: 2, overview: { nights: [{ night_id: "n2" }, { night_id: "n1" }] } }),
      get_sleep_history: () => ({ nights: [{ night_id: "old1" }, { night_id: "old2" }], history_rev: "r1", skip: 2 }),
    },
    { mac: MAC_A },
  );
  card._selectedMac = MAC_A;
  await card._fetchData(true);
  await tick();
  await card._fetchData(true);
  await tick();
  const hist = calls.filter((c) => c.type.endsWith("get_sleep_history"));
  assert.equal(hist.length, 1);
  assert.equal(hist[0].skip, 2);
  assert.deepEqual(card._overviewNights().map((n) => n.night_id), ["n2", "n1", "old1", "old2"]);
});
