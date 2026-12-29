import test from "node:test";
import assert from "node:assert/strict";
import { makeCard, device, sleepData, MAC_A, MAC_B } from "./harness.mjs";

const now = () => Math.floor(Date.now() / 1000);
const inBed = { in_bed: true, sleep_stage: "awake", sleep_signal: "push", likely_asleep: false, asleep: false };

// The card while someone lies in bed: `sleptS` seconds of sleep so far, `score` or none.
function liveCard({ sleptS = 0, score = null, snap = {}, night = {} } = {}) {
  const current = { ...inBed, ...snap };
  const row = {
    night_id: "tonight", start_ts: now() - 45 * 60, end_ts: now() - 120, in_progress: true, completed: false,
    total_sleep_s: sleptS, withings_score: score, recovery_score: score, ...night,
  };
  const detail = {
    night_id: "tonight", start_ts: row.start_ts, end_ts: row.end_ts, in_progress: row.in_progress, completed: row.completed,
    withings_score: { score, pillars: score === null ? {} : { duration: 50 }, metrics: {} },
    recovery_score: { score, pillars: {}, insights: [] },
  };
  const { card } = makeCard();
  card._data = sleepData(MAC_A, { current, night_detail: detail, overview: { nights: [row] }, main_night_id: "tonight" });
  return card._renderNightDashboard();
}

test("a night without any sleep yet has no score, no verdict and no empty stage bars", () => {
  const html = liveCard();
  assert.match(html, /Not asleep yet/);
  assert.match(html, /In bed since [^<]+ · 45m/);
  assert.match(liveCard({ snap: { bed_entry_ts: now() - 5 * 60 } }), /In bed since [^<]+ · 5m/); // back from a break
  assert.match(html, /Your score comes after 3 hours of sleep/);
  assert.doesNotMatch(html, /Rest Needed|ot-tier-badge|ot-stage-grid|ot-pillars-box/);
});

test("the mat's word comes before its minutes: asleep or falling asleep, never 'Not asleep yet'", () => {
  const since = now() - 20 * 60;
  const asleep = liveCard({ snap: { likely_asleep: true, asleep: true, asleep_since_ts: since } });
  assert.match(asleep, /<div class="ot-metric-big">Asleep<\/div>/);
  assert.match(asleep, /Since [^<]+ · the details take up to 30 min/);
  const falling = liveCard({ snap: { likely_asleep: true } });
  assert.match(falling, /<div class="ot-metric-big">Falling asleep<\/div>/);
  for (const html of [asleep, falling]) assert.doesNotMatch(html, /Not asleep yet/);
});

test("a running night says 'So far', a finished one gets its verdict or the reason there is none", () => {
  const short = liveCard({ sleptS: 80 * 60 });
  assert.match(short, /So far/);
  assert.match(short, /Your score comes after 3 hours of sleep/);
  const late = liveCard({ sleptS: 4 * 3600, score: 40 });
  assert.match(late, /So far/);
  assert.doesNotMatch(late, /Rest Needed|Your score comes/);
  const over = { in_progress: false, completed: true };
  assert.match(liveCard({ sleptS: 4 * 3600, score: 40, night: over, snap: { in_bed: false } }), /Rest Needed/);
  const none = liveCard({ sleptS: 600, night: over, snap: { in_bed: false } });
  assert.match(none, /No score/);
  assert.match(none, /Too little sleep for a score/);
});

test("both sleepers' tiles show pulse, breathing and pressure, whatever one mat lacks at the moment", () => {
  const { card } = makeCard();
  const left = device(MAC_A, { in_bed: true, bed_id: "b", bed_side: "left", person_name: "Alex" });
  const right = device(MAC_B, { in_bed: true, bed_id: "b", bed_side: "right", person_name: "Sam" });
  const bed = { bed_id: "b", bed_name: "Bed", layout: "king", left_mac: MAC_A, right_mac: MAC_B, members: [left, right] };
  const vitals = { ...inBed, heart_rate: 75, respiratory_rate: 13, bladder_pressure: 7040 };
  card._data = sleepData(MAC_A, {
    device: left, bed, beds: [bed], devices: [left, right], current: vitals,
    partner: { ...right, current: { ...inBed, heart_rate: null, respiratory_rate: null, bladder_pressure: 8000 } },
  });
  const html = card._renderSharedBedStrip(left, card._data.partner, bed);
  const tiles = html.split('class="ot-side-pill').slice(1);
  assert.equal(tiles.length, 2);
  assert.match(tiles[0], /75 bpm · 13 br\/m/);
  assert.match(tiles[0], /70\.4 mmHg/);
  assert.match(tiles[1], /Waiting for pulse/);
  assert.match(tiles[1], /80\.0 mmHg/);
});
