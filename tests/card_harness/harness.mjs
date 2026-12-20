import "./dom_stub.mjs";

const mod = await import("../../custom_components/openthings/www/openthings-sleep-card.js");
export const { OpenThingsSleepCard, afibRuns, afibSummary, chartAxis, chartPath, nearestSampleIndex, normalizeMac, spotRecordingProblem } = mod;

// A card wired to a scripted Home Assistant. `handlers[type](msg)` answers a websocket call
// (it may return a promise); every call is recorded in `calls`.
export function makeCard(handlers = {}, config = {}) {
  const card = new OpenThingsSleepCard();
  const calls = [];
  card._config = { show_header: true, ...config };
  card._hass = {
    user: { is_admin: true },
    callWS: async (msg) => {
      calls.push(msg);
      const type = msg.type.replace(/^openthings\//, "");
      if (!handlers[type]) throw new Error(`unscripted call ${type}`);
      return handlers[type](msg);
    },
  };
  card.attachShadow({ mode: "open" });
  card._render();
  return { card, calls, html: () => card.shadowRoot.root.innerHTML };
}

export function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

export const tick = () => new Promise((r) => setTimeout(r, 0));

const MAC_A = "aa:bb:cc:dd:ee:01";
const MAC_B = "aa:bb:cc:dd:ee:02";
export { MAC_A, MAC_B };

export function device(mac, extra = {}) {
  return {
    mac,
    name: `Mat ${mac.slice(-2)}`,
    model: "WSM02",
    bed_side: "left",
    firmware_version: 105,
    last_seen: Math.floor(Date.now() / 1000) - 30,
    freshness: "fresh",
    in_bed: false,
    hardware_settings: { microphone_snoring: false, sensitive_presence: true, high_frequency_sync: true },
    ...extra,
  };
}

// One minute-by-minute series. `gaps` are [fromIndex, toIndex) ranges of minutes that were never recorded.
export function nightSeries(minutes, { t0 = 1_800_000_000, gaps = [], extra = {} } = {}) {
  const t = [];
  for (let i = 0; i < minutes; i++) {
    if (gaps.some(([a, b]) => i >= a && i < b)) continue;
    t.push(t0 + i * 60);
  }
  const n = t.length;
  const fill = (v) => Array.from({ length: n }, () => v);
  return {
    t,
    stage: fill(1),
    hr: fill(58),
    rr: fill(14),
    hrv_rmssd: fill(40),
    snoring: fill(0),
    mic_rms: fill(120),
    afib: fill(null),
    estimated: fill(0),
    ...extra,
  };
}

export function sleepData(mac, over = {}) {
  const dev = device(mac);
  return {
    configured: true,
    device: dev,
    partner: null,
    bed: null,
    beds: [],
    current: { in_bed: false, sleep_stage: "not_in_bed" },
    night_detail: null,
    overview: { nights: [] },
    history_rev: "r1",
    recent_nights: 14,
    ui_settings: {},
    devices: [dev],
    ...over,
  };
}
