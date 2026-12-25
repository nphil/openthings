import { OT_BRAND } from "./openthings-brand.js?v=0.11.7";
import "./openthings-onboarding-wizard.js?v=0.11.7";
import { createSupportReport, SUPPORT_REPORT_CSS } from "./openthings-support-report.js?v=0.11.7";

const STAGE_META = {
  0: { label: "Awake", color: "#f59e0b", row: 0 },
  3: { label: "REM", color: "#8b5cf6", row: 1 },
  1: { label: "Light", color: "#0ea5e9", row: 2 },
  2: { label: "Deep", color: "#4338ca", row: 3 },
};

function esc(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeImgUrl(url) {
  const s = String(url ?? "").trim();
  if (/^(\/|https?:\/\/|data:image\/)/i.test(s)) return s;
  return "";
}

function fmtDurMin(minutes) {
  if (minutes === null || minutes === undefined || Number.isNaN(Number(minutes))) return "--";
  const m = Math.max(0, Math.round(Number(minutes)));
  const h = Math.floor(m / 60);
  const rem = m % 60;
  return h > 0 ? `${h}h ${String(rem).padStart(2, "0")}m` : `${rem}m`;
}

function fmtDurSec(sec) {
  if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return "--";
  return fmtDurMin(Number(sec) / 60);
}

function fmtTime(epoch) {
  if (!epoch || epoch <= 0) return "--:--";
  const d = new Date(Number(epoch) * 1000);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

// Instant sleep status for one sleeper. Returns null when the data predates the instant-sleep fields
// (likely_asleep / sleep_signal), so older data renders exactly as before.
const AFIB_FLAG_PCT = 50;
const AFIB_MAX_STEP_S = 90; // a longer step between samples is a gap in the recording
const LOW_CONFIDENCE_NOTE_MIN = 20;
const hasNums = (arr) => Array.isArray(arr) && arr.some((v) => v !== null && v !== undefined && Number.isFinite(Number(v)));
const numOrNull = (v) => (v !== null && v !== undefined && Number.isFinite(Number(v)) ? Number(v) : null);
function liveSleepState(snap) {
  if (!snap || (snap.likely_asleep === undefined && snap.sleep_signal === undefined)) return null;
  if (!snap.in_bed) return { key: "away", label: "Away" };
  if (snap.asleep) {
    const ts = Number(snap.asleep_since_ts);
    return {
      key: "asleep",
      label: Number.isFinite(ts) && ts > 0 ? `Asleep since ${fmtTime(ts)}` : "Asleep",
    };
  }
  if (snap.likely_asleep) return { key: "falling", label: "Falling asleep" };
  return { key: "inbed", label: "In bed" };
}

function fmtDateShort(epoch) {
  if (!epoch || epoch <= 0) return "--";
  const d = new Date(Number(epoch) * 1000);
  return d.toLocaleDateString([], { month: "short", day: "numeric" });
}

function fmtHourCompact(epoch) {
  if (!epoch || epoch <= 0) return "";
  const d = new Date(Number(epoch) * 1000);
  const h = d.getHours();
  const suffix = h >= 12 ? "p" : "a";
  const h12 = h % 12 || 12;
  return `${h12}${suffix}`;
}

function localDayStart(d) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}

function localDateKey(epochOrDate) {
  const d = epochOrDate instanceof Date ? epochOrDate : new Date(Number(epochOrDate) * 1000);
  if (Number.isNaN(d.getTime())) return "";
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function addLocalDays(dateObj, days) {
  return new Date(dateObj.getFullYear(), dateObj.getMonth(), dateObj.getDate() + days);
}

function getWeekStartDate(dateObj, weekStart = "monday") {
  const base = localDayStart(dateObj);
  const dow = base.getDay(); // 0=Sun..6=Sat
  const offset = weekStart === "sunday" ? dow : (dow + 6) % 7;
  return addLocalDays(base, -offset);
}

function isDaytimeNap(night) {
  if (!night) return false;
  const sleepMin = Math.round(Number(night.total_sleep_s || 0) / 60);
  const startTs = Number(night.start_ts || 0);
  const startHr = startTs ? new Date(startTs * 1000).getHours() : 0;
  return sleepMin > 0 && sleepMin < 180 && startHr >= 9 && startHr <= 19;
}

function groupNightsByLocalDay(nights) {
  const map = new Map();
  for (const n of nights || []) {
    const anchorTs = Number(n.end_ts || n.start_ts || 0);
    if (!anchorTs) continue;
    const key = localDateKey(anchorTs);
    if (!key) continue;
    if (!map.has(key)) map.set(key, []);
    map.get(key).push(n);
  }
  for (const list of map.values()) {
    list.sort((a, b) => {
      const aNap = isDaytimeNap(a) ? 1 : 0;
      const bNap = isDaytimeNap(b) ? 1 : 0;
      if (aNap !== bNap) return aNap - bNap;
      return Number(b.total_sleep_s || 0) - Number(a.total_sleep_s || 0);
    });
  }
  return map;
}

function fmtWeekRange(weekStartDate) {
  const endDate = addLocalDays(weekStartDate, 6);
  const nowYear = new Date().getFullYear();
  const sMon = weekStartDate.toLocaleDateString([], { month: "short" });
  const eMon = endDate.toLocaleDateString([], { month: "short" });
  const sDay = weekStartDate.getDate();
  const eDay = endDate.getDate();
  const yrSuffix = endDate.getFullYear() !== nowYear ? `, ${endDate.getFullYear()}` : "";
  if (sMon === eMon) {
    return `${sMon} ${sDay} \u2013 ${eDay}${yrSuffix}`;
  }
  return `${sMon} ${sDay} \u2013 ${eMon} ${eDay}${yrSuffix}`;
}

function fmtWeekRelative(weekStartDate, weekStartPref) {
  const thisWeek = getWeekStartDate(new Date(), weekStartPref);
  const diffWeeks = Math.round((thisWeek.getTime() - weekStartDate.getTime()) / (7 * 86400000));
  if (diffWeeks <= 0) return "This week";
  if (diffWeeks === 1) return "Last week";
  return `${diffWeeks} weeks ago`;
}

function fmtBytesCompact(bytes) {
  const b = Number(bytes || 0);
  if (b <= 0) return "0 B";
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  return `${(b / (1024 * 1024)).toFixed(2)} MB`;
}

// `fresh` (reporting now), `stale` (stopped reporting) or `never_seen`, as the backend decides it.
function matFreshness(dev) {
  return dev?.freshness || (Number(dev?.last_seen || 0) > 0 ? "fresh" : "never_seen");
}

const CHART_W = 720;
// A silence between two samples longer than this is a gap in the recording, not a flat line.
const CHART_GAP_S = 180;

// Position by timestamp: the axis runs from the first minute to the end of the last one.
function chartAxis(t) {
  const t0 = Number(t[0]);
  const span = Math.max(60, Number(t[t.length - 1]) - t0 + 60);
  return {
    t0,
    span,
    x: (ts) => ((Number(ts) - t0) / span) * CHART_W,
    ts: (ratio) => t0 + ratio * span,
    minuteW: (60 / span) * CHART_W,
  };
}

// Index of the sample nearest to a timestamp, or -1 when the nearest one is further than a
// minute and a half away (the pointer is over a gap).
function nearestSampleIndex(t, ts) {
  let lo = 0;
  let hi = t.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (Number(t[mid]) < ts) lo = mid + 1;
    else hi = mid;
  }
  let best = lo;
  if (lo > 0 && Math.abs(Number(t[lo - 1]) - ts) <= Math.abs(Number(t[lo]) - ts)) best = lo - 1;
  return Math.abs(Number(t[best]) - ts) <= 90 ? best : -1;
}

// SVG path through the values, lifting the pen at a missing value or a gap in time.
function chartPath(t, vals, xOf, yOf) {
  const parts = [];
  let prevTs = null;
  let pen = false;
  for (let i = 0; i < t.length; i++) {
    const v = vals[i];
    if (v === null || v === undefined || !Number.isFinite(Number(v))) {
      pen = false;
      continue;
    }
    const ts = Number(t[i]);
    if (pen && prevTs !== null && ts - prevTs > CHART_GAP_S) pen = false;
    parts.push(`${pen ? "L" : "M"}${xOf(ts).toFixed(1)},${yOf(Number(v)).toFixed(1)}`);
    pen = true;
    prevTs = ts;
  }
  return parts.join(" ");
}

// Sleep stage codes of the minute series that count as asleep (light, deep, REM).
function isAsleepStage(code) {
  return code === 1 || code === 2 || code === 3;
}

// Peak and flagged minutes of the irregular-rhythm probability, asleep minutes only.
// Runs of flagged asleep minutes as [first, last + 1) sample indexes. A run ends at a gap in the
// recording, so two flagged minutes hours apart are never drawn as one long episode.
function afibRuns(series) {
  const runs = [];
  const len = Array.isArray(series?.afib) ? series.afib.length : 0;
  let runStart = -1;
  for (let i = 0; i <= len; i++) {
    const v = i < len && isAsleepStage(series.stage?.[i]) ? Number(series.afib[i]) : NaN;
    const hit = Number.isFinite(v) && v >= AFIB_FLAG_PCT;
    const gap = hit && runStart >= 0 && Number(series.t?.[i]) - Number(series.t?.[i - 1]) > AFIB_MAX_STEP_S;
    if (runStart >= 0 && (!hit || gap)) {
      runs.push([runStart, i]);
      runStart = -1;
    }
    if (hit && runStart < 0) runStart = i;
  }
  return runs;
}

function afibSummary(night, series) {
  if (night && Object.prototype.hasOwnProperty.call(night, "afib_max")) {
    const max = night.afib_max;
    if (max === null || max === undefined || !Number.isFinite(Number(max))) {
      return { afibMax: null, afibMins: 0 };
    }
    const mins = Number(night.afib_high_minutes);
    return { afibMax: Number(max), afibMins: Number.isFinite(mins) ? mins : 0 };
  }
  const vals = [];
  if (Array.isArray(series?.afib)) {
    series.afib.forEach((v, i) => {
      if (v !== null && v !== undefined && Number.isFinite(Number(v)) && isAsleepStage(series.stage?.[i])) {
        vals.push(Number(v));
      }
    });
  }
  return {
    afibMax: vals.length ? Math.max(...vals) : null,
    afibMins: vals.filter((v) => v >= AFIB_FLAG_PCT).length,
  };
}

// Calibration work belongs to one mat: its empty-bed pressure, recorded spots and live samples.
function emptySpotState() {
  return {
    emptyMmhg: null,
    recording: false,
    recordStartedAt: 0,
    recordEndsAt: 0,
    samples: [],
    spots: [],
    activeSpotId: "",
  };
}

// A spot is only scored from a real recording: enough live frames, spread over the recording,
// the newest one close to its end. Returns an error text, or "" when the samples are good.
const SPOT_MIN_SAMPLES = 8;
function spotRecordingProblem(samples, startedAt, endedAt) {
  if (!Array.isArray(samples) || samples.length < SPOT_MIN_SAMPLES) {
    return "No fresh live samples arrived during the recording; nothing was scored.";
  }
  const elapsed = Math.max(1, endedAt - startedAt);
  const first = Number(samples[0].t);
  const last = Number(samples[samples.length - 1].t);
  if (last - first < Math.min(6000, elapsed * 0.6) || endedAt - last > 3000) {
    return "The live stream stalled during the recording; nothing was scored.";
  }
  return "";
}

function formatNightTriggerMeta(activeNight, overview, snap, matFresh = true, mainNightId = "") {
  if (!activeNight) {
    return { label: "Last Night", isLive: false, isLastNight: true, isEmpty: true };
  }
  const now = new Date();
  const today = localDayStart(now);
  const anchorTs = Number(activeNight.end_ts || activeNight.start_ts || 0);
  const wakeDate = anchorTs ? localDayStart(new Date(anchorTs * 1000)) : today;
  const daysDiff = Math.round((today.getTime() - wakeDate.getTime()) / 86400000);
  const isLatest = Boolean(mainNightId && mainNightId === activeNight.night_id);
  const isLive = Boolean(matFresh && activeNight.in_progress && snap?.in_bed);
  const nap = isDaytimeNap(activeNight);

  if (isLive) {
    return { label: "Tonight", isLive: true, isLastNight: true, isEmpty: false };
  }
  if (!nap && (daysDiff === 0 || (isLatest && daysDiff === 1 && now.getHours() < 6))) {
    return { label: "Last Night", isLive: false, isLastNight: true, isEmpty: false };
  }
  if (nap && daysDiff === 0) {
    return { label: "Today · Nap", isLive: false, isLastNight: false, isEmpty: false };
  }
  const dayStr = wakeDate.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  const dayKey = localDateKey(wakeDate);
  const sameDayCount = (overview || []).filter((n) => localDateKey(n.end_ts || n.start_ts) === dayKey).length;
  let label = dayStr;
  if (sameDayCount > 1) {
    label = nap ? `${dayStr} · Nap` : `${dayStr} · ${fmtHourCompact(activeNight.start_ts || anchorTs)}`;
  }
  return { label, isLive: false, isLastNight: false, isEmpty: false };
}

function fmtSessionRange(startTs, endTs) {
  if (!startTs || !endTs) return "--:--";
  const spanS = Math.abs(Number(endTs) - Number(startTs));
  if (spanS >= 20 * 3600) {
    return `${fmtDateShort(startTs)} ${fmtTime(startTs)} - ${fmtDateShort(endTs)} ${fmtTime(endTs)}`;
  }
  return `${fmtTime(startTs)} - ${fmtTime(endTs)}`;
}

function buildNightLabels(nights) {
  // Always produce unique, unmistakable labels when multiple sessions end on the
  // same calendar day (e.g. a daytime nap + overnight sleep, or split sessions).
  const baseById = new Map();
  const counts = new Map();
  for (const n of nights) {
    const base = fmtDateShort(n.end_ts || n.start_ts);
    baseById.set(n.night_id, base);
    counts.set(base, (counts.get(base) || 0) + 1);
  }
  const labels = new Map();
  const used = new Set();
  for (const n of nights) {
    const base = baseById.get(n.night_id) || "--";
    let label = base;
    if ((counts.get(base) || 0) > 1) {
      const startTs = Number(n.start_ts || 0);
      const endTs = Number(n.end_ts || startTs);
      const startDay = fmtDateShort(startTs);
      const endDay = fmtDateShort(endTs);
      const sleepMin = Math.round(Number(n.total_sleep_s || 0) / 60);
      const startHr = startTs ? new Date(startTs * 1000).getHours() : 0;
      const isDaytimeNap = sleepMin > 0 && sleepMin < 180 && startHr >= 9 && startHr <= 19;
      if (startTs && endTs && endTs - startTs >= 24 * 3600 && startDay !== endDay) {
        const endDayNum = new Date(endTs * 1000).getDate();
        label = `${startDay}\u2013${endDayNum}`;
      } else if (isDaytimeNap) {
        label = `${base} · Nap`;
      } else {
        label = `${base} · ${fmtHourCompact(startTs || endTs)}`;
      }
      if (used.has(label)) {
        label = `${base} · ${fmtTime(startTs || endTs)}`;
      }
    }
    used.add(label);
    labels.set(n.night_id, label);
  }
  return labels;
}

function fmtAgo(epoch) {
  if (!epoch || epoch <= 0) return "never";
  const delta = Math.max(0, Math.round(Date.now() / 1000 - Number(epoch)));
  if (delta < 60) return `${delta}s ago`;
  if (delta < 3600) return `${Math.floor(delta / 60)}m ago`;
  if (delta < 86400) return `${Math.floor(delta / 3600)}h ago`;
  return `${Math.floor(delta / 86400)}d ago`;
}

function svgIco(name, size = 16) {
  const s = `width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"`;
  switch (name) {
    case "brand":
      return `<svg width="${size}" height="${size}" viewBox="0 0 64 64" fill="none" aria-hidden="true"><rect x="4" y="4" width="56" height="56" rx="14" fill="#14233C"/><path d="M 42 19 A 17 17 0 1 0 47 36" stroke="#38BDF8" stroke-width="4.5" stroke-linecap="round"/><circle cx="46" cy="23" r="3" fill="#2DD4BF"/><path d="M 18 33 H 24 L 28 26 L 32 39 L 36 29 L 39 33 H 45" stroke="#F8FAFC" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
    case "plus":
      return `<svg ${s}><path d="M12 5v14"/><path d="M5 12h14"/></svg>`;
    case "import":
      return `<svg ${s}><path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M5 20h14"/></svg>`;
    case "gear":
      return `<svg ${s}><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.08a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.08a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z"/></svg>`;
    case "close":
      return `<svg ${s}><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>`;
    case "bed":
      return `<svg ${s}><path d="M3 18v-5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v5"/><path d="M3 16h18"/><path d="M6 11V7a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v4"/></svg>`;
    case "upload":
      return `<svg ${s}><path d="M12 15V4"/><path d="m7 9 5-5 5 5"/><path d="M5 20h14"/></svg>`;
    case "heart":
      return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 21.35l-1.45-1.32C5.4 15.36 2 12.28 2 8.5 2 5.42 4.42 3 7.5 3c1.74 0 3.41.81 4.5 2.09C13.09 3.81 14.76 3 16.5 3 19.58 3 22 5.42 22 8.5c0 3.78-3.4 6.86-8.55 11.54L12 21.35z"/></svg>`;
    case "gauge":
      return `<svg ${s}><path d="M4.93 18.07A9.5 9.5 0 1 1 19.07 18.07"/><path d="M12 13l4-4"/><circle cx="12" cy="13" r="1.4"/></svg>`;
    case "calendar":
      return `<svg ${s}><rect x="3" y="4" width="18" height="18" rx="2.5"/><path d="M16 2v4"/><path d="M8 2v4"/><path d="M3 10h18"/></svg>`;
    case "chevron-down":
      return `<svg ${s}><path d="m6 9 6 6 6-6"/></svg>`;
    case "chevron-left":
      return `<svg ${s}><path d="m15 18-6-6 6-6"/></svg>`;
    case "chevron-right":
      return `<svg ${s}><path d="m9 18 6-6-6-6"/></svg>`;
    case "download":
      return `<svg ${s}><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/><path d="M12 15V3"/></svg>`;
    case "shield":
      return `<svg ${s}><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z"/><path d="m9 12 2 2 4-4"/></svg>`;
    default:
      return `<svg ${s}><circle cx="12" cy="12" r="9"/></svg>`;
  }
}

function computeSpotMetrics(emptyMmhg, occSamples) {
  if (!occSamples || !occSamples.length) return null;
  const press = occSamples
    .map((s) => Number(s.press_mmhg))
    .filter((v) => Number.isFinite(v))
    .sort((a, b) => a - b);
  if (!press.length) return null;
  const occMed = press[Math.floor(press.length / 2)];
  let deltaMed = 0;
  if (emptyMmhg !== null && emptyMmhg !== undefined && Number.isFinite(Number(emptyMmhg))) {
    deltaMed = Math.max(0, occMed - Number(emptyMmhg));
  } else {
    const deltas = occSamples
      .map((s) => Number(s.delta_mmhg))
      .filter((v) => Number.isFinite(v))
      .sort((a, b) => a - b);
    deltaMed = deltas.length ? Math.max(0, deltas[Math.floor(deltas.length / 2)]) : 0;
  }
  const bcgs = occSamples
    .map((s) => Math.max(0, Number(s.bcg_amp || 0)))
    .sort((a, b) => a - b);
  const bcgP75 = bcgs[Math.min(bcgs.length - 1, Math.floor(0.75 * bcgs.length))] || 0;
  const mlPeak = occSamples.reduce(
    (mx, s) => Math.max(mx, Math.max(0, Math.min(100, Number(s.ml_pct || 0)))),
    0
  );

  let headroomPts = 25;
  if (occMed > 100) headroomPts = Math.max(0, 5 - (occMed - 100) * 0.5);
  else if (occMed > 85) headroomPts = Math.max(5, 25 - (occMed - 85) * 1.25);

  let contrastPts = 0;
  if (deltaMed >= 10) contrastPts = 35;
  else if (deltaMed >= 4) contrastPts = 26 + (deltaMed - 4) * (9 / 6);
  else if (deltaMed >= 2) contrastPts = 16 + (deltaMed - 2) * 5;
  else contrastPts = Math.max(0, deltaMed * 8);

  let bcgPts = 0;
  if (bcgP75 >= 220) bcgPts = 25;
  else if (bcgP75 >= 140) bcgPts = 18 + (bcgP75 - 140) * (7 / 80);
  else if (bcgP75 >= 80) bcgPts = 10 + (bcgP75 - 80) * (8 / 60);
  else bcgPts = Math.max(0, bcgP75 * (10 / 80));

  const mlPts = 15 * Math.min(1, mlPeak / 75);
  const score = Math.max(0, Math.min(100, Math.round(headroomPts + contrastPts + bcgPts + mlPts)));
  const recDp = Math.round(Math.max(1.5, Math.min(7.0, 0.35 * deltaMed)) * 10) / 10;
  let recPf = 660;
  let profileLabel = "Direct / High Contrast";
  if (deltaMed < 2.2) {
    recPf = 520;
    profileLabel = "Plush / Deep Attenuation";
  } else if (deltaMed < 8.0) {
    recPf = 580;
    profileLabel = "Balanced Coupling";
  } else if (deltaMed < 18.0) {
    recPf = 620;
    profileLabel = "Responsive Layer";
  }

  let coaching = "Readable signal with moderate damping; save calibration to tune entry sensitivity for this depth.";
  if (occMed > 95) {
    coaching = "Peak pressure is near the 110 mmHg ceiling; check for a slat edge, bed hinge pinch, or folded pad.";
  } else if (deltaMed < 2.2 || bcgP75 < 100) {
    coaching = "Signal is heavily damped here; center under chest or try one layer closer to the body for stronger contrast.";
  } else if (score >= 80) {
    coaching = "Strong weight contrast, clean breathing wave, and clear BCG coupling across this placement stack.";
  }
  return {
    score,
    empty_mmhg: emptyMmhg !== null && emptyMmhg !== undefined ? Math.round(Number(emptyMmhg) * 100) / 100 : null,
    occupied_mmhg: Math.round(occMed * 100) / 100,
    delta_mmhg: Math.round(deltaMed * 100) / 100,
    headroom_mmhg: Math.round(Math.max(0, 110 - occMed) * 10) / 10,
    bcg_p75: Math.round(bcgP75),
    ml_peak: Math.round(mlPeak),
    recommended_dp_enter_min_mmhg: recDp,
    recommended_p_forest_enter: recPf,
    recommended_exit_empty_ticks: 15,
    profile_label: profileLabel,
    coaching,
  };
}

// Live heart rate and breathing view: opened on purpose, stops by itself.
const LIVE_MAX_MS = 120000; // the card stops the stream after this long
const LIVE_SERVER_MAX_S = 135; // the hub also ends it by itself if this card disappears
const LIVE_FW_MIN = 104; // mat firmware that can stream pressure on demand
const LIVE_WINDOW_S = 15; // seconds of trace on screen
const LIVE_STALE_MS = 5000; // no frames for this long: say we are waiting for the mat
const LIVE_GRID_S = 0.1; // one trace point per 0.1 s
// mmHg half-height floors: noise is never zoomed into a convincing-looking wave
const LIVE_AMP_FLOOR = { wave: 0.15, pulse: 0.02 };

// Pure helpers, exported so the card's own tests can exercise them.
// The backend accepts a MAC in any form and answers in lowercase colon form; the card keeps
// every MAC it selects or compares in that one form.
function normalizeMac(mac) {
  const raw = String(mac ?? "").trim().toLowerCase();
  const hex = raw.replace(/[^0-9a-f]/g, "");
  return hex.length === 12 ? hex.match(/../g).join(":") : raw;
}

export { afibRuns, afibSummary, chartAxis, chartPath, nearestSampleIndex, normalizeMac, spotRecordingProblem };

export class OpenThingsSleepCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this._hass = null;
    this._data = null;
    this._deviceList = null;
    this._selectedMac = "";
    this._reportMac = "";
    this._supportReport = createSupportReport({
      getHass: () => this._hass,
      getParams: () => ({ mac: this._reportMac || this._selectedMac }),
      wsPrefix: OT_BRAND.wsPrefix,
    });
    this._selectedBedId = "";
    this._selectedNightId = "";
    this._scoreMode = "withings"; // "withings" | "recovery"
    this._curveMetric = "hr"; // "hr" | "rr" | "hrv" | "snoring"
    this._scrubTs = null;
    this._scrubRaf = null;
    // Snoring clip playback and deletion (admin only). The audio element lives here because _render() rebuilds the DOM.
    this._clip = null; // { epoch, state: "loading" | "playing", audio, objUrl }
    this._clipToken = 0;
    this._clipError = "";
    this._clipDeleteConfirm = false;
    this._clipBusy = false;
    this._drawerOpen = false;
    this._drawerTab = "bed"; // "bed" | "placement" | "import" | "device"
    // Change Wi-Fi (Firmware tab). The password lives here only until the change is started.
    this._wifi = this._newWifiState("");
    this._wifiPoll = null;
    this._calendarOpen = false;
    this._calendarWeekStart = null;
    this._calendarAnchor = null;
    this._weekStartPref = this._readCachedWeekStart();
    this._exportBusy = "";
    this._exportNotice = "";
    this._onKeydownBound = (ev) => this._handleKeydown(ev);
    this._calibTimer = null;
    this._studioOpen = false;
    this._studioMac = "";
    this._calibRateHz = 5;
    this._calibSubId = 0;
    this._calibUnsub = null;
    this._calibSubToken = 0;
    this._calibRaf = 0;
    this._calibRecTimer = null;
    this._calibHistory = [];
    this._calibLatest = null;
    this._calibDraftDirty = false;
    this._calibSpot = emptySpotState();
    // The mat the spot state above belongs to; opening the studio for another mat starts it over.
    this._calibStateMac = "";
    this._studioGen = 0; // bumps each time the studio opens or closes: answers to an older one are dropped
    this._calibDraft = {
      dpEnterMin: 250,
      pForestEnter: 580,
      exitEmptyTicks: 15,
      calEnabled: true,
    };
    this._calibMeta = {
      connected: false,
      streamActive: false,
      ended: "",
      supportsLive: true,
      fwVersion: null,
      rttMs: null,
      rxFrames: 0,
      droppedFrames: 0,
      busy: false,
      error: "",
      notice: "",
      calibRev: 0,
      calAnchorActive: false,
    };
    // Live heart rate and breathing view (explicit and time-limited)
    this._liveOpen = false;
    this._liveMac = "";
    this._liveStatus = "idle"; // "idle" | "connecting" | "running" | "stopped"
    this._liveStopNote = "";
    this._liveError = "";
    this._liveLink = null; // why frames are (not) arriving, as the hub reports it
    this._liveStartedAt = 0;
    this._liveToken = 0;
    this._liveUnsub = null;
    this._liveEndsAt = 0;
    this._liveTick = null;
    this._liveRaf = 0;
    this._liveV = null;
    this._liveFrameAt = 0;
    this._liveHead = null; // { idx, at } newest trace index and when it arrived
    this._liveTraces = { wave: [], pulse: [] };
    this._liveAmp = { wave: LIVE_AMP_FLOOR.wave * 2, pulse: LIVE_AMP_FLOOR.pulse * 2 };
    this._liveColors = null;
    this._onVisibilityBound = () => this._handleVisibilityChange();
    this._lastSyncedSelect = null;
    this._importTab = "ha"; // "ha" | "file"
    this._importSources = null;
    this._importPreview = null;
    this._importLoading = false;
    this._importError = "";
    this._hwNotice = "";
    // One authoritative settings object per mat (the drawer and the studio both read it), the
    // mats with a change in flight, and a counter that tells a fetch it was overtaken.
    this._hwSettings = {};
    this._hwPending = new Set();
    this._hwVersion = 0;
    this._uploadFile = null;
    this._haImportCfg = {
      entryId: "",
      mode: "cloud_and_recorder",
      lookbackDays: 365,
      overwrite: false,
    };
    this._fileImportCfg = {
      lookbackDays: 0,
      overwrite: false,
    };
    this._loading = false;
    // Generation of the newest sleep-data request. A reply from an older one is dropped.
    this._fetchSeq = 0;
    // Nights older than the ones every refresh carries: {mac, rev, nights}, loaded on demand.
    this._history = null;
    this._historyAsk = null;
    this._overviewMemo = null;
    this._error = "";
    this._lastFetch = 0;
  }

  static getConfigElement() {
    return document.createElement(OT_BRAND.editorTag);
  }

  static getStubConfig() {
    return {
      title: "Sleep Insights",
      show_header: true,
    };
  }

  setConfig(config) {
    this._config = { show_header: true, ...(config || {}) };
    if (config?.mac && !this._selectedMac) {
      this._selectedMac = normalizeMac(config.mac);
    }
    if (config?.bed_id && !this._selectedBedId) {
      this._selectedBedId = config.bed_id;
    }
    if (this._hass) {
      this._fetchData(true);
    } else {
      this._render();
    }
  }

  connectedCallback() {
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", this._onVisibilityBound);
      document.addEventListener("keydown", this._onKeydownBound);
    }
  }

  disconnectedCallback() {
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", this._onVisibilityBound);
      document.removeEventListener("keydown", this._onKeydownBound);
    }
    this._stopCalibTimer();
    this._stopWifiPoll();
    this._closeStudio(true);
    this._closeLive(true);
    this._stopClip(false);
  }

  // ---- Change Wi-Fi (settings drawer, Firmware tab) ----------------------------------------

  _newWifiState(mac) {
    return { mac, open: false, loaded: false, scanning: false, scanned: false, aps: [], current: "", ssid: "", password: "", busy: false, error: "", job: null };
  }

  _stopWifiPoll() {
    if (this._wifiPoll) {
      window.clearInterval(this._wifiPoll);
      this._wifiPoll = null;
    }
  }

  // Someone in this mat's bed, or in its partner's: the mat restarts, which would cut sleep tracking.
  _wifiBedOccupied(mac) {
    const all = [...(this._data?.devices || []), ...(this._deviceList?.devices || [])];
    const me = all.find((d) => d.mac === mac);
    const bed = me?.bed_id || "";
    return all.some((d) => d.in_bed === true && (d.mac === mac || (bed && d.bed_id === bed)));
  }

  _wifiBlockedReason(dev) {
    if (!dev.wifi_remote && !dev.ble_mac) return "Needs the mat's Bluetooth address. Run the Setup Wizard for this mat once.";
    if (this._wifiBedOccupied(dev.mac)) return "Changing networks could interrupt sleep tracking. Try again when the bed is empty.";
    return "";
  }

  async _wifiLoadStatus(mac) {
    try {
      let job = await this._hass.callWS({ type: `${OT_BRAND.domain}/change_wifi_status`, mac });
      // A finished change from long ago is not news; a running one always is.
      if (job && job.state !== "running" && !this._wifi.job && Date.now() / 1000 - job.started_at > 1200) job = null;
      if (this._wifi.mac !== mac) return;
      const was = this._wifi.job?.state || "";
      this._wifi.loaded = true;
      this._wifi.job = job;
      if (job) this._wifi.open = true;
      if (job?.state === "running") {
        if (!this._wifiPoll) this._wifiPoll = window.setInterval(() => this._wifiLoadStatus(mac), 2000);
      } else {
        this._stopWifiPoll();
        if (was === "running" && job?.state === "done") this._fetchDevicesAndAreas();
      }
      if (!job && !was) return;
      if (job?.state === "running" && was === "running" && this._paintWifi()) return;
      if (this._drawerOpen && this._drawerTab === "device") this._render();
    } catch (_e) {
      this._stopWifiPoll();
    }
  }

  _wifiProgressHtml(job) {
    const left = job.deadline_at ? Math.max(0, Math.round(job.deadline_at - Date.now() / 1000)) : 0;
    const clock = job.deadline_at ? ` (${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} left)` : "";
    // While the hub waits for the mat's Bluetooth, unplugging it is the quick way, not a risk.
    return job.stage === "waking" ? `${esc(job.label)}${clock}.` : `${esc(job.label)}${clock}. Do not unplug the mat.`;
  }

  // Update the progress line in place; a full render would reset the drawer's scroll position.
  _paintWifi() {
    const el = this.shadowRoot?.querySelector('[data-wifi="progress"]');
    if (!el || !this._wifi.job) return false;
    el.innerHTML = this._wifiProgressHtml(this._wifi.job);
    return true;
  }

  async _wifiScan() {
    const w = this._wifi;
    const dev = this._deviceList?.devices?.find((d) => d.mac === w.mac);
    if (!dev?.ble_mac || w.scanning) return;
    w.scanning = true;
    w.scanStarted = Date.now();
    w.error = "";
    this._render();
    // Tick the waiting line in place (a full render would reset the drawer's scroll position).
    const tick = window.setInterval(() => {
      const el = this.shadowRoot?.querySelector('[data-wifi="scan"]');
      if (el) el.innerHTML = this._wifiScanHtml();
    }, 1000);
    try {
      const res = await this._hass.callWS({ type: `${OT_BRAND.domain}/ble_scan_wifi`, address: dev.ble_mac, mac: w.mac });
      w.aps = Array.isArray(res?.networks) ? res.networks : [];
      w.current = String(res?.current_ssid || "");
      w.scanned = true;
    } catch (err) {
      w.error = `Could not scan over Bluetooth: ${err?.message || err} You can also type the network name below.`;
    } finally {
      window.clearInterval(tick);
      w.scanning = false;
      this._render();
    }
  }

  _wifiScanHtml() {
    const s = Math.max(0, Math.round((Date.now() - (this._wifi.scanStarted || Date.now())) / 1000));
    const clock = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    // A mat on firmware 112+ with an empty bed gets a wake packet and answers within seconds.
    const dev = this._deviceList?.devices?.find((d) => d.mac === this._wifi.mac);
    const instant = Number(dev?.firmware_version ?? 0) >= 112 && !this._wifiBedOccupied(this._wifi.mac);
    const answer = instant
      ? "It usually answers within about 10 seconds. If it does not, it answers at its next check-in, within 4 minutes."
      : "It answers at its next check-in, usually within 4 minutes.";
    return `Waking the mat's Bluetooth (${clock}). ${answer} To skip the wait, unplug the mat's power for 3 seconds and plug it back in.`;
  }

  async _wifiStart() {
    const w = this._wifi;
    if (w.busy || !w.ssid.trim()) return;
    w.busy = true;
    w.error = "";
    this._render();
    try {
      w.job = await this._hass.callWS({ type: `${OT_BRAND.domain}/change_wifi`, mac: w.mac, ssid: w.ssid.trim(), password: w.password, bluetooth: Boolean(w.bluetooth) });
      if (!this._wifiPoll) this._wifiPoll = window.setInterval(() => this._wifiLoadStatus(w.mac), 2000);
    } catch (err) {
      w.error = err?.message || "Could not start the change. Check the Home Assistant connection.";
    } finally {
      w.password = "";
      w.busy = false;
      this._render();
    }
  }

  // Shown on the Placement tab and next to "Reboot Mat": a restart pumps in more air.
  // The empty pressure of a mat that stopped reporting is old news, so it is left out.
  _firmMatNote(dev) {
    const snap = this._data?.current;
    if (!snap?.empty_pressure_high || matFreshness(this._latestDeviceSummary(dev.mac) || dev) !== "fresh") return "";
    const mmhg = Math.round(Number(snap.idle_baseline_pressure) / 100);
    return `<div class="ot-alert-mini">This mat is very firm: ${mmhg} mmHg with the bed empty, usually 30 to 50. To let the extra air out, unplug it for 10 seconds with nobody in the bed, plug it back in and stay off the bed for 10 minutes. <strong>Reboot Mat</strong> does not do this and can pump in more air.</div>`;
  }

  _renderWifiPanel(dev) {
    const w = this._wifi;
    if (!w.open) return "";
    const job = w.job;
    const blocked = this._wifiBlockedReason(dev);
    const remote = dev.wifi_remote && !w.bluetooth;
    let inner;
    if (job?.state === "running") {
      inner = `
        <div class="ot-alert-mini" role="status" data-wifi="progress">${this._wifiProgressHtml(job)}</div>
        <div class="ot-muted-text">${job.stage.startsWith("waiting_") && job.stage !== "waiting_checkin" ? "If the new network cannot reach Home Assistant, the mat will try its old network again." : "The mat restarts after saving the network."}</div>`;
    } else if (job?.state === "done") {
      inner = `
        <div class="ot-alert-mini ot-ok-txt" role="status">The mat checked in again from its new network${job.ip ? ` (${esc(job.ip)})` : ""}.</div>
        <div class="ot-foot"><button class="ot-btn ot-btn-primary" data-action="wifi-close">Done</button></div>`;
    } else if (job?.state === "failed") {
      inner = `
        <div class="ot-alert-mini ot-err-txt" role="alert">${esc(job.error)}${job.hint && !job.error.includes(job.hint) ? ` ${esc(job.hint)}` : ""}</div>
        <div class="ot-muted-text">If it keeps failing, use Copy report for GitHub below.</div>
        <div class="ot-foot">
          <button class="ot-btn ot-btn-soft" data-action="wifi-close">Close</button>
          <button class="ot-btn ot-btn-primary" data-action="wifi-retry">Try again</button>
        </div>`;
    } else {
      const options = w.aps
        .map((ap) => `<option value="${esc(ap.ssid)}" ${ap.ssid === w.ssid ? "selected" : ""}>${esc(ap.ssid)}${ap.ssid === w.current ? " (current)" : ""} (${esc(ap.rssi)} dBm)</option>`)
        .join("");
      const canStart = !blocked && !w.busy && !w.scanning && w.ssid.trim();
      inner = `
        <div class="ot-muted-text">${remote ? "Enter the network Home Assistant is on. The mat gets the details at its next encrypted check-in. No Bluetooth or restart needed." : "Choose a network that can reach Home Assistant. Bluetooth setup restarts the mat after it saves the network."}</div>
        ${dev.wifi_remote && dev.ble_mac ? `<button class="ot-btn ot-btn-soft" data-action="wifi-mode" ${w.scanning || w.busy ? "disabled" : ""}>${remote ? "Use Bluetooth recovery" : "Use Wi-Fi instead"}</button>` : ""}
        ${blocked ? `<div class="ot-alert-mini ot-err-txt" role="status">${esc(blocked)}</div>` : ""}
        ${w.aps.length ? `<div class="ot-field"><label for="ot-wifi-pick">Networks the mat can see</label><select id="ot-wifi-pick" class="ot-input"><option value="">Choose a network...</option>${options}</select></div>` : ""}
        ${w.scanning ? `<div class="ot-muted-text" role="status" data-wifi="scan">${this._wifiScanHtml()}</div>` : ""}
        <div class="ot-field"><label for="ot-wifi-ssid">Wi-Fi name (2.4 GHz only)</label><input id="ot-wifi-ssid" class="ot-input" type="text" autocomplete="off" value="${esc(w.ssid)}" /></div>
        <div class="ot-field"><label for="ot-wifi-pass">Wi-Fi password</label><input id="ot-wifi-pass" class="ot-input" type="password" autocomplete="new-password" placeholder="Leave empty if there is no password" value="${esc(w.password)}" /></div>
        ${w.error ? `<div class="ot-alert-mini ot-err-txt" role="alert">${esc(w.error)}</div>` : ""}
        <div class="ot-foot">
          <button class="ot-btn ot-btn-soft" data-action="wifi-close">Cancel</button>
          ${remote ? "" : `<button class="ot-btn ot-btn-soft" data-action="wifi-scan" ${w.scanning || !dev.ble_mac || blocked ? "disabled" : ""}>${w.scanned ? "Scan again" : "Scan networks"}</button>`}
          <button class="ot-btn ot-btn-primary" data-action="wifi-start" ${canStart ? "" : "disabled"}>${w.busy ? "Starting..." : remote ? "Change Wi-Fi" : "Join network"}</button>
        </div>`;
    }
    return `<div class="ot-panel" id="ot-wifi-panel"><h4>Change Wi-Fi</h4>${inner}</div>`;
  }

  _readCachedWeekStart() {
    try {
      const v = String(window.localStorage?.getItem("openthings_week_start") || "").toLowerCase();
      return v === "sunday" ? "sunday" : "monday";
    } catch (_e) {
      return "monday";
    }
  }

  _getWeekStart() {
    const cfg = String(this._config?.week_start || "").trim().toLowerCase();
    if (cfg === "monday" || cfg === "sunday") return cfg;
    const srv = String(this._data?.ui_settings?.week_start || "").trim().toLowerCase();
    if (srv === "monday" || srv === "sunday") return srv;
    return this._weekStartPref === "sunday" ? "sunday" : "monday";
  }

  async _setWeekStart(val) {
    const norm = String(val || "").trim().toLowerCase() === "sunday" ? "sunday" : "monday";
    this._weekStartPref = norm;
    try {
      window.localStorage?.setItem("openthings_week_start", norm);
    } catch (_e) {
      // storage optional
    }
    if (this._data) {
      this._data = {
        ...this._data,
        ui_settings: { ...(this._data.ui_settings || {}), week_start: norm },
      };
    }
    if (this._calendarWeekStart) {
      this._calendarWeekStart = getWeekStartDate(addLocalDays(this._calendarWeekStart, 3), norm);
    }
    this._render();
    if (this._hass) {
      try {
        await this._hass.callWS({
          type: `${OT_BRAND.wsPrefix}/set_ui_setting`,
          setting: "week_start",
          value: norm,
        });
      } catch (_e) {
        // local preference still active
      }
    }
  }

  _handleKeydown(ev) {
    if (ev.key !== "Escape") return;
    if (this._liveOpen) {
      this._closeLive();
      return;
    }
    if (this._calendarOpen) {
      this._closeCalendar();
    } else if (this._studioOpen) {
      this._closeStudio();
    } else if (this._drawerOpen) {
      this._closeDrawer();
    }
  }

  _openCalendar(triggerEl = null) {
    const weekStart = this._getWeekStart();
    const overview = this._overviewNights();
    const targetId = this._selectedNightId || this._data?.night_detail?.night_id || overview[0]?.night_id;
    const activeNight = overview.find((n) => n.night_id === targetId) || overview[0] || null;
    const anchorDate = activeNight
      ? new Date(Number(activeNight.end_ts || activeNight.start_ts) * 1000)
      : new Date();
    this._calendarWeekStart = getWeekStartDate(anchorDate, weekStart);

    if (triggerEl && typeof window !== "undefined") {
      const rect = triggerEl.getBoundingClientRect();
      const vw = window.innerWidth || 1024;
      const vh = window.innerHeight || 768;
      const popW = Math.min(448, Math.max(300, vw - 24));
      const left = Math.max(12, Math.min(rect.left, vw - popW - 12));
      const spaceBelow = vh - rect.bottom - 16;
      const placeAbove = spaceBelow < 320 && rect.top > 320;
      const top = placeAbove ? Math.max(12, rect.top - 8) : Math.min(vh - 120, rect.bottom + 8);
      this._calendarAnchor = { left, top, width: popW, placeAbove };
    } else {
      this._calendarAnchor = null;
    }
    this._calendarOpen = true;
    this._render();
  }

  _closeCalendar() {
    if (!this._calendarOpen) return;
    this._calendarOpen = false;
    this._render();
  }

  _shiftCalendarWeek(deltaWeeks) {
    const weekStart = this._getWeekStart();
    const thisWeek = getWeekStartDate(new Date(), weekStart);
    const cur = this._calendarWeekStart || thisWeek;
    const next = addLocalDays(cur, deltaWeeks * 7);
    if (next.getTime() > thisWeek.getTime()) return;
    this._calendarWeekStart = next;
    this._render();
  }

  _selectNight(nightId, { closeCalendar = false, scrollToBar = false } = {}) {
    if (!nightId) return;
    this._selectedNightId = nightId;
    this._scrubTs = null;
    if (closeCalendar) {
      this._calendarOpen = false;
    }
    this._render();
    this._fetchData(true);
    if (scrollToBar) {
      const root = this.shadowRoot?.querySelector("#ot-card-root") || this.shadowRoot;
      root?.querySelector(".ot-night-bar")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  async _downloadExport(fmt = "zip") {
    if (!this._hass || !this._selectedMac || this._exportBusy) return;
    this._exportBusy = fmt;
    this._exportNotice = "";
    this._importError = "";
    this._render();
    try {
      const token = this._hass.auth?.data?.access_token;
      const base = OT_BRAND.exportUrl || `/api/${OT_BRAND.domain}/export`;
      const url = `${base}?mac=${encodeURIComponent(this._selectedMac)}&format=${encodeURIComponent(fmt)}`;
      const resp = await fetch(url, {
        method: "GET",
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!resp.ok) {
        let msg = `HTTP ${resp.status}`;
        try {
          const j = await resp.json();
          if (j?.error) msg = j.error;
        } catch (_e) {
          // ignore
        }
        throw new Error(msg);
      }
      const blob = await resp.blob();
      const cd = resp.headers.get("Content-Disposition") || "";
      const match = cd.match(/filename="([^"]+)"/i);
      const filename = match ? match[1] : `openthings_sleep.${fmt}`;
      const dlUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = dlUrl;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(dlUrl), 15000);
      this._exportNotice = `Downloaded ${filename} (${fmtBytesCompact(blob.size)}).`;
    } catch (err) {
      this._importError = err?.message || "Could not export sleep data.";
    } finally {
      this._exportBusy = "";
      this._render();
    }
  }

  _handleVisibilityChange() {
    if (typeof document === "undefined") return;
    if (this._liveOpen && document.visibilityState === "hidden") {
      this._stopLive("Stopped because the page was hidden. Start again to keep watching.");
    }
    if (!this._studioOpen) return;
    if (document.visibilityState === "hidden") {
      this._stopCalibStream();
    } else if (this._studioOpen && this._studioMac && this._calibMeta.supportsLive) {
      this._startCalibStream(this._studioMac);
    }
  }

  _startCalibTimer() {
    this._stopCalibTimer();
    this._calibTimer = window.setInterval(() => {
      if (this._drawerOpen && this._drawerTab === "placement" && !this._studioOpen) {
        if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
        this._fetchData(true);
      } else {
        this._stopCalibTimer();
      }
    }, 3000);
  }

  _stopCalibTimer() {
    if (this._calibTimer) {
      window.clearInterval(this._calibTimer);
      this._calibTimer = null;
    }
  }

  _closeDrawer() {
    this._drawerOpen = false;
    this._stopCalibTimer();
    this._render();
  }

  _getStudioDevice() {
    const targetMac = this._studioMac || this._selectedMac || this._data?.device?.mac || "";
    const devices = this._deviceList?.devices || [];
    return (
      devices.find((d) => d.mac === targetMac) ||
      (this._data?.device?.mac === targetMac ? this._data.device : null) ||
      this._data?.device ||
      devices[0] ||
      null
    );
  }

  // ---- Live heart rate and breathing -------------------------------------------------

  _liveSupportsFw(d) {
    if (!d) return false;
    const fw = d.firmware_version !== undefined && d.firmware_version !== null ? Number(d.firmware_version) : null;
    return Boolean(d.supports_live_calibration || (fw !== null && fw >= LIVE_FW_MIN && fw < 1000));
  }

  _liveSleepers() {
    const dev = this._data?.device;
    if (!dev) return [];
    const bed = this._data?.bed;
    const partner = this._data?.partner || null;
    const make = (d, peer) => ({
      mac: d.mac,
      label: this._shortBedPersonName(d, bed, peer),
      side: d.bed_side || "",
      fw: d.firmware_version ?? null,
      ok: this._liveSupportsFw(d),
    });
    const rank = (s) => (s.side === "left" ? 0 : s.side === "right" ? 1 : 2);
    return [make(dev, partner), ...(partner ? [make(partner, dev)] : [])].sort((a, b) => rank(a) - rank(b));
  }

  _liveReason(s) {
    return `Needs mat firmware v${LIVE_FW_MIN} or newer${s.fw ? ` (this mat has v${s.fw})` : ""}.`;
  }

  _liveActive() {
    return this._liveStatus === "connecting" || this._liveStatus === "running";
  }

  _openLive() {
    const dev = this._data?.device;
    if (!dev || !this._liveSupportsFw(dev) || !this._hass) return;
    this._liveOpen = true;
    this._liveMac = dev.mac;
    this._startLive();
    this.shadowRoot?.querySelector('[data-action="live-close"]')?.focus();
  }

  _closeLive(silent = false) {
    if (!this._liveOpen && this._liveStatus === "idle") return;
    this._stopLive("", true);
    this._liveOpen = false;
    this._liveStatus = "idle";
    this._liveV = null;
    this._liveHead = null;
    this._liveTraces = { wave: [], pulse: [] };
    if (!silent) this._render();
  }

  _startLive() {
    this._stopLiveStream();
    this._liveTraces = { wave: [], pulse: [] };
    this._liveV = null;
    this._liveHead = null;
    this._liveAmp = { wave: LIVE_AMP_FLOOR.wave * 2, pulse: LIVE_AMP_FLOOR.pulse * 2 };
    this._liveError = "";
    this._liveStopNote = "";
    this._liveLink = null;
    const now = Date.now();
    this._liveStartedAt = now;
    this._liveFrameAt = now;
    this._liveEndsAt = now + LIVE_MAX_MS;
    this._liveStatus = "connecting";
    window.clearInterval(this._liveTick);
    this._liveTick = window.setInterval(() => this._liveOnTick(), 1000);
    const mac = this._liveMac;
    if (!this._hass?.connection?.subscribeMessage || !mac) {
      this._liveError = "Could not reach Home Assistant for the live view.";
      this._stopLive("");
      return;
    }
    const token = ++this._liveToken;
    let unsubPromise;
    try {
      unsubPromise = this._hass.connection.subscribeMessage(
        (ev) => {
          if (token === this._liveToken) this._onLiveEvent(ev);
        },
        {
          type: `${OT_BRAND.wsPrefix}/subscribe_calibration`,
          mac,
          rate_hz: 10,
          vitals: true,
          max_s: LIVE_SERVER_MAX_S,
        }
      );
    } catch (err) {
      this._liveError = err?.message || "Could not start the live view.";
      this._stopLive("");
      return;
    }
    this._liveUnsub = unsubPromise;
    Promise.resolve(unsubPromise)
      .then((fn) => {
        // closed or restarted while the subscription was still being set up
        if (token !== this._liveToken && typeof fn === "function") Promise.resolve(fn()).catch(() => {});
      })
      .catch((err) => {
        if (token !== this._liveToken) return;
        this._liveError = err?.message || "Could not start the live view.";
        this._stopLive("");
      });
    this._render();
  }

  _stopLiveStream() {
    this._liveToken += 1;
    const unsub = this._liveUnsub;
    this._liveUnsub = null;
    if (unsub) {
      Promise.resolve(unsub)
        .then((fn) => (typeof fn === "function" ? fn() : undefined))
        .catch(() => {});
    }
  }

  _stopLive(note = "Stopped.", silent = false) {
    const wasActive = this._liveActive();
    this._stopLiveStream();
    window.clearInterval(this._liveTick);
    this._liveTick = null;
    if (this._liveRaf) {
      window.cancelAnimationFrame(this._liveRaf);
      this._liveRaf = 0;
    }
    if (wasActive) {
      this._liveStatus = "stopped";
      this._liveStopNote = note;
    }
    if (!silent && this._liveOpen) this._render();
  }

  _liveOnTick() {
    if (!this._liveActive()) return;
    if (Date.now() >= this._liveEndsAt) {
      this._stopLive("Stopped after 2 minutes. Start again to keep watching.");
      return;
    }
    this._scheduleLivePaint();
  }

  _onLiveEvent(ev) {
    if (!ev || !this._liveOpen || !this._liveActive()) return;
    if (ev.event === "status") {
      this._liveFrameAt = Date.now();
      if (ev.supports_live_calibration === false) {
        this._liveError = this._liveReason({ fw: ev.firmware_version ?? null });
        this._stopLive("");
        return;
      }
      this._liveStatus = "running";
      if (ev.link) this._liveLink = ev.link;
      this._scheduleLivePaint();
    } else if (ev.event === "link") {
      this._liveLink = ev;
      this._scheduleLivePaint();
    } else if (ev.event === "ended") {
      this._stopLive(
        ev.reason === "time_limit"
          ? "Stopped after the time limit. Start again to keep watching."
          : "The live stream ended. Start again to keep watching."
      );
    } else if (ev.event === "frame") {
      this._liveFrameAt = Date.now();
      this._liveStatus = "running";
      if (ev.frame?.vitals) this._liveIngest(ev.frame.vitals);
    }
  }

  _liveIngest(v) {
    this._liveV = v;
    const end = Number(v.wave_end_idx);
    if (Number.isFinite(end)) {
      this._liveHead = { idx: end, at: performance.now() };
      this._liveMerge(this._liveTraces.wave, v.wave, end);
      this._liveMerge(this._liveTraces.pulse, v.pulse, end);
    }
    this._scheduleLivePaint();
  }

  // Each result carries the newest ~10 s of a trace; stitch them by absolute grid index.
  _liveMerge(arr, pts, end) {
    if (!Array.isArray(pts) || !pts.length) return;
    const first = end - pts.length + 1;
    while (arr.length && arr[arr.length - 1][0] >= first) arr.pop();
    for (let k = 0; k < pts.length; k += 1) arr.push([first + k, Number(pts[k])]);
    const minIdx = end - Math.ceil((LIVE_WINDOW_S + 5) / LIVE_GRID_S);
    let drop = 0;
    while (drop < arr.length && arr[drop][0] < minIdx) drop += 1;
    if (drop) arr.splice(0, drop);
  }

  _liveSignal(kind) {
    // -> { text, value, conf } for "hr" or "rr"
    const none = (text) => ({ text, value: null, conf: null });
    if (this._liveStatus === "stopped") return none("Stopped");
    if (this._liveStatus === "connecting") return none("Connecting...");
    if (Date.now() - this._liveFrameAt > LIVE_STALE_MS) return none("Waiting for the mat...");
    const v = this._liveV;
    if (!v) return none("Measuring...");
    const st = (kind === "hr" ? v.hr_state : v.rr_state) || v.state;
    const value = Number(kind === "hr" ? v.hr_bpm : v.rr_bpm);
    const conf = Number(kind === "hr" ? v.hr_confidence : v.rr_confidence);
    if (st === "ok" && Number.isFinite(value)) {
      return {
        text: conf >= 70 ? "Good signal" : "Weak signal",
        value,
        conf: Number.isFinite(conf) ? Math.max(0, Math.min(100, conf)) : null,
      };
    }
    if (st === "empty_bed") return none("Bed is empty");
    if (st === "moving") return none("Moving");
    if (st === "rate_too_low") return none("Mat is sending too slowly");
    if (st === "no_signal") return none("No clear signal");
    return none("Measuring...");
  }

  // The hub tells why nothing is arriving; say it in words. Returns { html, tone } or null.
  _liveLinkView() {
    const l = this._liveLink;
    if (!l || !this._liveActive() || Date.now() - this._liveFrameAt <= LIVE_STALE_MS) return null;
    if (l.state === "waiting_checkin") {
      const mins = Math.max(1, Math.round((l.checkin_max_s || 120) / 60));
      const waited = Date.now() - this._liveStartedAt > (l.checkin_max_s || 120) * 1000;
      return {
        tone: "",
        html: waited
          ? `Still waiting for the mat. It has not checked in with Home Assistant yet. It normally does within ${mins} minutes, so check that the mat is powered and on Wi-Fi.`
          : `Waiting for the mat's next check-in (up to ${mins} minutes). It starts the live data when it checks in.`,
      };
    }
    if (l.state === "needs_tls") {
      return {
        tone: "",
        html: "This mat checks in over plain HTTP, and the live key is only sent over the encrypted port, so there is no live view for it. Set the mat up to use the encrypted port (8445).",
      };
    }
    if (l.state === "armed") return { tone: "", html: "The mat has been told to send live data. Waiting for the first data." };
    if (l.state === "stalled") return { tone: "", html: "The mat stopped sending live data. It restarts at its next check-in." };
    if (l.state !== "unreachable") return null;
    const port = esc(l.udp_port || 8446);
    const nets = l.mat_network && l.hub_network
      ? ` The mat is on ${esc(l.mat_network)}, Home Assistant is on ${esc(l.hub_network)}.`
      : "";
    const cause = l.different_network
      ? `The mat's network does not let it send live data to Home Assistant (UDP port ${port}).${nets}`
      : `The mat was told to send live data but none arrives. Something between the mat and Home Assistant may be blocking UDP port ${port} (a firewall, or Wi-Fi that keeps devices apart).${nets}`;
    const fix = l.different_network
      ? `Move the mat to Home Assistant's network with <strong>Change Wi-Fi</strong>, or allow UDP port ${port} from the mat to Home Assistant.`
      : `Allow UDP port ${port} from the mat to Home Assistant, or move the mat to Home Assistant's network with <strong>Change Wi-Fi</strong>.`;
    return {
      tone: "ot-err-txt",
      // The settings drawer shows the selected mat, so the shortcut only fits that mat.
      html: `${cause}<br>${fix}${this._liveMac === this._data?.device?.mac ? `<br><button type="button" class="ot-btn ot-btn-soft" data-action="live-wifi">Open Change Wi-Fi</button>` : ""}`,
    };
  }

  _liveCountText() {
    if (!this._liveActive()) return "Not running";
    const left = Math.max(0, Math.ceil((this._liveEndsAt - Date.now()) / 1000));
    return `Stops by itself in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
  }

  _scheduleLivePaint() {
    if (this._liveRaf || !this._liveOpen) return;
    this._liveRaf = window.requestAnimationFrame(() => this._paintLive());
  }

  _liveReduced() {
    return Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
  }

  _paintLive() {
    this._liveRaf = 0;
    if (!this._liveOpen) return;
    const root = this.shadowRoot?.querySelector("#ot-card-root");
    if (!root) return;
    const setText = (key, txt) => {
      const el = root.querySelector(`[data-live="${key}"]`);
      if (el && el.textContent !== txt) el.textContent = txt;
    };
    for (const kind of ["hr", "rr"]) {
      const s = this._liveSignal(kind);
      setText(`${kind}-state`, s.text);
      setText(`${kind}-num`, s.value !== null ? String(Math.round(s.value)) : "--");
      setText(`${kind}-conf`, s.conf !== null ? `Confidence ${Math.round(s.conf)}%` : "Confidence --");
      const bar = root.querySelector(`[data-live="${kind}-bar"]`);
      const w = s.conf !== null ? `${Math.round(s.conf)}%` : "0%";
      if (bar && bar.style.width !== w) bar.style.width = w;
    }
    setText("count", this._liveCountText());
    const linkEl = root.querySelector('[data-live="link"]');
    if (linkEl) {
      const view = this._liveLinkView();
      const html = view ? view.html : "";
      if (linkEl.innerHTML !== html) linkEl.innerHTML = html;
      linkEl.hidden = !view;
      linkEl.classList.toggle("ot-err-txt", Boolean(view?.tone));
    }
    const reduced = this._liveReduced();
    const head = this._liveHeadTime(reduced);
    const hr = this._liveSignal("hr");
    const rr = this._liveSignal("rr");
    this._drawLiveTrace(root.querySelector('[data-live-canvas="rr"]'), this._liveTraces.wave, head, "wave", rr.value === null);
    this._drawLiveTrace(root.querySelector('[data-live-canvas="hr"]'), this._liveTraces.pulse, head, "pulse", hr.value === null);
    if (this._liveActive() && !reduced) this._scheduleLivePaint();
  }

  _liveHeadTime(reduced) {
    const h = this._liveHead;
    if (!h) return null;
    const endT = h.idx * LIVE_GRID_S;
    if (reduced || !this._liveActive()) return endT;
    // play 1 s behind the newest point so the trace scrolls smoothly between 1 s updates
    return endT - 1 + Math.min(1000, performance.now() - h.at) / 1000;
  }

  _liveGetColors() {
    if (!this._liveColors) {
      const st = getComputedStyle(this);
      this._liveColors = {
        accent: st.getPropertyValue("--ot-accent").trim() || "#0ea5e9",
        border: st.getPropertyValue("--ot-border").trim() || "rgba(148,163,184,0.3)",
      };
    }
    return this._liveColors;
  }

  _drawLiveTrace(canvas, pts, head, key, dimmed) {
    if (!canvas) return;
    const cssW = canvas.clientWidth;
    const cssH = canvas.clientHeight;
    if (cssW < 10 || cssH < 10) return;
    const dpr = window.devicePixelRatio || 1;
    const w = Math.round(cssW * dpr);
    const h = Math.round(cssH * dpr);
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);
    const colors = this._liveGetColors();
    ctx.strokeStyle = colors.border;
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 4]);
    ctx.beginPath();
    ctx.moveTo(0, cssH / 2);
    ctx.lineTo(cssW, cssH / 2);
    ctx.stroke();
    ctx.setLineDash([]);
    if (!pts.length || head === null) return;
    const t1 = head;
    const t0 = head - LIVE_WINDOW_S;
    let peak = 0;
    for (const p of pts) {
      const t = p[0] * LIVE_GRID_S;
      if (t >= t0 && t <= t1) peak = Math.max(peak, Math.abs(p[1]));
    }
    const target = Math.max(LIVE_AMP_FLOOR[key], peak * 1.15);
    const cur = this._liveAmp[key];
    this._liveAmp[key] = target > cur ? target : cur + (target - cur) * 0.05;
    const amp = this._liveAmp[key];
    const mid = cssH / 2;
    const half = mid - 5;
    ctx.beginPath();
    let prev = null;
    for (const p of pts) {
      const t = p[0] * LIVE_GRID_S;
      if (t < t0 - 0.2 || t > t1) continue;
      const x = ((t - t0) / LIVE_WINDOW_S) * cssW;
      const y = mid - Math.max(-1.2, Math.min(1.2, p[1] / amp)) * half;
      // a jump in the index means the mat stopped or restarted: leave a visible break
      if (prev === null || p[0] - prev > 1.5) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
      prev = p[0];
    }
    ctx.globalAlpha = dimmed ? 0.4 : 1;
    ctx.strokeStyle = colors.accent;
    ctx.lineWidth = 2;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.stroke();
    ctx.globalAlpha = 1;
  }

  openStudio(mac = "") {
    const dev = this._getStudioDevice();
    const chosenMac = mac || dev?.mac || this._selectedMac || "";
    if (!chosenMac) return;
    this._studioMac = chosenMac;
    this._studioGen += 1;
    this._studioOpen = true;
    this._drawerOpen = false;
    this._stopCalibTimer();
    this._calibDraftDirty = false;
    if (this._calibStateMac !== chosenMac) {
      this._calibStateMac = chosenMac;
      this._calibSpot = emptySpotState();
    }
    this._calibSpot.recording = false;
    if (this._calibRecTimer) {
      window.clearInterval(this._calibRecTimer);
      this._calibRecTimer = null;
    }

    const fullDev = (this._deviceList?.devices || []).find((d) => d.mac === chosenMac) || dev || {};
    const fw = fullDev.firmware_version !== undefined && fullDev.firmware_version !== null
      ? Number(fullDev.firmware_version)
      : null;
    const supportsLive = Boolean(fullDev.supports_live_calibration || (fw !== null && fw >= 104 && fw < 1000));
    const prof = fullDev.calibration_profile || {};
    if (prof.dp_enter_min > 0) this._calibDraft.dpEnterMin = Number(prof.dp_enter_min);
    else this._calibDraft.dpEnterMin = 250;
    if (prof.p_forest_enter > 0) this._calibDraft.pForestEnter = Number(prof.p_forest_enter);
    else this._calibDraft.pForestEnter = 580;
    if (prof.exit_empty_ticks > 0) this._calibDraft.exitEmptyTicks = Number(prof.exit_empty_ticks);
    else this._calibDraft.exitEmptyTicks = 15;
    if (prof.cal_enabled !== undefined) this._calibDraft.calEnabled = Boolean(prof.cal_enabled);
    if (prof.base_mmhg !== undefined && prof.base_mmhg !== null) {
      this._calibSpot.emptyMmhg = Number(prof.base_mmhg);
    }
    const studioFresh = matFreshness(this._latestDeviceSummary(chosenMac) || fullDev) === "fresh";

    this._calibMeta = {
      connected: false,
      streamActive: false,
      ended: "",
      supportsLive,
      fwVersion: fw,
      rttMs: null,
      rxFrames: 0,
      droppedFrames: 0,
      busy: false,
      error: "",
      notice: "",
      calibRev: Number(prof.calib_rev || 0),
      calAnchorActive: Boolean(prof.cal_anchor_active),
    };
    this._calibHistory = [];
    this._calibLatest = null;
    if (!supportsLive && studioFresh && this._data?.current) {
      const snap = this._data.current;
      const pMmhg =
        snap.bladder_pressure_mmhg !== null && snap.bladder_pressure_mmhg !== undefined
          ? Number(snap.bladder_pressure_mmhg)
          : snap.bladder_pressure !== null && snap.bladder_pressure !== undefined
          ? Number(snap.bladder_pressure) / 100
          : null;
      const bMmhg =
        snap.idle_baseline_pressure !== null && snap.idle_baseline_pressure !== undefined
          ? Number(snap.idle_baseline_pressure) / 100
          : null;
      if (pMmhg !== null) {
        this._calibLatest = {
          press_mmhg: pMmhg,
          base_mmhg: bMmhg,
          delta_mmhg: bMmhg !== null ? Math.max(0, pMmhg - bMmhg) : 0,
          bcg_amp: null, // not known without the live stream
          ml_pct: snap.in_bed ? 85 : 5,
          in_bed: Boolean(snap.in_bed),
          stock_in_bed: Boolean(snap.in_bed),
          cal_anchor_active: false,
          cal_enabled: false,
          t: Date.now(),
        };
      }
    }
    this._render();
    if (supportsLive && this._hass?.connection?.subscribeMessage) {
      this._startCalibStream(chosenMac);
    }
  }

  _closeStudio(silent = false) {
    this._studioOpen = false;
    this._studioGen += 1;
    this._calibSpot.recording = false;
    if (this._calibRecTimer) {
      window.clearInterval(this._calibRecTimer);
      this._calibRecTimer = null;
    }
    if (this._calibRaf) {
      window.cancelAnimationFrame(this._calibRaf);
      this._calibRaf = 0;
    }
    this._stopCalibStream();
    if (!silent) {
      this._render();
    }
  }

  _restartCalibStream() {
    if (!this._studioOpen || !this._studioMac) return;
    this._calibMeta.error = "";
    this._startCalibStream(this._studioMac);
    this._render();
  }

  _stopCalibStream() {
    this._calibSubToken += 1;
    this._calibSubId = 0;
    const unsub = this._calibUnsub;
    this._calibUnsub = null;
    if (unsub) {
      Promise.resolve(unsub)
        .then((fn) => {
          if (typeof fn === "function") return fn();
          return undefined;
        })
        .catch(() => {});
    }
  }

  async _startCalibStream(mac) {
    this._stopCalibStream();
    this._calibMeta.ended = "";
    if (!this._hass?.connection?.subscribeMessage || !mac) return;
    const token = ++this._calibSubToken;
    try {
      const unsubPromise = this._hass.connection.subscribeMessage(
        (ev) => {
          if (token === this._calibSubToken) this._onCalibEvent(ev);
        },
        {
          type: `${OT_BRAND.wsPrefix}/subscribe_calibration`,
          mac,
          rate_hz: this._calibRateHz,
        }
      );
      this._calibUnsub = unsubPromise;
      const resolvedUnsub = await unsubPromise;
      if (token !== this._calibSubToken) {
        if (typeof resolvedUnsub === "function") resolvedUnsub().catch(() => {});
        return;
      }
      this._calibMeta.connected = true;
      this._scheduleCalibPaint();
    } catch (err) {
      if (token !== this._calibSubToken) return;
      this._calibMeta.error = err?.message || "Could not subscribe to live calibration stream.";
      this._render();
    }
  }

  _onCalibEvent(ev) {
    if (!ev || !this._studioOpen) return;
    if (ev.event === "ended") {
      // The hub ends every live stream after its time limit (and when the mat or hub goes away).
      // Say so, instead of leaving the last frame on screen as if it were live.
      this._calibMeta.ended = ev.reason || "ended";
      this._calibMeta.connected = false;
      this._calibMeta.streamActive = false;
      this._calibSubId = 0;
      this._calibUnsub = null;
      this._calibLatest = null;
      if (this._calibSpot.recording) {
        this._calibSpot.recording = false;
        if (this._calibRecTimer) {
          window.clearInterval(this._calibRecTimer);
          this._calibRecTimer = null;
        }
        this._calibMeta.error = "The live view ended during the recording; nothing was scored.";
      }
      this._render();
      return;
    }
    if (ev.event === "status") {
      this._calibMeta.connected = true;
      this._calibSubId = Number(ev.subscription_id || 0);
      if (ev.firmware_version !== undefined && ev.firmware_version !== null) {
        this._calibMeta.fwVersion = Number(ev.firmware_version);
        this._calibMeta.supportsLive = Boolean(ev.supports_live_calibration);
      }
      if (Array.isArray(ev.history) && ev.history.length && !this._calibHistory.length) {
        const baseNow = Date.now();
        const recent = ev.history.slice(-160);
        this._calibHistory = recent.map((f, idx) => ({
          ...f,
          t: f.received_at ? Number(f.received_at) * 1000 : baseNow - (recent.length - 1 - idx) * 200,
        }));
      }
      if (ev.last_frame && Object.keys(ev.last_frame).length && !this._calibLatest) {
        // The hub's cached last frame is from whenever it arrived, not from now. Show it only while
        // it is still recent, stamped with its real arrival time, and never record it as a sample.
        const now = Date.now();
        const at = Math.min(now, Number(ev.last_frame.received_at || 0) * 1000);
        if (at > 0 && now - at <= 5000) this._calibLatest = { ...ev.last_frame, t: at, cached: true };
      }
      const prof = ev.calibration_profile || {};
      if (!this._calibDraftDirty) {
        if (prof.dp_enter_min > 0) this._calibDraft.dpEnterMin = Number(prof.dp_enter_min);
        if (prof.p_forest_enter > 0) this._calibDraft.pForestEnter = Number(prof.p_forest_enter);
        if (prof.exit_empty_ticks > 0) this._calibDraft.exitEmptyTicks = Number(prof.exit_empty_ticks);
        if (prof.cal_enabled !== undefined) this._calibDraft.calEnabled = Boolean(prof.cal_enabled);
      }
      if (prof.base_mmhg !== undefined && prof.base_mmhg !== null && this._calibSpot.emptyMmhg === null) {
        this._calibSpot.emptyMmhg = Number(prof.base_mmhg);
      }
      this._calibMeta.rxFrames = Number(ev.rx_frames || this._calibMeta.rxFrames || 0);
      this._calibMeta.droppedFrames = Number(ev.dropped_frames || this._calibMeta.droppedFrames || 0);
      this._calibMeta.rttMs = ev.rtt_ms ?? this._calibMeta.rttMs;
      this._scheduleCalibPaint();
      return;
    }

    if (ev.event === "frame" && ev.frame) {
      const f = { ...ev.frame, t: Date.now() };
      this._calibLatest = f;
      this._calibHistory.push(f);
      const cutoff = f.t - 22000;
      while (this._calibHistory.length > 220 || (this._calibHistory.length > 2 && this._calibHistory[0].t < cutoff)) {
        this._calibHistory.shift();
      }
      this._calibMeta.connected = true;
      this._calibMeta.streamActive = true;
      this._calibMeta.error = "";
      this._calibMeta.rxFrames = Number(f.rx_frames || this._calibMeta.rxFrames + 1);
      this._calibMeta.droppedFrames = Number(f.dropped_frames || 0);
      if (f.rtt_ms !== null && f.rtt_ms !== undefined) this._calibMeta.rttMs = Number(f.rtt_ms);
      if (f.calib_rev !== undefined) this._calibMeta.calibRev = Number(f.calib_rev);
      if (f.cal_anchor_active !== undefined) this._calibMeta.calAnchorActive = Boolean(f.cal_anchor_active);
      if (f.cal_anchor_active && f.base_mmhg !== null && f.base_mmhg !== undefined) {
        this._calibSpot.emptyMmhg = Number(f.base_mmhg);
      }
      if (this._calibSpot.recording) {
        this._calibSpot.samples.push(f);
      }
      this._scheduleCalibPaint();
    }
  }

  _scheduleCalibPaint() {
    if (this._calibRaf || !this._studioOpen) return;
    this._calibRaf = window.requestAnimationFrame(() => {
      this._calibRaf = 0;
      if (!this._studioOpen) return;
      this._patchCalibrationInPlace();
      this._drawCalibCanvas();
    });
  }

  _patchCalibrationInPlace() {
    const root = this.shadowRoot?.querySelector("#ot-card-root") || this.shadowRoot;
    if (!root || !this._studioOpen) return;
    const f = this._calibLatest;
    const m = this._calibMeta;

    const pillEl = root.querySelector("#ot-st-pill");
    if (pillEl) {
      let cls = "ot-pill-status ";
      let label = "Connecting...";
      if (!m.supportsLive) {
        cls += "tone-warn";
        label = `fw ${m.fwVersion ?? "--"} Snapshot`;
      } else if (m.ended) {
        cls += "tone-warn";
        label = "Live view ended";
      } else if (m.streamActive && f) {
        cls += "tone-ok";
        const rttStr = m.rttMs !== null && m.rttMs !== undefined ? ` · ${Math.round(m.rttMs)} ms` : "";
        label = `Live · ${this._calibRateHz} Hz${rttStr}`;
      } else if (m.connected) {
        cls += "tone-muted";
        label = "Waiting for mat UDP...";
      } else {
        cls += "tone-muted";
      }
      pillEl.className = cls;
      pillEl.textContent = label;
    }
    const rearmEl = root.querySelector('[data-action="st-rearm"]');
    if (rearmEl) {
      rearmEl.hidden = !m.supportsLive || Boolean(m.streamActive);
    }
    const rxMetaEl = root.querySelector("#ot-st-rx-meta");
    if (rxMetaEl) {
      rxMetaEl.textContent =
        m.rxFrames > 0
          ? `RX ${m.rxFrames} · Drop ${m.droppedFrames} · NVRAM rev ${m.calibRev}`
          : "UDP port 8446 · Zero Recorder writes";
    }

    const pEl = root.querySelector("#ot-st-press");
    const baseEl = root.querySelector("#ot-st-base");
    const needleEl = root.querySelector("#ot-st-needle");
    const headEl = root.querySelector("#ot-st-headroom");
    const dpEl = root.querySelector("#ot-st-dp");
    const bcgEl = root.querySelector("#ot-st-bcg");
    const mlEl = root.querySelector("#ot-st-ml");
    const coachEl = root.querySelector("#ot-st-coaching");

    if (!f) {
      if (pEl) pEl.textContent = "-- mmHg";
      if (dpEl) dpEl.textContent = "--";
      if (bcgEl) bcgEl.textContent = "--";
      if (mlEl) mlEl.textContent = "--";
      if (coachEl) {
        coachEl.textContent = m.supportsLive
          ? "Listening for UDP packets on port 8446. If silent for over 10s, click Wake via HTTP."
          : "Firmware v104 enables 5-10 Hz live UDP streaming and NVRAM placement calibration.";
      }
      return;
    }

    const press = Number(f.press_mmhg ?? 0);
    const effBase =
      this._calibSpot.emptyMmhg !== null && this._calibSpot.emptyMmhg !== undefined
        ? Number(this._calibSpot.emptyMmhg)
        : f.base_mmhg !== null && f.base_mmhg !== undefined
        ? Number(f.base_mmhg)
        : null;
    const delta =
      effBase !== null
        ? press - effBase
        : Number(f.delta_mmhg ?? 0);
    const bcgKnown = f.bcg_amp !== null && f.bcg_amp !== undefined;
    const bcg = Number(f.bcg_amp ?? 0);
    const ml = Math.max(0, Math.min(100, Number(f.ml_pct ?? 0)));
    const headroom = Math.max(0, 110 - press);

    if (pEl) pEl.textContent = `${press.toFixed(1)} mmHg`;
    if (baseEl) {
      baseEl.textContent =
        effBase !== null
          ? `Empty baseline: ${effBase.toFixed(1)} mmHg${this._calibMeta.calAnchorActive ? " (locked)" : ""}`
          : "Empty baseline not captured yet";
    }
    if (headEl) headEl.textContent = `${headroom.toFixed(1)} mmHg headroom`;
    if (needleEl) {
      const pct = Math.max(2, Math.min(98, (press / 110) * 100));
      needleEl.style.left = `${pct.toFixed(1)}%`;
    }
    if (dpEl) dpEl.textContent = `${delta >= 0 ? "+" : ""}${delta.toFixed(1)} mmHg`;
    if (bcgEl) bcgEl.textContent = bcgKnown ? `${Math.round(bcg)}` : "--";
    if (mlEl) mlEl.textContent = `${Math.round(ml)}% · ${f.in_bed ? "In Bed" : "Empty"}`;

    if (coachEl) {
      if (press > 95) {
        coachEl.textContent = "High static load near the 110 mmHg ceiling; check for a slat edge or sharp pinch under the mat.";
      } else if (f.in_bed && (delta < 2.2 || (bcgKnown && bcg < 100))) {
        coachEl.textContent = "Light contrast through your layers; center directly below the chest or adjust Step 3 sensitivity.";
      } else if (f.in_bed && delta >= 3.0 && bcg >= 140) {
        coachEl.textContent = "Clean load contrast and strong cardiac/respiratory BCG coupling at this bed depth.";
      } else if (!f.in_bed && effBase === null) {
        coachEl.textContent = "Keep bed empty and click Capture Empty Baseline, then lie down to measure contrast and BCG.";
      } else if (!f.in_bed) {
        coachEl.textContent = `Empty bed baseline steady at ${press.toFixed(1)} mmHg. Lie down to test chest coupling here.`;
      } else {
        coachEl.textContent = "Readable coupling detected; record a 10s test spot to score and tune thresholds for this spot.";
      }
    }

    const waveSvg = root.querySelector("#ot-st-svg-wave");
    const padSvg = root.querySelector("#ot-st-svg-pad");
    const lockSvg = root.querySelector("#ot-st-svg-lock");
    if (waveSvg) {
      const strength = Math.max(0.25, Math.min(1, bcg / 220));
      waveSvg.style.opacity = strength.toFixed(2);
      waveSvg.setAttribute(
        "stroke",
        press > 95 ? "#f59e0b" : bcg >= 150 && delta >= 2.5 ? "#10b981" : "#38bdf8"
      );
    }
    if (padSvg) {
      padSvg.setAttribute(
        "fill",
        press > 95
          ? "rgba(245, 158, 11, 0.35)"
          : f.in_bed
          ? "rgba(16, 185, 129, 0.32)"
          : "rgba(56, 189, 248, 0.22)"
      );
    }
    if (lockSvg) {
      lockSvg.textContent = f.in_bed ? "IN BED" : "EMPTY";
    }
  }

  _drawCalibCanvas() {
    const root = this.shadowRoot?.querySelector("#ot-card-root") || this.shadowRoot;
    const canvas = root?.querySelector("#ot-st-canvas");
    if (!canvas || !canvas.getContext) return;

    const dpr = Math.max(1, Math.min(2, window.devicePixelRatio || 1));
    const rect = canvas.getBoundingClientRect();
    const cssW = Math.max(260, Math.round(rect.width || 560));
    const cssH = 144;
    if (canvas.width !== cssW * dpr || canvas.height !== cssH * dpr) {
      canvas.width = cssW * dpr;
      canvas.height = cssH * dpr;
    }

    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, cssW, cssH);

    const style = getComputedStyle(this);
    const accent = style.getPropertyValue("--ot-accent").trim() || "#0ea5e9";
    const muted = style.getPropertyValue("--ot-muted").trim() || "#64748b";
    const border = style.getPropertyValue("--ot-border").trim() || "rgba(148,163,184,0.22)";

    const pts = this._calibHistory;
    if (!pts.length) {
      ctx.fillStyle = muted;
      ctx.font = "600 12px Inter, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(
        this._calibMeta.supportsLive
          ? "Waiting for live UDP pressure frames..."
          : "Live 5-10 Hz waveform requires Firmware v104",
        cssW / 2,
        cssH / 2 + 4
      );
      ctx.restore();
      return;
    }

    const effBase =
      this._calibSpot.emptyMmhg !== null && this._calibSpot.emptyMmhg !== undefined
        ? Number(this._calibSpot.emptyMmhg)
        : this._calibLatest?.base_mmhg !== null && this._calibLatest?.base_mmhg !== undefined
        ? Number(this._calibLatest.base_mmhg)
        : null;
    const enterLine = effBase !== null ? effBase + this._calibDraft.dpEnterMin / 100 : null;

    const vals = pts.map((p) => Number(p.press_mmhg ?? 0));
    if (effBase !== null) vals.push(effBase);
    if (enterLine !== null) vals.push(enterLine);
    const vMinRaw = Math.min(...vals);
    const vMaxRaw = Math.max(...vals);
    const span = Math.max(4, vMaxRaw - vMinRaw);
    const yMin = Math.max(0, vMinRaw - span * 0.2);
    const yMax = Math.min(115, vMaxRaw + span * 0.25);

    const padL = 38;
    const padR = 10;
    const padT = 10;
    const padB = 20;
    const plotW = Math.max(60, cssW - padL - padR);
    const plotH = Math.max(40, cssH - padT - padB);
    const tEnd = pts[pts.length - 1].t;
    const tStart = tEnd - 20000;

    const toX = (t) => padL + Math.max(0, Math.min(1, (t - tStart) / 20000)) * plotW;
    const toY = (v) => padT + (1 - Math.max(0, Math.min(1, (v - yMin) / Math.max(0.5, yMax - yMin)))) * plotH;

    // Subtle horizontal grid + scale labels
    ctx.strokeStyle = border;
    ctx.lineWidth = 1;
    ctx.fillStyle = muted;
    ctx.font = "600 10px Inter, sans-serif";
    ctx.textAlign = "right";
    for (let i = 0; i <= 2; i++) {
      const frac = i / 2;
      const val = yMin + (yMax - yMin) * (1 - frac);
      const y = padT + plotH * frac;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(cssW - padR, y);
      ctx.stroke();
      ctx.fillText(val.toFixed(1), padL - 5, y + 3);
    }

    // Empty baseline dashed line
    if (effBase !== null) {
      const yb = toY(effBase);
      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = muted;
      ctx.beginPath();
      ctx.moveTo(padL, yb);
      ctx.lineTo(cssW - padR, yb);
      ctx.stroke();
      ctx.restore();
    }

    // Entry threshold dashed emerald line
    if (enterLine !== null) {
      const ye = toY(enterLine);
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "#10b981";
      ctx.beginPath();
      ctx.moveTo(padL, ye);
      ctx.lineTo(cssW - padR, ye);
      ctx.stroke();
      ctx.restore();
    }

    // Trace path
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const x = toX(p.t);
      const y = toY(Number(p.press_mmhg ?? 0));
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = accent;
    ctx.lineWidth = 2.2;
    ctx.lineJoin = "round";
    ctx.stroke();

    // Subtle area fill below live trace
    const lastPt = pts[pts.length - 1];
    ctx.lineTo(toX(lastPt.t), padT + plotH);
    ctx.lineTo(toX(pts[0].t), padT + plotH);
    ctx.closePath();
    const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
    grad.addColorStop(0, "rgba(14, 165, 233, 0.22)");
    grad.addColorStop(1, "rgba(14, 165, 233, 0.0)");
    ctx.fillStyle = grad;
    ctx.fill();

    // Active endpoint dot
    ctx.beginPath();
    ctx.arc(toX(lastPt.t), toY(Number(lastPt.press_mmhg ?? 0)), 3.5, 0, Math.PI * 2);
    ctx.fillStyle = accent;
    ctx.fill();

    ctx.fillStyle = muted;
    ctx.textAlign = "left";
    ctx.fillText("-20s", padL, cssH - 4);
    ctx.textAlign = "right";
    ctx.fillText("Now", cssW - padR, cssH - 4);
    ctx.restore();
  }

  // A calibration request belongs to the studio session and mat that made it: its answer may be
  // applied only while both are still the ones on screen.
  _studioTicket() {
    return { gen: this._studioGen, mac: this._studioMac };
  }

  _studioTicketHolds(t) {
    return this._studioOpen && t.gen === this._studioGen && t.mac === this._studioMac;
  }

  async _setCalibRate(rateHz) {
    const rate = rateHz === 10 ? 10 : 5;
    if (this._calibRateHz === rate) return;
    this._calibRateHz = rate;
    this._render();
    if (!this._hass || !this._studioMac || !this._calibMeta.supportsLive) return;
    try {
      await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/calibration_command`,
        mac: this._studioMac,
        action: "set_rate",
        subscription_id: this._calibSubId || 0,
        rate_hz: rate,
      });
    } catch (_e) {
      // Keep rate UI responsive; stream re-subscribes if needed
    }
  }

  async _captureEmptyBaseline() {
    if (!this._studioMac) return;
    const ticket = this._studioTicket();
    this._calibMeta.busy = true;
    this._calibMeta.error = "";
    this._calibMeta.notice = "";
    this._render();
    try {
      if (this._calibMeta.supportsLive && this._hass) {
        const res = await this._hass.callWS({
          type: `${OT_BRAND.wsPrefix}/calibration_command`,
          mac: ticket.mac,
          action: "capture_baseline",
        });
        if (!this._studioTicketHolds(ticket)) return;
        const baseMmhg = res?.ack?.base_mmhg ?? res?.calibration_profile?.base_mmhg ?? null;
        if (baseMmhg !== null) {
          this._calibSpot.emptyMmhg = Number(baseMmhg);
          this._calibMeta.calAnchorActive = true;
          this._calibMeta.calibRev = Number(res?.ack?.calib_rev || this._calibMeta.calibRev);
          this._calibMeta.notice = `Captured empty baseline at ${Number(baseMmhg).toFixed(1)} mmHg (rev ${this._calibMeta.calibRev}).`;
        }
      } else if (this._calibLatest?.press_mmhg !== undefined) {
        this._calibSpot.emptyMmhg = Number(this._calibLatest.press_mmhg);
        this._calibMeta.notice = `Captured preview baseline at ${this._calibSpot.emptyMmhg.toFixed(1)} mmHg.`;
      }
    } catch (err) {
      if (!this._studioTicketHolds(ticket)) return;
      this._calibMeta.error = err?.message || "Failed to capture empty baseline.";
    }
    this._calibMeta.busy = false;
    this._render();
  }

  async _finishSpotRecording() {
    const ticket = this._studioTicket();
    if (this._calibRecTimer) {
      window.clearInterval(this._calibRecTimer);
      this._calibRecTimer = null;
    }
    this._calibSpot.recording = false;
    const samples = this._calibSpot.samples.filter((f) => !f.cached);
    const problem = spotRecordingProblem(
      samples,
      this._calibSpot.recordStartedAt,
      Math.min(Date.now(), this._calibSpot.recordEndsAt || Date.now()),
    );
    if (problem) {
      this._calibMeta.error = problem;
      this._render();
      return;
    }

    const root = this.shadowRoot?.querySelector("#ot-card-root") || this.shadowRoot;
    const rawLabel = root?.querySelector("#ot-st-spot-label")?.value?.trim();
    const label = rawLabel || `Spot ${this._calibSpot.spots.length + 1}`;
    let rec = computeSpotMetrics(this._calibSpot.emptyMmhg, samples);
    if (this._hass && this._calibMeta.supportsLive) {
      try {
        const res = await this._hass.callWS({
          type: `${OT_BRAND.wsPrefix}/calibration_command`,
          mac: ticket.mac,
          action: "evaluate_spot",
          empty_mmhg: this._calibSpot.emptyMmhg,
          samples: samples.map((s) => ({
            press_mmhg: s.press_mmhg,
            delta_mmhg: s.delta_mmhg,
            bcg_amp: s.bcg_amp,
            ml_pct: s.ml_pct,
          })),
        });
        if (!this._studioTicketHolds(ticket)) return;
        if (res?.ok === false) {
          this._calibMeta.error = res.message || "The hub could not score this recording.";
          this._render();
          return;
        }
        if (res?.recommendation) rec = res.recommendation;
      } catch (_e) {
        // Keep identical local physics evaluation
      }
    }
    if (!this._studioTicketHolds(ticket)) return;
    if (rec) {
      const spotObj = { id: `spot_${Date.now()}`, label, ...rec };
      this._calibSpot.spots.push(spotObj);
      this._calibSpot.activeSpotId = spotObj.id;
      this._applySpotRecommendation(spotObj, false);
      this._calibMeta.notice = `${label}: score ${spotObj.score}/100 (${spotObj.profile_label}).`;
    }
    this._render();
  }

  _toggleRecordSpot() {
    if (this._calibSpot.recording) {
      this._finishSpotRecording();
      return;
    }
    this._calibMeta.error = "";
    this._calibMeta.notice = "";
    this._calibSpot.samples = [];
    this._calibSpot.recording = true;
    this._calibSpot.recordStartedAt = Date.now();
    this._calibSpot.recordEndsAt = Date.now() + 10000;
    this._render();
    this._calibRecTimer = window.setInterval(() => {
      if (!this._studioOpen || !this._calibSpot.recording) {
        window.clearInterval(this._calibRecTimer);
        this._calibRecTimer = null;
        return;
      }
      const remMs = Math.max(0, this._calibSpot.recordEndsAt - Date.now());
      const root = this.shadowRoot?.querySelector("#ot-card-root") || this.shadowRoot;
      const recBtn = root?.querySelector("#ot-st-rec-btn");
      if (recBtn) {
        recBtn.textContent = `Stop & Score (${Math.ceil(remMs / 1000)}s)`;
      }
      if (remMs <= 0) {
        this._finishSpotRecording();
      }
    }, 250);
  }

  _applySpotRecommendation(spot, shouldRender = true) {
    if (!spot) return;
    this._calibSpot.activeSpotId = spot.id;
    this._calibDraftDirty = true;
    this._calibDraft.dpEnterMin = Math.round(Number(spot.recommended_dp_enter_min_mmhg || 2.5) * 100);
    this._calibDraft.pForestEnter = Number(spot.recommended_p_forest_enter || 580);
    this._calibDraft.exitEmptyTicks = Number(spot.recommended_exit_empty_ticks || 15);
    this._calibDraft.calEnabled = true;
    this._calibMeta.notice = `Loaded ${spot.label} recommendation into Step 3 thresholds.`;
    if (shouldRender) this._render();
  }

  async _saveStudioProfile() {
    if (!this._hass || !this._studioMac || !this._calibMeta.supportsLive) return;
    const ticket = this._studioTicket();
    this._calibMeta.busy = true;
    this._calibMeta.error = "";
    this._calibMeta.notice = "";
    this._render();
    const activeSpot =
      this._calibSpot.spots.find((s) => s.id === this._calibSpot.activeSpotId) ||
      this._calibSpot.spots[this._calibSpot.spots.length - 1] ||
      null;
    try {
      const res = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/calibration_command`,
        mac: ticket.mac,
        action: "save_profile",
        dp_enter_min: Number(this._calibDraft.dpEnterMin),
        p_forest_enter: Number(this._calibDraft.pForestEnter),
        exit_empty_ticks: Number(this._calibDraft.exitEmptyTicks),
        cal_enabled: Boolean(this._calibDraft.calEnabled),
        ...(activeSpot
          ? {
              spot_label: activeSpot.label,
              fit_grade: String(activeSpot.score),
              empty_mmhg: activeSpot.empty_mmhg,
              occupied_mmhg: activeSpot.occupied_mmhg,
              delta_mmhg: activeSpot.delta_mmhg,
              bcg_amp: activeSpot.bcg_p75,
              ml_pct: activeSpot.ml_peak,
            }
          : {}),
      });
      // The registry changed whichever mat is on screen now.
      await this._fetchDevicesAndAreas();
      if (!this._studioTicketHolds(ticket)) return;
      this._calibDraftDirty = false;
      this._calibMeta.calibRev = Number(res?.ack?.calib_rev || this._calibMeta.calibRev);
      this._calibMeta.notice = `Calibration saved to mat NVRAM (rev ${this._calibMeta.calibRev}).`;
    } catch (err) {
      if (!this._studioTicketHolds(ticket)) return;
      this._calibMeta.error = err?.message || "Failed to write calibration to mat.";
    }
    this._calibMeta.busy = false;
    this._render();
  }

  async _resetStudioProfile() {
    if (!this._hass || !this._studioMac || !this._calibMeta.supportsLive) return;
    const ticket = this._studioTicket();
    this._calibMeta.busy = true;
    this._calibMeta.error = "";
    this._calibMeta.notice = "";
    this._render();
    try {
      const res = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/calibration_command`,
        mac: ticket.mac,
        action: "reset_defaults",
      });
      await this._fetchDevicesAndAreas();
      if (!this._studioTicketHolds(ticket)) return;
      this._calibDraftDirty = false;
      this._calibDraft = { dpEnterMin: 250, pForestEnter: 580, exitEmptyTicks: 15, calEnabled: false };
      this._calibSpot.emptyMmhg = null;
      this._calibMeta.calAnchorActive = false;
      this._calibMeta.calibRev = Number(res?.ack?.calib_rev || this._calibMeta.calibRev);
      this._calibMeta.notice = `Factory detection defaults restored (rev ${this._calibMeta.calibRev}).`;
    } catch (err) {
      if (!this._studioTicketHolds(ticket)) return;
      this._calibMeta.error = err?.message || "Failed to reset calibration.";
    }
    this._calibMeta.busy = false;
    this._render();
  }

  async _rearmStudioHttp() {
    if (!this._hass || !this._studioMac) return;
    const ticket = this._studioTicket();
    this._calibMeta.error = "";
    try {
      await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/calibration_command`,
        mac: ticket.mac,
        action: "rearm_http",
      });
      if (!this._studioTicketHolds(ticket)) return;
      this._calibMeta.notice = "Queued X-Yow-Cmd: live for the mat's next HTTPS session check-in.";
    } catch (err) {
      if (!this._studioTicketHolds(ticket)) return;
      this._calibMeta.error = err?.message || "Could not queue HTTP wake command.";
    }
    this._render();
  }

  _matchBedMemberByLabel(label) {
    const needle = String(label || "").trim().toLowerCase();
    const members = this._data?.bed?.members || [];
    if (!needle || !members.length) return null;
    return (
      members.find((m) => {
        const peer = members.find((p) => p.mac !== m.mac) || null;
        const shortN = this._shortBedPersonName(m, this._data?.bed, peer).toLowerCase();
        const pInfo = this._resolvePerson(m);
        return [shortN, pInfo.name, m.person_name, m.user_name, m.name]
          .filter(Boolean)
          .some((cand) => String(cand).trim().toLowerCase() === needle);
      }) || null
    );
  }

  _syncFromSelectEntity(hass) {
    const syncId = String(this._config?.sync_select_entity || "").trim();
    if (!syncId || !hass?.states) return;
    const members = this._data?.bed?.members || [];
    if (!members.length) return;
    const st = hass.states[syncId];
    if (!st || !st.state || st.state === "unknown" || st.state === "unavailable") return;
    if (this._lastSyncedSelect === st.state) return;
    this._lastSyncedSelect = st.state;
    const matched = this._matchBedMemberByLabel(st.state);
    if (matched && matched.mac && normalizeMac(matched.mac) !== this._selectedMac) {
      this._selectedMac = normalizeMac(matched.mac);
      this._selectedNightId = "";
      this._scrubTs = null;
      this._fetchData(true);
    }
  }

  async _pushToSelectEntity(mac) {
    const syncId = String(this._config?.sync_select_entity || "").trim();
    if (!syncId || !this._hass?.states) return;
    const members = this._data?.bed?.members || [];
    const member = members.find((m) => m.mac === mac);
    if (!member) return;
    const peer = members.find((m) => m.mac !== mac) || null;
    const st = this._hass.states[syncId];
    const opts = st?.attributes?.options || [];
    const cands = [
      this._shortBedPersonName(member, this._data?.bed, peer),
      this._resolvePerson(member).name,
      member.user_name,
      member.name,
    ]
      .filter(Boolean)
      .map((x) => String(x).trim().toLowerCase());
    const pickedOpt = opts.find((o) => cands.includes(String(o).trim().toLowerCase()));
    if (!pickedOpt || st?.state === pickedOpt) return;
    this._lastSyncedSelect = pickedOpt;
    try {
      const dom = syncId.split(".", 1)[0] || "input_select";
      await this._hass.callService(dom, "select_option", {
        entity_id: syncId,
        option: pickedOpt,
      });
    } catch (_e) {
      // keep bed switch responsive even if helper lacks write access
    }
  }

  set hass(hass) {
    const first = !this._hass && hass;
    this._hass = hass;
    const wiz = this.shadowRoot?.querySelector(OT_BRAND.wizardTag);
    if (wiz) wiz.hass = hass;
    this._syncFromSelectEntity(hass);
    const isVisible = typeof document === "undefined" || document.visibilityState !== "hidden";
    const modalOpen = this._drawerOpen || this._studioOpen || this._liveOpen || this._calendarOpen || Boolean(wiz?._open);
    if (first || (isVisible && !modalOpen && Date.now() - this._lastFetch > 15000 && !this._loading)) {
      this._fetchData(first);
    }
  }

  getCardSize() {
    return 7;
  }

  // The nights the card works with: what every refresh carries (the recent ones) plus the longer
  // history once it has arrived for this mat.
  // The newest summary of a mat from the last refresh (changing state such as freshness).
  _latestDeviceSummary(mac) {
    const want = normalizeMac(mac);
    const d = this._data;
    return [d?.device, d?.partner, ...(d?.devices || [])].find((x) => x && normalizeMac(x.mac) === want) || null;
  }

  // Last night's main sleep, as the backend picked it (never a nap after it).
  _mainNightId() {
    const id = this._data?.main_night_id;
    const nights = this._overviewNights();
    if (id && nights.some((n) => n.night_id === id)) return id;
    return nights[0]?.night_id || "";
  }

  _overviewNights() {
    const recent = this._data?.overview?.nights || [];
    const h = this._history;
    if (!h || !h.nights.length || h.mac !== this._data?.device?.mac) return recent;
    const memo = this._overviewMemo;
    if (memo && memo.recent === recent && memo.history === h) return memo.nights;
    const seen = new Set(recent.map((n) => n.night_id));
    const nights = recent.concat(h.nights.filter((n) => !seen.has(n.night_id)));
    this._overviewMemo = { recent, history: h, nights };
    return nights;
  }

  // The longer history is its own request, made only when the server says it changed.
  _syncHistory(res) {
    const mac = res?.device?.mac;
    const rev = res?.history_rev;
    if (!this._hass || !mac || !rev) return;
    if (this._history?.mac === mac && this._history.rev === rev) return;
    if (this._historyAsk?.mac === mac && this._historyAsk.rev === rev) return;
    const ask = { mac, rev };
    this._historyAsk = ask;
    this._hass
      .callWS({
        type: `${OT_BRAND.wsPrefix}/get_sleep_history`,
        mac,
        nights: 365,
        skip: res.recent_nights || 14,
      })
      .then((page) => {
        if (this._historyAsk !== ask) return;
        // A page built from another revision than the one asked for may repeat or miss nights:
        // leave it out, and let the next refresh (which carries the newer revision) ask again.
        if (page?.history_rev !== rev) {
          this._historyAsk = null;
          return;
        }
        this._history = { mac, rev, nights: page.nights || [] };
        this._render();
      })
      .catch(() => {
        if (this._historyAsk === ask) this._historyAsk = null;
      });
  }

  // The night's detail, only when it is the night on screen (never another night's graph).
  _activeDetail() {
    const detail = this._data?.night_detail;
    if (!detail || !this._dataFitsSelection()) return null;
    if (this._selectedNightId && detail.night_id !== this._selectedNightId) return null;
    return detail;
  }

  _dataFitsSelection() {
    const mac = this._data?.device?.mac;
    return !this._selectedMac || !mac || normalizeMac(mac) === normalizeMac(this._selectedMac);
  }

  async _fetchData(force = false) {
    if (!this._hass || (this._loading && !force)) return;
    const seq = ++this._fetchSeq;
    const ask = { mac: this._selectedMac, bedId: this._selectedBedId, nightId: this._selectedNightId };
    const hwVersion = this._hwVersion;
    this._loading = true;
    this._lastFetch = Date.now();
    try {
      const res = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/get_sleep_data`,
        ...(ask.mac ? { mac: ask.mac } : {}),
        ...(ask.bedId && !ask.mac ? { bed_id: ask.bedId } : {}),
        ...(ask.nightId ? { night_id: ask.nightId } : {}),
      });
      // A newer request, or a different selection, has overtaken this reply: it describes a view
      // the user already left.
      const overtaken =
        seq !== this._fetchSeq ||
        normalizeMac(ask.mac) !== normalizeMac(this._selectedMac) ||
        ask.bedId !== this._selectedBedId ||
        ask.nightId !== this._selectedNightId;
      if (overtaken || (ask.mac && res?.device?.mac && normalizeMac(res.device.mac) !== normalizeMac(ask.mac))) {
        return;
      }
      this._data = res;
      this._error = "";
      const hwDevices = [res?.device, res?.partner, ...(res?.devices || [])].filter(Boolean);
      this._adoptHardwareSettings(hwDevices, hwVersion);
      if (res?.device?.mac && !this._selectedMac) {
        this._selectedMac = res.device.mac;
      }
      if (res?.bed?.bed_id && !this._selectedBedId) {
        this._selectedBedId = res.bed.bed_id;
      }
      const srvWeek = String(res?.ui_settings?.week_start || "").toLowerCase();
      if (srvWeek === "monday" || srvWeek === "sunday") {
        this._weekStartPref = srvWeek;
        try {
          window.localStorage?.setItem("openthings_week_start", srvWeek);
        } catch (_e) {
          // ignore
        }
      }
      this._syncHistory(res);
    } catch (err) {
      if (seq === this._fetchSeq) this._error = err?.message || "Could not load OpenThings sleep telemetry.";
    } finally {
      if (seq === this._fetchSeq) {
        this._loading = false;
        this._render();
        if (this._config?.sync_select_entity && this._hass) {
          this._syncFromSelectEntity(this._hass);
        }
      }
    }
  }

  async _fetchDevicesAndAreas() {
    if (!this._hass) return;
    try {
      const hwVersion = this._hwVersion;
      const list = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/list_devices`,
      });
      this._deviceList = list;
      this._adoptHardwareSettings(list?.devices || [], hwVersion);
      this._render();
    } catch (_e) {
      // keep drawer responsive
    }
  }

  async _fetchImportSources() {
    if (!this._hass) return;
    this._importLoading = true;
    this._importError = "";
    this._render();
    try {
      const res = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/import_sources`,
      });
      this._importSources = res;
      if (res?.withings_entries?.length && !this._haImportCfg.entryId) {
        this._haImportCfg.entryId = res.withings_entries[0].entry_id;
      }
    } catch (err) {
      this._importError = err?.message || "Failed to inspect HA Withings sources.";
    } finally {
      this._importLoading = false;
      this._render();
    }
  }

  async _runHaImport(dryRun) {
    if (!this._hass || !this._selectedMac) return;
    this._importLoading = true;
    this._importError = "";
    this._importPreview = null;
    this._render();
    try {
      const res = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/import_from_ha_withings`,
        mac: this._selectedMac,
        ...(this._haImportCfg.entryId ? { withings_entry_id: this._haImportCfg.entryId } : {}),
        mode: this._haImportCfg.mode,
        lookback_days: Number(this._haImportCfg.lookbackDays || 365),
        dry_run: Boolean(dryRun),
        overwrite_existing: Boolean(this._haImportCfg.overwrite),
      });
      this._importPreview = res;
      if (!dryRun) {
        await this._fetchData(true);
      }
    } catch (err) {
      this._importError = err?.message || "Withings HA import failed.";
    } finally {
      this._importLoading = false;
      this._render();
    }
  }

  async _runFileImport(dryRun) {
    if (!this._hass || !this._selectedMac || !this._uploadFile) return;
    this._importLoading = true;
    this._importError = "";
    this._importPreview = null;
    this._render();
    try {
      const fd = new FormData();
      fd.append("file", this._uploadFile, this._uploadFile.name);
      fd.append("mac", this._selectedMac);
      fd.append("dry_run", dryRun ? "true" : "false");
      fd.append("overwrite_existing", this._fileImportCfg.overwrite ? "true" : "false");
      if (this._fileImportCfg.lookbackDays > 0) {
        fd.append("lookback_days", String(this._fileImportCfg.lookbackDays));
      }
      const token = this._hass.auth?.data?.access_token;
      const resp = await fetch(OT_BRAND.uploadUrl, {
        method: "POST",
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        body: fd,
      });
      const json = await resp.json();
      if (!resp.ok || !json?.ok) {
        throw new Error(json?.error || `HTTP ${resp.status}`);
      }
      this._importPreview = json;
      if (!dryRun) {
        await this._fetchData(true);
      }
    } catch (err) {
      this._importError = err?.message || "File upload import failed.";
    } finally {
      this._importLoading = false;
      this._render();
    }
  }

  _openWizard(prefill = null) {
    let wiz = this.shadowRoot?.querySelector(OT_BRAND.wizardTag);
    if (!wiz) {
      this._render();
      wiz = this.shadowRoot?.querySelector(OT_BRAND.wizardTag);
    }
    if (wiz) {
      wiz.hass = this._hass;
      wiz.open(prefill);
    }
  }

  _openDrawer(tab = "bed", importTab = null) {
    this._drawerOpen = true;
    this._drawerTab = tab;
    if (importTab) this._importTab = importTab;
    if (tab === "placement") {
      this._startCalibTimer();
    } else {
      this._stopCalibTimer();
    }
    this._render();
    this._fetchDevicesAndAreas();
    if (tab === "import") {
      this._fetchImportSources();
    }
  }

  async _saveBedAssignment() {
    if (!this._hass || !this._selectedMac) return;
    const root = this.shadowRoot?.querySelector("#ot-card-root") || this.shadowRoot;
    const name = root.querySelector("#ot-bed-dev-name")?.value?.trim();
    const bedMode = root.querySelector("#ot-bed-mode-sel")?.value || "separate";
    const bedName = root.querySelector("#ot-bed-group-name")?.value?.trim();
    const bedSide = bedMode === "separate" ? "single" : root.querySelector("#ot-bed-side-sel")?.value || "left";
    const areaId = root.querySelector("#ot-bed-area-sel")?.value ?? "";
    const personEntityId = root.querySelector("#ot-bed-person-sel")?.value ?? "";
    try {
      await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/update_bed_assignment`,
        mac: this._selectedMac,
        ...(name ? { name } : {}),
        bed_mode: bedMode,
        ...(bedName ? { bed_name: bedName } : {}),
        bed_side: bedSide,
        person_entity_id: personEntityId,
        area_id: areaId,
      });
      await this._fetchData(true);
      await this._fetchDevicesAndAreas();
      window.setTimeout(() => this._fetchData(true), 1200);
    } catch (err) {
      this._error = err?.message || "Failed to update bed placement.";
      this._render();
    }
  }

  // True while the Snoring chart shows clip markers for the night on screen.
  _clipMarkersShown() {
    const clips = this._activeDetail()?.snore_clips;
    return (
      this._curveMetric === "snoring" &&
      Boolean(this._hass?.user?.is_admin) &&
      Array.isArray(clips) &&
      clips.length > 0
    );
  }

  _stopClip(render = true) {
    this._clipToken += 1;
    const c = this._clip;
    this._clip = null;
    if (c?.audio) {
      c.audio.onended = null;
      c.audio.onerror = null;
      try {
        c.audio.pause();
        c.audio.removeAttribute("src");
        c.audio.load();
      } catch (_e) {
        // nothing to release
      }
    }
    if (c?.objUrl) URL.revokeObjectURL(c.objUrl);
    if (render && c) this._render();
  }

  async _playClip(epoch) {
    if (!this._hass || !this._selectedMac || !Number.isFinite(epoch)) return;
    if (this._clip?.epoch === epoch) {
      this._stopClip();
      return;
    }
    this._stopClip(false);
    const token = this._clipToken;
    this._clipError = "";
    this._clip = { epoch, state: "loading", audio: null, objUrl: "" };
    this._render();
    let objUrl = "";
    try {
      const url = `/api/${OT_BRAND.domain}/snore_clip/${encodeURIComponent(this._selectedMac)}/${epoch}`;
      const resp = this._hass.fetchWithAuth
        ? await this._hass.fetchWithAuth(url)
        : await fetch(url, { headers: { Authorization: `Bearer ${this._hass.auth?.data?.access_token || ""}` } });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const blob = await resp.blob();
      if (token !== this._clipToken) return;
      objUrl = URL.createObjectURL(blob);
      const audio = new Audio(objUrl);
      const clip = { epoch, state: "playing", audio, objUrl };
      const done = () => {
        if (this._clip === clip) this._stopClip();
      };
      audio.onended = done;
      audio.onerror = () => {
        if (this._clip !== clip) return;
        this._clipError = "Could not play that clip.";
        this._stopClip();
      };
      this._clip = clip;
      this._render();
      await audio.play();
    } catch (_err) {
      if (token !== this._clipToken) {
        if (objUrl) URL.revokeObjectURL(objUrl);
        return;
      }
      this._clipError = "Could not play that clip.";
      if (this._clip) this._stopClip();
      else if (objUrl) URL.revokeObjectURL(objUrl);
      this._render();
    }
  }

  async _deleteAllClips() {
    if (!this._hass || !this._selectedMac || this._clipBusy) return;
    this._clipBusy = true;
    this._stopClip(false);
    this._render();
    try {
      await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/delete_snore_clips`,
        mac: this._selectedMac,
      });
      this._hwNotice = "All snoring clips deleted.";
    } catch (err) {
      this._hwNotice = err?.message || "Could not delete the clips.";
    }
    this._clipBusy = false;
    this._clipDeleteConfirm = false;
    await this._fetchDevicesAndAreas();
    await this._fetchData(true);
  }

  // Play markers under the Snoring chart, one per stored clip. Nothing is drawn when the night has none.
  _renderClipStrip(detail, series) {
    if (!this._clipMarkersShown() || !series?.t?.length) return "";
    const axis = chartAxis(series.t);
    const cur = this._clip;
    const marks = detail.snore_clips
      .map((c) => ({ epoch: Number(c.epoch) }))
      .filter((c) => Number.isFinite(c.epoch))
      .map((c) => {
        const pct = Math.max(3, Math.min(97, ((axis.x(c.epoch) + axis.minuteW / 2) / CHART_W) * 100));
        const on = cur?.epoch === c.epoch;
        const label = `${on ? "Stop" : "Play"} snoring clip at ${fmtTime(c.epoch)}`;
        const glyph = on
          ? `<svg viewBox="0 0 10 10" width="9" height="9" aria-hidden="true"><rect x="2" y="2" width="6" height="6" fill="currentColor"/></svg>`
          : `<svg viewBox="0 0 10 10" width="9" height="9" aria-hidden="true"><path d="M2.5 1.2 8.6 5 2.5 8.8z" fill="currentColor"/></svg>`;
        return `<button type="button" class="ot-clip-mark ${on ? "on" : ""} ${on && cur.state === "loading" ? "busy" : ""}" style="left:${pct.toFixed(2)}%" data-clip="${c.epoch}" aria-label="${esc(label)}" title="${esc(label)}">${glyph}</button>`;
      })
      .join("");
    const caption = cur
      ? `<span class="num">${cur.state === "loading" ? "Loading" : "Playing"} ${esc(fmtTime(cur.epoch))}</span><button type="button" class="ot-btn-mini" data-clip="${cur.epoch}">Stop</button>`
      : `<span>Snoring clips: tap a marker to listen</span>`;
    const err = this._clipError ? `<span class="ot-clip-err">${esc(this._clipError)}</span>` : "";
    return `<div class="ot-clips"><div class="ot-clip-track">${marks}</div><div class="ot-clip-cap">${caption}${err}</div></div>`;
  }

  _hwFor(mac) {
    return this._hwSettings[mac] || {};
  }

  // Take the settings the server reported as the truth, except for a mat whose change is in
  // flight, and except when the reply is older than a change made since it was requested.
  _adoptHardwareSettings(devices, requestedAtVersion) {
    if (requestedAtVersion !== this._hwVersion) return;
    for (const d of devices) {
      if (!d?.mac || !d.hardware_settings || this._hwPending.has(d.mac)) continue;
      this._hwSettings[d.mac] = { ...d.hardware_settings };
    }
  }

  async _toggleHardwareSetting(setting, nextValue, mac = this._selectedMac) {
    if (!this._hass || !mac || this._hwPending.has(mac)) return;
    const prev = this._hwSettings[mac] || {};
    this._hwPending.add(mac);
    this._hwVersion += 1;
    this._hwSettings[mac] = { ...prev, [setting]: Boolean(nextValue) };
    this._hwNotice = "";
    this._render();
    try {
      const res = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/set_hardware_setting`,
        mac,
        setting,
        value: Boolean(nextValue),
      });
      if (res?.hardware_settings) this._hwSettings[mac] = { ...res.hardware_settings };
      this._hwNotice = "Saved. Takes effect on the mat's next session check-in.";
    } catch (err) {
      this._hwSettings[mac] = prev;
      this._hwNotice = err?.message || "Failed to update hardware setting.";
    } finally {
      this._hwPending.delete(mac);
      this._hwVersion += 1;
      this._render();
    }
  }

  _renderHeader(dev, beds) {
    if (this._config.show_header === false) return "";
    const statusPill = dev
      ? (() => {
          const fr = matFreshness(dev);
          if (fr === "never_seen") {
            return `<span class="ot-live-pill"><i class="ot-dot-live"></i> Not seen yet</span>`;
          }
          if (fr === "stale") {
            return `<span class="ot-live-pill"><i class="ot-dot-live"></i> Offline · last seen ${fmtAgo(dev.last_seen)}</span>`;
          }
          const live = liveSleepState(this._data?.current);
          if (dev.in_bed) {
            return `<span class="ot-live-pill on"><i class="ot-dot-live"></i> ${live ? esc(live.label) : "In Bed"} · ${fmtAgo(dev.last_seen)}</span>`;
          }
          return `<span class="ot-live-pill"><i class="ot-dot-live"></i> ${live ? esc(live.label) : "Out of Bed"} · fw ${dev.firmware_version ?? "--"} · synced ${fmtAgo(dev.last_seen)}</span>`;
        })()
      : `<span class="ot-live-pill">No sleep mat configured yet</span>`;

    const bedPills =
      beds.length > 1
        ? `<div class="ot-bed-pills">
             ${beds
               .map(
                 (b) => `
                   <button class="ot-chip ${this._selectedBedId === b.bed_id ? "active" : ""}" data-select-bed="${esc(b.bed_id)}">
                     ${esc(b.bed_name)}
                   </button>`
               )
               .join("")}
           </div>`
        : "";

    return `
      <header class="ot-hdr">
        <div class="ot-hdr-left">
          ${svgIco("brand", 34)}
          <div>
            <h2 class="ot-title">${esc(this._data?.bed?.bed_name || dev?.name || this._config.title || OT_BRAND.brandName)}</h2>
            <div class="ot-sub num">${statusPill}</div>
          </div>
        </div>
        <div class="ot-hdr-actions">
          ${bedPills}
          ${this._renderLiveEntry(dev)}
          <button class="ot-btn ot-btn-soft" data-action="open-wizard">${svgIco("plus", 15)} Add Mat</button>
          <button class="ot-btn ot-btn-soft" data-action="open-import">${svgIco("import", 15)} Import</button>
          <button class="ot-btn-ico" data-action="open-settings" title="Settings">${svgIco("gear", 17)}</button>
        </div>
      </header>
    `;
  }

  _isDarkTheme() {
    if (typeof this._hass?.themes?.darkMode === "boolean") {
      return this._hass.themes.darkMode;
    }
    if (typeof window !== "undefined" && typeof getComputedStyle === "function") {
      const bg = getComputedStyle(this).getPropertyValue("--card-background-color").trim();
      const hexM = bg.match(/^#([0-9a-f]{6})$/i);
      if (hexM) {
        const h = hexM[1];
        const lum =
          0.299 * parseInt(h.slice(0, 2), 16) +
          0.587 * parseInt(h.slice(2, 4), 16) +
          0.114 * parseInt(h.slice(4, 6), 16);
        return lum < 128;
      }
      const rgbM = bg.match(/^rgba?\((\d+),\s*(\d+),\s*(\d+)/i);
      if (rgbM) {
        const lum = 0.299 * Number(rgbM[1]) + 0.587 * Number(rgbM[2]) + 0.114 * Number(rgbM[3]);
        return lum < 128;
      }
      if (window.matchMedia?.("(prefers-color-scheme: dark)").matches) {
        return true;
      }
    }
    return true;
  }

  _listHaPersons() {
    const byId = new Map();
    for (const p of this._deviceList?.persons || []) {
      if (p?.entity_id) {
        byId.set(p.entity_id, {
          entity_id: p.entity_id,
          name: String(p.name || p.entity_id.replace(/^person\./, "")),
          entity_picture: safeImgUrl(p.entity_picture || ""),
          state: String(p.state || ""),
        });
      }
    }
    for (const [eid, st] of Object.entries(this._hass?.states || {})) {
      if (!eid.startsWith("person.")) continue;
      byId.set(eid, {
        entity_id: eid,
        name: String(st?.attributes?.friendly_name || eid.replace(/^person\./, "")),
        entity_picture: safeImgUrl(st?.attributes?.entity_picture || ""),
        state: String(st?.state || ""),
      });
    }
    return Array.from(byId.values()).sort(
      (a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase()) || a.entity_id.localeCompare(b.entity_id)
    );
  }

  _resolvePerson(member) {
    const eid = String(member?.person_entity_id || "").trim();
    if (!eid) {
      return { entity_id: "", name: "", picture: "", state: "" };
    }
    const st = this._hass?.states?.[eid];
    if (st) {
      return {
        entity_id: eid,
        name: String(st.attributes?.friendly_name || member?.person_name || eid.replace(/^person\./, "")),
        picture: safeImgUrl(st.attributes?.entity_picture || member?.person_picture || ""),
        state: String(st.state || member?.person_state || ""),
      };
    }
    return {
      entity_id: eid,
      name: String(member?.person_name || ""),
      picture: safeImgUrl(member?.person_picture || ""),
      state: String(member?.person_state || ""),
    };
  }

  _renderAvatarBadge(person, fallbackName) {
    const pic = safeImgUrl(person?.entity_picture || person?.picture || "");
    if (pic) {
      return `<span class="ot-avatar-mini"><img src="${esc(pic)}" alt="" /></span>`;
    }
    const label = String(person?.name || fallbackName || "").trim();
    const initial = label ? label.charAt(0).toUpperCase() : "?";
    return `<span class="ot-avatar-mini">${esc(initial)}</span>`;
  }

  _shortBedPersonName(member, bed, peerMember = null) {
    const linked = this._resolvePerson(member);
    if (linked.name) {
      const full = linked.name.trim();
      const firstWord = full.split(/\s+/)[0];
      const peerLinked = peerMember ? this._resolvePerson(peerMember) : null;
      const peerFirst = peerLinked?.name ? peerLinked.name.trim().split(/\s+/)[0] : "";
      if (firstWord && peerFirst && firstWord.toLowerCase() === peerFirst.toLowerCase()) {
        return full;
      }
      return firstWord || full;
    }
    const uname = String(member?.user_name || "").trim();
    const rawName = String(member?.name || "").trim();
    if (uname && !/\bsleep\b|\bmat\b/i.test(uname) && uname.length <= 20) {
      return uname;
    }
    let clean = rawName || uname || "Mat";
    const bedPrefix = String(bed?.bed_name || "").trim();
    if (bedPrefix && clean.toLowerCase().startsWith(bedPrefix.toLowerCase() + " ")) {
      clean = clean.slice(bedPrefix.length).trim();
    }
    clean = clean
      .replace(/(?:'s|\u2019s)\s+sleep\s+mat$/i, "")
      .replace(/\s+sleep\s+mat$/i, "")
      .replace(/(?:'s|\u2019s)\s+mat$/i, "")
      .replace(/\s+mat$/i, "")
      .trim();
    return clean || rawName || uname || "Mat";
  }

  _extractSideMetrics(member, snap) {
    const stageConfig = {
      deep: { label: "Deep", color: "#4338ca" },
      rem: { label: "REM", color: "#8b5cf6" },
      light: { label: "Light", color: "#0ea5e9" },
      awake: { label: "Awake", color: "#f59e0b" },
    };
    // The backend decides whether the mat is reporting (fresh), has stopped (stale) or never
    // reported (never_seen). Only a fresh mat may show a bed state, vitals or pressure.
    const freshness = member?.freshness || (Number(member?.last_seen || 0) > 0 ? "fresh" : "never_seen");
    const fresh = freshness === "fresh";
    const inBed = fresh && Boolean(snap?.in_bed ?? member?.in_bed);
    const stageRaw = String(snap?.sleep_stage || (inBed ? "awake" : "not_in_bed")).toLowerCase();
    const stageMeta = !fresh
      ? { label: freshness === "never_seen" ? "Not seen yet" : "No signal", color: "#64748b" }
      : !inBed
      ? { label: "Away", color: "#64748b" }
      : stageConfig[stageRaw] || { label: "In Bed", color: "#0ea5e9" };
    const hrRaw = Number(snap?.heart_rate);
    const hrVal = fresh && Number.isFinite(hrRaw) && hrRaw > 0 ? hrRaw : null;
    const rrRaw = Number(snap?.respiratory_rate);
    const rrVal = fresh && Number.isFinite(rrRaw) && rrRaw > 0 ? rrRaw : null;
    const pressVal =
      fresh &&
      snap?.bladder_pressure !== null &&
      snap?.bladder_pressure !== undefined &&
      Number.isFinite(Number(snap.bladder_pressure))
        ? Number(snap.bladder_pressure)
        : null;
    const pressMmhg =
      fresh &&
      snap?.bladder_pressure_mmhg !== null &&
      snap?.bladder_pressure_mmhg !== undefined &&
      Number.isFinite(Number(snap.bladder_pressure_mmhg))
        ? Number(snap.bladder_pressure_mmhg)
        : pressVal !== null
        ? pressVal / 100
        : null;
    const hrDur = (60 / Math.max(42, Math.min(130, hrVal || 64))).toFixed(2);
    const rrDur = (60 / Math.max(8, Math.min(28, rrVal || 15))).toFixed(2);
    const pressScale =
      pressMmhg !== null ? Math.max(0.08, Math.min(1, (pressMmhg - 10) / 100)) : 0;
    const online = fresh;
    const lastSeen = Number(member?.last_seen || 0);
    const offlineText =
      freshness === "never_seen" ? "Not seen yet" : lastSeen > 0 ? `Offline, last seen ${fmtAgo(lastSeen)}` : "Offline";
    const snoring = Boolean(inBed && snap?.snoring_active);
    const asleep = Boolean(inBed && (snap?.asleep || stageRaw === "deep" || stageRaw === "rem" || stageRaw === "light"));
    // Live sleep status: only when the mat/backend reports the instant-sleep fields; otherwise unchanged.
    const live = fresh ? liveSleepState(snap) : null;
    const stageMetaOut = live ? { ...stageMeta, label: live.label } : stageMeta;
    return { freshness, offlineText, inBed, asleep, snoring, online, stageMeta: stageMetaOut, hrVal, rrVal, pressVal, pressMmhg, hrDur, rrDur, pressScale };
  }

  _renderSvgMatZone(x, y, w, h, clipId, member, metrics, isSelected, palette) {
    if (!member) {
      return `
        <g aria-label="Unpaired bed side">
          <rect x="${x}" y="${y}" width="${w}" height="${h}" rx="10"
            fill="none" stroke="${palette.rimStrong}" stroke-width="1.2" stroke-dasharray="4 4"/>
          <path d="M${x + w / 2 - 5},${y + h / 2 - 2} H${x + w / 2 + 5} M${x + w / 2},${y + h / 2 - 7} V${y + h / 2 + 3}"
            stroke="${palette.rimStrong}" stroke-width="1.6" stroke-linecap="round"/>
        </g>`;
    }

    const { inBed, asleep, snoring, online, stageMeta, hrDur, rrDur, pressScale } = metrics;
    const tone = inBed ? stageMeta.color : "#38bdf8";
    const cx = x + w / 2;
    const cy = y + h / 2;
    const wavePath = `M${x + 6},${cy} H${x + w * 0.2} L${x + w * 0.25},${cy - 3} L${x + w * 0.29},${cy + 4} L${x + w * 0.33},${cy - 10} L${x + w * 0.38},${cy + 9} L${x + w * 0.43},${cy - 2} L${x + w * 0.48},${cy} H${x + w * 0.65} L${x + w * 0.69},${cy - 3} L${x + w * 0.73},${cy + 4} L${x + w * 0.77},${cy - 9} L${x + w * 0.82},${cy + 8} L${x + w * 0.86},${cy - 2} L${x + w * 0.91},${cy} H${x + w - 6}`;

    const aura = inBed
      ? `<ellipse cx="${cx}" cy="${cy}" rx="${w * 0.56}" ry="${h * 0.92}"
           fill="${tone}" fill-opacity="${asleep ? "0.22" : "0.14"}"/>`
      : "";

    const breathRing = inBed
      ? `<rect class="ot-svg-breath" x="${x - 3}" y="${y - 3}" width="${w + 6}" height="${h + 6}" rx="12"
           fill="none" stroke="${tone}" stroke-width="1.5" stroke-opacity="0.55"
           style="--ot-rr-dur:${rrDur}s"/>`
      : "";

    const snoreRings =
      inBed && snoring
        ? `<circle class="ot-svg-snore" cx="${cx}" cy="${y - 35}" r="10" fill="none" stroke="#f59e0b" stroke-width="1.4"/>
           <circle class="ot-svg-snore" cx="${cx}" cy="${y - 35}" r="16" fill="none" stroke="#f59e0b" stroke-width="1" style="animation-delay:0.85s"/>`
        : "";

    const ribCount = 4;
    let ribs = "";
    for (let i = 1; i <= ribCount; i++) {
      const rxPos = (x + (w / (ribCount + 1)) * i).toFixed(1);
      ribs += `<line x1="${rxPos}" y1="${y + 5}" x2="${rxPos}" y2="${y + h - 5}"
        stroke="${inBed ? tone : palette.rimSoft}" stroke-opacity="${inBed ? "0.35" : "0.55"}" stroke-width="1"/>`;
    }

    const strokeColor = inBed ? tone : isSelected ? "var(--ot-accent, #0ea5e9)" : palette.rimStrong;
    const strokeWidth = inBed || isSelected ? "1.5" : "1.1";

    return `
      <g>
        ${aura}
        ${breathRing}
        ${snoreRings}
        <rect x="${x}" y="${y}" width="${w}" height="${h}" rx="10"
          fill="${palette.matBg}" stroke="${strokeColor}" stroke-width="${strokeWidth}"/>
        <g clip-path="url(#${clipId})">
          <rect class="ot-svg-press-fill" x="${x}" y="${y}" width="${w}" height="${h}"
            fill="${tone}" fill-opacity="${inBed ? "0.34" : "0.22"}"
            style="transform: scaleX(${pressScale.toFixed(3)})"/>
          ${
            inBed
              ? `<path d="${wavePath}" fill="none" stroke="${tone}" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" opacity="0.28"/>
                 <path d="${wavePath}" fill="none" stroke="${tone}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"
                   stroke-dasharray="48 120" class="ot-svg-wave-glide" filter="url(#ot-mat-glow)"
                   style="--ot-hr-dur:${hrDur}s"/>`
              : `<line x1="${x + 8}" y1="${cy}" x2="${x + w - 8}" y2="${cy}"
                   stroke="${palette.rimSoft}" stroke-width="1.1" stroke-dasharray="3 4" opacity="0.65"/>`
          }
        </g>
        ${ribs}
        <circle cx="${x + w - 9}" cy="${y + 9}" r="2.8"
          fill="${inBed ? tone : online ? "#10b981" : "#64748b"}"
          fill-opacity="${inBed || online ? "0.95" : "0.45"}"/>
      </g>`;
  }

  _bedSvgDefs(dark) {
    const p = dark
      ? {
          headA: "#313e56",
          headB: "#1e2738",
          headC: "#131926",
          bolster: "#242f44",
          mattA: "#27344b",
          mattB: "#1b2435",
          pillowA: "#415270",
          pillowB: "#2d3a52",
          pillowC: "#212b3f",
          duvetA: "#2f3e59",
          duvetB: "#222d43",
          duvetC: "#182132",
          cuffA: "#3f5172",
          cuffB: "#2c3a54",
          matBg: "#121a28",
          rimSoft: "rgba(255,255,255,0.12)",
          rimStrong: "rgba(255,255,255,0.22)",
          hiLight: "rgba(255,255,255,0.24)",
          shadowCol: "rgba(0,0,0,0.34)",
        }
      : {
          headA: "#94a3b8",
          headB: "#64748b",
          headC: "#475569",
          bolster: "#7788a0",
          mattA: "#ffffff",
          mattB: "#eef2f7",
          pillowA: "#ffffff",
          pillowB: "#f1f5f9",
          pillowC: "#e2e8f0",
          duvetA: "#e1e8f2",
          duvetB: "#cdd7e6",
          duvetC: "#b9c7da",
          cuffA: "#f8fafc",
          cuffB: "#e2e8f0",
          matBg: "#eef3f8",
          rimSoft: "rgba(15,23,42,0.12)",
          rimStrong: "rgba(15,23,42,0.24)",
          hiLight: "rgba(255,255,255,0.82)",
          shadowCol: "rgba(15,23,42,0.16)",
        };

    const defs = `
      <defs>
        <radialGradient id="ot-bed-floor" cx="50%" cy="50%" r="50%">
          <stop offset="0%" stop-color="#000000" stop-opacity="${dark ? "0.42" : "0.22"}"/>
          <stop offset="68%" stop-color="#000000" stop-opacity="${dark ? "0.14" : "0.07"}"/>
          <stop offset="100%" stop-color="#000000" stop-opacity="0"/>
        </radialGradient>
        <linearGradient id="ot-head-grad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${p.headA}"/>
          <stop offset="55%" stop-color="${p.headB}"/>
          <stop offset="100%" stop-color="${p.headC}"/>
        </linearGradient>
        <linearGradient id="ot-matt-grad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${p.mattA}"/>
          <stop offset="100%" stop-color="${p.mattB}"/>
        </linearGradient>
        <linearGradient id="ot-pillow-grad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${p.pillowA}"/>
          <stop offset="55%" stop-color="${p.pillowB}"/>
          <stop offset="100%" stop-color="${p.pillowC}"/>
        </linearGradient>
        <linearGradient id="ot-duvet-grad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${p.duvetA}"/>
          <stop offset="52%" stop-color="${p.duvetB}"/>
          <stop offset="100%" stop-color="${p.duvetC}"/>
        </linearGradient>
        <linearGradient id="ot-cuff-grad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${p.cuffA}"/>
          <stop offset="100%" stop-color="${p.cuffB}"/>
        </linearGradient>
        <filter id="ot-mat-glow" x="-20%" y="-40%" width="140%" height="180%">
          <feGaussianBlur stdDeviation="2.2" result="blur"/>
          <feMerge>
            <feMergeNode in="blur"/>
            <feMergeNode in="SourceGraphic"/>
          </feMerge>
        </filter>
        <clipPath id="ot-mat-clip-l"><rect x="32" y="104" width="136" height="46" rx="10"/></clipPath>
        <clipPath id="ot-mat-clip-r"><rect x="192" y="104" width="136" height="46" rx="10"/></clipPath>
        <clipPath id="ot-mat-clip-s"><rect x="56" y="104" width="136" height="46" rx="10"/></clipPath>
        <clipPath id="ot-ava-clip-l"><circle cx="100" cy="69" r="18"/></clipPath>
        <clipPath id="ot-ava-clip-r"><circle cx="260" cy="69" r="18"/></clipPath>
        <clipPath id="ot-ava-clip-s"><circle cx="124" cy="69" r="18"/></clipPath>
      </defs>`;
    return { palette: p, defs };
  }

  _renderSharedBedStrip(dev, partner, bed) {
    if (!bed || !dev) return "";
    const isKing = bed.layout === "king" || (bed.members?.length || 0) >= 2;
    const dark = this._isDarkTheme();
    const { palette: p, defs } = this._bedSvgDefs(dark);

    const renderPillow = (x, y, w, h, member, peerMember, avaClipId, metrics, isSelected) => {
      if (!member) {
        return `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="15"
             fill="none" stroke="${p.rimSoft}" stroke-width="1.2" stroke-dasharray="4 4"/>`;
      }
      const cx = x + w / 2;
      const cy = y + h / 2;
      const person = this._resolvePerson(member);
      const displayName = this._shortBedPersonName(member, bed, peerMember);
      const initial = (displayName || "M").trim().charAt(0).toUpperCase();
      const tone = metrics.inBed ? metrics.stageMeta.color : "#38bdf8";
      const ringCol = metrics.inBed
        ? metrics.stageMeta.color
        : isSelected
        ? "var(--ot-accent, #0ea5e9)"
        : p.rimStrong;
      const bgFill = dark ? "#1a2538" : "#dce5f2";
      const breathCircle = metrics.inBed
        ? `<circle class="ot-svg-breath" cx="${cx}" cy="${cy}" r="21.5" fill="none"
             stroke="${tone}" stroke-width="1.45" style="--ot-rr-dur:${metrics.rrDur}s"/>`
        : "";
      const portraitInner = person.picture
        ? `<image href="${esc(person.picture)}" x="${cx - 18}" y="${cy - 18}" width="36" height="36"
             clip-path="url(#${avaClipId})" preserveAspectRatio="xMidYMid slice"
             ${!metrics.inBed ? 'style="filter:saturate(0.72)"' : ""}/>`
        : `<text x="${cx}" y="${cy + 5}" text-anchor="middle" font-size="14" font-weight="700"
             fill="${dark ? "#e2e8f0" : "#1e293b"}">${esc(initial)}</text>`;
      const statusDot =
        metrics.inBed || metrics.online
          ? `<circle cx="${cx + 13}" cy="${cy + 13}" r="3.6"
               fill="${metrics.inBed ? metrics.stageMeta.color : "#10b981"}"
               stroke="${p.pillowB}" stroke-width="1.5"/>`
          : "";

      return `<g>
             <ellipse cx="${cx}" cy="${y + h + 2}" rx="${w * 0.44}" ry="4.5" fill="${p.shadowCol}"/>
             <rect x="${x}" y="${y}" width="${w}" height="${h}" rx="15"
               fill="url(#ot-pillow-grad)" stroke="${p.rimStrong}" stroke-width="1.15"/>
             <path d="M${x + 14},${y + 5} Q${cx},${y + 1.5} ${x + w - 14},${y + 5}"
               fill="none" stroke="${p.hiLight}" stroke-width="1.35" stroke-linecap="round"/>
             <g opacity="${metrics.inBed ? "1" : "0.74"}">
               ${breathCircle}
               <circle cx="${cx}" cy="${cy}" r="18" fill="${bgFill}"/>
               ${portraitInner}
               <circle cx="${cx}" cy="${cy}" r="18.5" fill="none" stroke="${ringCol}"
                 stroke-width="${metrics.inBed || isSelected ? "2.0" : "1.25"}"/>
               ${statusDot}
             </g>
           </g>`;
    };

    const renderSidePill = (sideLabel, member, peerMember, _snap, metrics, emptySide) => {
      if (!member) {
        return `
          <button type="button" class="ot-side-pill is-unpaired" data-pair-side="${esc(emptySide)}">
            <div class="ot-side-top">
              <span class="ot-side-left">
                <span class="ot-side-dot"></span>
                <span class="ot-side-name">${sideLabel} Side</span>
              </span>
              <span class="ot-btn-inline">+ Pair</span>
            </div>
            <div class="ot-side-sub">Tap to add partner mat</div>
          </button>`;
      }
      const isSelected = member.mac === dev.mac;
      const shortName = this._shortBedPersonName(member, bed, peerMember);
      const { inBed, stageMeta, hrVal, rrVal, pressMmhg, pressScale, hrDur, online, offlineText } = metrics;
      const subRow = !online
        ? `<div class="ot-side-sub num">${esc(offlineText)}</div>`
        : inBed && hrVal !== null
          ? `<div class="ot-side-sub num">${esc(
              rrVal !== null ? `${Math.round(hrVal)} bpm · ${rrVal.toFixed(0)} br/m` : `${Math.round(hrVal)} bpm`
            )}</div>`
          : pressMmhg !== null
          ? `<div class="ot-side-sub ot-press-inline num" title="Air bladder pressure (${pressMmhg.toFixed(1)} mmHg)">
               <span class="ot-press-ico">${svgIco("gauge", 12)}</span>
               <span class="ot-press-bar"><i style="width:${Math.round(pressScale * 100)}%"></i></span>
               <span>${pressMmhg.toFixed(1)} mmHg</span>
             </div>`
          : `<div class="ot-side-sub num">${esc(inBed ? "In bed" : "Standby")}</div>`;

      return `
        <button type="button" class="ot-side-pill ${inBed ? "occupied" : ""}"
          data-select-mac="${esc(member.mac)}"
          aria-pressed="${isSelected ? "true" : "false"}"
          style="--ot-stage-col:${stageMeta.color};--ot-hr-dur:${hrDur}s">
          <div class="ot-side-top">
            <span class="ot-side-left">
              ${
                inBed && hrVal !== null
                  ? `<span class="ot-heart-ico">${svgIco("heart", 12)}</span>`
                  : `<span class="ot-side-dot" style="background:${inBed ? stageMeta.color : "#64748b"}"></span>`
              }
              <span class="ot-side-name">${esc(shortName)}</span>
            </span>
            <span class="ot-side-stage">${esc(stageMeta.label)}</span>
          </div>
          ${subRow}
        </button>`;
    };

    if (isKing) {
      const byMac = {
        [dev.mac]: {
          member: {
            mac: dev.mac,
            name: dev.name,
            user_name: dev.user_name,
            person_entity_id: dev.person_entity_id || "",
            person_name: dev.person_name || "",
            person_picture: dev.person_picture || "",
            person_state: dev.person_state || "",
            bed_side: dev.bed_side,
            in_bed: dev.in_bed,
            last_seen: dev.last_seen,
            freshness: dev.freshness,
          },
          snap: this._data?.current,
        },
        ...(partner ? { [partner.mac]: { member: partner, snap: partner.current } } : {}),
      };
      const leftObj = bed.left_mac ? byMac[bed.left_mac] : null;
      const rightObj = bed.right_mac ? byMac[bed.right_mac] : null;
      const bedMembers = bed.members || [];
      const mergeMember = (obj, mac) => {
        if (!obj) return null;
        const mMeta = bedMembers.find((m) => m.mac === mac);
        return { ...(mMeta || {}), ...obj.member, mac: obj.member.mac };
      };
      const leftFull = leftObj ? mergeMember(leftObj, bed.left_mac) : null;
      const rightFull = rightObj ? mergeMember(rightObj, bed.right_mac) : null;
      const leftMetrics = this._extractSideMetrics(leftFull, leftObj?.snap);
      const rightMetrics = this._extractSideMetrics(rightFull, rightObj?.snap);

      const leftSelected = Boolean(leftFull && leftFull.mac === dev.mac);
      const rightSelected = Boolean(rightFull && rightFull.mac === dev.mac);
      const stageGlow = this._extractSideMetrics(dev, this._data?.current).inBed
        ? this._extractSideMetrics(dev, this._data?.current).stageMeta.color
        : "#38bdf8";

      const leftHighlight = leftSelected
        ? `<rect x="24" y="35" width="154" height="274" rx="13" fill="var(--ot-accent, #0ea5e9)" fill-opacity="0.06" stroke="var(--ot-accent, #0ea5e9)" stroke-opacity="0.45" stroke-width="1.2"/>`
        : "";
      const rightHighlight = rightSelected
        ? `<rect x="182" y="35" width="154" height="274" rx="13" fill="var(--ot-accent, #0ea5e9)" fill-opacity="0.06" stroke="var(--ot-accent, #0ea5e9)" stroke-opacity="0.45" stroke-width="1.2"/>`
        : "";

      const leftHitAttr = leftFull
        ? `data-select-mac="${esc(leftFull.mac)}" aria-label="Inspect ${esc(this._shortBedPersonName(leftFull, bed, rightFull))}"`
        : `data-pair-side="left" aria-label="Pair left side"`;
      const rightHitAttr = rightFull
        ? `data-select-mac="${esc(rightFull.mac)}" aria-label="Inspect ${esc(this._shortBedPersonName(rightFull, bed, leftFull))}"`
        : `data-pair-side="right" aria-label="Pair right side"`;

      const kingSvg = `
        <svg class="ot-bed-svg" viewBox="0 0 360 332" role="img" aria-label="King bed dual sleep mat view">
          ${defs}
          <ellipse cx="180" cy="321" rx="154" ry="8" fill="url(#ot-bed-floor)"/>
          <rect x="26" y="305" width="14" height="12" rx="4" fill="${p.headC}" stroke="${p.rimSoft}" stroke-width="0.9"/>
          <rect x="320" y="305" width="14" height="12" rx="4" fill="${p.headC}" stroke="${p.rimSoft}" stroke-width="0.9"/>
          <rect x="12" y="8" width="336" height="32" rx="10" fill="url(#ot-head-grad)" stroke="${p.rimStrong}" stroke-width="1.2"/>
          <path d="M24,11 H336" stroke="${p.hiLight}" stroke-width="1.4" stroke-linecap="round"/>
          <rect x="22" y="14" width="152" height="20" rx="6" fill="${p.bolster}" stroke="${p.rimSoft}" stroke-width="0.9"/>
          <rect x="186" y="14" width="152" height="20" rx="6" fill="${p.bolster}" stroke="${p.rimSoft}" stroke-width="0.9"/>
          <rect x="18" y="30" width="324" height="284" rx="18" fill="url(#ot-matt-grad)" stroke="${p.rimStrong}" stroke-width="1.3"/>
          <rect x="23" y="35" width="314" height="274" rx="14" fill="none" stroke="${p.rimSoft}" stroke-width="0.9"/>
          ${leftHighlight}
          ${rightHighlight}
          <line x1="180" y1="36" x2="180" y2="152" stroke="${p.rimStrong}" stroke-opacity="0.45" stroke-width="1" stroke-dasharray="3 4"/>
          ${renderPillow(34, 44, 132, 50, leftFull, rightFull, "ot-ava-clip-l", leftMetrics, leftSelected)}
          ${renderPillow(194, 44, 132, 50, rightFull, leftFull, "ot-ava-clip-r", rightMetrics, rightSelected)}
          ${this._renderSvgMatZone(32, 104, 136, 46, "ot-mat-clip-l", leftFull, leftMetrics, leftSelected, p)}
          ${this._renderSvgMatZone(192, 104, 136, 46, "ot-mat-clip-r", rightFull, rightMetrics, rightSelected, p)}
          <path d="M20,156 Q100,163 180,157 Q260,163 340,156 L340,296 Q340,312 324,312 L36,312 Q20,312 20,296 Z"
            fill="url(#ot-duvet-grad)" stroke="${p.rimStrong}" stroke-width="1.1" style="pointer-events:none"/>
          <path d="M20,156 Q100,163 180,157 Q260,163 340,156 L340,176 Q260,184 180,177 Q100,184 20,176 Z"
            fill="url(#ot-cuff-grad)" stroke="${p.rimSoft}" stroke-width="1" style="pointer-events:none"/>
          <path d="M24,178 Q100,186 180,179 Q260,186 336,178" fill="none" stroke="${p.shadowCol}" stroke-width="2.1" stroke-linecap="round" style="pointer-events:none"/>
          <path d="M98,196 Q102,242 99,296 M180,188 Q180,242 180,298 M262,196 Q258,242 261,296" fill="none" stroke="${p.hiLight}" stroke-opacity="0.18" stroke-width="1.2" stroke-linecap="round" style="pointer-events:none"/>
          <path d="M36,294 Q180,299 324,294" fill="none" stroke="${p.rimSoft}" stroke-width="1" stroke-linecap="round" style="pointer-events:none"/>
          <rect x="20" y="30" width="160" height="284" rx="12" fill="transparent" class="ot-svg-hit" role="button" tabindex="0" ${leftHitAttr}/>
          <rect x="180" y="30" width="160" height="284" rx="12" fill="transparent" class="ot-svg-hit" role="button" tabindex="0" ${rightHitAttr}/>
        </svg>`;

      return `
        <div class="ot-bed-stage" style="--ot-stage-glow:${stageGlow}">
          <div class="ot-bed-svg-wrap" style="max-width:390px">${kingSvg}</div>
          <div class="ot-bed-sides">
            ${renderSidePill("Left", leftFull, rightFull, leftObj?.snap, leftMetrics, "left")}
            ${renderSidePill("Right", rightFull, leftFull, rightObj?.snap, rightMetrics, "right")}
          </div>
        </div>`;
    }

    // Standalone single bed
    const singleMetrics = this._extractSideMetrics(dev, this._data?.current);
    const singleSvg = `
      <svg class="ot-bed-svg" viewBox="0 0 248 332" role="img" aria-label="Sleep mat bed view">
        ${defs}
        <ellipse cx="124" cy="321" rx="94" ry="8" fill="url(#ot-bed-floor)"/>
        <rect x="34" y="305" width="12" height="12" rx="4" fill="${p.headC}" stroke="${p.rimSoft}" stroke-width="0.9"/>
        <rect x="202" y="305" width="12" height="12" rx="4" fill="${p.headC}" stroke="${p.rimSoft}" stroke-width="0.9"/>
        <rect x="22" y="8" width="204" height="32" rx="10" fill="url(#ot-head-grad)" stroke="${p.rimStrong}" stroke-width="1.2"/>
        <path d="M34,11 H214" stroke="${p.hiLight}" stroke-width="1.4" stroke-linecap="round"/>
        <rect x="32" y="14" width="184" height="20" rx="6" fill="${p.bolster}" stroke="${p.rimSoft}" stroke-width="0.9"/>
        <rect x="28" y="30" width="192" height="284" rx="18" fill="url(#ot-matt-grad)" stroke="${p.rimStrong}" stroke-width="1.3"/>
        <rect x="33" y="35" width="182" height="274" rx="14" fill="none" stroke="${p.rimSoft}" stroke-width="0.9"/>
        ${renderPillow(58, 44, 132, 50, dev, null, "ot-ava-clip-s", singleMetrics, true)}
        ${this._renderSvgMatZone(56, 104, 136, 46, "ot-mat-clip-s", dev, singleMetrics, true, p)}
        <path d="M30,156 Q124,163 218,156 L218,296 Q218,312 202,312 L46,312 Q30,312 30,296 Z"
          fill="url(#ot-duvet-grad)" stroke="${p.rimStrong}" stroke-width="1.1" style="pointer-events:none"/>
        <path d="M30,156 Q124,163 218,156 L218,176 Q124,184 30,176 Z"
          fill="url(#ot-cuff-grad)" stroke="${p.rimSoft}" stroke-width="1" style="pointer-events:none"/>
        <path d="M34,178 Q124,186 214,178" fill="none" stroke="${p.shadowCol}" stroke-width="2.1" stroke-linecap="round" style="pointer-events:none"/>
        <path d="M124,190 Q124,242 124,298" fill="none" stroke="${p.hiLight}" stroke-opacity="0.18" stroke-width="1.2" stroke-linecap="round" style="pointer-events:none"/>
        <path d="M46,294 Q124,299 202,294" fill="none" stroke="${p.rimSoft}" stroke-width="1" stroke-linecap="round" style="pointer-events:none"/>
      </svg>`;

    return `
      <div class="ot-bed-stage" style="--ot-stage-glow:${singleMetrics.inBed ? singleMetrics.stageMeta.color : "#38bdf8"}">
        <div class="ot-bed-svg-wrap" style="max-width:265px">${singleSvg}</div>
        <div class="ot-bed-sides single">
          ${renderSidePill("Single", dev, null, this._data?.current, singleMetrics, "single")}
        </div>
      </div>`;
  }

  _formatScrubReadout(series, ts, valsRaw, defaultText) {
    if (ts === null || !series?.t?.length) return defaultText;
    const idx = nearestSampleIndex(series.t, ts);
    if (idx < 0) return `${fmtTime(ts)} · No data`;
    const stLabel =
      (STAGE_META[series.stage[idx]]?.label || "Away") + (Number(series.estimated?.[idx] || 0) > 0 ? " (estimated)" : "");
    const valNow = numOrNull(valsRaw[idx]);
    let valTxt;
    if (this._curveMetric === "snoring") {
      const layers = this._snoreLayers(series);
      const det = layers.detected[idx];
      const snore = det === null ? "Snoring: no data" : det ? "Snoring detected" : "No snoring detected";
      const lvl =
        valNow === null
          ? `${layers.label.toLowerCase()}: no data`
          : `${layers.label.toLowerCase()} ${Math.round(valNow)}`;
      valTxt = `${snore} · ${lvl}`;
    } else {
      const unit = this._curveMetric === "rr" ? "br/m" : this._curveMetric === "hrv" ? "ms" : "bpm";
      valTxt = valNow !== null ? `${valNow.toFixed(this._curveMetric === "rr" ? 1 : 0)} ${unit}` : "No data";
    }
    const conf = this._detailOn() ? numOrNull(series.confidence?.[idx]) : null;
    return `${fmtTime(series.t[idx])} · ${stLabel} · ${valTxt}${conf !== null ? ` · confidence ${Math.round(conf)}%` : ""}`;
  }

  // "Detailed night data" delivered for the shown night.
  _detailOn() {
    return this._activeDetail()?.detail?.available === true;
  }

  _useSnoreIntensity(series) {
    return this._detailOn() && hasNums(series?.snore_intensity);
  }

  // What the Snoring chart shows, kept apart on purpose:
  //   level    the curve: snoring intensity when the mat reported it, else the microphone sound level
  //   detected per minute true / false, or null when the mat sent nothing for that minute
  // A positive sound level alone is never "snoring", and a missing minute is never "quiet".
  _snoreLayers(series) {
    const n = series?.t?.length || 0;
    const intensity = this._useSnoreIntensity(series);
    const level = intensity ? series.snore_intensity : series?.mic_rms || [];
    const flags = Array.isArray(series?.snoring) ? series.snoring : [];
    const detected = [];
    for (let i = 0; i < n; i++) {
      const f = numOrNull(flags[i]);
      const lv = intensity ? numOrNull(level[i]) : null;
      if (f === null && lv === null) detected.push(null);
      else detected.push((f !== null && f > 0) || (lv !== null && lv > 0));
    }
    return { intensity, level, detected, label: intensity ? "Snoring intensity" : "Sound level" };
  }

  _getCurveSeries(series) {
    if (!series) return [];
    if (this._curveMetric === "rr") return series.rr || [];
    if (this._curveMetric === "hrv") return series.hrv_rmssd || [];
    if (this._curveMetric === "snoring") return this._snoreLayers(series).level;
    return series.hr || [];
  }

  _renderHypnogramSvg(detail) {
    const series = detail?.series;
    if (!series?.t?.length) {
      // The night on screen is still being fetched: say so instead of drawing another night.
      if (!detail && this._loading) return `<div class="ot-chart-empty">Loading this night...</div>`;
      return `<div class="ot-chart-empty">Minute-by-minute telemetry appears here after the mat uploads sleep epochs.</div>`;
    }
    const len = series.t.length;
    const W = CHART_W;
    const H = 196;
    const stageTop = 8;
    const stageH = 70;
    const curveTop = 98;
    const curveH = 84;
    const axis = chartAxis(series.t);
    const xAt = (i) => axis.x(series.t[i]);

    const bars = [];
    const bw = Math.max(1.2, axis.minuteW);
    for (let i = 0; i < len; i++) {
      const st = series.stage[i];
      const meta = STAGE_META[st];
      if (!meta) continue;
      const x = xAt(i);
      const bandH = stageH / 4;
      const y = stageTop + meta.row * bandH;
      const est = Number(series.estimated?.[i] || 0) > 0;
      bars.push(
        est
          ? `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${(bw + 0.4).toFixed(1)}" height="${(bandH - 1.5).toFixed(1)}" rx="1.5" fill="${meta.color}" opacity="0.4" stroke="${meta.color}" stroke-width="0.8" stroke-dasharray="2 1.5" />`
          : `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${(bw + 0.4).toFixed(1)}" height="${(bandH - 1.5).toFixed(1)}" rx="1.5" fill="${meta.color}" opacity="0.92" />`,
      );
    }
    const hasEst = (series.estimated || []).some((v) => Number(v) > 0);

    const snoreMode = this._curveMetric === "snoring";
    const layers = snoreMode ? this._snoreLayers(series) : null;
    const valsRaw = this._getCurveSeries(series);
    const valid = valsRaw.filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v))).map(Number);
    let curvePath = "";
    let curveRange = "";
    if (valid.length >= 2) {
      const lo = Math.min(...valid);
      const hi = Math.max(...valid);
      const span = Math.max(1, hi - lo);
      curvePath = chartPath(
        series.t,
        valsRaw,
        (ts) => axis.x(ts),
        (v) => curveTop + curveH - ((v - lo) / span) * (curveH - 10) - 5,
      );
      curveRange = snoreMode ? layers.label : `${Math.round(lo)} - ${Math.round(hi)}`;
    }

    const curveColor =
      this._curveMetric === "rr"
        ? "#0ea5e9"
        : this._curveMetric === "hrv"
        ? "#10b981"
        : snoreMode
        ? "#94a3b8"
        : "#f43f5e";
    const defaultText = `${fmtTime(series.t[0])} - ${fmtTime(series.t[len - 1])} · ${curveRange}`;
    const scrubOn = this._scrubTs !== null && this._scrubTs >= axis.t0 && this._scrubTs <= axis.t0 + axis.span;
    const scrubX = scrubOn ? axis.x(this._scrubTs) : 0;
    const scrubVis = scrubOn ? "visible" : "hidden";
    const scrubReadout = this._formatScrubReadout(series, scrubOn ? this._scrubTs : null, valsRaw, defaultText);
    const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => fmtTime(axis.ts(f * (axis.span - 60) / axis.span)));

    // Minutes with no value for the curve: faint ticks on the baseline (a gap of several minutes
    // is simply left empty by the path).
    const missingSvg = valsRaw.length
      ? series.t
          .map((_t, i) =>
            numOrNull(valsRaw[i]) === null && (!snoreMode || layers.detected[i] === null)
              ? `<rect x="${xAt(i).toFixed(1)}" y="${curveTop + curveH - 2}" width="${(bw + 0.4).toFixed(1)}" height="2" fill="currentColor" opacity="0.22"><title>No data</title></rect>`
              : "",
          )
          .join("")
      : "";

    // Minutes where irregular rhythm was flagged (asleep minutes only): thin marks under the curve, merged into runs.
    let afibMarks = "";
    let hasAfibMarks = false;
    if (Array.isArray(series.afib)) {
      const runs = afibRuns(series);
      if (runs.length) {
        hasAfibMarks = true;
        afibMarks = runs
          .map(([a, b]) => {
            const x = xAt(a);
            const w = Math.max(2, axis.x(Number(series.t[b - 1]) + 60) - x);
            return `<rect x="${x.toFixed(1)}" y="${H - 10}" width="${w.toFixed(1)}" height="6" rx="2" fill="#f59e0b"><title>Irregular rhythm flagged</title></rect>`;
          })
          .join("");
      }
    }

    // Mat-reported detail layers (only when "Detailed night data" delivered them).
    const detOn = this._detailOn();
    let confStripSvg = "";
    if (detOn && hasNums(series.confidence)) {
      const parts = [];
      for (let i = 0; i < len; i++) {
        const c = numOrNull(series.confidence[i]);
        if (c === null) continue;
        const col = STAGE_META[series.stage[i]]?.color || "#0ea5e9";
        parts.push(
          `<rect x="${xAt(i).toFixed(1)}" y="81" width="${(bw + 0.4).toFixed(1)}" height="5" fill="${col}" opacity="${(0.12 + 0.88 * Math.max(0, Math.min(100, c)) / 100).toFixed(2)}" />`,
        );
      }
      confStripSvg = parts.join("");
    }
    let limbTicksSvg = "";
    if (detOn && hasNums(series.limb_movements)) {
      const parts = [];
      for (let i = 0; i < len; i++) {
        if (!(Number(series.limb_movements[i]) > 0)) continue;
        parts.push(`<rect x="${xAt(i).toFixed(1)}" y="87" width="${Math.max(1.5, bw * 0.8).toFixed(1)}" height="4" rx="0.7" fill="#ec4899" />`);
      }
      limbTicksSvg = parts.join("");
    }
    // Snoring chart: detected snoring is its own amber layer (bars by intensity when the mat reported
    // it, else a strip), apart from the grey sound-level curve.
    let snoreBarsSvg = "";
    if (snoreMode) {
      const peak = layers.intensity ? Math.max(1, ...valid) : 1;
      const parts = [];
      for (let i = 0; i < len; i++) {
        const x = xAt(i);
        const det = layers.detected[i];
        if (det) {
          parts.push(`<rect x="${x.toFixed(1)}" y="${curveTop + curveH - 6}" width="${(bw + 0.4).toFixed(1)}" height="4" fill="#f59e0b" opacity="0.9"><title>Snoring detected</title></rect>`);
        }
        const v = layers.intensity ? numOrNull(valsRaw[i]) : null;
        if (v !== null && v > 0) {
          const h = Math.max(1.5, (v / peak) * (curveH - 12));
          parts.push(`<rect x="${x.toFixed(1)}" y="${(curveTop + curveH - 7 - h).toFixed(1)}" width="${Math.max(1.2, bw).toFixed(1)}" height="${h.toFixed(1)}" fill="#f59e0b" opacity="0.85" />`);
        }
      }
      snoreBarsSvg = parts.join("");
      if (layers.intensity) curvePath = "";
    }

    return `
      <div class="ot-chart-head">
        <div class="ot-seg-inline">
          <button class="${this._curveMetric === "hr" ? "active" : ""}" data-curve="hr">Heart Rate</button>
          <button class="${this._curveMetric === "rr" ? "active" : ""}" data-curve="rr">Resp Rate</button>
          <button class="${this._curveMetric === "hrv" ? "active" : ""}" data-curve="hrv">HRV RMSSD</button>
          <button class="${this._curveMetric === "snoring" ? "active" : ""}" data-curve="snoring">Snoring</button>
        </div>
        <span class="ot-scrub-pill num" id="ot-scrub-text">${esc(scrubReadout)}</span>
      </div>
      <svg id="ot-hypno-svg" viewBox="0 0 ${W} ${H}" class="ot-hypno-svg" role="img" aria-label="Sleep stages and vital signs timeline">
        ${bars.join("")}
        <line x1="0" y1="${curveTop - 6}" x2="${W}" y2="${curveTop - 6}" stroke="currentColor" stroke-opacity="0.12" />
        ${curvePath ? `<path d="${curvePath}" fill="none" stroke="${curveColor}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />` : ""}
        ${afibMarks}
        ${missingSvg}
        ${snoreBarsSvg}
        ${confStripSvg}
        ${limbTicksSvg}
        <line id="ot-scrub-line" x1="${scrubX.toFixed(1)}" y1="4" x2="${scrubX.toFixed(1)}" y2="${H - 4}" stroke="currentColor" stroke-opacity="0.65" stroke-dasharray="3 3" style="visibility:${scrubVis}" />
      </svg>
      <div class="ot-time-axis num">${ticks.map((tk) => `<span>${esc(tk)}</span>`).join("")}</div>
      ${this._renderClipStrip(detail, series)}
      <div class="ot-legend">
        <span><i style="background:#4338ca"></i>Deep</span>
        <span><i style="background:#8b5cf6"></i>REM</span>
        <span><i style="background:#0ea5e9"></i>Light</span>
        <span><i style="background:#f59e0b"></i>Awake</span>
        ${hasEst ? `<span title="Estimated: partner on your mat hid your heartbeat; sleep inferred from stillness"><i style="background:rgba(14,165,233,0.4);outline:1px dashed #0ea5e9;outline-offset:-1px"></i>Estimated</span>` : ""}
        ${hasAfibMarks ? `<span title="Screening hint from the mat, not a diagnosis"><i style="background:#f59e0b;height:4px;border-radius:2px;align-self:center"></i>Irregular rhythm flagged</span>` : ""}
        ${confStripSvg ? `<span title="How sure the mat was about each minute's sleep stage: stronger colour means more sure"><i style="background:linear-gradient(90deg,rgba(14,165,233,0.2),#0ea5e9)"></i>Stage confidence</span>` : ""}
        ${snoreMode ? `<span title="Minutes the mat detected snoring"><i style="background:#f59e0b"></i>Snoring detected</span><span title="Microphone sound level, which is not the same as snoring"><i style="background:#94a3b8;height:3px;align-self:center"></i>Sound level</span>` : ""}
        ${missingSvg ? `<span title="The mat sent nothing for these minutes"><i style="background:currentColor;opacity:0.25;height:3px;align-self:center"></i>No data</span>` : ""}
        ${limbTicksSvg ? `<span title="Minutes with a limb movement"><i style="background:#ec4899;width:3px;height:9px"></i>Limb movement</span>` : ""}
      </div>
    `;
  }

  _renderNightDashboard() {
    const d = this._data;
    const snap = d?.current || {};
    const detail = this._activeDetail();
    const overview = this._overviewNights();
    const targetNightId = this._selectedNightId || detail?.night_id || overview[0]?.night_id;
    const activeNight = overview.find((n) => n.night_id === targetNightId) || overview[0];
    const matchingDetail = detail && (!activeNight || detail.night_id === activeNight.night_id) ? detail : null;
    const isLatestNight = !activeNight || activeNight.night_id === this._mainNightId();

    const scoreObj =
      this._scoreMode === "recovery"
        ? matchingDetail?.recovery_score || {
            score: activeNight ? activeNight.recovery_score : snap.recovery_score,
            pillars: activeNight ? activeNight.recovery_pillars : snap.recovery_pillars,
            insights: activeNight ? activeNight.recovery_insights : snap.recovery_insights,
          }
        : matchingDetail?.withings_score || {
            score: activeNight ? activeNight.withings_score : snap.sleep_score,
            pillars: activeNight ? activeNight.withings_pillars : snap.withings_pillars,
          };

    const scoreVal = scoreObj?.score ?? "--";
    const numScore = Number.isFinite(Number(scoreVal)) ? Math.max(0, Math.min(100, Number(scoreVal))) : 0;
    const circ = 2 * Math.PI * 44;
    const dashOffset = circ * (1 - numScore / 100);
    const ringColor = numScore >= 80 ? "#10b981" : numScore >= 60 ? "#0ea5e9" : "#f59e0b";
    const scoreTier = !Number.isFinite(Number(scoreVal))
      ? "Awaiting Night"
      : numScore >= 85
      ? "Optimal"
      : numScore >= 70
      ? "Good"
      : numScore >= 55
      ? "Fair"
      : "Rest Needed";

    const totalSleepMin = activeNight ? activeNight.total_sleep_s / 60 : snap.total_sleep_minutes;
    const estSleepS = Number((activeNight ? activeNight.estimated_sleep_s : matchingDetail?.estimated_sleep_s) || 0);
    const estNote =
      estSleepS >= 60
        ? `<div class="ot-muted-text num" style="opacity:0.82" title="Estimated: partner on your mat hid your heartbeat; sleep inferred from stillness">includes ${esc(fmtDurMin(estSleepS / 60))} estimated</div>`
        : "";
    const deepMin = activeNight ? activeNight.deep_s / 60 : snap.deep_sleep_minutes;
    const remMin = activeNight ? activeNight.rem_s / 60 : snap.rem_sleep_minutes;
    const lightMin = activeNight ? activeNight.light_s / 60 : snap.light_sleep_minutes;
    const awakeMin = activeNight ? activeNight.awake_s / 60 : snap.awake_minutes;
    const stageSum = Math.max(1, (deepMin || 0) + (remMin || 0) + (lightMin || 0) + (awakeMin || 0));
    const pctOf = (m) => `${Math.round(((m || 0) / stageSum) * 100)}%`;

    const effVal = activeNight ? activeNight.efficiency : snap.sleep_efficiency;
    const toSleepMin = activeNight
      ? activeNight.duration_to_sleep_s !== null && activeNight.duration_to_sleep_s !== undefined
        ? activeNight.duration_to_sleep_s / 60
        : isLatestNight
        ? snap.time_to_sleep_minutes
        : null
      : snap.time_to_sleep_minutes;
    const hrAvg = activeNight ? activeNight.hr_avg : snap.average_heart_rate;
    const hrMin = activeNight ? activeNight.hr_min : snap.minimum_heart_rate;
    const hrMax = activeNight ? (activeNight.hr_max ?? (isLatestNight ? snap.maximum_heart_rate : null)) : snap.maximum_heart_rate;
    const hrDip = activeNight ? (activeNight.hr_dip_pct ?? (isLatestNight ? snap.hr_dip_pct : null)) : snap.hr_dip_pct;
    const rrAvg = activeNight ? activeNight.rr_avg : snap.average_respiratory_rate;
    const rrMin = activeNight?.rr_min ?? null;
    const rrMax = activeNight?.rr_max ?? null;
    const hrvVal = activeNight ? activeNight.hrv_rmssd : snap.hrv_rmssd;
    const hrvDelta = activeNight
      ? activeNight.hrv_recovery_delta ?? (isLatestNight ? snap.hrv_recovery_delta : null)
      : snap.hrv_recovery_delta;
    const snoreMin = activeNight ? activeNight.snoring_s / 60 : snap.snoring_minutes;
    const snoreEp = activeNight ? activeNight.snoring_episodes : snap.snoring_episodes;
    const wakeupCount = activeNight
      ? activeNight.wakeup_count ?? (isLatestNight ? snap.wakeup_count : 0)
      : snap.wakeup_count;
    const ahiVal = activeNight ? activeNight.ahi : snap.apnea_hypopnea_index;
    const insights = scoreObj?.insights || (isLatestNight ? snap.recovery_insights : []) || [];

    const triggerMeta = formatNightTriggerMeta(activeNight, overview, snap, matFreshness(d?.device) === "fresh", this._mainNightId());
    const recentTrend = overview.slice(0, 14);
    const nightLabels = buildNightLabels(recentTrend);

    const PILLAR_LABELS = {
      duration: "Duration",
      deep: "Deep",
      rem: "REM",
      efficiency: "Efficiency",
      interruptions: "Interruptions",
      sleep_score: "Sleep Score",
      hrv_recovery: "HRV Recovery",
      hr_dip: "HR Dip",
      resp_stability: "Resp Stability",
    };
    const pillars = scoreObj?.pillars || {};
    const pillarBars = Object.entries(pillars)
      .slice(0, 5)
      .map(([k, v]) => {
        const pct = Math.max(0, Math.min(100, Number(v || 0)));
        const label = PILLAR_LABELS[k] || k.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
        return `
          <div class="ot-pillar">
            <div class="ot-pillar-top"><span>${esc(label)}</span><span class="num">${Math.round(pct)}</span></div>
            <div class="ot-pillar-track"><div style="width:${pct}%"></div></div>
          </div>`;
      })
      .join("");

    const validTrendScores = recentTrend
      .map((n) => (this._scoreMode === "recovery" ? n.recovery_score : n.withings_score))
      .filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v)))
      .map(Number);
    const avgTrendScore = validTrendScores.length
      ? Math.round(validTrendScores.reduce((a, b) => a + b, 0) / validTrendScores.length)
      : null;

    const trendBars =
      recentTrend.length >= 2
        ? recentTrend
            .slice()
            .reverse()
            .map((n) => {
              const rawScore = this._scoreMode === "recovery" ? n.recovery_score : n.withings_score;
              const numScore = Number(rawScore);
              const hasScore = rawScore !== null && rawScore !== undefined && Number.isFinite(numScore);
              const pct = hasScore ? Math.max(10, Math.min(100, numScore)) : 12;
              const barColor = !hasScore
                ? "var(--ot-border)"
                : numScore >= 80
                ? "#10b981"
                : numScore >= 60
                ? "#0ea5e9"
                : "#f59e0b";
              const sel = activeNight?.night_id === n.night_id;
              const barLbl = nightLabels.get(n.night_id) || fmtDateShort(n.end_ts || n.start_ts);
              return `
                <button class="ot-trend-col ${sel ? "active" : ""}" data-select-night="${esc(n.night_id)}" title="${esc(barLbl)} (${esc(fmtSessionRange(n.start_ts, n.end_ts))}): ${hasScore ? Math.round(numScore) : "--"} pts">
                  <span class="ot-trend-val num">${hasScore ? Math.round(numScore) : "--"}</span>
                  <div class="ot-trend-bar"><span style="height:${pct}%;background:${barColor}"></span></div>
                  <small class="num">${esc(barLbl.replace(" · ", "\n").replace(/\s+/, "\n"))}</small>
                </button>`;
            })
            .join("")
        : "";

    const segStyle = (mins, color) => {
      const pct = ((mins || 0) / stageSum) * 100;
      return pct > 0 ? `<i style="width:${pct.toFixed(2)}%;background:${color}"></i>` : "";
    };

    const rrSub =
      isLatestNight && matFreshness(d?.device) === "fresh" && snap.respiratory_rate
        ? `Live ${Number(snap.respiratory_rate).toFixed(1)}`
        : rrMin !== null && rrMax !== null
        ? `${Number(rrMin).toFixed(1)}\u2013${Number(rrMax).toFixed(1)} br/m`
        : "Night avg";

    const sleepStartTs = activeNight?.sleep_start_ts || matchingDetail?.sleep_start_ts || null;
    const sleepEndTs = activeNight?.sleep_end_ts || matchingDetail?.sleep_end_ts || null;
    const hasDistinctSleepWindow = Boolean(sleepStartTs && sleepEndTs && sleepEndTs > sleepStartTs);
    const preSleepMin =
      activeNight?.pre_sleep_s !== null && activeNight?.pre_sleep_s !== undefined
        ? Math.round(Number(activeNight.pre_sleep_s) / 60)
        : toSleepMin !== null && toSleepMin !== undefined
        ? Math.round(Number(toSleepMin))
        : null;
    const isLoungeBeforeSleep = Boolean(
      activeNight?.pre_sleep_active || (preSleepMin !== null && preSleepMin > 35)
    );
    const effStr = effVal !== undefined && effVal !== null ? `${Math.round(effVal)}% eff` : "--";
    const primaryRangeLine = hasDistinctSleepWindow
      ? `Asleep · ${fmtSessionRange(sleepStartTs, sleepEndTs)} · ${effStr}`
      : `In bed · ${activeNight ? fmtSessionRange(activeNight.start_ts, activeNight.end_ts) : "--:--"} · ${effStr}${
          toSleepMin !== null && toSleepMin !== undefined ? ` · fell asleep in ${fmtDurMin(toSleepMin)}` : ""
        }`;
    const bedContextLine =
      hasDistinctSleepWindow && activeNight
        ? `In bed · ${fmtSessionRange(activeNight.start_ts, activeNight.end_ts)}${
            preSleepMin !== null && preSleepMin > 0
              ? isLoungeBeforeSleep
                ? ` · ${fmtDurMin(preSleepMin)} awake before sleep`
                : ` · fell asleep in ${fmtDurMin(preSleepMin)}`
              : ""
          }`
        : "";

    // Irregular rhythm only counts in minutes the sleeper was asleep. The server's figure for the
    // night wins; a null from it means "no data" and is never replaced by a raw maximum.
    const { afibMax, afibMins } = afibSummary(activeNight, matchingDetail?.series);
    let rhythmTile = "";
    if (afibMax !== null) {
      const flagged = afibMins > 0 || afibMax >= AFIB_FLAG_PCT;
      rhythmTile = `
      <section class="ot-rhythm ${flagged ? "is-flagged" : "is-calm"} ${this._isDarkTheme() ? "is-dark" : ""}" title="Screening hint from the mat, not a diagnosis">
        <div class="ot-rhythm-line">
          ${svgIco("heart", 14)}
          <span>${
            flagged
              ? `Irregular rhythm flagged for ${esc(afibMins)} min (peak ${Math.round(afibMax)}%)`
              : "No irregular rhythm signs"
          }</span>
        </div>
        <small>Screening hint from the mat, not a diagnosis</small>
      </section>`;
    }

    // Extra mat detail (confidence, snoring peak, limb movements, HRV extras). Every value may be missing;
    // nothing is drawn for a missing value. The night's own detail wins, the overview row is the fallback.
    const dt = matchingDetail?.detail && matchingDetail.detail.available === true ? matchingDetail.detail : null;
    const pickDetail = (dKey, nKey) => numOrNull(dt?.[dKey]) ?? numOrNull(activeNight?.[nKey]);
    const confAvg = pickDetail("confidence_avg", "confidence_avg");
    const lowConfMin = Number(dt?.low_confidence_minutes || 0);
    const snoreMax = pickDetail("snore_intensity_max", "snore_intensity_max");
    const limbCount = pickDetail("limb_movements", "limb_movements");
    const limbPerHr = pickDetail("limb_movements_per_hour", "limb_movements_per_hour");
    const limbTxt =
      limbCount !== null
        ? `Limb movements ${Math.round(limbCount)}${limbPerHr !== null ? ` (${limbPerHr.toFixed(1)}/h)` : ""}`
        : "";
    const pnn50 = numOrNull(dt?.hrv?.pnn50) ?? numOrNull(activeNight?.hrv_pnn50);
    const sdnn = numOrNull(dt?.hrv?.sdnn);
    const hrvExtra = [
      pnn50 !== null ? `pNN50 ${Math.round(pnn50)}%` : "",
      sdnn !== null ? `SDNN ${Math.round(sdnn)} ms` : "",
    ]
      .filter(Boolean)
      .join(" · ");
    const confNote =
      confAvg !== null
        ? `<div class="ot-muted-text ot-conf-note num" title="How sure the mat was about each minute's sleep stage">Stage confidence ${Math.round(confAvg)}%${
            lowConfMin >= LOW_CONFIDENCE_NOTE_MIN ? ` · ${esc(Math.round(lowConfMin))} min uncertain` : ""
          }</div>`
        : "";

    return `
      <div class="ot-night-bar">
        <button
          type="button"
          class="ot-date-trigger ${this._calendarOpen ? "is-open" : ""} ${!triggerMeta.isLastNight ? "is-past" : ""}"
          data-action="toggle-calendar"
          aria-haspopup="dialog"
          aria-expanded="${this._calendarOpen ? "true" : "false"}"
          title="Open weekly sleep calendar"
        >
          <span class="ot-date-trigger-ico">
            ${triggerMeta.isLive ? `<i class="ot-live-dot-pulse"></i>` : svgIco("calendar", 15)}
          </span>
          <span class="ot-date-trigger-lbl">${esc(triggerMeta.label)}</span>
          <span class="ot-date-trigger-chev">${svgIco("chevron-down", 14)}</span>
        </button>
        <div class="ot-seg-inline">
          <button class="${this._scoreMode === "withings" ? "active" : ""}" data-score-mode="withings">Sleep Score</button>
          <button class="${this._scoreMode === "recovery" ? "active" : ""}" data-score-mode="recovery">Recovery</button>
        </div>
      </div>

      <section class="ot-hero-grid">
        <div class="ot-score-box">
          <svg width="112" height="112" viewBox="0 0 112 112" aria-label="Score ring" style="flex-shrink:0">
            <circle cx="56" cy="56" r="44" fill="none" stroke="currentColor" stroke-opacity="0.1" stroke-width="10" />
            <circle cx="56" cy="56" r="44" fill="none" stroke="${ringColor}" stroke-width="10" stroke-linecap="round"
              stroke-dasharray="${circ.toFixed(1)}" stroke-dashoffset="${dashOffset.toFixed(1)}"
              transform="rotate(-90 56 56)" />
            <text x="56" y="62" text-anchor="middle" fill="currentColor" class="num" font-size="28" font-weight="800">${esc(scoreVal)}</text>
          </svg>
          <div class="ot-score-meta">
            <div class="ot-score-top-row">
              <div class="ot-metric-big num">${fmtDurMin(totalSleepMin)}</div>
              <span class="ot-tier-badge">${esc(scoreTier)}</span>
            </div>
            ${estNote}
            ${confNote}
            <div class="ot-muted-text num">${esc(primaryRangeLine)}</div>
            ${bedContextLine ? `<div class="ot-muted-text num" style="opacity:0.82">${esc(bedContextLine)}</div>` : ""}
            <div class="ot-stage-stack" title="Sleep stages: Deep, REM, Light, Awake">
              ${segStyle(deepMin, "#4338ca")}
              ${segStyle(remMin, "#8b5cf6")}
              ${segStyle(lightMin, "#0ea5e9")}
              ${segStyle(awakeMin, "#f59e0b")}
            </div>
            <div class="ot-stage-grid num">
              <div class="ot-stage-item"><span class="ot-stage-lbl"><i style="background:#4338ca"></i>Deep</span><strong>${fmtDurMin(deepMin)} <em>${pctOf(deepMin)}</em></strong></div>
              <div class="ot-stage-item"><span class="ot-stage-lbl"><i style="background:#8b5cf6"></i>REM</span><strong>${fmtDurMin(remMin)} <em>${pctOf(remMin)}</em></strong></div>
              <div class="ot-stage-item"><span class="ot-stage-lbl"><i style="background:#0ea5e9"></i>Light</span><strong>${fmtDurMin(lightMin)} <em>${pctOf(lightMin)}</em></strong></div>
              <div class="ot-stage-item"><span class="ot-stage-lbl"><i style="background:#f59e0b"></i>Awake</span><strong>${fmtDurMin(awakeMin)} <em>${pctOf(awakeMin)}</em></strong></div>
            </div>
          </div>
        </div>

        <div class="ot-pillars-box">
          ${pillarBars || `<span class="ot-muted-text">Score pillars populate once a night completes.</span>`}
          ${
            insights.length
              ? `<div class="ot-insights">${insights.slice(0, 2).map((txt) => `<span>${esc(txt)}</span>`).join("")}</div>`
              : ""
          }
        </div>
      </section>

      <section class="ot-kpi-grid num">
        <div class="ot-kpi">
          <small>Avg Heart Rate</small>
          <strong>${hrAvg ? `${Math.round(hrAvg)} bpm` : "--"}</strong>
          <span>${hrMin ? `Low ${Math.round(hrMin)}` : "--"}${hrMax ? ` - High ${Math.round(hrMax)}` : ""}${hrDip !== null && hrDip !== undefined ? ` · ${Math.round(hrDip)}% dip` : ""}</span>
        </div>
        <div class="ot-kpi">
          <small>Resp Rate</small>
          <strong>${rrAvg ? `${Number(rrAvg).toFixed(1)} br/m` : "--"}</strong>
          <span>${esc(rrSub)} · AHI ${ahiVal !== null && ahiVal !== undefined ? Number(ahiVal).toFixed(1) : "--"}</span>
        </div>
        <div class="ot-kpi">
          <small>HRV RMSSD</small>
          <strong>${hrvVal ? `${Math.round(hrvVal)} ms` : "--"}</strong>
          <span>Rebound ${hrvDelta !== null && hrvDelta !== undefined ? `${hrvDelta > 0 ? "+" : ""}${Math.round(hrvDelta)} ms` : "--"}</span>
          ${hrvExtra ? `<span title="Extra heart-rhythm detail from the mat">${esc(hrvExtra)}</span>` : ""}
        </div>
        <div class="ot-kpi">
          <small>Snoring & Rest</small>
          <strong>${fmtDurMin(snoreMin)}</strong>
          <span>${snoreEp !== null && snoreEp !== undefined ? `${snoreEp} episodes` : "Quiet"} · ${wakeupCount ?? 0} wakeups</span>
          ${snoreMax !== null ? `<span title="Loudest minute of the night, 0 to 255">peak intensity ${Math.round(snoreMax)}</span>` : ""}
          ${limbTxt ? `<span title="Small leg or arm movements the mat picked up">${esc(limbTxt)}</span>` : ""}
        </div>
      </section>

      ${rhythmTile}

      <section class="ot-chart-box">${this._renderHypnogramSvg(matchingDetail)}</section>

      ${
        trendBars
          ? `<section class="ot-trend-section">
               <div class="ot-trend-head">
                 <span>${this._scoreMode === "recovery" ? "Recovery Score Trend" : "Sleep Score Trend"} (${recentTrend.length} nights)</span>
                 <span class="ot-muted-text num">${avgTrendScore !== null ? `Avg ${avgTrendScore} pts · ` : ""}Tap bar to view</span>
               </div>
               <div class="ot-trend-strip">${trendBars}</div>
             </section>`
          : ""
      }
    `;
  }

  _renderWeekCalendar() {
    if (!this._calendarOpen) return "";
    const overview = this._overviewNights();
    const targetNightId = this._selectedNightId || this._data?.night_detail?.night_id || overview[0]?.night_id;
    const activeNight = overview.find((n) => n.night_id === targetNightId) || overview[0] || null;
    const weekStartPref = this._getWeekStart();
    const today = localDayStart(new Date());
    const todayKey = localDateKey(today);
    const thisWeekStart = getWeekStartDate(today, weekStartPref);
    const weekStart = this._calendarWeekStart
      ? getWeekStartDate(this._calendarWeekStart, weekStartPref)
      : thisWeekStart;

    const byDay = groupNightsByLocalDay(overview);
    const isCurrentWeek = weekStart.getTime() >= thisWeekStart.getTime();
    const activeDayKey = activeNight ? localDateKey(activeNight.end_ts || activeNight.start_ts) : "";
    const isLatestSelected = !activeNight || activeNight.night_id === this._mainNightId();
    const showJumpLastNight = Boolean(overview.length && (!isLatestSelected || !isCurrentWeek));

    const r = 13;
    const circ = 2 * Math.PI * r;
    const weekRecorded = [];
    let selectedDaySessions = [];

    const dayCells = [];
    for (let i = 0; i < 7; i++) {
      const d = addLocalDays(weekStart, i);
      const key = localDateKey(d);
      const sessions = byDay.get(key) || [];
      const primary = sessions[0] || null;
      const isToday = key === todayKey;
      const isFuture = d.getTime() > today.getTime();
      const isSelected = Boolean(activeNight && sessions.some((s) => s.night_id === activeNight.night_id));
      if (isSelected && sessions.length > 1) {
        selectedDaySessions = sessions;
      }

      let rawScore = null;
      if (primary) {
        weekRecorded.push(primary);
        rawScore = this._scoreMode === "recovery" ? primary.recovery_score : primary.withings_score;
      }
      const hasScore = rawScore !== null && rawScore !== undefined && Number.isFinite(Number(rawScore));
      const numScore = hasScore ? Math.max(0, Math.min(100, Number(rawScore))) : 0;
      const dashOff = circ * (1 - numScore / 100);
      const col = !hasScore
        ? "var(--ot-border)"
        : numScore >= 80
        ? "#10b981"
        : numScore >= 60
        ? "#0ea5e9"
        : "#f59e0b";

      const dowLbl = d.toLocaleDateString([], { weekday: "short" }).slice(0, 3);
      const durStr = primary ? fmtDurMin((primary.total_sleep_s || 0) / 60) : "";
      const tip = primary
        ? `${d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })} · ${fmtSessionRange(primary.start_ts, primary.end_ts)} · ${durStr}${hasScore ? ` · ${Math.round(numScore)} pts` : ""}`
        : `${d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })} · No sleep recorded`;

      dayCells.push(`
        <button
          type="button"
          class="ot-cal-day ${primary ? "has-data" : "is-empty"} ${isSelected ? "is-selected" : ""} ${isToday ? "is-today" : ""} ${isFuture ? "is-future" : ""}"
          ${primary ? `data-cal-night="${esc(primary.night_id)}"` : "disabled"}
          title="${esc(tip)}"
          aria-pressed="${isSelected ? "true" : "false"}"
        >
          <span class="ot-cal-dow">${esc(dowLbl)}</span>
          <span class="ot-cal-num num">${d.getDate()}</span>
          <span class="ot-cal-ring-wrap">
            <svg class="ot-cal-ring" viewBox="0 0 34 34" aria-hidden="true">
              <circle cx="17" cy="17" r="${r}" fill="none" stroke="currentColor" stroke-opacity="${primary ? "0.14" : "0.08"}" stroke-width="3" />
              ${
                hasScore
                  ? `<circle cx="17" cy="17" r="${r}" fill="none" stroke="${col}" stroke-width="3" stroke-linecap="round"
                       stroke-dasharray="${circ.toFixed(1)}" stroke-dashoffset="${dashOff.toFixed(1)}"
                       transform="rotate(-90 17 17)" />`
                  : ""
              }
            </svg>
            <strong class="ot-cal-score num">${hasScore ? Math.round(numScore) : primary ? "·" : "\u2013"}</strong>
          </span>
          <span class="ot-cal-dur num">${primary ? esc(durStr) : ""}</span>
          ${sessions.length > 1 ? `<i class="ot-cal-multi-dot" title="${sessions.length} sessions"></i>` : ""}
        </button>
      `);
    }

    // Weekly summary metrics
    const scores = weekRecorded
      .map((n) => (this._scoreMode === "recovery" ? n.recovery_score : n.withings_score))
      .filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v)))
      .map(Number);
    const avgScore = scores.length ? Math.round(scores.reduce((a, b) => a + b, 0) / scores.length) : null;
    const avgSleepMin = weekRecorded.length
      ? weekRecorded.reduce((a, n) => a + Number(n.total_sleep_s || 0), 0) / weekRecorded.length / 60
      : null;
    const effs = weekRecorded
      .map((n) => n.efficiency)
      .filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v)))
      .map(Number);
    const avgEff = effs.length ? Math.round(effs.reduce((a, b) => a + b, 0) / effs.length) : null;

    const sumDeep = weekRecorded.reduce((a, n) => a + Number(n.deep_s || 0), 0);
    const sumRem = weekRecorded.reduce((a, n) => a + Number(n.rem_s || 0), 0);
    const sumLight = weekRecorded.reduce((a, n) => a + Number(n.light_s || 0), 0);
    const sumAwake = weekRecorded.reduce((a, n) => a + Number(n.awake_s || 0), 0);
    const stageTot = sumDeep + sumRem + sumLight + sumAwake;
    const weekSeg = (val, col) =>
      stageTot > 0 && val > 0 ? `<i style="width:${((val / stageTot) * 100).toFixed(2)}%;background:${col}"></i>` : "";

    const multiSessionHtml = selectedDaySessions.length > 1
      ? `<div class="ot-cal-sessions">
           <span class="ot-muted-text">Sessions on this day:</span>
           <div class="ot-cal-session-pills">
             ${selectedDaySessions
               .map((s) => {
                 const nap = isDaytimeNap(s);
                 const lbl = `${nap ? "Nap" : "Sleep"} · ${fmtTime(s.start_ts)} (${fmtDurMin((s.total_sleep_s || 0) / 60)})`;
                 return `<button type="button" class="ot-chip ${activeNight?.night_id === s.night_id ? "active" : ""}" data-cal-night="${esc(s.night_id)}">${esc(lbl)}</button>`;
               })
               .join("")}
           </div>
         </div>`
      : "";

    const anchor = this._calendarAnchor;
    const posStyle = anchor
      ? `left:${Math.round(anchor.left)}px;${anchor.placeAbove ? `bottom:${Math.max(12, Math.round((window.innerHeight || 768) - anchor.top))}px;` : `top:${Math.round(anchor.top)}px;`}width:${Math.round(anchor.width)}px;`
      : "";

    return `
      <div class="ot-cal-backdrop" role="dialog" aria-modal="true" aria-label="Weekly Sleep Calendar">
        <div class="ot-cal-popover" style="${posStyle}">
          <div class="ot-cal-handle" aria-hidden="true"><span></span></div>
          <div class="ot-cal-head">
            <div class="ot-cal-nav">
              <button type="button" class="ot-cal-ico-btn" data-cal-shift="-1" aria-label="Previous week">${svgIco("chevron-left", 16)}</button>
              <div class="ot-cal-title-grp">
                <strong class="num">${esc(fmtWeekRange(weekStart))}</strong>
                <small>${esc(fmtWeekRelative(weekStart, weekStartPref))}</small>
              </div>
              <button type="button" class="ot-cal-ico-btn" data-cal-shift="1" ${isCurrentWeek ? "disabled" : ""} aria-label="Next week">${svgIco("chevron-right", 16)}</button>
            </div>
            <div class="ot-cal-head-right">
              ${showJumpLastNight ? `<button type="button" class="ot-cal-today-btn" data-cal-jump-latest="1">Last Night</button>` : ""}
              <button type="button" class="ot-cal-ico-btn" data-action="close-calendar" aria-label="Close calendar">${svgIco("close", 15)}</button>
            </div>
          </div>

          <div class="ot-cal-grid">${dayCells.join("")}</div>

          ${multiSessionHtml}

          <div class="ot-cal-summary num">
            ${
              weekRecorded.length
                ? `<div class="ot-cal-sum-row">
                     <div class="ot-cal-stat">
                       <small>Avg ${this._scoreMode === "recovery" ? "Recovery" : "Score"}</small>
                       <strong>${avgScore !== null ? avgScore : "--"}</strong>
                     </div>
                     <div class="ot-cal-stat">
                       <small>Avg Sleep</small>
                       <strong>${avgSleepMin !== null ? fmtDurMin(avgSleepMin) : "--"}</strong>
                     </div>
                     <div class="ot-cal-stat">
                       <small>Efficiency</small>
                       <strong>${avgEff !== null ? `${avgEff}%` : "--"}</strong>
                     </div>
                     <div class="ot-cal-stat">
                       <small>Recorded</small>
                       <strong>${weekRecorded.length}/7</strong>
                     </div>
                   </div>
                   ${
                     stageTot > 0
                       ? `<div class="ot-cal-stage-bar" title="Weekly average stages: Deep, REM, Light, Awake">
                            ${weekSeg(sumDeep, "#4338ca")}
                            ${weekSeg(sumRem, "#8b5cf6")}
                            ${weekSeg(sumLight, "#0ea5e9")}
                            ${weekSeg(sumAwake, "#f59e0b")}
                          </div>`
                       : ""
                   }`
                : `<div class="ot-cal-empty-week">No sleep recorded in this week. Use the arrows to check another week.</div>`
            }
          </div>

          <div class="ot-cal-foot">
            <button type="button" class="ot-cal-pref-link" data-action="open-cal-settings">
              Week starts ${weekStartPref === "sunday" ? "Sunday" : "Monday"} · Change in Settings
            </button>
          </div>
        </div>
      </div>
    `;
  }

  _renderDrawer() {
    if (!this._drawerOpen) return "";
    const dev = this._data?.device || {};
    const devices = this._deviceList?.devices || [];
    const curFull = devices.find((x) => x.mac === dev.mac) || dev;
    const areas = this._deviceList?.areas || [];
    const isShared = curFull.bed_side === "left" || curFull.bed_side === "right";

    let body = "";
    if (this._drawerTab === "bed") {
      const hw = this._hwFor(dev.mac);
      const hwBusy = this._hwPending.has(dev.mac);
      const hwDefs = [
        { key: "microphone_snoring", title: "Snoring Microphone", desc: "Detect snoring duration and episodes acoustically" },
        { key: "sensitive_presence", title: "Sensitive Bed Presence", desc: "Improve light-sleeper occupancy and partner edge rejection" },
        { key: "apnea_detection", title: "Sleep Apnea Detection", desc: "Compute nocturnal breathing disturbance & AHI scores" },
        { key: "high_frequency_sync", title: "High-Frequency Telemetry", desc: "Capture richer minute-by-minute HRV & cardiac data" },
        { key: "debug_streams", title: "Detailed night data", desc: "Uploads the mat's own confidence, heart-rhythm and snoring detail a few times a day. Off by default." },
      ];
      if (curFull.supports_snore_clips) {
        hwDefs.push({
          key: "snore_clips",
          title: "Snoring clips",
          desc: "Records up to 6 short sound clips a night while snoring is detected. Bedroom audio can include speech. Kept 7 days. Off by default.",
        });
      }
      const clipCount = curFull.supports_snore_clips ? Number(curFull.snore_clip_count || 0) : 0;
      const clipsDeleteRow = clipCount > 0
        ? this._clipDeleteConfirm
          ? `<div class="ot-hw-row">
               <div><strong>Delete all ${clipCount} clips?</strong><small>This cannot be undone.</small></div>
               <div class="ot-clip-del-btns">
                 <button type="button" class="ot-btn-mini" data-clip-del-cancel ${this._clipBusy ? "disabled" : ""}>Cancel</button>
                 <button type="button" class="ot-btn-mini danger" data-clip-del-confirm ${this._clipBusy ? "disabled" : ""}>Delete</button>
               </div>
             </div>`
          : `<div class="ot-hw-row">
               <div><strong>${clipCount} stored ${clipCount === 1 ? "clip" : "clips"}</strong><small>Played from the Snoring chart</small></div>
               <button type="button" class="ot-btn-mini" data-clip-del>Delete all clips</button>
             </div>`
        : "";
      const weekStartCur = this._getWeekStart();
      body = `
        <div class="ot-panel">
          <div class="ot-panel-head">
            <h4>Calendar & Display</h4>
          </div>
          <div class="ot-hw-row">
            <div>
              <strong>Week starts on</strong>
              <small>Choose the first day of the week in the sleep calendar</small>
            </div>
            <div class="ot-seg-inline">
              <button type="button" class="${weekStartCur === "monday" ? "active" : ""}" data-week-start="monday">Monday</button>
              <button type="button" class="${weekStartCur === "sunday" ? "active" : ""}" data-week-start="sunday">Sunday</button>
            </div>
          </div>
        </div>
        <div class="ot-panel">
          <div class="ot-panel-head">
            <h4>Sleep Mat Hardware Controls</h4>
            <span class="ot-model-badge num">${esc(curFull.model_code || "WSM02")}${curFull.firmware_version ? ` · v${esc(curFull.firmware_version)}` : ""}</span>
          </div>
          ${this._hwNotice ? `<div class="ot-alert-mini">${esc(this._hwNotice)}</div>` : ""}
          <div class="ot-hw-list">
            ${hwDefs
              .map((item) => {
                const on = Boolean(hw[item.key]);
                return `
                  <div class="ot-hw-row">
                    <div>
                      <strong>${item.title}</strong>
                      <small>${item.desc}</small>
                    </div>
                    <button type="button" class="ot-switch ${on ? "on" : ""}" role="switch" aria-checked="${on ? "true" : "false"}" data-hw-toggle="${item.key}" data-hw-mac="${esc(dev.mac)}" ${hwBusy ? "disabled" : ""}>
                      <span></span>
                    </button>
                  </div>`;
              })
              .join("")}
            ${clipsDeleteRow}
          </div>
        </div>
        <div class="ot-panel">
          <h4>Bed Placement, Person & Area</h4>
          ${(() => {
            const persons = this._listHaPersons();
            const curPersonId = String(curFull.person_entity_id || "").trim();
            const selPerson = persons.find((item) => item.entity_id === curPersonId) || null;
            return `
              <div class="ot-field">
                <label>Linked Home Assistant Person</label>
                <div class="ot-person-row">
                  <span id="ot-bed-person-preview">${this._renderAvatarBadge(selPerson, curFull.user_name || curFull.name)}</span>
                  <select id="ot-bed-person-sel" class="ot-input">
                    <option value="">Not linked</option>
                    ${persons
                      .map(
                        (item) =>
                          `<option value="${esc(item.entity_id)}" ${curPersonId === item.entity_id ? "selected" : ""}>${esc(item.name)}</option>`
                      )
                      .join("")}
                  </select>
                </div>
              </div>
            `;
          })()}
          <div class="ot-field">
            <label>Mat Name</label>
            <input id="ot-bed-dev-name" class="ot-input" value="${esc(curFull.name || "")}" />
          </div>
          <div class="ot-field-row">
            <div class="ot-field">
              <label>Placement Mode</label>
              <select id="ot-bed-mode-sel" class="ot-input">
                <option value="shared" ${isShared ? "selected" : ""}>Shared Bed (Left / Right)</option>
                <option value="separate" ${!isShared ? "selected" : ""}>Separate / Standalone Bed</option>
              </select>
            </div>
            <div class="ot-field">
              <label>Bed Side</label>
              <select id="ot-bed-side-sel" class="ot-input">
                <option value="left" ${curFull.bed_side === "left" ? "selected" : ""}>Left Side</option>
                <option value="right" ${curFull.bed_side === "right" ? "selected" : ""}>Right Side</option>
                <option value="single" ${curFull.bed_side === "single" ? "selected" : ""}>Single</option>
              </select>
            </div>
          </div>
          <div class="ot-field-row">
            <div class="ot-field">
              <label>Bed Name (matches partner)</label>
              <input id="ot-bed-group-name" class="ot-input" value="${esc(curFull.bed_name || curFull.name || "")}" />
            </div>
            <div class="ot-field">
              <label>Home Assistant Area</label>
              <select id="ot-bed-area-sel" class="ot-input">
                <option value="">Unassigned</option>
                ${areas.map((a) => `<option value="${esc(a.id)}" ${curFull.area_id === a.id ? "selected" : ""}>${esc(a.name)}</option>`).join("")}
              </select>
            </div>
          </div>
          <div class="ot-foot">
            <button class="ot-btn ot-btn-primary" data-action="save-bed">Save Placement</button>
          </div>
        </div>
      `;
    } else if (this._drawerTab === "placement") {
      const snap = this._data?.current || {};
      // Freshness changes every few seconds: it comes from the newest response, never from the
      // device list (which only carries registry and configuration).
      const liveFull = this._latestDeviceSummary(curFull.mac) || curFull;
      const matFr = matFreshness(liveFull);
      const matFresh = matFr === "fresh";
      const rawPress = snap.bladder_pressure;
      const pressMmhg = !matFresh
        ? null
        : snap.bladder_pressure_mmhg !== null &&
        snap.bladder_pressure_mmhg !== undefined &&
        Number.isFinite(Number(snap.bladder_pressure_mmhg))
          ? Number(snap.bladder_pressure_mmhg)
          : rawPress !== null && rawPress !== undefined && Number.isFinite(Number(rawPress))
          ? Number(rawPress) / 100
          : null;
      const baseRaw = snap.idle_baseline_pressure;
      const baseMmhg =
        baseRaw !== null && baseRaw !== undefined && Number.isFinite(Number(baseRaw))
          ? Number(baseRaw) / 100
          : null;
      const deltaMmhg =
        matFresh && snap.in_bed && pressMmhg !== null && baseMmhg !== null ? pressMmhg - baseMmhg : null;
      const statusMeta = !matFresh
        ? { label: matFr === "never_seen" ? "Not seen yet" : "Offline", tone: "muted" }
        : pressMmhg === null
          ? { label: "Waiting", tone: "muted" }
          : snap.empty_pressure_high
          ? { label: "Very Firm", tone: "warn" }
          : pressMmhg < 15
          ? { label: "Too Loose", tone: "warn" }
          : pressMmhg > 95
          ? { label: "High Compression", tone: "warn" }
          : { label: "Optimal", tone: "ok" };
      const needlePct =
        pressMmhg !== null
          ? Math.max(2, Math.min(98, (pressMmhg / 110) * 100)).toFixed(1)
          : null;
      const stKey = String(snap.sleep_stage || (snap.in_bed ? "awake" : "not_in_bed")).toLowerCase();
      const stLabels = { deep: "Deep", rem: "REM", light: "Light", awake: "Awake", not_in_bed: "Away" };
      const stLabel = !matFresh
        ? matFr === "never_seen" ? "Not seen yet" : "No signal"
        : stLabels[stKey] || (snap.in_bed ? "In Bed" : "Away");
      const hrStr =
        matFresh && snap.in_bed && snap.heart_rate && Number(snap.heart_rate) > 0
          ? `${Math.round(Number(snap.heart_rate))} bpm`
          : "--";
      const rrStr =
        matFresh && snap.in_bed && snap.respiratory_rate && Number(snap.respiratory_rate) > 0
          ? `${Number(snap.respiratory_rate).toFixed(1)} br/m`
          : "--";

      const fw = curFull.firmware_version !== undefined && curFull.firmware_version !== null
        ? Number(curFull.firmware_version)
        : null;
      const supportsLive = Boolean(curFull.supports_live_calibration || (fw !== null && fw >= 104 && fw < 1000));
      const prof = curFull.calibration_profile || {};
      const calPill = prof.cal_enabled
        ? `Calibrated · Enter ${(Number(prof.dp_enter_min_mmhg || (prof.dp_enter_min || 250) / 100)).toFixed(1)} mmHg`
        : "Factory Default Sensitivity";

      body = `
        <div class="ot-panel">
          <div class="ot-panel-head">
            <h4>Placement & Calibration</h4>
            <span class="ot-pill-status tone-${statusMeta.tone}">${esc(statusMeta.label)}</span>
          </div>
          <div class="ot-calib-head num">
            <div>
              <small class="ot-muted-text">Bladder Pressure (${esc(curFull.name || "Sleep Mat")})</small>
              <div class="ot-calib-read">${pressMmhg !== null ? `${pressMmhg.toFixed(1)} mmHg` : "-- mmHg"}</div>
            </div>
            <div class="ot-muted-text" style="text-align:right">
              ${
                deltaMmhg !== null
                  ? `<strong>${deltaMmhg >= 0 ? "+" : ""}${deltaMmhg.toFixed(1)} mmHg</strong> vs empty baseline (${baseMmhg.toFixed(1)})`
                  : baseMmhg !== null
                  ? `Idle baseline ${baseMmhg.toFixed(1)} mmHg`
                  : !matFresh
                  ? matFr === "never_seen" ? "Mat not seen yet" : `Offline, last seen ${fmtAgo(liveFull.last_seen)}`
                  : pressMmhg !== null
                  ? "No empty-bed reference yet"
                  : "Awaiting pressure sample"
              }
            </div>
          </div>
          <div class="ot-calib-track-wrap">
            <div class="ot-calib-track">
              <span class="ot-zone-loose" style="width:13.6%"></span>
              <span class="ot-zone-edge" style="width:4.6%"></span>
              <span class="ot-zone-ideal" style="width:59.1%"></span>
              <span class="ot-zone-edge" style="width:9.1%"></span>
              <span class="ot-zone-high" style="width:13.6%"></span>
              ${needlePct !== null ? `<i class="ot-calib-needle" style="left:${needlePct}%"></i>` : ""}
            </div>
            <div class="ot-calib-scale num">
              <span>0 (Loose &lt;15)</span>
              <span>20-85 Ideal in bed</span>
              <span>(&gt;95 Compressed) 110</span>
            </div>
          </div>
          ${this._firmMatNote(curFull)}
          <div class="ot-calib-grid num">
            <div class="ot-calib-card">
              <small>Occupancy & Stage</small>
              <strong>${!matFresh ? "--" : snap.in_bed ? "In Bed" : "Out of Bed"}</strong>
              <span>Stage: ${esc(stLabel)}</span>
            </div>
            <div class="ot-calib-card">
              <small>Cardiac & Breath</small>
              <strong>${esc(hrStr)} · ${esc(rrStr)}</strong>
              <span>HR/RR Gain: ${snap.hrrr_gain !== null && snap.hrrr_gain !== undefined ? esc(snap.hrrr_gain) : "--"}</span>
            </div>
            <div class="ot-calib-card">
              <small>Detection Profile</small>
              <strong>${esc(calPill)}</strong>
              <span>Anchor: ${prof.base_mmhg !== undefined && prof.base_mmhg !== null ? `${Number(prof.base_mmhg).toFixed(1)} mmHg` : "Stock Baseline"}</span>
            </div>
            <div class="ot-calib-card">
              <small>Live Studio Stream</small>
              <strong>${supportsLive ? "Ready (UDP 8446 · 5-10 Hz)" : `Upgrade to v104 (on v${fw ?? "--"})`}</strong>
              <span>Latency: ${curFull.last_sync_latency_ms ? `${Math.round(curFull.last_sync_latency_ms)} ms` : "--"}</span>
            </div>
          </div>
          <div class="ot-alert-mini ot-muted-text">
            Test any mattress depth or support (slats, adjustable frame, under a 3-4 inch latex topper, or under protector) using real-time 5-10 Hz pressure delta and BCG coupling instead of static material presets.
          </div>
          <div class="ot-foot">
            <button class="ot-btn ot-btn-soft" data-action="calib-refresh">Refresh Snapshot</button>
            <button class="ot-btn ot-btn-primary" data-action="open-studio">Open Live Placement Studio</button>
          </div>
        </div>
      `;
    } else if (this._drawerTab === "import") {
      const src = this._importSources;
      const entries = src?.withings_entries || [];
      const hasHaWithings = entries.length > 0 || (src?.recorder_stat_count || 0) > 0;
      const preview = this._importPreview;

      const previewHtml = preview
        ? `<div class="ot-preview-box">
             <strong>${preview.dry_run ? "Preview Result (Nothing written yet)" : "Import Completed"}</strong>
             <div class="ot-preview-stats num">
               <span>Nights found: <b>${preview.nights_found}</b></span>
               <span>Card nights merged: <b>${preview.nights_merged}</b></span>
               <span>Recorder points: <b>${preview.dry_run ? preview.statistics_planned : preview.statistics_written}</b></span>
               <span>Matched entities: <b>${(preview.entities_matched || []).length}</b></span>
             </div>
             ${preview.earliest_epoch ? `<div class="ot-muted-text num">Span: ${fmtDateShort(preview.earliest_epoch)} (${new Date(preview.earliest_epoch * 1000).getFullYear()}) - ${fmtDateShort(preview.latest_epoch)} (${new Date(preview.latest_epoch * 1000).getFullYear()})</div>` : ""}
             ${(preview.warnings || []).map((w) => `<div class="ot-alert-mini">${esc(w)}</div>`).join("")}
           </div>`
        : "";

      const st = this._data?.storage_status || {};
      const archMeta = [
        st.nights_total !== undefined ? `${st.nights_total} nights stored` : null,
        st.primary_bytes ? `${fmtBytesCompact(st.primary_bytes)} gzip` : null,
        st.checksum_short ? `SHA-256 ${st.checksum_short}` : null,
        st.has_backup || st.snapshot_count
          ? `${st.has_backup ? "Mirror + " : ""}${st.snapshot_count || 0} daily snapshots`
          : null,
      ]
        .filter(Boolean)
        .join(" · ");

      body = `
        <div class="ot-panel">
          <div class="ot-panel-head">
            <h4>Export & Redundant Archive</h4>
            <span class="ot-pill-status tone-ok">${svgIco("shield", 13)} Verified</span>
          </div>
          <p class="ot-muted-text">Sleep history is stored in a compact columnar gzip archive with SHA-256 integrity checks, atomic writes, a mirror backup, and 7-day rolling snapshots.</p>
          ${archMeta ? `<div class="ot-alert-mini num ot-muted-text">${esc(archMeta)}</div>` : ""}
          ${this._exportNotice ? `<div class="ot-alert-mini ot-ok-txt">${esc(this._exportNotice)}</div>` : ""}
          <div class="ot-foot" style="justify-content:flex-start">
            <button type="button" class="ot-btn ot-btn-primary" data-export-fmt="zip" ${this._exportBusy ? "disabled" : ""}>${svgIco("download", 14)} ${this._exportBusy === "zip" ? "Exporting..." : "Full Archive (.zip)"}</button>
            <button type="button" class="ot-btn ot-btn-soft" data-export-fmt="csv" ${this._exportBusy ? "disabled" : ""}>${svgIco("download", 14)} ${this._exportBusy === "csv" ? "Exporting..." : "Summary CSV"}</button>
            <button type="button" class="ot-btn ot-btn-soft" data-export-fmt="json" ${this._exportBusy ? "disabled" : ""}>${svgIco("download", 14)} ${this._exportBusy === "json" ? "Exporting..." : "Portable JSON"}</button>
          </div>
        </div>

        <div class="ot-subtabs">
          <button class="${this._importTab === "ha" ? "active" : ""}" data-import-tab="ha">From HA Withings Integration</button>
          <button class="${this._importTab === "file" ? "active" : ""}" data-import-tab="file">Upload Backup / Export (.zip / .csv / .json)</button>
        </div>

        ${this._importError ? `<div class="ot-alert-mini ot-err-txt">${esc(this._importError)}</div>` : ""}

        ${
          this._importTab === "ha"
            ? `<div class="ot-panel">
                 <h4>Import from Home Assistant Withings</h4>
                 ${
                   hasHaWithings
                     ? `<p class="ot-muted-text">Detected ${entries.length} native Withings integration entry and ${src?.recorder_stat_count || 0} Recorder sleep entities. Pull historical sleep data directly into OpenThings Recorder history and the 30-night Sleep Card.</p>
                        ${
                          entries.length
                            ? `<div class="ot-field">
                                 <label>Withings Integration Account</label>
                                 <select id="ot-ha-entry" class="ot-input">
                                   ${entries.map((e) => `<option value="${esc(e.entry_id)}" ${this._haImportCfg.entryId === e.entry_id ? "selected" : ""}>${esc(e.title)} (${e.cloud_api_available ? "Cloud API + Recorder" : "Recorder only"})</option>`).join("")}
                                 </select>
                               </div>`
                            : ""
                        }
                        <div class="ot-field-row">
                          <div class="ot-field">
                            <label>Import Source Mode</label>
                            <select id="ot-ha-mode" class="ot-input">
                              <option value="cloud_and_recorder" ${this._haImportCfg.mode === "cloud_and_recorder" ? "selected" : ""}>Cloud API + Recorder (Recommended)</option>
                              <option value="cloud" ${this._haImportCfg.mode === "cloud" ? "selected" : ""}>Withings Cloud API only</option>
                              <option value="recorder" ${this._haImportCfg.mode === "recorder" ? "selected" : ""}>HA Recorder history only</option>
                            </select>
                          </div>
                          <div class="ot-field">
                            <label>Lookback History</label>
                            <select id="ot-ha-days" class="ot-input">
                              <option value="90" ${Number(this._haImportCfg.lookbackDays) === 90 ? "selected" : ""}>Last 90 days</option>
                              <option value="365" ${Number(this._haImportCfg.lookbackDays) === 365 ? "selected" : ""}>Last 1 year</option>
                              <option value="1825" ${Number(this._haImportCfg.lookbackDays) === 1825 ? "selected" : ""}>Last 5 years</option>
                              <option value="3650" ${Number(this._haImportCfg.lookbackDays) === 3650 ? "selected" : ""}>Up to 10 years</option>
                            </select>
                          </div>
                        </div>
                        <label class="ot-check-line"><input id="ot-ha-overwrite" type="checkbox" ${this._haImportCfg.overwrite ? "checked" : ""} /> Overwrite overlapping local card nights</label>
                        <div class="ot-foot">
                          <button class="ot-btn ot-btn-soft" data-action="preview-ha" ${this._importLoading ? "disabled" : ""}>Preview (Dry Run)</button>
                          <button class="ot-btn ot-btn-primary" data-action="run-ha" ${this._importLoading ? "disabled" : ""}>${this._importLoading ? "Importing..." : "Import Statistics"}</button>
                        </div>`
                     : `<p class="ot-muted-text">No native Home Assistant <code>withings</code> integration or Withings Recorder statistics were detected on this instance. Switch to <strong>Upload Withings Export (.zip / .csv)</strong> to import from your Withings GDPR download.</p>
                        <div class="ot-foot"><button class="ot-btn ot-btn-soft" data-import-tab="file">Switch to File Upload</button></div>`
                 }
               </div>`
            : `<div class="ot-panel">
                 <h4>Upload OpenThings Backup or Withings Export</h4>
                 <p class="ot-muted-text">Supports OpenThings full archives (<code>.zip</code>, <code>.json</code>, <code>.json.gz</code>, <code>.csv</code>) and official Withings GDPR exports (<code>.zip</code>, <code>sleep.csv</code>).</p>
                 <label class="ot-upload-box">
                   ${svgIco("upload", 20)}
                   <span>${this._uploadFile ? `${esc(this._uploadFile.name)} (${Math.round(this._uploadFile.size / 1024)} KB)` : "Choose .zip, .csv, .json, or .json.gz file"}</span>
                   <input id="ot-file-input" type="file" accept=".zip,.csv,.json,.gz" />
                 </label>
                 <label class="ot-check-line"><input id="ot-file-overwrite" type="checkbox" ${this._fileImportCfg.overwrite ? "checked" : ""} /> Overwrite overlapping local card nights</label>
                 <div class="ot-foot">
                   <button class="ot-btn ot-btn-soft" data-action="preview-file" ${!this._uploadFile || this._importLoading ? "disabled" : ""}>Preview File</button>
                   <button class="ot-btn ot-btn-primary" data-action="run-file" ${!this._uploadFile || this._importLoading ? "disabled" : ""}>${this._importLoading ? "Uploading..." : "Upload & Import"}</button>
                 </div>
               </div>`
        }
        ${previewHtml}
      `;
    } else {
      this._reportMac = curFull.mac || "";
      if (this._wifi.mac !== curFull.mac) {
        this._stopWifiPoll();
        this._wifi = this._newWifiState(curFull.mac || "");
      }
      const wifiBlocked = this._wifiBlockedReason(curFull);
      body = `
        <div class="ot-panel num">
          <h4>Hardware & Firmware</h4>
          <div class="ot-kv-list">
            <div><span>Model</span><strong>${esc(curFull.model_label || "Sleep / Sleep Analyzer (WSM02)")}</strong></div>
            <div><span>Hardware Model</span><strong>${esc(curFull.model_code || (curFull.model ? `ID-${curFull.model}` : "--"))}${curFull.model ? ` (PID ${esc(curFull.model)})` : ""}</strong></div>
            ${curFull.bootloader_version !== null && curFull.bootloader_version !== undefined ? `<div><span>Bootloader</span><strong>BL${esc(curFull.bootloader_version)}</strong></div>` : ""}
            ${curFull.mfg_id ? `<div><span>Hardware ID</span><strong>${esc(curFull.mfg_id)}</strong></div>` : ""}
            <div><span>Wi-Fi MAC</span><strong>${esc(curFull.mac || "--")}</strong></div>
            <div><span>Bluetooth MAC</span><strong>${esc(curFull.ble_mac || "--")}</strong></div>
            <div><span>Firmware</span><strong>v${esc(curFull.firmware_version ?? "--")}</strong></div>
            <div><span>Last IP</span><strong>${esc(curFull.last_ip || "--")}</strong></div>
            <div><span>Sync Latency</span><strong>${curFull.last_sync_latency_ms ? `${Math.round(curFull.last_sync_latency_ms)} ms` : "--"}</strong></div>
            <div><span>Local Hub</span><strong>${esc(this._deviceList?.hub?.lan_host || "--")}:${esc(this._deviceList?.hub?.tls_port || 8445)}</strong></div>
          </div>
          ${curFull.supports_sleep_push === false ? `<div class="ot-muted-text">Instant sleep detection needs mat firmware v105</div>` : ""}
          ${this._firmMatNote(curFull)}
          <div class="ot-foot">
            <button class="ot-btn ot-btn-soft" data-action="cmd-ble">Enable BLE Mode (65s)</button>
            <button class="ot-btn ot-btn-soft" data-action="cmd-reboot">Reboot Mat</button>
            <button class="ot-btn ot-btn-soft" data-action="wifi-open" ${wifiBlocked && !this._wifi.open ? "disabled" : ""} ${wifiBlocked ? `title="${esc(wifiBlocked)}"` : ""}>Change Wi-Fi</button>
            <button class="ot-btn ot-btn-primary" data-action="open-wizard">Re-run Setup Wizard</button>
          </div>
          ${wifiBlocked && !this._wifi.open ? `<div class="ot-muted-text">${esc(wifiBlocked)}</div>` : ""}
        </div>
        ${this._renderWifiPanel(curFull)}
        <div class="ot-report-row">
          <span>Report a problem</span>
          <button class="ot-btn ot-btn-soft" data-action="report-open">Copy report for GitHub</button>
        </div>
        <div id="ot-report-slot"></div>
      `;
    }

    return `
      <div class="ot-drawer-backdrop" role="dialog" aria-modal="true" aria-label="OpenThings Settings">
        <div class="ot-drawer">
          <div class="ot-drawer-head">
            <div class="ot-subtabs">
              <button class="${this._drawerTab === "bed" ? "active" : ""}" data-drawer-tab="bed">Bed & Display</button>
              <button class="${this._drawerTab === "placement" ? "active" : ""}" data-drawer-tab="placement">Placement</button>
              <button class="${this._drawerTab === "import" ? "active" : ""}" data-drawer-tab="import">Backup & Import</button>
              <button class="${this._drawerTab === "device" ? "active" : ""}" data-drawer-tab="device">Firmware</button>
            </div>
            <button class="ot-btn-ico" data-action="close-drawer" aria-label="Close">${svgIco("close", 17)}</button>
          </div>
          <div class="ot-drawer-body">${body}</div>
        </div>
      </div>
    `;
  }

  // The only control on the main card: one header button, same style as Add Mat / Import.
  _renderLiveEntry(dev) {
    if (!dev) return "";
    const s = this._liveSleepers().find((x) => x.mac === dev.mac);
    if (!s) return "";
    return `<button type="button" class="ot-btn ot-btn-soft" data-action="live-open" aria-label="Live heart rate and breathing" title="${
      s.ok ? "Live heart rate and breathing" : esc(this._liveReason(s))
    }" ${s.ok ? "" : "disabled"}>${svgIco("heart", 15)}<span class="ot-live-lbl"> Live</span></button>`;
  }

  _renderLive() {
    if (!this._liveOpen) return "";
    const sleepers = this._liveSleepers();
    const cur = sleepers.find((s) => s.mac === this._liveMac);
    const active = this._liveActive();
    const tile = (kind, title, unit) => `
      <section class="ot-live-tile" aria-label="${title}">
        <div class="ot-live-tile-top">
          <span class="ot-live-label">${title}</span>
          <span class="ot-live-state" data-live="${kind}-state" role="status"></span>
        </div>
        <div class="ot-live-read">
          <span class="ot-live-num num" data-live="${kind}-num">--</span>
          <span class="ot-live-unit">${unit}</span>
          <span class="ot-live-conf">
            <span class="ot-live-conf-bar"><i data-live="${kind}-bar"></i></span>
            <span class="ot-live-conf-txt num" data-live="${kind}-conf">Confidence --</span>
          </span>
        </div>
        <canvas class="ot-live-canvas" data-live-canvas="${kind}" aria-hidden="true"></canvas>
      </section>`;
    const switcher =
      sleepers.length > 1
        ? `<div class="ot-seg-inline ot-live-who" role="group" aria-label="Whose heart rate and breathing">
             ${sleepers
               .map(
                 (s) => `<button type="button" class="${s.mac === this._liveMac ? "active" : ""}"
                   data-live-person="${esc(s.mac)}" aria-pressed="${s.mac === this._liveMac}" ${s.ok ? "" : "disabled"}>${esc(s.label)}</button>`
               )
               .join("")}
           </div>
           ${sleepers
             .filter((s) => !s.ok)
             .map((s) => `<div class="ot-live-reason">${esc(s.label)}: ${esc(this._liveReason(s))}</div>`)
             .join("")}`
        : "";
    return `
      <div class="ot-live-backdrop" role="dialog" aria-modal="true" aria-label="Live heart rate and breathing">
        <div class="ot-live">
          <div class="ot-live-head">
            <div class="ot-studio-title">
              <h3>Live heart rate and breathing</h3>
              <span class="ot-muted-text">${esc(cur?.label || "This mat")}</span>
            </div>
            <button type="button" class="ot-btn-ico" data-action="live-close" aria-label="Close live view">${svgIco("close", 16)}</button>
          </div>
          <div class="ot-live-body">
            ${switcher}
            <div class="ot-live-grid">
              ${tile("hr", "Heart rate", "bpm")}
              ${tile("rr", "Breathing", "breaths/min")}
            </div>
            <div class="ot-alert-mini ot-live-link" data-live="link" role="status" hidden></div>
            ${this._liveError ? `<div class="ot-alert-mini ot-err-txt">${esc(this._liveError)}</div>` : ""}
            ${!active && this._liveStopNote ? `<div class="ot-alert-mini">${esc(this._liveStopNote)}</div>` : ""}
            <div class="ot-live-run">
              <span class="ot-live-count num" data-live="count">${esc(this._liveCountText())}</span>
              ${
                active
                  ? `<button type="button" class="ot-btn ot-btn-primary" data-action="live-stop">Stop</button>`
                  : `<button type="button" class="ot-btn ot-btn-primary" data-action="live-start">Start again</button>`
              }
            </div>
            <p class="ot-live-note">Lie still. The first heart rate takes about 15 seconds and breathing about 25 seconds.</p>
            <p class="ot-live-note">Live view pauses snore detection while it runs. Experimental: numbers are not yet checked against a pulse reading.</p>
          </div>
        </div>
      </div>`;
  }

  _renderStudio() {
    if (!this._studioOpen) return "";
    const dev = this._getStudioDevice() || {};
    const m = this._calibMeta;
    const sp = this._calibSpot;
    const dr = this._calibDraft;
    const hw = this._hwFor(dev.mac || this._studioMac);
    const hwBusy = this._hwPending.has(dev.mac || this._studioMac);
    const f = this._calibLatest;
    const press = f ? Number(f.press_mmhg ?? 0) : null;
    const needlePct = press !== null ? Math.max(2, Math.min(98, (press / 110) * 100)).toFixed(1) : null;
    const activeSpot = sp.spots.find((s) => s.id === sp.activeSpotId) || null;
    const bestScore = sp.spots.length ? Math.max(...sp.spots.map((s) => Number(s.score || 0))) : null;

    const spotRows = sp.spots
      .map((row) => {
        const isBest = bestScore !== null && Number(row.score) === bestScore;
        const isActive = sp.activeSpotId === row.id;
        return `
          <tr class="${isActive ? "is-active" : ""}">
            <td>
              <strong>${esc(row.label)}</strong>
              ${isBest ? `<span class="ot-tag-best">Best</span>` : ""}
            </td>
            <td class="num">${row.empty_mmhg !== null && row.empty_mmhg !== undefined ? `${Number(row.empty_mmhg).toFixed(1)}` : "--"}</td>
            <td class="num">+${Number(row.delta_mmhg || 0).toFixed(1)}</td>
            <td class="num">${Math.round(Number(row.bcg_p75 || 0))}</td>
            <td class="num">${Math.round(Number(row.ml_peak || 0))}%</td>
            <td class="num"><strong>${row.score}</strong>/100</td>
            <td><button class="ot-btn-mini ${isActive ? "active" : ""}" data-apply-spot="${esc(row.id)}">${isActive ? "Loaded" : "Apply"}</button></td>
          </tr>
        `;
      })
      .join("");

    return `
      <div class="ot-drawer-backdrop" role="dialog" aria-modal="true" aria-label="Placement and Calibration Studio">
        <div class="ot-studio">
          <div class="ot-studio-head">
            <div class="ot-studio-title">
              <h3>Placement & Calibration Studio</h3>
              <span class="ot-muted-text num">${esc(dev.name || "Sleep Mat")} · ${esc(dev.mac || "")}</span>
            </div>
            <div class="ot-studio-actions">
              <div class="ot-seg-inline num" role="group" aria-label="Stream Rate">
                <button class="${this._calibRateHz === 5 ? "active" : ""}" data-st-rate="5">5 Hz</button>
                <button class="${this._calibRateHz === 10 ? "active" : ""}" data-st-rate="10">10 Hz</button>
              </div>
              <span id="ot-st-pill" class="ot-pill-status tone-muted num">${m.supportsLive ? "Connecting..." : `fw ${m.fwVersion ?? "--"} Snapshot`}</span>
              <button class="ot-btn ot-btn-soft" data-action="st-close">Done</button>
            </div>
          </div>

          <div class="ot-studio-body">
            ${
              !m.supportsLive
                ? `<div class="ot-alert-mini">
                     Firmware v${esc(m.fwVersion ?? "--")} is using 2-minute snapshot fallback. Upgrade this mat to Firmware v104 via Wi-Fi OTA in Settings to unlock 5-10 Hz UDP waveforms and NVRAM threshold saving.
                   </div>`
                : ""
            }
            ${m.ended ? `<div class="ot-alert-mini" data-st-ended>Live view ended${m.ended === "time_limit" ? " after its time limit" : ""}. <button type="button" class="ot-btn ot-btn-soft" data-action="st-restart-live">Start again</button></div>` : ""}
            ${m.error ? `<div class="ot-alert-mini ot-err-txt">${esc(m.error)}</div>` : ""}
            ${m.notice ? `<div class="ot-alert-mini ot-ok-txt">${esc(m.notice)}</div>` : ""}

            <section class="ot-st-section">
              <div class="ot-st-physics-top">
                <div class="ot-st-readouts num">
                  <div>
                    <span class="ot-st-lbl">Mat Bladder Load</span>
                    <div id="ot-st-press" class="ot-st-big">${press !== null ? `${press.toFixed(1)} mmHg` : "-- mmHg"}</div>
                    <div id="ot-st-base" class="ot-muted-text">
                      ${
                        sp.emptyMmhg !== null
                          ? `Empty baseline: ${sp.emptyMmhg.toFixed(1)} mmHg${m.calAnchorActive ? " (locked)" : ""}`
                          : "Empty baseline not captured yet"
                      }
                    </div>
                  </div>
                  <div id="ot-st-headroom" class="ot-st-headroom">
                    ${press !== null ? `${Math.max(0, 110 - press).toFixed(1)} mmHg headroom` : "110 mmHg ceiling"}
                  </div>
                </div>

                <svg class="ot-st-diagram" viewBox="0 0 340 124" aria-label="Bed stack acoustic and pressure transfer schematic">
                  <rect x="6" y="6" width="328" height="22" rx="6" fill="currentColor" fill-opacity="0.06" stroke="currentColor" stroke-opacity="0.16" />
                  <text x="16" y="20.5" font-size="10.5" font-weight="600" fill="currentColor" fill-opacity="0.82">Sleeper Chest Load &amp; Cardiac Pulse</text>
                  <path id="ot-st-svg-wave" d="M 110 34 Q 140 38 170 34 T 230 34" fill="none" stroke="#38bdf8" stroke-width="2.2" stroke-linecap="round" style="opacity:0.45" />
                  <rect x="16" y="42" width="308" height="23" rx="5" fill="currentColor" fill-opacity="0.04" stroke="currentColor" stroke-opacity="0.15" stroke-dasharray="3 3" />
                  <text x="26" y="57" font-size="9.8" fill="currentColor" fill-opacity="0.72">Mattress Stack (sheet, 3-4&quot; topper, or full mattress)</text>
                  <rect id="ot-st-svg-pad" x="34" y="72" width="272" height="21" rx="10.5" fill="rgba(56, 189, 248, 0.22)" stroke="#38bdf8" stroke-width="1.5" />
                  <text x="46" y="86" font-size="10" font-weight="700" fill="currentColor">WSM02 Pneumatic Sensor</text>
                  <text id="ot-st-svg-lock" x="294" y="86" font-size="9.5" font-weight="700" text-anchor="end" fill="currentColor" fill-opacity="0.86">${f?.in_bed ? "IN BED" : "EMPTY"}</text>
                  <rect x="6" y="99" width="328" height="19" rx="4" fill="currentColor" fill-opacity="0.08" />
                  <text x="16" y="112" font-size="9.5" fill="currentColor" fill-opacity="0.68">Support Base (adjustable frame, slats, or foundation)</text>
                </svg>
              </div>

              <div class="ot-calib-track-wrap">
                <div class="ot-calib-track">
                  <span class="ot-zone-ideal" style="width:77.2%"></span>
                  <span class="ot-zone-edge" style="width:9.1%"></span>
                  <span class="ot-zone-high" style="width:13.7%"></span>
                  <i id="ot-st-needle" class="ot-calib-needle" style="left:${needlePct ?? 2}%;${needlePct === null ? "opacity:0.25" : ""}"></i>
                </div>
                <div class="ot-calib-scale num">
                  <span>0 mmHg</span>
                  <span>1-85 Ideal mmHg</span>
                  <span>&gt;95 High · 110</span>
                </div>
              </div>

              <div class="ot-st-canvas-wrap">
                <canvas id="ot-st-canvas"></canvas>
              </div>

              <div class="ot-st-tiles num">
                <div class="ot-st-tile">
                  <small>Load Contrast (ΔP)</small>
                  <strong id="ot-st-dp">--</strong>
                  <span>Target &gt;= 2.5 mmHg</span>
                </div>
                <div class="ot-st-tile">
                  <small>BCG Pulse Coupling</small>
                  <strong id="ot-st-bcg">--</strong>
                  <span>Target &gt;= 120 amp</span>
                </div>
                <div class="ot-st-tile">
                  <small>ML Occupancy Lock</small>
                  <strong id="ot-st-ml">--</strong>
                  <span>Forest threshold ${dr.pForestEnter}</span>
                </div>
              </div>

              <div id="ot-st-coaching" class="ot-st-coaching">
                Capture an empty baseline first, then lie in your normal sleeping position to evaluate coupling across your mattress layers.
              </div>
            </section>

            <section class="ot-st-section">
              <div class="ot-st-steps-grid">
                <div class="ot-st-step">
                  <div class="ot-st-step-head">
                    <span class="ot-step-badge num">1</span>
                    <strong>Capture Empty Bed</strong>
                  </div>
                  <p class="ot-muted-text">With nobody on the bed, lock the empty preload of this spot (${sp.emptyMmhg !== null ? `${sp.emptyMmhg.toFixed(1)} mmHg` : "unset"}).</p>
                  <button class="ot-btn ot-btn-soft" data-action="st-capture-empty" ${m.busy ? "disabled" : ""}>
                    Capture Empty Baseline
                  </button>
                </div>

                <div class="ot-st-step">
                  <div class="ot-st-step-head">
                    <span class="ot-step-badge num">2</span>
                    <strong>Record 10s Test Spot</strong>
                  </div>
                  <div class="ot-st-spot-row">
                    <input id="ot-st-spot-label" class="ot-input" placeholder="e.g. Under 3in Topper" value="${esc(activeSpot ? activeSpot.label : `Spot ${sp.spots.length + 1}`)}" />
                    <button id="ot-st-rec-btn" class="ot-btn ${sp.recording ? "ot-btn-primary" : "ot-btn-soft"}" data-action="st-record-spot">
                      ${sp.recording ? "Stop & Score (10s)" : "Record 10s Spot"}
                    </button>
                  </div>
                  <p class="ot-muted-text">Lie naturally at chest level for 10s. Move the mat across depths/locations and record more spots to compare side by side.</p>
                </div>
              </div>

              ${
                sp.spots.length
                  ? `<div class="ot-st-table-wrap">
                       <table class="ot-st-table">
                         <thead>
                           <tr>
                             <th>Spot</th>
                             <th>Empty</th>
                             <th>ΔP</th>
                             <th>BCG</th>
                             <th>ML</th>
                             <th>Fit Score</th>
                             <th></th>
                           </tr>
                         </thead>
                         <tbody>${spotRows}</tbody>
                       </table>
                     </div>`
                  : ""
              }
            </section>

            <section class="ot-st-section">
              <div class="ot-st-step-head">
                <span class="ot-step-badge num">3</span>
                <strong>Tune & Save Detection Thresholds</strong>
              </div>

              <div class="ot-st-tune-grid">
                <div class="ot-st-control">
                  <div class="ot-st-ctrl-top">
                    <label for="ot-st-dp-slider">Presence Entry Threshold (ΔP)</label>
                    <strong id="ot-st-dp-val" class="num">${(dr.dpEnterMin / 100).toFixed(1)} mmHg</strong>
                  </div>
                  <input id="ot-st-dp-slider" class="ot-slider" type="range" min="1.5" max="7.0" step="0.1" value="${(dr.dpEnterMin / 100).toFixed(1)}" />
                  <small class="ot-muted-text">Lower values detect light weight through deep toppers; higher values ignore restless empty bumps.</small>
                </div>

                <div class="ot-st-control">
                  <label>Exit Anti-Roll Hold</label>
                  <div class="ot-seg-inline num">
                    <button class="${dr.exitEmptyTicks === 12 ? "active" : ""}" data-st-exit="12">Fast 12s</button>
                    <button class="${dr.exitEmptyTicks === 18 || dr.exitEmptyTicks === 15 ? "active" : ""}" data-st-exit="18">Balanced 18s</button>
                    <button class="${dr.exitEmptyTicks === 25 ? "active" : ""}" data-st-exit="25">Anti-Roll 25s</button>
                  </div>
                  <small class="ot-muted-text">Prevents brief edge-roll dropouts when shifting sleep positions.</small>
                </div>

                <div class="ot-st-control">
                  <label>ML Lock Sensitivity</label>
                  <div class="ot-seg-inline num">
                    <button class="${dr.pForestEnter <= 530 ? "active" : ""}" data-st-pf="520">Plush (520)</button>
                    <button class="${dr.pForestEnter > 530 && dr.pForestEnter <= 610 ? "active" : ""}" data-st-pf="580">Balanced (580)</button>
                    <button class="${dr.pForestEnter > 610 ? "active" : ""}" data-st-pf="640">Firm (640)</button>
                  </div>
                  <small class="ot-muted-text">Confidence threshold for cardiorespiratory entry confirmation.</small>
                </div>

                <div class="ot-st-control">
                  <label>Mat Radio & Sensitivity Mode</label>
                  <div class="ot-st-toggles">
                    <label class="ot-check-line"><input id="ot-st-hw-sens" type="checkbox" ${hw.sensitive_presence ? "checked" : ""} ${hwBusy ? "disabled" : ""} /> Sensitive Presence</label>
                    <label class="ot-check-line"><input id="ot-st-hw-hf" type="checkbox" ${hw.high_frequency_sync !== false ? "checked" : ""} ${hwBusy ? "disabled" : ""} /> High-Freq Sync</label>
                  </div>
                </div>
              </div>
            </section>
          </div>

          <div class="ot-studio-foot">
            <div class="ot-studio-foot-left">
              <button class="ot-btn ot-btn-soft" data-action="st-reset" ${!m.supportsLive || m.busy ? "disabled" : ""}>Reset to Defaults</button>
              <button class="ot-btn ot-btn-soft" data-action="st-rearm" ${!m.supportsLive || m.streamActive ? "hidden" : ""}>Wake via HTTP</button>
            </div>
            <div class="ot-studio-foot-right">
              <span id="ot-st-rx-meta" class="ot-muted-text num">${m.rxFrames > 0 ? `RX ${m.rxFrames} · Drop ${m.droppedFrames} · NVRAM rev ${m.calibRev}` : "UDP port 8446 · Zero Recorder writes"}</span>
              <button class="ot-btn ot-btn-primary" data-action="st-save" ${!m.supportsLive || m.busy ? "disabled" : ""}>Save Calibration to Mat</button>
            </div>
          </div>
        </div>
      </div>
    `;
  }

  _bindEvents(root = null) {
    if (!root) {
      root = this.shadowRoot?.querySelector("#ot-card-root") || this.shadowRoot;
    }
    if (!root) return;

    root.querySelector('[data-action="report-open"]')?.addEventListener("click", () => {
      this._supportReport.start();
    });
    const reportSlot = root.querySelector("#ot-report-slot");
    if (reportSlot) this._supportReport.mount(reportSlot);
    else this._supportReport.hide();
    root.querySelectorAll('[data-action="open-wizard"]').forEach((el) => {
      el.addEventListener("click", () => {
        this._closeDrawer();
        this._openWizard();
      });
    });
    root.querySelector('[data-action="open-import"]')?.addEventListener("click", () => {
      this._openDrawer("import", "ha");
    });
    root.querySelector('[data-action="open-settings"]')?.addEventListener("click", () => {
      this._openDrawer("bed");
    });
    root.querySelector('[data-action="close-drawer"]')?.addEventListener("click", () => {
      this._closeDrawer();
    });
    root.querySelector(".ot-drawer-backdrop")?.addEventListener("click", (ev) => {
      if (ev.target === ev.currentTarget) {
        if (this._studioOpen) this._closeStudio();
        else this._closeDrawer();
      }
    });
    root.querySelector('[data-action="live-open"]')?.addEventListener("click", () => {
      this._openLive();
    });
    root.querySelector('[data-action="live-close"]')?.addEventListener("click", () => {
      this._closeLive();
    });
    root.querySelector('[data-live="link"]')?.addEventListener("click", (ev) => {
      if (!ev.target.closest?.('[data-action="live-wifi"]')) return;
      const mac = this._liveMac;
      this._closeLive(true);
      if (this._wifi.mac !== mac) this._wifi = this._newWifiState(mac);
      this._wifi.open = true;
      this._openDrawer("device");
    });
    root.querySelector('[data-action="live-stop"]')?.addEventListener("click", () => {
      this._stopLive("Stopped.");
    });
    root.querySelector('[data-action="live-start"]')?.addEventListener("click", () => {
      this._startLive();
    });
    root.querySelectorAll("[data-live-person]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mac = btn.getAttribute("data-live-person");
        if (mac && mac !== this._liveMac) {
          this._liveMac = mac;
          this._startLive();
        }
      });
    });
    root.querySelector(".ot-live-backdrop")?.addEventListener("click", (ev) => {
      if (ev.target === ev.currentTarget) this._closeLive();
    });
    root.querySelector('[data-action="open-studio"]')?.addEventListener("click", () => {
      this.openStudio(this._selectedMac);
    });
    root.querySelector('[data-action="st-close"]')?.addEventListener("click", () => {
      this._closeStudio();
    });
    root.querySelectorAll("[data-st-rate]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._setCalibRate(Number(btn.getAttribute("data-st-rate")));
      });
    });
    root.querySelector('[data-action="st-capture-empty"]')?.addEventListener("click", () => {
      this._captureEmptyBaseline();
    });
    root.querySelector('[data-action="st-record-spot"]')?.addEventListener("click", () => {
      this._toggleRecordSpot();
    });
    root.querySelectorAll("[data-apply-spot]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const sid = btn.getAttribute("data-apply-spot");
        const found = this._calibSpot.spots.find((s) => s.id === sid);
        if (found) this._applySpotRecommendation(found, true);
      });
    });
    root.querySelector("#ot-st-dp-slider")?.addEventListener("input", (ev) => {
      const mmhg = Number(ev.target.value);
      this._calibDraftDirty = true;
      this._calibDraft.dpEnterMin = Math.round(mmhg * 100);
      this._calibDraft.calEnabled = true;
      const valEl = root.querySelector("#ot-st-dp-val");
      if (valEl) valEl.textContent = `${mmhg.toFixed(1)} mmHg`;
      this._drawCalibCanvas();
    });
    root.querySelectorAll("[data-st-exit]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._calibDraftDirty = true;
        this._calibDraft.exitEmptyTicks = Number(btn.getAttribute("data-st-exit"));
        this._calibDraft.calEnabled = true;
        this._render();
      });
    });
    root.querySelectorAll("[data-st-pf]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._calibDraftDirty = true;
        this._calibDraft.pForestEnter = Number(btn.getAttribute("data-st-pf"));
        this._calibDraft.calEnabled = true;
        this._render();
      });
    });
    root.querySelector("#ot-st-hw-sens")?.addEventListener("change", (ev) => {
      this._toggleHardwareSetting("sensitive_presence", Boolean(ev.target.checked), this._studioMac);
    });
    root.querySelector("#ot-st-hw-hf")?.addEventListener("change", (ev) => {
      this._toggleHardwareSetting("high_frequency_sync", Boolean(ev.target.checked), this._studioMac);
    });
    root.querySelector('[data-action="st-save"]')?.addEventListener("click", () => {
      this._saveStudioProfile();
    });
    root.querySelector('[data-action="st-reset"]')?.addEventListener("click", () => {
      this._resetStudioProfile();
    });
    root.querySelector('[data-action="st-rearm"]')?.addEventListener("click", () => {
      this._rearmStudioHttp();
    });
    root.querySelector('[data-action="st-restart-live"]')?.addEventListener("click", () => {
      this._restartCalibStream();
    });

    root.querySelectorAll("[data-select-bed]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._selectedBedId = btn.getAttribute("data-select-bed");
        this._selectedMac = "";
        this._selectedNightId = "";
        this._scrubTs = null;
        this._fetchData(true);
      });
    });

    root.querySelectorAll("[data-select-mac]").forEach((btn) => {
      const pick = () => {
        const mac = normalizeMac(btn.getAttribute("data-select-mac"));
        this._selectedMac = mac;
        this._selectedNightId = "";
        this._scrubTs = null;
        this._pushToSelectEntity(mac);
        this._fetchData(true);
      };
      btn.addEventListener("click", pick);
      if (btn.classList.contains("ot-svg-hit")) {
        btn.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            pick();
          }
        });
      }
    });

    root.querySelectorAll("[data-pair-side]").forEach((btn) => {
      const pair = () => {
        const bed = this._data?.bed;
        const dev = this._data?.device;
        this._openWizard({
          bedMode: "shared",
          bedId: bed?.bed_id || "",
          bedName: bed?.bed_name || "Master Bed",
          bedSide: btn.getAttribute("data-pair-side") || "right",
          partnerMac: dev?.mac || "",
          areaId: dev?.area_id || "",
        });
      };
      btn.addEventListener("click", pair);
      if (btn.classList.contains("ot-svg-hit")) {
        btn.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            pair();
          }
        });
      }
    });

    root.querySelectorAll("[data-select-night]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nid = btn.getAttribute("data-select-night");
        this._selectNight(nid, { scrollToBar: Boolean(btn.closest(".ot-trend-strip")) });
      });
    });

    root.querySelector('[data-action="toggle-calendar"]')?.addEventListener("click", (ev) => {
      if (this._calendarOpen) {
        this._closeCalendar();
      } else {
        this._openCalendar(ev.currentTarget);
      }
    });
    root.querySelector('[data-action="close-calendar"]')?.addEventListener("click", () => {
      this._closeCalendar();
    });
    root.querySelector(".ot-cal-backdrop")?.addEventListener("click", (ev) => {
      if (ev.target === ev.currentTarget) {
        this._closeCalendar();
      }
    });
    root.querySelectorAll("[data-cal-shift]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._shiftCalendarWeek(Number(btn.getAttribute("data-cal-shift") || 0));
      });
    });
    root.querySelectorAll("[data-cal-night]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nid = btn.getAttribute("data-cal-night");
        this._selectNight(nid, { closeCalendar: true });
      });
    });
    root.querySelector("[data-cal-jump-latest]")?.addEventListener("click", () => {
      const latestId = this._mainNightId();
      if (latestId) {
        this._selectNight(latestId, { closeCalendar: true });
      } else {
        this._calendarWeekStart = getWeekStartDate(new Date(), this._getWeekStart());
        this._render();
      }
    });
    root.querySelector('[data-action="open-cal-settings"]')?.addEventListener("click", () => {
      this._calendarOpen = false;
      this._openDrawer("bed");
    });
    root.querySelectorAll("[data-week-start]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._setWeekStart(btn.getAttribute("data-week-start"));
      });
    });
    root.querySelectorAll("[data-export-fmt]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._downloadExport(btn.getAttribute("data-export-fmt") || "zip");
      });
    });

    root.querySelectorAll("[data-score-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._scoreMode = btn.getAttribute("data-score-mode");
        this._render();
      });
    });

    root.querySelectorAll("[data-curve]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._curveMetric = btn.getAttribute("data-curve");
        if (this._curveMetric !== "snoring") this._stopClip(false);
        this._render();
      });
    });

    root.querySelectorAll("[data-clip]").forEach((btn) => {
      btn.addEventListener("click", () => this._playClip(Number(btn.getAttribute("data-clip"))));
    });
    root.querySelector("[data-clip-del]")?.addEventListener("click", () => {
      this._clipDeleteConfirm = true;
      this._render();
    });
    root.querySelector("[data-clip-del-cancel]")?.addEventListener("click", () => {
      this._clipDeleteConfirm = false;
      this._render();
    });
    root.querySelector("[data-clip-del-confirm]")?.addEventListener("click", () => this._deleteAllClips());

    const svgEl = root.querySelector("#ot-hypno-svg");
    const series = this._activeDetail()?.series;
    if (svgEl && series?.t?.length) {
      const len = series.t.length;
      const axis = chartAxis(series.t);
      const valsRaw = this._getCurveSeries(series);
      const valid = valsRaw.filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v))).map(Number);
      const curveRange = valid.length >= 2
        ? this._curveMetric === "snoring"
          ? this._snoreLayers(series).label
          : `${Math.round(Math.min(...valid))} - ${Math.round(Math.max(...valid))}`
        : "";
      const defaultText = `${fmtTime(series.t[0])} - ${fmtTime(series.t[len - 1])} · ${curveRange}`;
      const lineEl = root.querySelector("#ot-scrub-line");
      const pillEl = root.querySelector("#ot-scrub-text");

      const applyScrub = (ts) => {
        this._scrubTs = ts;
        if (!lineEl || !pillEl) return;
        if (ts === null) {
          lineEl.style.visibility = "hidden";
          pillEl.textContent = defaultText;
        } else {
          const x = axis.x(ts).toFixed(1);
          lineEl.setAttribute("x1", x);
          lineEl.setAttribute("x2", x);
          lineEl.style.visibility = "visible";
          pillEl.textContent = this._formatScrubReadout(series, ts, valsRaw, defaultText);
        }
      };

      const scheduleScrub = (clientX) => {
        const rect = svgEl.getBoundingClientRect();
        const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
        const ts = axis.ts(ratio);
        if (this._scrubRaf) window.cancelAnimationFrame(this._scrubRaf);
        this._scrubRaf = window.requestAnimationFrame(() => applyScrub(ts));
      };

      svgEl.addEventListener("pointermove", (ev) => scheduleScrub(ev.clientX));
      svgEl.addEventListener("pointerdown", (ev) => scheduleScrub(ev.clientX));
      svgEl.addEventListener("pointerleave", () => {
        if (this._scrubRaf) window.cancelAnimationFrame(this._scrubRaf);
        applyScrub(null);
      });
    }

    root.querySelectorAll("[data-hw-toggle]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.getAttribute("data-hw-toggle");
        const mac = btn.getAttribute("data-hw-mac");
        // The saved value, not whatever the button was drawn with.
        this._toggleHardwareSetting(key, !this._hwFor(mac)[key], mac);
      });
    });

    root.querySelectorAll("[data-drawer-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tab = btn.getAttribute("data-drawer-tab");
        this._drawerTab = tab;
        if (tab === "placement") {
          this._startCalibTimer();
        } else {
          this._stopCalibTimer();
        }
        this._render();
        if (tab === "import" && !this._importSources) {
          this._fetchImportSources();
        }
      });
    });

    root.querySelectorAll("[data-import-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._importTab = btn.getAttribute("data-import-tab");
        this._importPreview = null;
        this._importError = "";
        this._render();
      });
    });

    root.querySelector("#ot-bed-person-sel")?.addEventListener("change", (ev) => {
      const eid = String(ev.target.value || "").trim();
      const picked = this._listHaPersons().find((p) => p.entity_id === eid) || null;
      const dev = this._data?.device || {};
      const devices = this._deviceList?.devices || [];
      const curFull = devices.find((x) => x.mac === dev.mac) || dev;
      const prevEl = root.querySelector("#ot-bed-person-preview");
      if (prevEl) {
        prevEl.innerHTML = this._renderAvatarBadge(picked, curFull.user_name || curFull.name);
      }
    });

    root.querySelector('[data-action="save-bed"]')?.addEventListener("click", () => this._saveBedAssignment());
    root.querySelector("#ot-ha-entry")?.addEventListener("change", (ev) => {
      this._haImportCfg.entryId = ev.target.value;
    });
    root.querySelector("#ot-ha-mode")?.addEventListener("change", (ev) => {
      this._haImportCfg.mode = ev.target.value;
    });
    root.querySelector("#ot-ha-days")?.addEventListener("change", (ev) => {
      this._haImportCfg.lookbackDays = Number(ev.target.value);
    });
    root.querySelector("#ot-ha-overwrite")?.addEventListener("change", (ev) => {
      this._haImportCfg.overwrite = Boolean(ev.target.checked);
    });
    root.querySelector('[data-action="preview-ha"]')?.addEventListener("click", () => this._runHaImport(true));
    root.querySelector('[data-action="run-ha"]')?.addEventListener("click", () => this._runHaImport(false));

    root.querySelector("#ot-file-input")?.addEventListener("change", (ev) => {
      this._uploadFile = ev.target.files?.[0] || null;
      this._importPreview = null;
      this._render();
    });
    root.querySelector("#ot-file-overwrite")?.addEventListener("change", (ev) => {
      this._fileImportCfg.overwrite = Boolean(ev.target.checked);
    });
    root.querySelector('[data-action="preview-file"]')?.addEventListener("click", () => this._runFileImport(true));
    root.querySelector('[data-action="run-file"]')?.addEventListener("click", () => this._runFileImport(false));

    root.querySelector('[data-action="calib-refresh"]')?.addEventListener("click", () => {
      this._fetchData(true);
    });
    const sendCmd = async (btn, command, doneText) => {
      if (!this._hass || !this._selectedMac || !btn) return;
      const label = btn.textContent;
      btn.disabled = true;
      try {
        await this._hass.callService(OT_BRAND.domain, "send_command", { mac: this._selectedMac, command });
        btn.textContent = doneText;
      } catch (err) {
        btn.textContent = "Not sent";
        btn.title = err?.message || String(err);
      }
      window.setTimeout(() => {
        btn.textContent = label;
        btn.disabled = false;
      }, 4000);
    };
    const bleBtn = root.querySelector('[data-action="cmd-ble"]');
    bleBtn?.addEventListener("click", () => sendCmd(bleBtn, "ble", "Sent: at next check-in"));
    const rebootBtn = root.querySelector('[data-action="cmd-reboot"]');
    rebootBtn?.addEventListener("click", () => sendCmd(rebootBtn, "reboot", "Sent: at next check-in"));
    // Change Wi-Fi
    if (root.querySelector('[data-action="wifi-open"]') && !this._wifi.loaded && this._hass) {
      this._wifi.loaded = true;
      this._wifiLoadStatus(this._wifi.mac);
    }
    root.querySelector('[data-action="wifi-open"]')?.addEventListener("click", () => {
      this._wifi.open = true;
      this._render();
      const mat = this._deviceList?.devices?.find((d) => d.mac === this._wifi.mac);
      if (mat && !mat.wifi_remote && !this._wifiBlockedReason(mat) && !this._wifi.scanned) this._wifiScan();
    });
    root.querySelector('[data-action="wifi-mode"]')?.addEventListener("click", () => {
      this._wifi.bluetooth = !this._wifi.bluetooth;
      this._wifi.error = "";
      this._render();
    });
    root.querySelectorAll('[data-action="wifi-close"]').forEach((el) =>
      el.addEventListener("click", () => {
        this._wifi = this._newWifiState(this._wifi.mac);
        this._wifi.loaded = true;
        this._render();
      })
    );
    root.querySelector('[data-action="wifi-retry"]')?.addEventListener("click", () => {
      this._wifi.job = null;
      this._wifi.error = "";
      this._render();
    });
    root.querySelector('[data-action="wifi-scan"]')?.addEventListener("click", () => this._wifiScan());
    root.querySelector('[data-action="wifi-start"]')?.addEventListener("click", () => this._wifiStart());
    root.querySelector("#ot-wifi-pick")?.addEventListener("change", (ev) => {
      this._wifi.ssid = ev.target.value;
      this._render();
    });
    root.querySelector("#ot-wifi-ssid")?.addEventListener("input", (ev) => {
      this._wifi.ssid = ev.target.value;
      const start = root.querySelector('[data-action="wifi-start"]');
      if (start) start.disabled = !this._wifi.ssid.trim() || this._wifi.busy || this._wifi.scanning || Boolean(this._wifiBlockedReason(this._deviceList?.devices?.find((d) => d.mac === this._wifi.mac) || {}));
    });
    root.querySelector("#ot-wifi-pass")?.addEventListener("input", (ev) => {
      this._wifi.password = ev.target.value;
    });
  }

  _render() {
    if (!this.shadowRoot) return;
    // Playback stops by itself once its markers are no longer on screen (other night, other tab, other mat).
    if (this._clip && !(this._clipMarkersShown() && this._activeDetail().snore_clips.some((c) => Number(c.epoch) === this._clip.epoch))) {
      this._stopClip(false);
    }
    const d = this._data;
    const dev = d?.device || null;
    const partner = d?.partner || null;
    const bed = d?.bed || null;
    const beds = d?.beds || [];

    const mainBody = (!d || !this._dataFitsSelection()) && this._loading
      ? `<div class="ot-empty">Loading sleep telemetry...</div>`
      : this._error
      ? `<div class="ot-alert-mini ot-err-txt">${esc(this._error)}</div>`
      : !d?.configured
      ? `<div class="ot-empty">
           ${svgIco("bed", 24)}
           <div>
             <strong>No Sleep Mat configured yet</strong>
             <p>Run the guided Bluetooth Setup Wizard to flash, connect Wi-Fi, and pair your mat.</p>
             <button class="ot-btn ot-btn-primary" data-action="open-wizard">${svgIco("plus", 15)} Set Up Sleep Mat</button>
           </div>
         </div>`
      : `${this._renderSharedBedStrip(dev, partner, bed)}${this._renderNightDashboard()}`;

    if (!this.shadowRoot.querySelector("#ot-card-root")) {
      this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          --ot-bg: var(--card-background-color, #ffffff);
          --ot-surface: var(--secondary-background-color, #f4f6f9);
          --ot-fg: var(--primary-text-color, #0f172a);
          --ot-muted: var(--secondary-text-color, #475569);
          --ot-border: var(--divider-color, rgba(15, 23, 42, 0.12));
          --ot-accent: var(--primary-color, #0284c7);
          --ot-accent-solid: #0369a1;
          font-family: var(--ha-card-font-family, Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
          color: var(--ot-fg);
        }
        * { box-sizing: border-box; }
        [hidden] { display: none !important; }
        .num { font-variant-numeric: tabular-nums; }
        ha-card, .ot-card {
          background: var(--ot-bg);
          color: var(--ot-fg);
          border-radius: 14px;
          border: 1px solid var(--ot-border);
          padding: 18px;
          display: flex;
          flex-direction: column;
          gap: 16px;
        }
        .ot-hdr { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
        .ot-hdr-left { display: flex; align-items: center; gap: 12px; }
        .ot-title { margin: 0; font-size: 18px; font-weight: 700; letter-spacing: -0.02em; }
        .ot-sub { font-size: 12px; color: var(--ot-muted); margin-top: 2px; }
        .ot-hdr-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
        .ot-bed-pills, .ot-night-pills { display: flex; gap: 6px; flex-wrap: wrap; }
        .ot-chip {
          padding: 5px 11px; border-radius: 999px; font-size: 12px; font-weight: 600;
          border: 1px solid var(--ot-border); background: transparent; color: var(--ot-muted); cursor: pointer;
        }
        .ot-chip.active { background: var(--ot-accent-solid); color: #fff; border-color: var(--ot-accent-solid); }
        .ot-btn {
          display: inline-flex; align-items: center; gap: 6px; cursor: pointer;
          border-radius: 10px; font-size: 12px; font-weight: 600; padding: 7px 12px;
          border: 1px solid transparent;
        }
        .ot-btn-primary { background: var(--ot-accent-solid); color: #fff; }
        .ot-btn-soft { background: var(--ot-surface); color: var(--ot-fg); border-color: var(--ot-border); }
        .ot-btn-ico {
          width: 34px; height: 34px; border-radius: 10px; border: 1px solid var(--ot-border);
          background: var(--ot-surface); color: var(--ot-fg); cursor: pointer;
          display: inline-flex; align-items: center; justify-content: center;
        }
        .ot-panel-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
        .ot-model-badge {
          font-size: 11px; font-weight: 700; padding: 3px 8px; border-radius: 999px;
          background: var(--ot-bg); border: 1px solid var(--ot-border); color: var(--ot-muted); white-space: nowrap;
        }
        .ot-bed-stage {
          border-radius: 14px;
          border: 1px solid var(--ot-border);
          background:
            radial-gradient(
              ellipse 80% 58% at 50% 40%,
              color-mix(in srgb, var(--ot-stage-glow, #38bdf8) 12%, transparent),
              transparent 74%
            ),
            var(--ot-surface);
          padding: 14px 12px 12px;
          display: flex;
          flex-direction: column;
          gap: 12px;
        }
        .ot-bed-svg-wrap { width: 100%; margin: 0 auto; }
        .ot-bed-svg { display: block; width: 100%; height: auto; overflow: visible; }
        .ot-svg-hit { cursor: pointer; outline: none; }
        .ot-svg-hit:focus-visible { stroke: var(--ot-accent); stroke-width: 2; }
        .ot-svg-press-fill {
          transform-box: fill-box;
          transform-origin: left center;
          transition: transform 700ms cubic-bezier(0.16, 1, 0.3, 1);
        }
        .ot-svg-breath {
          transform-box: fill-box;
          transform-origin: center;
          animation: ot-breathe var(--ot-rr-dur, 4.2s) ease-in-out infinite;
        }
        .ot-svg-wave-glide {
          animation: ot-wave-glide calc(var(--ot-hr-dur, 0.94s) * 2) linear infinite;
        }
        .ot-svg-snore {
          transform-box: fill-box;
          transform-origin: center;
          animation: ot-snore 2.2s ease-out infinite;
        }
        .ot-bed-sides {
          display: grid;
          grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
          gap: 10px;
          min-width: 0;
        }
        .ot-bed-sides.single { grid-template-columns: minmax(0, 1fr); max-width: 280px; width: 100%; margin: 0 auto; }
        .ot-side-pill {
          appearance: none;
          font-family: inherit;
          text-align: left;
          cursor: pointer;
          min-width: 0;
          width: 100%;
          padding: 9px 11px;
          border-radius: 11px;
          background: color-mix(in srgb, var(--ot-bg) 55%, transparent);
          border: 1px solid var(--ot-border);
          color: var(--ot-fg);
          display: flex;
          flex-direction: column;
          gap: 3px;
          transition: background-color 140ms ease, border-color 140ms ease;
        }
        .ot-side-pill:hover { background: var(--ot-bg); }
        .ot-side-pill[aria-pressed="true"] {
          background: var(--ot-bg);
          border-color: var(--ot-accent);
        }
        .ot-side-pill.is-unpaired { border-style: dashed; opacity: 0.78; }
        .ot-side-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; width: 100%; min-width: 0; }
        .ot-side-left { display: inline-flex; align-items: center; gap: 6px; min-width: 0; }
        .ot-side-dot { width: 7px; height: 7px; border-radius: 999px; background: var(--ot-muted); flex-shrink: 0; }
        .ot-side-name { font-size: 13px; font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .ot-side-stage { font-size: 11px; font-weight: 600; color: var(--ot-muted); white-space: nowrap; flex-shrink: 0; }
        .ot-side-pill.occupied .ot-side-stage { color: var(--ot-stage-col, var(--ot-accent)); }
        .ot-side-sub { font-size: 11.5px; color: var(--ot-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .ot-press-inline { display: flex; align-items: center; gap: 6px; width: 100%; min-width: 0; }
        .ot-press-ico { display: inline-flex; align-items: center; color: var(--ot-accent); flex-shrink: 0; }
        .ot-press-bar { flex: 1 1 36px; max-width: 58px; height: 5px; border-radius: 999px; background: color-mix(in srgb, var(--ot-fg) 10%, transparent); overflow: hidden; }
        .ot-press-bar > i { display: block; height: 100%; border-radius: 999px; background: linear-gradient(90deg, #38bdf8, #0ea5e9); }
        .ot-pill-status { display: inline-flex; align-items: center; gap: 4px; font-size: 11px; font-weight: 700; padding: 3px 9px; border-radius: 999px; }
        .ot-pill-status.tone-ok { background: color-mix(in srgb, #10b981 18%, transparent); color: #10b981; }
        .ot-pill-status.tone-warn { background: color-mix(in srgb, #f59e0b 18%, transparent); color: #f59e0b; }
        .ot-pill-status.tone-muted { background: var(--ot-bg); border: 1px solid var(--ot-border); color: var(--ot-muted); }
        .ot-calib-head { display: flex; justify-content: space-between; align-items: flex-end; gap: 10px; flex-wrap: wrap; }
        .ot-calib-read { font-size: 22px; font-weight: 800; letter-spacing: -0.02em; }
        .ot-calib-track-wrap { display: flex; flex-direction: column; gap: 5px; }
        .ot-calib-track {
          position: relative; height: 12px; border-radius: 999px; overflow: visible;
          display: flex; border: 1px solid var(--ot-border); background: var(--ot-bg);
        }
        .ot-calib-track > span:first-child { border-radius: 999px 0 0 999px; }
        .ot-calib-track > span:last-of-type { border-radius: 0 999px 999px 0; }
        .ot-zone-loose { background: rgba(245, 158, 11, 0.28); }
        .ot-zone-edge { background: rgba(14, 165, 233, 0.22); }
        .ot-zone-ideal { background: rgba(16, 185, 129, 0.36); }
        .ot-zone-high { background: rgba(244, 63, 94, 0.3); }
        .ot-calib-needle {
          position: absolute; top: -3px; bottom: -3px; width: 4px; margin-left: -2px;
          border-radius: 2px; background: var(--ot-fg); box-shadow: 0 0 0 2px var(--ot-bg);
        }
        .ot-calib-scale { display: flex; justify-content: space-between; font-size: 10.5px; color: var(--ot-muted); }
        .ot-calib-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
        .ot-calib-card {
          background: var(--ot-bg); border: 1px solid var(--ot-border); border-radius: 10px; padding: 9px 11px;
          display: flex; flex-direction: column; gap: 2px;
        }
        .ot-calib-card small { font-size: 10.5px; color: var(--ot-muted); font-weight: 600; }
        .ot-calib-card strong { font-size: 13.5px; font-weight: 700; }
        .ot-calib-card span { font-size: 11px; color: var(--ot-muted); }
        .ot-checklist { margin: 2px 0; padding-left: 18px; display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--ot-muted); line-height: 1.45; }
        .ot-heart-ico {
          display: inline-flex;
          align-items: center;
          color: #f43f5e;
          transform-origin: center;
          animation: ot-heartbeat var(--ot-hr-dur, 0.94s) ease-in-out infinite;
          flex-shrink: 0;
        }
        @keyframes ot-heartbeat {
          0%, 100% { transform: scale(1); opacity: 0.86; }
          14% { transform: scale(1.26); opacity: 1; }
          26% { transform: scale(0.96); opacity: 0.9; }
          38% { transform: scale(1.12); opacity: 0.96; }
          56% { transform: scale(1); opacity: 0.86; }
        }
        @keyframes ot-breathe {
          0%, 100% { opacity: 0.25; transform: scale(0.985); }
          50% { opacity: 0.65; transform: scale(1.025); }
        }
        @keyframes ot-wave-glide {
          from { stroke-dashoffset: 168; }
          to { stroke-dashoffset: 0; }
        }
        @keyframes ot-snore {
          0% { opacity: 0.7; transform: scale(0.75); }
          100% { opacity: 0; transform: scale(1.45); }
        }
        @media (prefers-reduced-motion: reduce) {
          .ot-svg-breath,
          .ot-svg-wave-glide,
          .ot-svg-snore,
          .ot-heart-ico {
            animation: none !important;
          }
          .ot-svg-press-fill { transition: none; }
        }
        .ot-btn-inline { font-size: 12px; font-weight: 700; color: var(--ot-accent); white-space: nowrap; flex-shrink: 0; }
        .ot-night-bar { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
        .ot-date-trigger {
          appearance: none;
          font-family: inherit;
          display: inline-flex;
          align-items: center;
          gap: 8px;
          min-height: 38px;
          padding: 0 11px 0 12px;
          border-radius: 11px;
          border: 1px solid var(--ot-border);
          background: linear-gradient(
            180deg,
            color-mix(in srgb, var(--ot-fg) 3.5%, var(--ot-surface)),
            var(--ot-surface)
          );
          color: var(--ot-fg);
          font-size: 13px;
          font-weight: 600;
          letter-spacing: -0.01em;
          cursor: pointer;
          white-space: nowrap;
          max-width: 100%;
          transition: background-color 150ms ease, border-color 150ms ease, transform 100ms ease, box-shadow 150ms ease;
        }
        .ot-date-trigger:hover {
          border-color: color-mix(in srgb, var(--ot-accent) 52%, var(--ot-border));
          background: color-mix(in srgb, var(--ot-accent) 9%, var(--ot-surface));
        }
        .ot-date-trigger:active { transform: scale(0.985); }
        .ot-date-trigger:focus-visible {
          outline: 2px solid var(--ot-accent);
          outline-offset: 2px;
        }
        .ot-date-trigger.is-open,
        .ot-date-trigger.is-past {
          border-color: color-mix(in srgb, var(--ot-accent) 60%, var(--ot-border));
          background: color-mix(in srgb, var(--ot-accent) 13%, var(--ot-surface));
        }
        .ot-date-trigger-ico {
          display: inline-flex;
          align-items: center;
          justify-content: center;
          color: var(--ot-accent);
          flex-shrink: 0;
        }
        .ot-date-trigger-lbl {
          overflow: hidden;
          text-overflow: ellipsis;
          line-height: 1.2;
        }
        .ot-date-trigger-chev {
          display: inline-flex;
          align-items: center;
          color: var(--ot-muted);
          margin-left: 1px;
          transition: transform 180ms cubic-bezier(0.16, 1, 0.3, 1);
          flex-shrink: 0;
        }
        .ot-date-trigger.is-open .ot-date-trigger-chev {
          transform: rotate(180deg);
          color: var(--ot-accent);
        }
        .ot-live-dot-pulse {
          width: 8px;
          height: 8px;
          border-radius: 999px;
          background: #10b981;
          display: inline-block;
          box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.22);
        }
        .ot-seg-inline {
          display: inline-flex;
          align-items: stretch;
          min-height: 38px;
          background: var(--ot-surface);
          border-radius: 11px;
          padding: 3px;
          border: 1px solid var(--ot-border);
        }
        .ot-seg-inline button {
          border: none;
          background: transparent;
          color: var(--ot-muted);
          font-size: 12.5px;
          font-weight: 600;
          padding: 0 11px;
          border-radius: 8px;
          cursor: pointer;
          white-space: nowrap;
          transition: background-color 140ms ease, color 140ms ease;
        }
        .ot-seg-inline button.active { background: var(--ot-bg); color: var(--ot-fg); }

        .ot-cal-backdrop {
          position: fixed;
          inset: 0;
          z-index: 9992;
          background: rgba(2, 6, 23, 0.24);
        }
        .ot-cal-popover {
          position: fixed;
          z-index: 9993;
          width: min(448px, calc(100vw - 24px));
          max-width: calc(100vw - 24px);
          max-height: calc(100dvh - 24px);
          overflow-y: auto;
          overflow-x: hidden;
          background: var(--ot-bg);
          color: var(--ot-fg);
          border: 1px solid var(--ot-border);
          border-radius: 16px;
          box-shadow: 0 22px 48px rgba(2, 6, 23, 0.36);
          padding: 14px;
          display: flex;
          flex-direction: column;
          gap: 12px;
          animation: ot-cal-in 150ms cubic-bezier(0.16, 1, 0.3, 1);
        }
        @keyframes ot-cal-in {
          from { opacity: 0; transform: translateY(-6px) scale(0.985); }
          to { opacity: 1; transform: translateY(0) scale(1); }
        }
        .ot-cal-handle { display: none; justify-content: center; padding: 2px 0 6px; }
        .ot-cal-handle span { width: 38px; height: 4px; border-radius: 999px; background: color-mix(in srgb, var(--ot-fg) 22%, transparent); }
        .ot-cal-head {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 8px;
          min-width: 0;
        }
        .ot-cal-nav {
          display: flex;
          align-items: center;
          gap: 6px;
          min-width: 0;
        }
        .ot-cal-title-grp {
          display: flex;
          flex-direction: column;
          min-width: 0;
          padding: 0 4px;
        }
        .ot-cal-title-grp strong {
          font-size: 14px;
          font-weight: 700;
          letter-spacing: -0.015em;
          line-height: 1.2;
          white-space: nowrap;
        }
        .ot-cal-title-grp small {
          font-size: 11px;
          color: var(--ot-muted);
          line-height: 1.25;
        }
        .ot-cal-head-right {
          display: flex;
          align-items: center;
          gap: 6px;
          flex-shrink: 0;
        }
        .ot-cal-ico-btn {
          appearance: none;
          width: 32px;
          height: 32px;
          border-radius: 9px;
          border: 1px solid var(--ot-border);
          background: var(--ot-surface);
          color: var(--ot-fg);
          display: inline-flex;
          align-items: center;
          justify-content: center;
          cursor: pointer;
          flex-shrink: 0;
          transition: background-color 120ms ease, border-color 120ms ease;
        }
        .ot-cal-ico-btn:hover:not(:disabled) {
          border-color: color-mix(in srgb, var(--ot-accent) 48%, var(--ot-border));
        }
        .ot-cal-ico-btn:disabled { opacity: 0.35; cursor: default; }
        .ot-cal-today-btn {
          appearance: none;
          font-family: inherit;
          height: 32px;
          padding: 0 10px;
          border-radius: 9px;
          border: 1px solid color-mix(in srgb, var(--ot-accent) 50%, var(--ot-border));
          background: color-mix(in srgb, var(--ot-accent) 14%, transparent);
          color: var(--ot-accent);
          font-size: 12px;
          font-weight: 650;
          cursor: pointer;
          white-space: nowrap;
        }
        .ot-cal-grid {
          display: grid;
          grid-template-columns: repeat(7, minmax(0, 1fr));
          gap: 6px;
          min-width: 0;
        }
        .ot-cal-day {
          appearance: none;
          font-family: inherit;
          position: relative;
          min-width: 0;
          padding: 8px 2px 7px;
          border-radius: 12px;
          border: 1px solid transparent;
          background: var(--ot-surface);
          color: var(--ot-fg);
          display: flex;
          flex-direction: column;
          align-items: center;
          gap: 3px;
          cursor: pointer;
          transition: background-color 130ms ease, border-color 130ms ease, transform 100ms ease;
        }
        .ot-cal-day.has-data:hover {
          border-color: color-mix(in srgb, var(--ot-accent) 55%, var(--ot-border));
          background: color-mix(in srgb, var(--ot-accent) 8%, var(--ot-surface));
        }
        .ot-cal-day.has-data:active { transform: scale(0.97); }
        .ot-cal-day.is-selected {
          border-color: var(--ot-accent);
          background: color-mix(in srgb, var(--ot-accent) 15%, var(--ot-surface));
        }
        .ot-cal-day.is-empty {
          background: color-mix(in srgb, var(--ot-surface) 55%, transparent);
          opacity: 0.56;
          cursor: default;
        }
        .ot-cal-day.is-future { opacity: 0.34; }
        .ot-cal-dow {
          font-size: 10.5px;
          font-weight: 600;
          color: var(--ot-muted);
          line-height: 1.1;
        }
        .ot-cal-day.is-today .ot-cal-dow { color: var(--ot-accent); font-weight: 700; }
        .ot-cal-num {
          font-size: 12px;
          font-weight: 700;
          line-height: 1.15;
          margin-bottom: 2px;
        }
        .ot-cal-ring-wrap {
          position: relative;
          width: 34px;
          height: 34px;
          display: inline-flex;
          align-items: center;
          justify-content: center;
        }
        .ot-cal-ring { width: 34px; height: 34px; display: block; }
        .ot-cal-score {
          position: absolute;
          inset: 0;
          display: flex;
          align-items: center;
          justify-content: center;
          font-size: 11px;
          font-weight: 700;
          color: var(--ot-fg);
        }
        .ot-cal-day.is-empty .ot-cal-score { color: var(--ot-muted); font-weight: 500; }
        .ot-cal-dur {
          font-size: 9.5px;
          font-weight: 600;
          color: var(--ot-muted);
          min-height: 12px;
          line-height: 1.2;
          white-space: nowrap;
          overflow: hidden;
          text-overflow: ellipsis;
          max-width: 100%;
        }
        .ot-cal-multi-dot {
          position: absolute;
          top: 5px;
          right: 5px;
          width: 5px;
          height: 5px;
          border-radius: 999px;
          background: var(--ot-accent);
        }
        .ot-cal-sessions {
          display: flex;
          flex-direction: column;
          gap: 6px;
          padding-top: 2px;
        }
        .ot-cal-session-pills { display: flex; flex-wrap: wrap; gap: 6px; }
        .ot-cal-summary {
          background: var(--ot-surface);
          border: 1px solid var(--ot-border);
          border-radius: 12px;
          padding: 10px 12px;
          display: flex;
          flex-direction: column;
          gap: 8px;
        }
        .ot-cal-sum-row {
          display: grid;
          grid-template-columns: repeat(4, minmax(0, 1fr));
          gap: 8px;
        }
        .ot-cal-stat {
          display: flex;
          flex-direction: column;
          gap: 1px;
          min-width: 0;
        }
        .ot-cal-stat small { font-size: 10.5px; color: var(--ot-muted); font-weight: 600; }
        .ot-cal-stat strong { font-size: 14px; font-weight: 700; white-space: nowrap; }
        .ot-cal-stage-bar {
          height: 6px;
          border-radius: 999px;
          overflow: hidden;
          display: flex;
          gap: 2px;
          background: rgba(128, 128, 128, 0.14);
        }
        .ot-cal-stage-bar i { display: block; height: 100%; border-radius: 2px; }
        .ot-cal-empty-week {
          font-size: 12px;
          color: var(--ot-muted);
          text-align: center;
          padding: 4px 0;
        }
        .ot-cal-foot {
          display: flex;
          justify-content: center;
        }
        .ot-cal-pref-link {
          appearance: none;
          border: none;
          background: transparent;
          color: var(--ot-muted);
          font-family: inherit;
          font-size: 11.5px;
          font-weight: 500;
          cursor: pointer;
          padding: 2px 6px;
          border-radius: 6px;
        }
        .ot-cal-pref-link:hover { color: var(--ot-accent); }
        .ot-hero-grid { display: grid; grid-template-columns: 1.35fr 1fr; gap: 14px; }
        .ot-score-box, .ot-pillars-box, .ot-chart-box, .ot-trend-section {
          background: var(--ot-surface); border-radius: 12px; padding: 14px; border: 1px solid var(--ot-border);
        }
        .ot-score-box { display: flex; align-items: center; flex-wrap: wrap; gap: 16px; }
        /* The text column wants 260px beside the ring; in a narrower box (a small dashboard column) it drops under the ring instead of squeezing every line. */
        .ot-score-meta { flex: 1 1 260px; min-width: 0; }
        .ot-conf-note { opacity: 0.82; text-wrap: balance; }
        .ot-metric-big { font-size: 26px; font-weight: 800; letter-spacing: -0.02em; }
        .ot-muted-text { font-size: 12px; color: var(--ot-muted); line-height: 1.45; }
        .ot-stage-stack { height: 10px; border-radius: 999px; overflow: hidden; display: flex; gap: 2px; margin: 10px 0 8px; background: rgba(128,128,128,0.14); }
        .ot-stage-stack i { display: block; height: 100%; border-radius: 3px; }
        .ot-stage-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 14px; }
        .ot-stage-item { display: flex; align-items: baseline; justify-content: space-between; gap: 6px; font-size: 11px; }
        .ot-stage-lbl { display: inline-flex; align-items: center; gap: 6px; color: var(--ot-muted); font-weight: 600; }
        .ot-stage-lbl i { width: 8px; height: 8px; border-radius: 2px; flex-shrink: 0; display: inline-block; }
        .ot-stage-item strong { font-weight: 600; color: var(--ot-fg); white-space: nowrap; }
        .ot-stage-item em { font-style: normal; color: var(--ot-muted); font-weight: 500; margin-left: 2px; }
        .ot-pillars-box { display: flex; flex-direction: column; justify-content: center; gap: 8px; }
        .ot-pillar-top { display: flex; justify-content: space-between; font-size: 12px; }
        .ot-pillar-track { height: 6px; border-radius: 999px; background: var(--ot-bg); overflow: hidden; }
        .ot-pillar-track > div { height: 100%; background: var(--ot-accent); }
        .ot-kpi-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; }
        .ot-kpi {
          background: var(--ot-surface); border: 1px solid var(--ot-border); border-radius: 12px; padding: 12px;
          display: flex; flex-direction: column; gap: 3px;
        }
        .ot-kpi small { font-size: 11px; color: var(--ot-muted); font-weight: 600; }
        .ot-kpi strong { font-size: 18px; font-weight: 700; }
        .ot-kpi span { font-size: 11px; color: var(--ot-muted); }
        .ot-rhythm { display: flex; flex-direction: column; gap: 3px; background: var(--ot-surface); border: 1px solid var(--ot-border); border-radius: 12px; padding: 10px 12px; }
        .ot-rhythm-line { display: flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 600; }
        .ot-rhythm-line svg { flex-shrink: 0; }
        .ot-rhythm small { font-size: 11px; color: var(--ot-muted); }
        .ot-rhythm.is-flagged { border-color: rgba(245, 158, 11, 0.55); background: rgba(245, 158, 11, 0.1); }
        .ot-rhythm.is-flagged .ot-rhythm-line { color: #b45309; }
        .ot-rhythm.is-calm .ot-rhythm-line { color: #047857; }
        .ot-rhythm.is-dark.is-flagged .ot-rhythm-line { color: #fbbf24; }
        .ot-rhythm.is-dark.is-calm .ot-rhythm-line { color: #34d399; }
        .ot-chart-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 8px; flex-wrap: wrap; }
        .ot-live-pill { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--ot-muted); }
        .ot-dot-live { width: 7px; height: 7px; border-radius: 999px; background: var(--ot-muted); display: inline-block; }
        .ot-live-pill.on { color: #10b981; font-weight: 600; }
        .ot-live-pill.on .ot-dot-live { background: #10b981; }
        .ot-score-top-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
        .ot-tier-badge {
          font-size: 11px; font-weight: 700; padding: 3px 9px; border-radius: 999px;
          background: color-mix(in srgb, var(--ot-accent) 16%, transparent); color: var(--ot-accent);
        }
        .ot-insights { display: flex; flex-direction: column; gap: 4px; margin-top: 4px; padding-top: 6px; border-top: 1px solid var(--ot-border); font-size: 11px; color: var(--ot-muted); }
        .ot-scrub-pill { font-size: 12px; font-weight: 600; color: var(--ot-fg); padding: 4px 10px; border-radius: 999px; background: var(--ot-bg); border: 1px solid var(--ot-border); }
        .ot-hypno-svg { width: 100%; height: auto; display: block; cursor: crosshair; touch-action: pan-y; }
        .ot-time-axis { display: flex; justify-content: space-between; font-size: 11px; color: var(--ot-muted); margin-top: 4px; }
        .ot-hw-list { display: flex; flex-direction: column; gap: 8px; }
        .ot-hw-row {
          display: flex; justify-content: space-between; align-items: center; gap: 10px 12px; flex-wrap: wrap;
          padding: 9px 10px; border-radius: 10px; background: var(--ot-bg); border: 1px solid var(--ot-border);
        }
        .ot-hw-row > div:first-child { min-width: 0; flex: 1 1 170px; }
        .ot-hw-row strong { display: block; font-size: 13px; }
        .ot-hw-row small { display: block; font-size: 11px; color: var(--ot-muted); margin-top: 2px; }
        .ot-switch {
          position: relative; width: 42px; height: 24px; border-radius: 999px; border: none; cursor: pointer;
          background: rgba(128, 128, 128, 0.35); flex-shrink: 0; transition: background 150ms ease;
        }
        .ot-switch span {
          position: absolute; top: 3px; left: 3px; width: 18px; height: 18px; border-radius: 999px;
          background: #fff; transition: transform 150ms ease;
        }
        .ot-switch.on { background: var(--ot-accent-solid); }
        .ot-switch.on span { transform: translateX(18px); }
        .ot-legend { display: flex; flex-wrap: wrap; gap: 6px 14px; font-size: 11px; color: var(--ot-muted); margin-top: 8px; }
        .ot-legend span { display: inline-flex; align-items: center; gap: 5px; }
        .ot-legend i { width: 9px; height: 9px; border-radius: 2px; display: inline-block; }
        .ot-trend-head { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; flex-wrap: wrap; font-size: 12px; font-weight: 600; margin-bottom: 10px; }
        .ot-trend-strip { display: flex; align-items: flex-end; gap: 8px; overflow-x: auto; padding-bottom: 2px; scrollbar-width: none; }
        .ot-trend-strip::-webkit-scrollbar { display: none; }
        .ot-trend-col { flex: 0 0 42px; background: transparent; border: none; color: var(--ot-muted); padding: 0; cursor: pointer; display: flex; flex-direction: column; align-items: center; gap: 4px; }
        .ot-trend-val { font-size: 11px; font-weight: 700; color: var(--ot-muted); line-height: 1; }
        .ot-trend-col.active .ot-trend-val { color: var(--ot-fg); }
        .ot-trend-bar { width: 100%; height: 64px; background: var(--ot-bg); border-radius: 7px; display: flex; align-items: flex-end; overflow: hidden; border: 1px solid var(--ot-border); }
        .ot-trend-bar span { width: 100%; display: block; border-radius: 5px 5px 0 0; opacity: 0.72; }
        .ot-trend-col.active .ot-trend-bar { border-color: var(--ot-accent); }
        .ot-trend-col.active .ot-trend-bar span { opacity: 1; }
        .ot-trend-col small { font-size: 10px; white-space: pre-line; text-align: center; line-height: 1.15; }
        .ot-empty { padding: 28px; border-radius: 12px; background: var(--ot-surface); border: 1px solid var(--ot-border); display: flex; align-items: center; gap: 14px; }
        .ot-empty p { margin: 4px 0 10px; font-size: 13px; color: var(--ot-muted); }
        .ot-drawer-backdrop {
          position: fixed; inset: 0; z-index: 9998; background: rgba(2, 6, 23, 0.56);
          display: flex; align-items: center; justify-content: center; padding: 16px;
        }
        .ot-drawer {
          width: min(680px, 100%); max-height: 90vh; background: var(--ot-bg); color: var(--ot-fg);
          border-radius: 16px; border: 1px solid var(--ot-border); box-shadow: 0 24px 50px rgba(2, 6, 23, 0.34);
          display: flex; flex-direction: column; overflow: hidden;
        }
        .ot-drawer-head { display: flex; justify-content: space-between; align-items: center; padding: 12px 16px; border-bottom: 1px solid var(--ot-border); background: var(--ot-surface); }
        .ot-drawer-body { padding: 18px; overflow-y: auto; overflow-x: hidden; display: flex; flex-direction: column; gap: 14px; }
        .ot-subtabs { display: flex; gap: 6px; flex-wrap: wrap; }
        .ot-subtabs button {
          padding: 7px 12px; border-radius: 9px; border: 1px solid var(--ot-border);
          background: var(--ot-bg); color: var(--ot-muted); font-size: 12px; font-weight: 600; cursor: pointer;
        }
        .ot-subtabs button.active { background: var(--ot-accent-solid); color: #fff; border-color: var(--ot-accent-solid); }
        .ot-panel { background: var(--ot-surface); border: 1px solid var(--ot-border); border-radius: 12px; padding: 14px; display: flex; flex-direction: column; gap: 10px; }
        .ot-panel h4 { margin: 0; font-size: 14px; }
        .ot-field { display: flex; flex-direction: column; gap: 4px; }
        .ot-field label { font-size: 12px; font-weight: 600; color: var(--ot-muted); }
        .ot-field-row { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
        .ot-person-row { display: flex; align-items: center; gap: 9px; }
        .ot-avatar-mini {
          width: 28px; height: 28px; border-radius: 999px; overflow: hidden; flex-shrink: 0;
          display: inline-flex; align-items: center; justify-content: center;
          background: color-mix(in srgb, var(--ot-accent) 16%, var(--ot-bg));
          border: 1px solid var(--ot-border); color: var(--ot-fg);
          font-size: 12px; font-weight: 700;
        }
        .ot-avatar-mini img { width: 100%; height: 100%; object-fit: cover; display: block; }
        .ot-input {
          width: 100%; padding: 8px 10px; border-radius: 8px;
          border: 1px solid var(--ot-border); background: var(--ot-bg); color: var(--ot-fg); font-size: 13px;
        }
        .ot-check-line { display: flex; align-items: center; gap: 8px; font-size: 12px; color: var(--ot-muted); }
        .ot-foot { display: flex; justify-content: flex-end; gap: 8px; flex-wrap: wrap; margin-top: 4px; }
        .ot-upload-box {
          display: flex; align-items: center; gap: 10px; padding: 14px; border-radius: 10px;
          border: 1px dashed var(--ot-accent); background: var(--ot-bg); cursor: pointer; font-size: 13px; font-weight: 600;
        }
        .ot-upload-box input { display: none; }
        .ot-preview-box { padding: 12px; border-radius: 10px; background: var(--ot-bg); border: 1px solid var(--ot-accent); display: flex; flex-direction: column; gap: 6px; font-size: 12px; }
        .ot-preview-stats { display: flex; flex-wrap: wrap; gap: 12px; }
        .ot-alert-mini { padding: 8px 10px; border-radius: 8px; background: var(--ot-bg); border: 1px solid var(--ot-border); font-size: 12px; }
        .ot-err-txt { color: #ef4444; border-color: rgba(239, 68, 68, 0.5); }
        .ot-ok-txt { color: #10b981; border-color: rgba(16, 185, 129, 0.45); }
        .ot-studio {
          width: min(820px, 100%); max-height: 92vh; background: var(--ot-bg); color: var(--ot-fg);
          border-radius: 16px; border: 1px solid var(--ot-border); box-shadow: 0 24px 56px rgba(2, 6, 23, 0.38);
          display: flex; flex-direction: column; overflow: hidden;
        }
        .ot-studio-head {
          display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;
          padding: 13px 18px; border-bottom: 1px solid var(--ot-border); background: var(--ot-surface);
        }
        .ot-studio-title h3 { margin: 0; font-size: 16px; font-weight: 700; letter-spacing: -0.02em; }
        .ot-studio-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
        .ot-studio-body { padding: 16px 20px; overflow-y: auto; display: flex; flex-direction: column; gap: 16px; }
        .ot-st-section {
          padding-bottom: 16px; border-bottom: 1px solid var(--ot-border);
          display: flex; flex-direction: column; gap: 12px;
        }
        .ot-st-section:last-child { padding-bottom: 2px; border-bottom: none; }
        .ot-st-physics-top { display: grid; grid-template-columns: 1fr 1.25fr; gap: 12px; align-items: center; }
        .ot-st-readouts { display: flex; flex-direction: column; gap: 6px; }
        .ot-st-lbl { font-size: 11px; font-weight: 600; color: var(--ot-muted); }
        .ot-st-big { font-size: 28px; font-weight: 800; letter-spacing: -0.025em; line-height: 1.1; }
        .ot-st-headroom { font-size: 12px; font-weight: 600; color: var(--ot-accent); }
        .ot-st-diagram {
          width: 100%; height: auto; display: block; color: var(--ot-fg);
          background: var(--ot-surface); border: 1px solid var(--ot-border); border-radius: 10px; padding: 6px;
        }
        .ot-st-canvas-wrap {
          border-radius: 10px; border: 1px solid var(--ot-border); background: var(--ot-surface);
          padding: 6px 8px; overflow: hidden;
        }
        .ot-st-canvas-wrap canvas { width: 100%; height: 144px; display: block; }
        .ot-st-tiles { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
        .ot-st-tile {
          background: var(--ot-surface); border: 1px solid var(--ot-border); border-radius: 10px;
          padding: 9px 11px; display: flex; flex-direction: column; gap: 2px;
        }
        .ot-st-tile small { font-size: 11px; color: var(--ot-muted); font-weight: 600; }
        .ot-st-tile strong { font-size: 16px; font-weight: 700; }
        .ot-st-tile span { font-size: 11px; color: var(--ot-muted); }
        .ot-st-coaching {
          font-size: 12.5px; color: var(--ot-fg); background: var(--ot-surface); border: 1px solid var(--ot-border);
          border-radius: 9px; padding: 9px 11px; line-height: 1.45;
        }
        .ot-st-steps-grid { display: grid; grid-template-columns: 1fr 1.35fr; gap: 12px; }
        .ot-st-step {
          background: var(--ot-surface); border: 1px solid var(--ot-border); border-radius: 10px;
          padding: 12px; display: flex; flex-direction: column; gap: 8px; justify-content: space-between;
        }
        .ot-st-step > .ot-btn { align-self: flex-start; }
        .ot-st-step p { margin: 0; }
        .ot-st-step-head { display: flex; align-items: center; gap: 8px; font-size: 13.5px; }
        .ot-step-badge {
          width: 22px; height: 22px; border-radius: 999px; background: var(--ot-accent-solid); color: #fff;
          display: inline-flex; align-items: center; justify-content: center; font-size: 11.5px; font-weight: 700; flex-shrink: 0;
        }
        .ot-st-spot-row { display: flex; gap: 8px; align-items: center; }
        .ot-st-spot-row .ot-btn { white-space: nowrap; flex-shrink: 0; }
        .ot-st-table-wrap { overflow-x: auto; border-radius: 10px; border: 1px solid var(--ot-border); background: var(--ot-surface); }
        .ot-st-table { width: 100%; border-collapse: collapse; font-size: 12px; text-align: left; }
        .ot-st-table th { font-size: 11px; color: var(--ot-muted); font-weight: 600; padding: 8px 10px; border-bottom: 1px solid var(--ot-border); }
        .ot-st-table td { padding: 8px 10px; border-bottom: 1px solid var(--ot-border); vertical-align: middle; }
        .ot-st-table tr:last-child td { border-bottom: none; }
        .ot-st-table tr.is-active { background: color-mix(in srgb, var(--ot-accent) 11%, transparent); }
        .ot-tag-best {
          margin-left: 6px; font-size: 10px; font-weight: 700; padding: 2px 6px; border-radius: 999px;
          background: rgba(16, 185, 129, 0.18); color: #10b981;
        }
        .ot-btn-mini {
          padding: 4px 10px; border-radius: 7px; font-size: 11.5px; font-weight: 600; cursor: pointer;
          border: 1px solid var(--ot-border); background: var(--ot-bg); color: var(--ot-fg);
        }
        .ot-btn-mini.active { background: var(--ot-accent-solid); color: #fff; border-color: var(--ot-accent-solid); }
        .ot-btn-mini.danger { background: #b91c1c; color: #fff; border-color: #b91c1c; }
        .ot-btn-mini:disabled { opacity: 0.55; cursor: default; }
        .ot-clip-del-btns { display: flex; gap: 6px; }
        .ot-clips { margin-top: 6px; }
        .ot-clip-track { position: relative; height: 32px; border-radius: 8px; background: var(--ot-surface); border: 1px solid var(--ot-border); }
        .ot-clip-mark {
          position: absolute; top: 50%; transform: translate(-50%, -50%); width: 24px; height: 24px; padding: 0;
          border-radius: 999px; border: 1.5px solid #f59e0b; background: var(--ot-bg); color: var(--ot-fg);
          display: inline-flex; align-items: center; justify-content: center; cursor: pointer;
        }
        .ot-clip-mark.on { background: #f59e0b; color: #fff; }
        .ot-clip-mark.busy { opacity: 0.6; }
        .ot-clip-mark:focus-visible { outline: 2px solid var(--ot-accent); outline-offset: 2px; }
        .ot-clip-cap { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 11px; color: var(--ot-muted); margin-top: 4px; }
        .ot-clip-err { color: #dc2626; font-weight: 600; }
        .ot-st-tune-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
        .ot-st-control {
          background: var(--ot-surface); border: 1px solid var(--ot-border); border-radius: 10px;
          padding: 10px 12px; display: flex; flex-direction: column; gap: 7px;
        }
        .ot-st-control .ot-seg-inline { align-self: flex-start; }
        .ot-st-control label { font-size: 12px; font-weight: 600; color: var(--ot-fg); }
        .ot-st-ctrl-top { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
        .ot-slider { width: 100%; accent-color: var(--ot-accent-solid); cursor: pointer; }
        .ot-st-toggles { display: flex; gap: 14px; flex-wrap: wrap; align-items: center; }
        .ot-studio-foot {
          display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap;
          padding: 12px 18px; border-top: 1px solid var(--ot-border); background: var(--ot-surface);
        }
        .ot-studio-foot-left, .ot-studio-foot-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
        .ot-kv-list { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; font-size: 12px; }
        .ot-kv-list > div { display: flex; justify-content: space-between; padding: 6px 10px; border-radius: 8px; background: var(--ot-bg); }
        .ot-kv-list span { color: var(--ot-muted); }
        .ot-hdr-actions .ot-btn:disabled { opacity: 0.55; cursor: not-allowed; }
        .ot-live-reason { font-size: 11.5px; color: var(--ot-muted); text-align: center; max-width: 36ch; line-height: 1.4; }
        .ot-live-backdrop {
          position: fixed; inset: 0; z-index: 9998; background: rgba(2, 6, 23, 0.56);
          display: flex; align-items: center; justify-content: center; padding: 16px;
        }
        .ot-live {
          width: min(640px, 100%); max-height: 92vh; background: var(--ot-bg); color: var(--ot-fg);
          border-radius: 16px; border: 1px solid var(--ot-border); box-shadow: 0 24px 56px rgba(2, 6, 23, 0.38);
          display: flex; flex-direction: column; overflow: hidden;
        }
        .ot-live-head {
          display: flex; justify-content: space-between; align-items: center; gap: 10px;
          padding: 12px 16px; border-bottom: 1px solid var(--ot-border); background: var(--ot-surface);
        }
        .ot-live-body { padding: 16px; overflow-y: auto; overflow-x: hidden; display: flex; flex-direction: column; gap: 14px; }
        .ot-live-who { align-self: flex-start; }
        .ot-live-who button:disabled { opacity: 0.5; cursor: not-allowed; }
        .ot-live-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
        .ot-live-tile {
          background: var(--ot-surface); border: 1px solid var(--ot-border); border-radius: 12px;
          padding: 12px; display: flex; flex-direction: column; gap: 8px; min-width: 0;
        }
        .ot-live-tile-top { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
        .ot-live-label { font-size: 12px; font-weight: 700; color: var(--ot-muted); }
        .ot-live-state { font-size: 12px; font-weight: 600; min-height: 1.4em; text-align: right; }
        .ot-live-read { display: flex; align-items: baseline; gap: 6px; min-height: 44px; }
        .ot-live-num { font-size: 38px; font-weight: 700; line-height: 1; letter-spacing: -0.03em; min-width: 3ch; }
        .ot-live-unit { font-size: 12px; color: var(--ot-muted); white-space: nowrap; }
        .ot-live-conf { margin-left: auto; display: flex; flex-direction: column; gap: 3px; align-items: flex-end; align-self: center; }
        .ot-live-conf-bar { width: 72px; height: 5px; border-radius: 999px; background: color-mix(in srgb, var(--ot-fg) 12%, transparent); overflow: hidden; }
        .ot-live-conf-bar i { display: block; height: 100%; width: 0; background: var(--ot-accent); border-radius: 999px; transition: width 400ms ease; }
        .ot-live-conf-txt { font-size: 11px; color: var(--ot-muted); white-space: nowrap; min-width: 11ch; text-align: right; }
        .ot-live-canvas { width: 100%; height: 84px; display: block; border-radius: 8px; background: var(--ot-bg); border: 1px solid var(--ot-border); }
        .ot-live-run { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
        .ot-live-count { font-size: 13px; color: var(--ot-muted); }
        .ot-live-note { margin: 0; font-size: 12px; color: var(--ot-muted); line-height: 1.5; }
        @media (max-width: 640px) {
          .ot-hero-grid, .ot-field-row, .ot-kv-list, .ot-st-physics-top, .ot-st-steps-grid, .ot-st-tune-grid { grid-template-columns: 1fr; }
          .ot-st-tiles { grid-template-columns: 1fr 1fr; }
          .ot-st-tile:last-child { grid-column: 1 / -1; }
          .ot-bed-sides { gap: 8px; }
          .ot-side-pill { padding: 8px 9px; }
          .ot-kpi-grid { grid-template-columns: 1fr 1fr; }
          .ot-score-box { flex-direction: column; flex-wrap: nowrap; align-items: flex-start; }
          .ot-score-meta { flex: 0 0 auto; width: 100%; }
          .ot-night-bar { gap: 8px; }
          .ot-date-trigger { padding: 0 10px 0 11px; font-size: 12.5px; }
          .ot-seg-inline button { padding: 0 9px; font-size: 12px; }
          .ot-cal-backdrop { background: rgba(2, 6, 23, 0.52); }
          .ot-cal-popover {
            left: 0 !important;
            right: 0 !important;
            top: auto !important;
            bottom: 0 !important;
            width: 100% !important;
            max-width: 100% !important;
            border-radius: 20px 20px 0 0;
            border-left: none;
            border-right: none;
            border-bottom: none;
            padding: 8px 14px calc(18px + env(safe-area-inset-bottom, 0px));
            animation: ot-cal-sheet-in 180ms cubic-bezier(0.16, 1, 0.3, 1);
          }
          @keyframes ot-cal-sheet-in {
            from { opacity: 0; transform: translateY(24px); }
            to { opacity: 1; transform: translateY(0); }
          }
          .ot-cal-handle { display: flex; }
          .ot-cal-grid { gap: 4px; }
          .ot-cal-day { padding: 7px 1px 6px; border-radius: 10px; }
          .ot-cal-ring-wrap, .ot-cal-ring { width: 32px; height: 32px; }
          .ot-cal-score { font-size: 10.5px; }
          .ot-cal-dur { font-size: 9px; }
          .ot-cal-sum-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
          .ot-drawer-backdrop { padding: 0; }
          .ot-drawer { width: 100%; max-width: 100%; height: 100dvh; max-height: 100dvh; border-radius: 0; border: none; }
          .ot-drawer-head { padding: calc(10px + env(safe-area-inset-top, 0px)) 14px 10px; }
          .ot-drawer-body { padding: 14px 14px calc(18px + env(safe-area-inset-bottom, 0px)); }
          .ot-live-backdrop { padding: 0; }
          .ot-hdr-actions [data-action="live-open"] .ot-live-lbl { display: none; }
          .ot-live { width: 100%; max-width: 100%; height: 100dvh; max-height: 100dvh; border-radius: 0; border: none; }
          .ot-live-head { padding: calc(10px + env(safe-area-inset-top, 0px)) 14px 10px; }
          .ot-live-body { padding: 14px 14px calc(18px + env(safe-area-inset-bottom, 0px)); }
          .ot-live-grid { grid-template-columns: 1fr; }
        }
        @media (prefers-reduced-motion: reduce) {
          .ot-cal-popover { animation: none !important; }
          .ot-live-conf-bar i { transition: none; }
        }
        .ot-report-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding: 10px 14px; border-radius: 12px; background: var(--ot-surface); border: 1px solid var(--ot-border); font-size: 13px; font-weight: 600; }
        ${SUPPORT_REPORT_CSS}
      </style>
      <div id="ot-card-root"></div>
      <${OT_BRAND.wizardTag}></${OT_BRAND.wizardTag}>
      `;
      const wiz = this.shadowRoot.querySelector(OT_BRAND.wizardTag);
      if (wiz) {
        wiz.hass = this._hass;
        wiz.addEventListener("mat-onboarded", () => this._fetchData(true));
        wiz.addEventListener("open-importer", (ev) => {
          if (ev.detail?.mac) this._selectedMac = normalizeMac(ev.detail.mac);
          this._openDrawer("import", "ha");
        });
      }
    }

    const wiz = this.shadowRoot.querySelector(OT_BRAND.wizardTag);
    if (wiz) wiz.hass = this._hass;
    const cardRoot = this.shadowRoot.querySelector("#ot-card-root");
    if (!cardRoot) return;
    cardRoot.innerHTML = `
      <div class="ot-card">
        ${this._renderHeader(dev, beds)}
        ${mainBody}
      </div>
      ${this._renderWeekCalendar()}
      ${this._renderDrawer()}
      ${this._renderStudio()}
      ${this._renderLive()}
    `;
    this._bindEvents(cardRoot);
    if (this._studioOpen) {
      this._scheduleCalibPaint();
    }
    if (this._liveOpen) {
      this._liveColors = null;
      this._scheduleLivePaint();
    }
  }
}

export class OpenThingsSleepCardEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this._hass = null;
  }

  setConfig(config) {
    this._config = { ...(config || {}) };
    this._render();
  }

  set hass(val) {
    this._hass = val;
  }

  _update(key, value) {
    const next = { ...this._config, [key]: value };
    if (value === "" || value === undefined) delete next[key];
    this._config = next;
    this.dispatchEvent(
      new CustomEvent("config-changed", { detail: { config: next }, bubbles: true, composed: true })
    );
  }

  _render() {
    if (!this.shadowRoot) return;
    this.shadowRoot.innerHTML = `
      <style>
        .ed { display: flex; flex-direction: column; gap: 12px; padding: 8px 0; font-family: inherit; }
        label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; font-weight: 600; }
        input, select { padding: 8px; border-radius: 6px; border: 1px solid var(--divider-color, #cbd5e1); background: var(--card-background-color, #fff); color: inherit; }
        .row { display: flex; flex-direction: row; align-items: center; gap: 8px; }
      </style>
      <div class="ed">
        <label>Card Title Override<input id="ed-title" value="${esc(this._config.title || "")}" placeholder="Sleep Insights" /></label>
        <label>Target Mat MAC (optional)<input id="ed-mac" value="${esc(this._config.mac || "")}" placeholder="aa:bb:cc:dd:ee:ff" /></label>
        <label>Target Bed ID (optional)<input id="ed-bed" value="${esc(this._config.bed_id || "")}" placeholder="master_bed" /></label>
        <label>Linked Selector Helper (optional)<input id="ed-sync-sel" value="${esc(this._config.sync_select_entity || "")}" placeholder="input_select.sleep_dashboard_person" /></label>
        <label>Calendar Week Starts On
          <select id="ed-week-start">
            <option value="" ${!this._config.week_start ? "selected" : ""}>Use OpenThings setting (default Monday)</option>
            <option value="monday" ${this._config.week_start === "monday" ? "selected" : ""}>Monday</option>
            <option value="sunday" ${this._config.week_start === "sunday" ? "selected" : ""}>Sunday</option>
          </select>
        </label>
        <label class="row"><input id="ed-hdr" type="checkbox" ${this._config.show_header !== false ? "checked" : ""} /> Show Header & Add/Import Actions</label>
      </div>
    `;
    this.shadowRoot.querySelector("#ed-title")?.addEventListener("input", (e) => this._update("title", e.target.value));
    this.shadowRoot.querySelector("#ed-mac")?.addEventListener("input", (e) => this._update("mac", e.target.value.trim()));
    this.shadowRoot.querySelector("#ed-bed")?.addEventListener("input", (e) => this._update("bed_id", e.target.value.trim()));
    this.shadowRoot.querySelector("#ed-sync-sel")?.addEventListener("input", (e) => this._update("sync_select_entity", e.target.value.trim()));
    this.shadowRoot.querySelector("#ed-week-start")?.addEventListener("change", (e) => this._update("week_start", e.target.value));
    this.shadowRoot.querySelector("#ed-hdr")?.addEventListener("change", (e) => this._update("show_header", Boolean(e.target.checked)));
  }
}

if (!customElements.get(OT_BRAND.cardTag)) {
  customElements.define(OT_BRAND.cardTag, OpenThingsSleepCard);
}
if (!customElements.get(OT_BRAND.editorTag)) {
  customElements.define(OT_BRAND.editorTag, OpenThingsSleepCardEditor);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === OT_BRAND.cardTag)) {
  window.customCards.push({
    type: OT_BRAND.cardTag,
    name: `${OT_BRAND.brandName} Sleep Card`,
    description: "Local sleep insights, multi-bed King Left/Right view, BLE setup wizard, and Withings statistics importer.",
    preview: true,
  });
}
