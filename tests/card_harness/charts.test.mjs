import test from "node:test";
import assert from "node:assert/strict";
import { makeCard, nightSeries, afibSummary, chartAxis, nearestSampleIndex, MAC_A } from "./harness.mjs";

const T0 = 1_800_000_000;

function chartCard(series, metric = "hr", detailOn = false) {
  const { card } = makeCard();
  card._curveMetric = metric;
  card._detailOn = () => detailOn;
  const detail = { night_id: "n1", series };
  card._activeDetail = () => detail;
  return card;
}

const pathOf = (svg) => (svg.match(/<path d="([^"]+)" fill="none"/) || [])[1] || "";

test("bars sit where their timestamp is, so a gap leaves empty space", () => {
  // 120 minutes with a 60 minute hole in the middle: 60 samples before, 0 for an hour, then 60 after.
  const series = nightSeries(180, { gaps: [[60, 120]] });
  const card = chartCard(series);
  const svg = card._renderHypnogramSvg({ series });
  const xs = [...svg.matchAll(/<rect x="([\d.]+)" y="[\d.]+" width="[\d.]+" height="[\d.]+" rx="1.5"/g)].map((m) => Number(m[1]));
  assert.equal(xs.length, series.t.length);
  const axis = chartAxis(series.t);
  // The first minute after the hole starts two thirds of the way along a 180 minute night.
  const expected = (120 / 180) * 720;
  assert.ok(xs.some((x) => Math.abs(x - expected) < 0.2), `no bar near ${expected}`);
  assert.ok(Math.abs(axis.x(T0 + 120 * 60) - expected) < 0.01);
});

test("the curve lifts the pen across a gap and at a missing value", () => {
  const series = nightSeries(180, { gaps: [[60, 120]] });
  series.hr[10] = null;
  const card = chartCard(series);
  const path = pathOf(card._renderHypnogramSvg({ series }));
  assert.equal((path.match(/M/g) || []).length, 3); // before the null, after it, after the gap
});

test("the readout over a gap says there is no data", () => {
  const series = nightSeries(180, { gaps: [[60, 120]] });
  const card = chartCard(series);
  const inGap = T0 + 90 * 60;
  assert.match(card._formatScrubReadout(series, inGap, series.hr, "dflt"), /No data$/);
  assert.equal(nearestSampleIndex(series.t, inGap), -1);
  assert.equal(nearestSampleIndex(series.t, T0 + 59 * 60 + 10), 59);
});

test("snoring chart: sound level is not snoring, and a missing minute is not quiet", () => {
  const series = nightSeries(20, {
    extra: {},
  });
  series.snoring = series.t.map((_t, i) => (i === 3 ? 1 : i === 5 ? null : 0));
  series.mic_rms = series.t.map((_t, i) => (i === 5 ? null : 400)); // loud room, no snoring
  const card = chartCard(series, "snoring");
  const read = (i) => card._formatScrubReadout(series, series.t[i], card._getCurveSeries(series), "dflt");
  assert.match(read(2), /No snoring detected · sound level 400/);
  assert.match(read(3), /Snoring detected/);
  assert.match(read(5), /Snoring: no data · sound level: no data/);
  const svg = card._renderHypnogramSvg({ series });
  assert.match(svg, /<title>Snoring detected<\/title>/);
  assert.match(svg, /<title>No data<\/title>/);
});

test("without microphone data the snoring flags alone say snoring or quiet, never a level", () => {
  const series = nightSeries(10);
  delete series.mic_rms;
  series.snoring = series.t.map((_t, i) => (i === 4 ? 1 : 0));
  const card = chartCard(series, "snoring");
  assert.match(card._formatScrubReadout(series, series.t[4], card._getCurveSeries(series), "d"), /Snoring detected · sound level: no data/);
});

test("AFib: a null backend maximum is no data, and only asleep minutes count", () => {
  assert.deepEqual(afibSummary({ afib_max: null, afib_high_minutes: 0 }, { afib: [99], stage: [1] }), { afibMax: null, afibMins: 0 });
  const series = { afib: [90, 20, 80, 95], stage: [0, 1, 2, 0] }; // 90 and 95 are awake minutes
  assert.deepEqual(afibSummary({}, series), { afibMax: 80, afibMins: 1 });
  assert.deepEqual(afibSummary({ afib_max: 70, afib_high_minutes: 4 }, series), { afibMax: 70, afibMins: 4 });
});

test("AFib marks are drawn on asleep minutes only", () => {
  const series = nightSeries(10);
  series.stage = series.t.map((_t, i) => (i < 5 ? 0 : 1));
  series.afib = series.t.map(() => 90);
  const card = chartCard(series);
  const svg = card._renderHypnogramSvg({ series });
  const marks = [...svg.matchAll(/<rect x="([\d.]+)" y="186"[^>]*>/g)];
  assert.equal(marks.length, 1);
  assert.ok(Number(marks[0][1]) >= chartAxis(series.t).x(T0 + 5 * 60) - 0.1);
});

test("snoring clips minutes apart each get their own button with its time", () => {
  const series = nightSeries(300);
  series.snoring = series.t.map((_t, i) => (i >= 100 && i <= 104 ? 1 : 0));
  const card = chartCard(series, "snoring");
  card._hass = { ...(card._hass || {}), user: { is_admin: true } };
  const at = [T0 + 102 * 60 + 9, T0 + 92 * 60, T0 + 112 * 60 + 7]; // ten minutes apart, not in order
  const detail = { night_id: "n1", series, snore_clips: at.map((epoch) => ({ epoch, duration_s: 4.1 })) };
  card._activeDetail = () => detail;
  const list = card._renderClipList(detail);
  const buttons = [...list.matchAll(/<button type="button" class="([^"]+)" data-clip="(\d+)" aria-label="([^"]+)">.*?<span class="num">([^<]+)<\/span><\/button>/g)];
  assert.deepEqual(buttons.map((m) => Number(m[2])), [...at].sort((a, b) => a - b));
  assert.equal(new Set(buttons.map((m) => m[4])).size, 3); // told apart by their time
  assert.doesNotMatch(list, /left:/); // not placed on the time line, where they would cover each other
  assert.deepEqual(buttons.map((m) => / heard/.test(m[1])), [false, true, false]);
  assert.match(buttons[1][3], /^Play the clip from .*, snoring detected$/);
  assert.equal((card._renderHypnogramSvg(detail).match(/<circle /g) || []).length, 3);

  card._clip = { epoch: at[0], state: "playing" };
  const playing = card._renderClipList(detail);
  assert.match(playing, new RegExp(`class="ot-clip-btn heard on run" data-clip="${at[0]}" aria-label="Stop the clip`));
  assert.equal((playing.match(/<button /g) || []).length, (list.match(/<button /g) || []).length); // nothing is added, so nothing moves
  card._curveMetric = "hr";
  assert.equal(card._renderClipList(detail), "");
  assert.doesNotMatch(card._renderHypnogramSvg(detail), /<circle /);
});

test("a clip plays without the room's noise unless the original is chosen, and switching restarts it", async () => {
  const series = nightSeries(300);
  const card = chartCard(series, "snoring");
  const [first, second] = [T0 + 90 * 60, T0 + 100 * 60];
  const detail = { night_id: "n1", series, snore_clips: [first, second].map((epoch) => ({ epoch, duration_s: 16.5 })) };
  card._activeDetail = () => detail;
  card._selectedMac = MAC_A;
  const asked = [];
  card._hass.fetchWithAuth = async (url) => (asked.push(url), { ok: true, blob: async () => ({}) });
  const [oldAudio, oldCreate, oldRevoke] = [globalThis.Audio, URL.createObjectURL, URL.revokeObjectURL];
  const sounds = [];
  globalThis.Audio = class {
    constructor() { sounds.push(this); this.currentTime = 0; this.playing = false; }
    async play() { this.playing = true; }
    pause() { this.playing = false; }
    removeAttribute() {}
    load() {}
  };
  URL.createObjectURL = () => `blob:${sounds.length}`;
  URL.revokeObjectURL = () => {};
  const chosen = () => card._renderClipList(detail).match(/data-clip-sound="(\w+)" aria-pressed="true"/)[1];
  try {
    assert.equal(chosen(), "clean");
    await card._playClip(first);
    assert.match(asked[0], new RegExp(`/snore_clip/${encodeURIComponent(MAC_A)}/${first}\\?sound=clean$`));

    sounds[0].currentTime = 5.25; // a redraw picks the progress line up where the sound is
    assert.match(card._renderClipList(detail), /style="--clip-s:16.5s;--clip-at:-5.25s"/);

    card._setClipSound("original");
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(chosen(), "original");
    assert.match(asked[1], new RegExp(`/${first}\\?sound=original$`), "the same clip again, as recorded");
    assert.deepEqual(sounds.map((a) => a.playing), [false, true], "one sound at a time");

    card._setClipSound("original"); // already chosen: the playing clip goes on
    assert.equal(asked.length, 2);
    assert.match(card._renderClipList(detail), / on run" /);
    sounds[1].onpause(); // the phone takes the sound away: the button is a play button again
    assert.doesNotMatch(card._renderClipList(detail), / on /);
    card._stopClip();
    card._setClipSound("clean"); // nothing plays: nothing starts
    assert.equal(asked.length, 2);
    await card._playClip(second);
    assert.match(asked[2], new RegExp(`/${second}\\?sound=clean$`));
  } finally {
    card._stopClip(false);
    [globalThis.Audio, URL.createObjectURL, URL.revokeObjectURL] = [oldAudio, oldCreate, oldRevoke];
  }
});
