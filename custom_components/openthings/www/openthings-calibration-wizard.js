// Guided bed calibration: one instruction at a time, for someone lying in bed with a phone.
// The hub runs the session; this element only draws the state it is sent and sends actions back,
// so closing it (or opening it on a second phone) never stops or changes anything by itself.
import { OT_BRAND } from "./openthings-brand.js?v=0.13.5";

const TAG = OT_BRAND.calibrationTag;
const MIN_FIRMWARE = 125;
const RUNNING = new Set(["connecting", "ready", "move", "hold", "failed_step", "analysing", "checking"]);
const SOUND_KEY = "openthings_calib_sound";
const PLACEMENT_KEY = "openthings_calib_placement";
const ACTIVE_KEY = "openthings_calib_active";
const PLACEMENTS = [
  ["mattress", "Under the mattress"],
  ["topper", "Under a topper"],
  ["other", "Somewhere else"],
];
const RING_R = 42;
const RING_C = 2 * Math.PI * RING_R;

const esc = (v) =>
  String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");

const readStore = (key) => {
  try {
    return window.localStorage?.getItem(key) || "";
  } catch (_e) {
    return "";
  }
};
const writeStore = (key, value) => {
  try {
    window.localStorage?.setItem(key, value);
  } catch (_e) {
    // storage is optional
  }
};

/** True when this phone last saw a calibration running, so the card can reopen it. */
export const calibrationWasRunning = () => readStore(ACTIVE_KEY) === "1";

const ICONS = {
  close: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  soundOn: '<path d="M11 5 6 9H3v6h3l5 4z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M19 5a10 10 0 0 1 0 14"/>',
  soundOff: '<path d="M11 5 6 9H3v6h3l5 4z"/><path d="m16 9 6 6"/><path d="m22 9-6 6"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  warn: '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
};
const icon = (name, size = 22) =>
  `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;

const list = (names) => (names.length < 3 ? names.join(" and ") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);

const btn = (act, label, kind = "soft", extra = "") => `<button type="button" class="cw-btn cw-${kind}" data-act="${act}" ${extra}>${label}</button>`;

export class OpenThingsCalibrationWizard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._open = false;
    // The card supplies the mats of this bed and can refresh them: { mats(), refresh(), openFirmware(), isAdmin() }.
    this.context = null;
    this._mac = "";
    this._state = null;
    this._subToken = 0;
    this._unsub = null;
    this._error = null; // { code, message } from a failed start or action
    this._sent = new Map(); // actions already sent for the current screen -> which request holds it
    this._ticket = 0;
    this._pushes = 0; // states the subscription has delivered
    this._conn = null;
    this._lost = false; // the connection to Home Assistant is gone: nothing on screen can be trusted
    this._lostRunning = false;
    this._retry = null;
    this._scrollKey = "";
    this._part = null; // chosen part on the intro: "solo:<mac>" | "together"
    this._placement = readStore(PLACEMENT_KEY) || "mattress";
    this._sound = readStore(SOUND_KEY) !== "off";
    this._confirm = ""; // action waiting for its second tap
    this._cue = null; // position the chime already announced
    this._shell = "";
    this._audio = null;
    this._lock = null;
    this._locking = false;
    this._blockedTimer = null;
    this._onVisible = () => {
      if (document.visibilityState === "visible") this._syncWakeLock();
    };
    this._onLost = () => this._connectionLost();
    this._onReady = () => {
      if (this._open && this._lost) this._resubscribe();
    };
  }

  set hass(value) {
    this._hass = value;
    if (this._open) this._watchConnection();
  }

  get isOpen() {
    return this._open;
  }

  /** `restore` is the card bringing back a session by itself: if there is none, nothing is shown. */
  open({ mac = "", restore = false } = {}) {
    this._mac = mac || this._mac;
    if (this._open) {
      this._render();
      return;
    }
    this._open = true;
    this._restore = restore;
    this._error = null;
    this._confirm = "";
    this._cue = null;
    this._shell = "";
    this._state = null;
    this._part = null;
    this._unlockAudio();
    document.addEventListener("visibilitychange", this._onVisible);
    this._lost = false;
    this._conn = null;
    this._watchConnection();
    this._subscribe();
    if (this._conn?.connected === false) this._connectionLost();
    this._render();
  }

  close() {
    if (!this._open) return;
    this._open = false;
    this._subToken += 1;
    this._unsubscribe();
    this._unwatchConnection();
    this._stopRetry();
    this._lost = false;
    document.removeEventListener?.("visibilitychange", this._onVisible);
    this._stopBlockedTimer();
    this._releaseWakeLock();
    this._audio?.close?.()?.catch?.(() => {});
    this._audio = null;
    this._render();
  }

  disconnectedCallback() {
    this.close();
  }

  // ---- Connection ------------------------------------------------------------------------------

  _watchConnection() {
    const conn = this._hass?.connection || null;
    if (conn === this._conn) return;
    const replaced = Boolean(this._conn);
    this._unwatchConnection();
    this._conn = conn;
    conn?.addEventListener?.("disconnected", this._onLost);
    conn?.addEventListener?.("ready", this._onReady);
    if (replaced) {
      this._unsubscribe();
      this._connectionLost();
    }
    // A connection that is already up has fired "ready" before we listened, also after a moment with none.
    if (this._lost && conn && conn.connected !== false) this._resubscribe();
  }

  _unwatchConnection() {
    this._conn?.removeEventListener?.("disconnected", this._onLost);
    this._conn?.removeEventListener?.("ready", this._onReady);
    this._conn = null;
  }

  /** The hub may move on or end while we cannot hear it, so no instruction or button stays up. */
  _connectionLost() {
    if (!this._open) return;
    if (!this._lost) this._lostRunning = this._wantsLock();
    this._lost = true;
    // The subscription died with the socket; answers still in flight belong to the old screen.
    this._subToken += 1;
    this._unsub = null;
    this._stopRetry();
    this._state = null;
    this._sent.clear();
    this._confirm = "";
    this._error = null;
    this._render();
  }

  _resubscribe() {
    this._stopRetry();
    this._unsubscribe();
    this._subscribe();
  }

  _stopRetry() {
    if (this._retry) window.clearTimeout(this._retry);
    this._retry = null;
  }

  // ---- Session state ---------------------------------------------------------------------------

  async _subscribe() {
    const token = ++this._subToken;
    const connection = this._hass?.connection;
    if (!connection?.subscribeMessage) return;
    try {
      // While idle the hub describes the bed this mat is on; a running session is sent to everyone.
      // This screen resubscribes itself after a reconnect, so it never draws from a replayed one.
      const unsub = connection.subscribeMessage(
        (ev) => this._onEvent(token, ev),
        { type: `${OT_BRAND.wsPrefix}/calibration_session_subscribe`, ...(this._mac ? { mac: this._mac } : {}) },
        { resubscribe: false }
      );
      this._unsub = unsub;
      await unsub;
    } catch (err) {
      if (token !== this._subToken) return;
      if (this._lost) {
        // Home Assistant is back but OpenThings may still be starting.
        this._retry = window.setTimeout(() => this._resubscribe(), 3000);
        return;
      }
      this._error = { code: err?.code || "", message: err?.message || "Could not reach the hub." };
      this._render();
    }
  }

  _unsubscribe() {
    const unsub = this._unsub;
    this._unsub = null;
    if (!unsub) return;
    Promise.resolve(unsub)
      .then((fn) => (typeof fn === "function" ? fn() : undefined))
      .catch(() => {});
  }

  _onEvent(token, ev) {
    if (token !== this._subToken) return;
    if (ev?.event === "ended") {
      // The integration was unloaded or reloaded: nothing on screen is true any more.
      this._subToken += 1;
      this._unsubscribe();
      this._state = null;
      this._restore = false;
      this._lost = false;
      this._sent.clear();
      this._error = { code: "ended", message: "OpenThings was restarted, so this screen stopped. Close it and open it again." };
      writeStore(ACTIVE_KEY, "");
      this._releaseWakeLock();
      this._render();
      return;
    }
    if (!ev?.state) return;
    this._pushes += 1;
    this._lost = false;
    this._applyState(ev.state);
  }

  _applyState(state) {
    const prev = this._state;
    // An answer that is older than what is on screen (another session or an earlier step) is ignored.
    if (prev?.started_at && state.started_at && state.started_at < prev.started_at) return;
    if (prev?.session_id && prev.session_id === state.session_id && state.rev < prev.rev) return;
    if (this._restore && state.phase === "idle") {
      writeStore(ACTIVE_KEY, "");
      this.close();
      return;
    }
    this._restore = false;
    // Both sleepers run the same check step one after the other, so who acts is part of the key.
    const key = (s) => `${s?.session_id}|${s?.rev}|${s?.phase}|${s?.step?.id}|${s?.step?.who}|${s?.apply?.state}`;
    if (key(prev) !== key(state)) {
      this._sent.clear();
      this._confirm = "";
      this._error = null;
    }
    // Someone got up since the start was refused.
    if (this._error?.code === "bed_occupied" && state.phase === "idle" && !state.mats?.some((m) => m.in_bed)) this._error = null;
    this._state = state;
    writeStore(ACTIVE_KEY, RUNNING.has(state.phase) || state.phase === "result" ? "1" : "");
    this._announce(prev === null);
    this._syncWakeLock();
    this._render();
  }

  // ---- Sound, vibration, screen on --------------------------------------------------------------

  _unlockAudio() {
    if (this._audio) {
      this._audio.resume?.();
      return;
    }
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    try {
      this._audio = new Ctx();
      this._audio.resume?.();
    } catch (_e) {
      this._audio = null;
    }
  }

  _chime(high) {
    const ctx = this._audio;
    if (!this._sound || !ctx) return;
    const at = ctx.currentTime;
    for (const [i, freq] of (high ? [660, 990] : [880, 660]).entries()) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      const t = at + i * 0.18;
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, t);
      gain.gain.exponentialRampToValueAtTime(0.25, t + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.35);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(t);
      osc.stop(t + 0.4);
    }
  }

  /** Chimes and buzzes once for every new instruction. The first state after opening is silent. */
  _announce(first) {
    const s = this._state;
    let cue = s.phase;
    if (s.phase === "move" || s.phase === "hold") cue = `step:${s.step?.id}`;
    else if (s.phase === "failed_step") cue = `failed:${s.step?.id}`;
    else if (s.phase === "checking") cue = `check:${s.step?.id}:${s.step?.who}`;
    const changed = this._cue !== cue;
    this._cue = cue;
    if (!changed || first || !(RUNNING.has(s.phase) || s.phase === "done" || s.phase === "result")) return;
    this._chime(s.phase === "done" || s.phase === "result");
    window.navigator?.vibrate?.(s.phase === "failed_step" ? [200, 100, 200] : [200]);
  }

  _wantsLock() {
    if (this._lost) return this._open && this._lostRunning;
    const phase = this._state?.phase;
    return this._open && (RUNNING.has(phase) || phase === "result");
  }

  async _syncWakeLock() {
    if (!this._wantsLock()) {
      this._releaseWakeLock();
      return;
    }
    const api = window.navigator?.wakeLock;
    if (!api || this._locking || (this._lock && !this._lock.released)) return;
    this._locking = true;
    try {
      const lock = await api.request("screen");
      // The session may have ended, or the screen closed, while the request was pending.
      if (this._wantsLock()) this._lock = lock;
      else lock.release?.()?.catch?.(() => {});
    } catch (_e) {
      // refused (low battery, hidden page): the screen may dim, nothing else changes
    } finally {
      this._locking = false;
    }
  }

  _releaseWakeLock() {
    const lock = this._lock;
    this._lock = null;
    lock?.release?.()?.catch?.(() => {});
  }

  // ---- Actions -----------------------------------------------------------------------------------

  _mats() {
    const fromCard = this.context?.mats?.() || [];
    const fromState = this._state?.mats || [];
    if (this._state && this._state.phase !== "idle") {
      // A running session says who is in it; this phone's card may be showing another bed.
      return (fromState.length ? fromState : this._state.people || []).map((m) => {
        const card = fromCard.find((c) => c.mac === m.mac);
        return { ...m, firmware: card?.firmware ?? null, online: m.link !== "lost" };
      });
    }
    if (!fromCard.length) {
      return fromState.map((m) => ({ ...m, firmware: null, online: m.link !== "lost" }));
    }
    return fromCard.map((mat) => {
      const live = fromState.find((m) => m.mac === mat.mac);
      return live ? { ...mat, ...live, name: mat.name, firmware: mat.firmware, online: mat.online, in_bed: live.in_bed ?? mat.in_bed } : mat;
    });
  }

  _name(mac) {
    return this._mats().find((m) => m.mac === mac)?.name || this._state?.people?.find((p) => p.mac === mac)?.name || "Sleeper";
  }

  _parts(mats) {
    const done = this._state?.parts_done || {};
    const solo = mats.map((m) => ({
      key: `solo:${m.mac}`,
      part: "solo",
      mac: m.mac,
      label: mats.length > 1 ? `${m.name} alone` : "You, alone in bed",
      done: Boolean(done.solo?.includes(m.mac)),
      locked: false,
    }));
    if (mats.length < 2) return solo;
    return [
      ...solo,
      { key: "together", part: "together", mac: "", label: "Both together", done: Boolean(done.together), locked: solo.some((p) => !p.done) },
    ];
  }

  _chosenPart(parts) {
    const picked = parts.find((p) => p.key === this._part && !p.locked);
    if (picked) return picked;
    const open = parts.filter((p) => !p.done && !p.locked);
    return open.find((p) => p.mac === this._mac) || open[0] || parts.find((p) => p.mac === this._mac) || parts[0];
  }

  _problem(mats) {
    if (this.context?.isAdmin?.() === false) {
      return { title: "Ask an administrator", text: "Only a Home Assistant administrator can calibrate the bed.", action: null };
    }
    const old = mats.filter((m) => m.firmware !== null && m.firmware !== undefined && m.firmware < MIN_FIRMWARE);
    const code = this._error?.code;
    if (old.length || code === "firmware_upgrade_required") {
      return {
        title: "Update the mat first",
        text: old.length
          ? `${old.length > 1 ? "Both mats need" : `${old[0].name}'s mat needs`} firmware ${MIN_FIRMWARE} or newer.`
          : this._error.message,
        action: btn("firmware", "Open firmware settings", "primary", `data-value="${esc(old[0]?.mac || this._mac)}"`),
      };
    }
    const offline = mats.filter((m) => m.online === false);
    if (offline.length || code === "mat_offline") {
      return {
        title: "A mat is not reporting",
        text: `Check that ${offline.length ? list(offline.map((m) => `${m.name}'s mat`)) : "the mat"} is plugged in and on Wi-Fi.`,
        action: btn("check", "Check again", "primary"),
      };
    }
    const inBed = mats.filter((m) => m.in_bed);
    if (inBed.length || code === "bed_occupied") {
      return {
        title: "Get out of bed first",
        text: inBed.length ? `${list(inBed.map((m) => m.name))} ${inBed.length > 1 ? "are" : "is"} still in bed. The first step needs an empty bed.` : "The first step needs an empty bed.",
        action: btn("check", "Check again", "primary"),
      };
    }
    return null;
  }

  async _call(msg, lockKey) {
    if (this._sent.has(lockKey) || !this._hass || this._lost) return;
    const ticket = ++this._ticket;
    this._sent.set(lockKey, ticket);
    this._error = null;
    this._render();
    const token = this._subToken;
    const pushes = this._pushes;
    try {
      const res = await this._hass.callWS(msg);
      // Anything the subscription has said since is newer than this answer.
      if (token !== this._subToken || pushes !== this._pushes) return;
      const next = res?.state || (res?.phase ? res : null);
      if (next) this._applyState(next);
    } catch (err) {
      // A late refusal says nothing about a screen that has moved on: its locks belong to what is
      // shown now.
      if (token !== this._subToken || this._sent.get(lockKey) !== ticket) return;
      this._sent.delete(lockKey);
      // Someone else moved it on ("stale") or started it: the subscription shows the newest state.
      if (err?.code !== "already_running" && err?.code !== "stale") {
        this._error = { code: err?.code || "", message: err?.message || "That did not work. Try again." };
      }
      this._render();
    }
  }

  start(chosen = null) {
    const mats = this._mats();
    if (this._problem(mats)) return Promise.resolve();
    const part = chosen || this._chosenPart(this._parts(mats));
    if (!part) return Promise.resolve();
    writeStore(PLACEMENT_KEY, this._placement);
    return this._call(
      { type: `${OT_BRAND.wsPrefix}/calibration_session_start`, part: part.part, mac: part.mac || mats[0].mac, placement: this._placement },
      "start"
    );
  }

  action(name, extra = {}, lockKey = name) {
    const msg = { type: `${OT_BRAND.wsPrefix}/calibration_session_action`, action: name, ...extra };
    // Reset is sent while idle, so it has to say which bed. Everything else names the screen it was
    // tapped on, so a second phone cannot act on something it was not showing.
    if (name === "reset") msg.mac = this._mac || this._mats()[0]?.mac;
    else Object.assign(msg, { session_id: this._state?.session_id, rev: this._state?.rev });
    return this._call(msg, lockKey);
  }

  async onAct(act, value = "") {
    this._unlockAudio();
    if ((act === "cancel" || act === "reset") && this._confirm !== act) {
      this._confirm = act;
      this._render();
      return;
    }
    this._confirm = "";
    switch (act) {
      case "close":
        this.close();
        break;
      case "sound":
        this._sound = !this._sound;
        writeStore(SOUND_KEY, this._sound ? "on" : "off");
        this._render();
        break;
      case "placement":
        this._placement = value;
        this._render();
        break;
      case "part":
        this._part = value;
        this._render();
        break;
      case "check":
        this._error = null;
        await this.context?.refresh?.();
        this._render();
        break;
      case "firmware":
        this.close();
        await this.context?.openFirmware?.(value);
        break;
      case "start":
        await this.start();
        break;
      case "nights":
        await this.start({ part: "nights" });
        break;
      case "choose":
        // The two answers at the very end of the last check; "stay" is still allowed after "out".
        await this.action("finish", { value }, `finish:${value}`);
        break;
      case "finish": {
        // Puts the finished session away, so the next opening starts fresh.
        const sent = this.action("discard");
        this.close();
        await sent;
        break;
      }
      default:
        await this.action(act);
    }
  }

  // ---- Screens -----------------------------------------------------------------------------------

  _view() {
    const s = this._state;
    if (this._lost) return "lost";
    if (!s) return "loading";
    return s.phase === "idle" ? "intro" : s.phase;
  }

  _reducedMotion() {
    return Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
  }

  _spinner(text) {
    return `<div class="cw-center">
      <div class="cw-spinner ${this._reducedMotion() ? "" : "cw-spin"}" aria-hidden="true"></div>
      <p class="cw-status" role="status">${esc(text)}</p>
    </div>`;
  }

  _confirmLabel(act, label) {
    return this._confirm === act ? "Tap again to confirm" : label;
  }

  _stopButton(label = "Stop calibration") {
    return btn("cancel", this._confirmLabel("cancel", label), "quiet", this._sent.has("cancel") ? "disabled" : "");
  }

  _actionButton(act, label, kind) {
    return btn(act, label, kind, this._sent.has(act) ? "disabled" : "");
  }

  _intro() {
    const mats = this._mats();
    if (!mats.length) return { body: this._spinner("Reading your mats"), foot: "" };
    const problem = this._problem(mats);
    if (problem) {
      return {
        title: "Not possible yet",
        body: `<div class="cw-center"><div class="cw-badge cw-warn-badge">${icon("warn", 34)}</div><h2>${esc(problem.title)}</h2><p>${esc(problem.text)}</p></div>`,
        foot: (problem.action || "") + btn("close", "Close", "quiet"),
      };
    }
    const s = this._state;
    const parts = this._parts(mats);
    const chosen = this._chosenPart(parts);
    const two = mats.length > 1;
    const taught = !!(s.nights?.ready || s.nights?.in_use);
    // The hub words why, per mat.
    const notes = Object.values(s.needs_recalibration || {});
    const calibrated = s.calibrated_at
      ? `<div class="cw-row cw-between"><span class="cw-muted">Calibrated ${esc(new Date(s.calibrated_at * 1000).toLocaleDateString([], { day: "numeric", month: "short" }))}</span>
           ${btn("reset", this._confirmLabel("reset", "Use factory settings"), "quiet cw-small", this._sent.has("reset") ? "disabled" : "")}</div>`
      : "";
    return {
      body: `
        <p class="cw-lead">Teaches the ${two ? "mats" : "mat"} where you lie, so ${two ? "they notice" : "it notices"} sooner when you get up.${taught ? "" : " You just follow the instructions."}</p>
        ${notes.map((text) => `<p class="cw-note">${esc(text)}</p>`).join("")}
        ${this._nights(s)}
        <p class="cw-muted">${taught ? "Or by hand: three" : two ? "Three" : "About 6 minutes."}${two ? " parts of about 7 minutes each. You can do them on different days." : ""} Start with the bed empty.</p>
        <fieldset><legend>Where is the mat?</legend>
          <div class="cw-choices">${PLACEMENTS.map(
            ([key, label]) => `<button type="button" class="cw-choice" data-act="placement" data-value="${key}" aria-pressed="${this._placement === key}">${label}</button>`
          ).join("")}</div>
        </fieldset>
        ${
          two
            ? `<fieldset><legend>Which part now?</legend><div class="cw-choices">${parts
                .map(
                  (p) => `<button type="button" class="cw-choice cw-part" data-act="part" data-value="${esc(p.key)}" aria-pressed="${chosen.key === p.key}" ${p.locked ? "disabled" : ""}>
                    <span>${esc(p.label)}</span><small>${p.done ? "Done" : p.locked ? "After both solo parts" : "Not done yet"}</small></button>`
                )
                .join("")}</div></fieldset>`
            : ""
        }
        ${calibrated}
        ${this._error ? `<p class="cw-note cw-bad" role="alert">${esc(this._error.message)}</p>` : ""}`,
      foot: btn("start", taught ? "Start by hand" : "Start", taught ? "soft" : "primary", this._sent.has("start") ? "disabled" : ""),
    };
  }

  /** Minutes someone was shown in bed by mistake: with the settings now, and with new ones. */
  _mistakes(before, after) {
    return `<div class="cw-compare num">
        <div><small>Current settings</small><strong>${Number(before) || 0} min</strong></div>
        <div><small>New settings</small><strong class="cw-good">${Number(after) || 0} min</strong></div>
      </div>`;
  }

  /** What the stored nights taught this bed. The guided parts below stay for everyone it does not suit. */
  _nights(s) {
    const n = s.nights;
    if (!n) return "";
    if (n.in_use && !n.ready) return `<p class="cw-note">Learned from your nights, and checked again after every night.</p>`;
    if (!n.ready) {
      return `<p class="cw-note num">${
        n.nights < n.nights_needed
          ? `Your nights can do this for you: ${Number(n.nights)} of ${Number(n.nights_needed)} nights so far.`
          : "Your nights have not shown better settings yet."
      }</p>`;
    }
    return `<section class="cw-card"><h3>Your nights already did the work</h3>
        <p class="num">Learned from ${Number(n.nights)} nights. Nobody has to lie down for it.</p>
        ${this._mistakes(n.wrong_before, n.wrong_after)}
        <p class="cw-muted">Shown in bed by mistake, counted on nights it had not learned from.</p>
        ${btn("nights", "Use what they taught", "primary", this._sent.has("start") ? "disabled" : "")}
      </section>`;
  }

  _nightsRows(mats) {
    return (mats || [])
      .map((m) => {
        const better = Number(m.wrong_after) < Number(m.wrong_before);
        return `<section class="cw-card"><h3>${esc(m.name)}</h3>${
          better
            ? `${this._mistakes(m.wrong_before, m.wrong_after)}<p class="cw-muted num">Clearly better on ${Number(m.better_nights)} of ${Number(m.nights)} nights, worse on none.</p>`
            : `<p class="cw-muted">Stays as it is.</p>`
        }</section>`;
      })
      .join("");
  }

  _dots(s) {
    const steps = s.steps || [];
    if (!steps.length) return "";
    const active = s.step ? s.step.index : steps.findIndex((x) => x.state === "active");
    const at = s.step ? Math.min(steps.length, (s.step.index ?? 0) + 1) : active + 1;
    return `<div class="cw-dots" role="img" aria-label="Step ${at} of ${steps.length}">${steps
      .map((x) => `<i class="cw-dot cw-dot-${esc(x.state)}"></i>`)
      .join("")}</div>`;
  }

  /** Top view of the bed: where everyone is for this step. */
  _bed(s, mats) {
    const two = mats.length > 1;
    const sorted = [...mats].sort((a, b) => (a.side === "right") - (b.side === "right"));
    const id = s.step?.id || "";
    const who = s.step?.who || [];
    const movers = who.length === 1 ? who[0] : id.startsWith("second") ? sorted[1]?.mac : sorted[0]?.mac;
    const solo = !/^(both|first|second|check)/.test(id);
    const people = [];
    sorted.forEach((m, i) => {
      const home = two ? [95, 165][i] : 130;
      const outer = two ? [68, 192][i] : 88;
      const inner = two ? [116, 144][i] : 130;
      const outside = two ? [24, 236][i] : 232;
      const mine = who.includes(m.mac) || (!who.length && i === 0);
      let spot = null;
      if (solo) {
        if (!mine || id === "empty") return;
        spot = { normal: { x: home }, edge: { x: outer }, middle: { x: inner }, sitting: { x: home, sit: true }, out: { x: outside, out: true } }[id] || { x: home };
      } else if (id === "both_out" || id === "check_wait") {
        spot = { x: outside, out: true };
      } else if (id === "both_close") {
        spot = { x: two ? [112, 148][i] : home };
      } else if (id === "first_out" || id === "second_out" || id === "check_out") {
        spot = m.mac === movers ? { x: outside, out: true } : { x: 130 };
      } else {
        spot = { x: home };
      }
      people.push({ ...spot, i, name: m.name });
    });
    const figure = (p) => {
      const body = p.sit
        ? `<circle cx="${p.x}" cy="92" r="15"/><rect x="${p.x - 20}" y="106" width="40" height="44" rx="18"/>`
        : `<circle cx="${p.x}" cy="46" r="14"/><rect x="${p.x - 17}" y="63" width="34" height="112" rx="17"/>`;
      return `<g class="cw-person cw-p${p.i} ${p.out ? "cw-out" : ""}">${body}</g>`;
    };
    const mat = (x) => `<rect class="cw-mat" x="${x - 26}" y="78" width="52" height="24" rx="6"/>`;
    const width = two ? [50, 160] : [72, 116];
    const legend = sorted
      .map((m, i) => ({ m, i, p: people.find((x) => x.i === i) }))
      .map(({ m, i, p }) => {
        const where = !p ? "not in bed" : p.out ? "out of bed" : p.sit ? "sitting up" : "";
        return `<span class="cw-key"><i class="cw-p${i}"></i>${esc(m.name)}${where ? `<small>${where}</small>` : ""}</span>`;
      })
      .join("");
    return `<div class="cw-bedwrap">
      <svg class="cw-bed" viewBox="0 0 260 196" role="img" aria-label="${esc(
        people.length ? people.map((p) => `${p.name} ${p.out ? "out of bed" : p.sit ? "sitting up" : "lying in bed"}`).join(", ") : "Empty bed"
      )}">
        <rect class="cw-frame" x="${width[0]}" y="8" width="${width[1]}" height="180" rx="16"/>
        ${(two ? [95, 165] : [130]).map((x) => `<rect class="cw-pillow" x="${x - 28}" y="16" width="56" height="24" rx="9"/>${mat(x)}`).join("")}
        ${people.map(figure).join("")}
      </svg>
      <div class="cw-legend">${legend}</div>
    </div>`;
  }

  _ringNumbers(s) {
    const counting = s.phase === "hold" || s.step?.id === "check_wait";
    const left = Math.max(0, Math.round(Number(s.step?.seconds_left) || 0));
    const hold = Number(s.step?.hold_s) || 0;
    const done = counting && hold ? Math.min(1, Math.max(0, 1 - left / hold)) : 0;
    const clock = left < 100 ? String(left) : `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
    return { text: counting ? clock : "...", offset: (RING_C * (1 - done)).toFixed(1), label: counting ? `${left} seconds left` : "Waiting" };
  }

  _ring(s, pulse) {
    const ring = this._ringNumbers(s);
    return `<div class="cw-ring ${pulse && !this._reducedMotion() ? "cw-pulse" : ""}" data-live="ring" role="timer" aria-label="${ring.label}">
            <svg viewBox="0 0 100 100" aria-hidden="true">
              <circle class="cw-ring-bg" cx="50" cy="50" r="${RING_R}"/>
              <circle class="cw-ring-fg" data-live="arc" cx="50" cy="50" r="${RING_R}" stroke-dasharray="${RING_C.toFixed(1)}" stroke-dashoffset="${ring.offset}"/>
            </svg>
            <span class="num" data-live="secs">${ring.text}</span>
          </div>`;
  }

  _statusText(s) {
    const lost = (s.mats || []).filter((m) => m.link === "lost");
    if (lost.length) return { tone: "bad", text: `Lost the signal from ${list(lost.map((m) => `${this._name(m.mac)}'s mat`))}. Waiting for it.` };
    const step = s.step || {};
    if (step.id === "check_end") {
      return { tone: step.quality === "good" ? "good" : "wait", text: step.hint || "" };
    }
    if (step.id === "check_wait") {
      return step.quality === "good"
        ? { tone: "good", text: step.hint || "The bed is empty. Stay out until the time is up." }
        : { tone: "wait", text: step.hint || "Everyone out of bed, please." };
    }
    if (step.quality === "good") return { tone: "good", text: "Good, hold still" };
    if (step.quality === "poor") return { tone: "bad", text: step.hint || "Not quite there yet" };
    const waiting = s.phase === "hold" ? "Hold still" : step.id === "check_out" ? "Timing how fast the mat notices" : "Get into place. It starts by itself.";
    return { tone: "wait", text: step.hint || waiting };
  }

  _stepScreen(s) {
    const mats = this._mats();
    const step = s.step || {};
    const names = (step.who || []).map((m) => this._name(m));
    const status = this._statusText(s);
    return {
      body: `
        ${this._dots(s)}
        <div aria-live="polite">
          ${names.length && mats.length > 1 ? `<div class="cw-who">${esc(list(names))}</div>` : ""}
          <h2 class="cw-do">${esc(step.title)}</h2>
          <p class="cw-how">${esc(step.instruction)}</p>
        </div>
        ${this._bed(s, mats)}
        <div class="cw-live">
          ${this._ring(s, s.phase === "move")}
          <p class="cw-status cw-${status.tone}" data-live="status" role="status">${esc(status.text)}</p>
        </div>`,
      foot: this._stopButton(),
    };
  }

  _skipButton(s, label) {
    return s.step?.can_skip === false ? "" : this._actionButton("skip", label, "soft");
  }

  /** The last word before presence comes back: has everyone got out, or are they staying? */
  _endScreen(s) {
    const step = s.step;
    const one = this._mats().length < 2;
    const label = { out: one ? "I am out of bed" : "We are both out of bed", stay: one ? "I stay in bed" : "We stay in bed" };
    const status = this._statusText(s);
    const choices = ["out", "stay"]
      .map((value) => {
        const off = step.chosen === value || this._sent.has(`finish:${value}`) ? "disabled" : "";
        return btn("choose", label[value], `big cw-${step.chosen === value ? "primary" : "soft"}`, `data-value="${value}" aria-pressed="${step.chosen === value}" ${off}`);
      })
      .join("");
    return {
      body: `
        <div aria-live="polite">
          <div class="cw-who">Last check</div>
          <h2 class="cw-do">${esc(step.title)}</h2>
          <p class="cw-how">${esc(step.instruction)}</p>
        </div>
        <div class="cw-check">${this._checkRows(s.check)}</div>
        <p class="cw-status cw-center-text cw-${status.tone}" data-live="status" role="status">${esc(status.text)}</p>`,
      foot: choices + this._stopButton(),
    };
  }

  _checkScreen(s) {
    if (s.step?.id === "check_end") return this._endScreen(s);
    const mats = this._mats();
    const step = s.step || {};
    const names = (step.who || []).map((m) => this._name(m));
    const status = this._statusText(s);
    const settling = step.id === "check_wait";
    return {
      body: `
        <div aria-live="polite">
          <div class="cw-who">${esc(names.length ? `Last check: ${list(names)}` : "Last check")}</div>
          <h2 class="cw-do">${esc(step.title || "Finishing")}</h2>
          <p class="cw-how">${esc(step.instruction)}</p>
        </div>
        ${step.id ? this._bed(s, mats) : ""}
        ${
          settling
            ? `<div class="cw-live">${this._ring(s, false)}<p class="cw-status cw-${status.tone}" data-live="status" role="status">${esc(status.text)}</p></div>`
            : `<p class="cw-status cw-center-text cw-${status.tone}" data-live="status" role="status">${esc(status.text)}</p>
        <div class="cw-check">${this._checkRows(s.check)}</div>`
        }`,
      foot: this._skipButton(s, settling ? "Skip the wait" : "Skip this check") + this._stopButton(),
    };
  }

  _checkRows(rows) {
    return `<ul class="cw-list">${(rows || [])
      .map((c) => {
        const n = c.seconds === null || c.seconds === undefined ? null : Math.round(c.seconds);
        const seconds = n === null ? "" : `${n} ${n === 1 ? "second" : "seconds"}`;
        const text = c.state === "passed" ? `Noticed in ${seconds}` : c.state === "failed" ? (seconds ? `Too slow: ${seconds}` : "Not noticed") : "Not checked yet";
        const tone = c.state === "passed" ? "good" : c.state === "failed" ? "bad" : "wait";
        return `<li><span>${esc(c.name || this._name(c.mac))}</span><strong class="cw-${tone} num">${esc(text)}</strong></li>`;
      })
      .join("")}</ul>`;
  }

  // Shown while nothing has been applied, so the second column is only what could be.
  _resultRows(mats) {
    return (mats || [])
      .map((m) => {
        const checked = Number(m.checked) || 0;
        const score = checked
          ? `<div class="cw-compare num">
               <div><small>Current settings</small><strong>${Number(m.right_before) || 0} of ${checked}</strong></div>
               <div><small>New settings</small><strong class="cw-good">${Number(m.right_after) || 0} of ${checked}</strong></div>
             </div><p class="cw-muted">Positions and exits it got right.</p>`
          : "";
        const nights = Number(m.nights_checked) || 0;
        const worse = Number(m.nights_worse) || 0;
        const history = nights
          ? `<p class="cw-muted num">Tried on ${nights} past ${nights === 1 ? "night" : "nights"}: ${worse ? `${worse} came out worse` : "none came out worse"}.</p>`
          : "";
        return `<section class="cw-card"><h3>${esc(m.name || this._name(m.mac))}</h3>${score}${history}</section>`;
      })
      .join("");
  }

  _applyRows(mats) {
    return (mats || [])
      .map((m) => `<section class="cw-card"><h3>${esc(m.name || this._name(m.mac))}</h3><p>${esc(m.text)}</p></section>`)
      .join("");
  }

  /** The new settings on their way to the mats, going back, or stuck. */
  _applyScreen(s) {
    const { state, mats } = s.apply;
    if (state !== "failed") {
      return {
        body: this._spinner(state === "restoring" ? "Putting the old settings back" : "Sending the new settings"),
        foot: state === "restoring" ? "" : this._stopButton(),
      };
    }
    const allOld = (mats || []).every((m) => m.settings === "old");
    return {
      body: `<div class="cw-center"><div class="cw-badge cw-warn-badge">${icon("warn", 34)}</div>
          <h2>The settings did not all arrive</h2>
          ${s.error?.code === "apply_partial" ? "" : `<p role="alert">${esc(s.error?.message)}</p>`}</div>
        ${this._applyRows(mats)}`,
      foot:
        this._actionButton("apply", "Try again", "primary") +
        this._actionButton("discard", allOld ? "Keep the old ones" : "Leave it like this", "soft") +
        btn("close", "Close", "quiet"),
    };
  }

  _screen() {
    const s = this._state;
    const view = this._view();
    const two = this._mats().length > 1;
    switch (view) {
      case "lost":
        return {
          body: `<div class="cw-center" role="alert"><div class="cw-badge cw-warn-badge">${icon("warn", 34)}</div>
              <h2>Connection lost.</h2>
              <p>${this._lostRunning ? "Home Assistant keeps recording: stay where you are and reconnect." : "Reconnect to carry on."}</p></div>`,
          foot: "",
        };
      case "loading":
        return this._error
          ? { body: `<div class="cw-center"><p class="cw-bad" role="alert">${esc(this._error.message)}</p></div>`, foot: btn("close", "Close", "primary") }
          : { body: this._spinner("One moment"), foot: "" };
      case "intro":
        return this._intro();
      case "connecting":
        return { body: this._spinner(two ? "Reaching both mats" : "Reaching the mat"), foot: this._stopButton() };
      case "ready":
        return {
          body: `${this._dots(s)}
            <div class="cw-center">
              <h2 class="cw-do">${esc(s.step?.title || "Ready?")}</h2>
              <p class="cw-how">${esc(s.step?.instruction || "Stand next to the bed and tap Begin.")}</p>
              ${this._bed(s, this._mats())}
              <p class="cw-muted">A chime and a buzz tell you when to move.</p>
            </div>`,
          foot: this._actionButton("begin", "Begin", "primary") + this._stopButton(),
        };
      case "move":
      case "hold":
        return this._stepScreen(s);
      case "failed_step": {
        const why = s.step?.hint || s.error?.message || "The mat did not see the position it expected.";
        return {
          body: `${this._dots(s)}
            <div class="cw-center">
              <div class="cw-badge cw-warn-badge">${icon("warn", 34)}</div>
              <h2>That step did not work</h2>
              <p class="cw-status">${esc(why)}</p>
              <p class="cw-muted">${esc(s.step?.title || "")}</p>
            </div>`,
          foot: this._actionButton("redo", "Try again", "primary") + this._skipButton(s, "Skip this step") + this._stopButton(),
        };
      }
      case "analysing":
        return { body: this._spinner("Working out your settings. You can relax now."), foot: this._stopButton() };
      case "result": {
        if (s.apply) return this._applyScreen(s);
        const r = s.result || {};
        if (s.part === "nights") {
          return {
            body: `<h2>Better settings from your nights</h2>${this._nightsRows(r.mats)}
              <p class="cw-muted">Minutes shown in bed by mistake, counted on nights they were not learned from.</p>`,
            foot: this._actionButton("apply", "Use these settings", "primary") + this._actionButton("discard", "Keep the old ones", "quiet"),
          };
        }
        return r.accepted
          ? {
              body: `<h2>Better settings found</h2><p>${esc(r.reason)}</p>${this._resultRows(r.mats)}`,
              foot: this._actionButton("apply", "Use these settings", "primary") + this._actionButton("discard", "Keep the old ones", "quiet"),
            }
          : {
              body: `<div class="cw-center"><h2>Nothing changed</h2><p>${esc((r.reason || "").replace(/^Nothing changed\.\s*/, "") || "The new settings were not better.")}</p></div>${this._resultRows(r.mats)}`,
              foot: btn("finish", "Done", "primary"),
            };
      }
      case "checking":
        return this._checkScreen(s);
      case "done": {
        const nights = s.part === "nights";
        const left = nights ? [] : this._parts(this._mats()).filter((p) => !p.done);
        return {
          body: `<div class="cw-center">
              <div class="cw-badge cw-good-badge">${icon("check", 34)}</div>
              <h2>${left.length && two ? "This part is saved" : "All done"}</h2>
              <p>${left.length && two ? `Still to do: ${esc(list(left.map((p) => p.label)))}.` : nights ? "From now on the mats are checked again after every night, and improve by themselves." : "You can close this."}</p>
            </div>
            ${s.check?.length ? this._checkRows(s.check) : ""}`,
          foot:
            left.length && two
              ? this._actionButton("discard", "Next part", "primary") + btn("finish", "Done", "quiet")
              : btn("finish", "Done", "primary"),
        };
      }
      case "cancelled": {
        // A check list only exists once the new settings have been put on the mats. Stopped while
        // they were still going out, the hub says for each mat which ones it has.
        const unsure = !s.check?.length && s.apply?.mats?.some((m) => m.settings !== "old");
        return {
          body: `<div class="cw-center"><h2>Calibration stopped</h2>${
            unsure ? this._applyRows(s.apply.mats) : `<p>${s.check?.length ? "The new settings stay on." : "Nothing was changed."}</p>`
          }</div>`,
          foot: this._actionButton("discard", "Start again", "primary") + btn("finish", "Done", "quiet"),
        };
      }
      default:
        return {
          body: `<div class="cw-center">
              <div class="cw-badge cw-warn-badge">${icon("warn", 34)}</div>
              <h2>Something went wrong</h2>
              <p>${esc(s.error?.message || "The calibration stopped.")}</p>
            </div>`,
          foot: this._actionButton("discard", "Start again", "primary") + btn("finish", "Done", "quiet"),
        };
    }
  }

  _partTitle(s) {
    if (!s || !RUNNING.has(s.phase)) return "Calibrate this bed";
    if (s.part === "together") return "Both together";
    if (s.part === "nights") return "From your nights";
    const who = s.step?.who?.[0] || s.people?.[0]?.mac;
    return this._mats().length > 1 && who ? `${this._name(who)} alone` : "Calibrate this bed";
  }

  _failure(view) {
    if (view === "intro" || view === "loading") return "";
    const message = this._error?.message || (view === "result" && !this._state.apply ? this._state.error?.message : "");
    return message ? `<p class="cw-note cw-bad" role="alert">${esc(message)}</p>` : "";
  }

  /** The countdown ticks twice a second; patching it in place keeps the buttons under the finger. */
  _patch(root, s) {
    const status = root.querySelector('[data-live="status"]');
    if (!status) return false;
    const settling = s.step?.id === "check_wait";
    if (s.phase !== "checking" || settling) {
      const ring = root.querySelector('[data-live="ring"]');
      const arc = root.querySelector('[data-live="arc"]');
      const secs = root.querySelector('[data-live="secs"]');
      if (!ring || !arc || !secs) return false;
      const n = this._ringNumbers(s);
      ring.setAttribute("aria-label", n.label);
      arc.setAttribute("stroke-dashoffset", n.offset);
      secs.textContent = n.text;
    }
    const st = this._statusText(s);
    if (status.textContent !== st.text) status.textContent = st.text;
    status.className = `cw-status ${s.phase === "checking" && !settling ? "cw-center-text " : ""}cw-${st.tone}`;
    return true;
  }

  _syncBlockedTimer(view) {
    const blocked = this._open && view === "intro" && Boolean(this._problem(this._mats()));
    if (!blocked) this._stopBlockedTimer();
    else if (!this._blockedTimer) {
      this._blockedTimer = window.setInterval(async () => {
        if (document.visibilityState === "hidden") return;
        await this.context?.refresh?.();
        this._render();
      }, 5000);
    }
  }

  _stopBlockedTimer() {
    if (!this._blockedTimer) return;
    window.clearInterval(this._blockedTimer);
    this._blockedTimer = null;
  }

  _render() {
    if (!this.shadowRoot) return;
    // A session being brought back stays invisible until the hub says there really is one.
    if (this._open && this._restore && !this._state && !this._error) return;
    let root = this.shadowRoot.querySelector("#ot-cal-root");
    if (!root) {
      this.shadowRoot.innerHTML = `<style>${CSS}</style><div id="ot-cal-root"></div>`;
      root = this.shadowRoot.querySelector("#ot-cal-root");
      root?.addEventListener("click", (ev) => {
        const el = ev.target.closest?.("[data-act]");
        if (el && !el.disabled) this.onAct(el.getAttribute("data-act"), el.getAttribute("data-value") || "");
      });
    }
    if (!root) return;
    if (!this._open) {
      root.innerHTML = "";
      this._shell = "";
      return;
    }
    const s = this._state;
    const view = this._view();
    this._syncBlockedTimer(view);
    // Everything that changes the screen's structure; the ring and status line are patched below.
    const shell = JSON.stringify([
      view,
      s?.session_id,
      s?.step?.id,
      s?.step?.title,
      s?.step?.who,
      s?.steps?.map((x) => x.state),
      s?.check,
      s?.error?.code,
      s?.rev,
      s?.apply,
      s?.step?.chosen,
      s?.step?.can_skip,
      this._sound,
      this._confirm,
      [...this._sent.keys()],
      this._error,
      this._mats().map((m) => m.name),
    ]);
    if ((view === "move" || view === "hold" || view === "checking") && shell === this._shell && this._patch(root, s)) return;
    this._shell = shell;
    const screen = this._screen();
    // The scroll position belongs to one instruction: a new one starts at its top.
    const scrollKey = `${view}|${s?.step?.id}|${s?.step?.who}|${s?.apply?.state}`;
    const scrolled = scrollKey === this._scrollKey ? root.querySelector(".cw-body")?.scrollTop : 0;
    this._scrollKey = scrollKey;
    root.innerHTML = `
      <div class="cw-back" role="dialog" aria-modal="true" aria-label="Calibrate this bed">
        <div class="cw-box">
          <header>
            <h1>${esc(screen.title || this._partTitle(s))}</h1>
            <button type="button" class="cw-ico" data-act="sound" aria-pressed="${this._sound}" aria-label="Sound ${this._sound ? "on" : "off"}">${icon(this._sound ? "soundOn" : "soundOff")}</button>
            <button type="button" class="cw-ico" data-act="close" aria-label="${s && RUNNING.has(s.phase) ? "Hide. Calibration keeps running" : "Close"}">${icon("close")}</button>
          </header>
          <div class="cw-body">${screen.body}</div>
          ${screen.foot ? `<footer>${this._failure(view)}${screen.foot}</footer>` : ""}
        </div>
      </div>`;
    const body = root.querySelector(".cw-body");
    if (body && scrolled) body.scrollTop = scrolled;
  }
}

// Colours follow the card: its variables inherit into this shadow tree.
const CSS = `
  :host {
    --bg: var(--ot-bg, var(--card-background-color, #fff));
    --surface: var(--ot-surface, var(--secondary-background-color, #f4f6f9));
    --fg: var(--ot-fg, var(--primary-text-color, #0f172a));
    --muted: var(--ot-muted, var(--secondary-text-color, #475569));
    --line: var(--ot-border, var(--divider-color, rgba(15, 23, 42, 0.12)));
    --accent: var(--ot-accent, var(--primary-color, #0284c7));
    --solid: var(--ot-accent-solid, #0369a1);
    --good: color-mix(in srgb, #059669 70%, var(--fg));
    --bad: color-mix(in srgb, #d97706 62%, var(--fg));
    --p0: var(--accent);
    --p1: #8b5cf6;
    font-family: var(--ha-card-font-family, Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
    color: var(--fg);
  }
  * { box-sizing: border-box; }
  .num { font-variant-numeric: tabular-nums; }
  .cw-back { position: fixed; inset: 0; z-index: 9999; background: rgba(2, 6, 23, 0.62); display: flex; align-items: center; justify-content: center; padding: 16px; }
  .cw-box { width: min(460px, 100%); height: min(780px, 92vh); height: min(780px, 92dvh); background: var(--bg); border: 1px solid var(--line); border-radius: 16px; box-shadow: 0 24px 54px rgba(2, 6, 23, 0.34); display: flex; flex-direction: column; overflow: hidden; }
  header { display: flex; align-items: center; gap: 4px; padding: 8px 8px 8px 16px; border-bottom: 1px solid var(--line); flex-shrink: 0; }
  h1 { flex: 1; min-width: 0; margin: 0; font-size: 16px; font-weight: 700; }
  .cw-ico { width: 44px; height: 44px; flex-shrink: 0; border: 0; border-radius: 10px; background: transparent; color: var(--fg); cursor: pointer; display: inline-flex; align-items: center; justify-content: center; }
  .cw-body { flex: 1; min-height: 0; overflow-y: auto; overflow-x: hidden; padding: 14px 16px; display: flex; flex-direction: column; gap: 12px; }
  footer { flex-shrink: 0; display: flex; flex-direction: column; gap: 6px; padding: 10px 16px calc(12px + env(safe-area-inset-bottom, 0px)); border-top: 1px solid var(--line); }
  h2 { margin: 0; font-size: 24px; line-height: 1.2; letter-spacing: -0.02em; }
  h3 { margin: 0; font-size: 17px; }
  p { margin: 0; font-size: 16px; line-height: 1.45; }
  .cw-lead { font-size: 18px; }
  .cw-muted { color: var(--muted); font-size: 14px; }
  .cw-do { font-size: 30px; line-height: 1.15; text-align: center; }
  .cw-how { text-align: center; color: var(--muted); margin-top: 4px; }
  .cw-who { text-align: center; font-size: 15px; font-weight: 700; color: var(--muted); }
  .cw-center { margin: auto 0; display: flex; flex-direction: column; align-items: center; text-align: center; gap: 12px; }
  .cw-center > * { max-width: 100%; }
  .cw-badge { width: 68px; height: 68px; border-radius: 999px; display: flex; align-items: center; justify-content: center; }
  .cw-warn-badge { color: var(--bad); background: color-mix(in srgb, #f59e0b 16%, transparent); }
  .cw-good-badge { color: var(--good); background: color-mix(in srgb, #10b981 16%, transparent); }
  .cw-btn { min-height: 52px; width: 100%; padding: 10px 16px; border-radius: 12px; border: 1px solid transparent; font: inherit; font-size: 17px; font-weight: 700; cursor: pointer; }
  .cw-primary { background: var(--solid); color: #fff; }
  .cw-soft { background: var(--surface); color: var(--fg); border-color: var(--line); }
  .cw-quiet { min-height: 44px; background: transparent; color: var(--muted); font-size: 15px; font-weight: 600; }
  .cw-small { width: auto; font-size: 14px; padding: 8px 10px; }
  .cw-big { min-height: 66px; font-size: 18px; }
  .cw-do, .cw-how { text-wrap: balance; }
  .cw-btn:disabled, .cw-choice:disabled { opacity: 0.55; cursor: default; }
  button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  fieldset { border: 0; margin: 0; padding: 0; min-width: 0; }
  legend { padding: 0 0 6px; font-size: 14px; font-weight: 700; color: var(--muted); }
  .cw-choices { display: flex; flex-direction: column; gap: 6px; }
  .cw-choice { min-height: 46px; width: 100%; padding: 8px 14px; text-align: left; border-radius: 12px; border: 1px solid var(--line); background: var(--surface); color: var(--fg); font: inherit; font-size: 15px; font-weight: 600; cursor: pointer; }
  .cw-choice[aria-pressed="true"] { border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--surface)); }
  .cw-part { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 2px 10px; }
  .cw-part small { font-size: 13px; font-weight: 600; color: var(--muted); }
  .cw-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
  .cw-between { justify-content: space-between; }
  .cw-note { padding: 10px 12px; border-radius: 10px; border: 1px solid var(--line); background: var(--surface); font-size: 14px; }
  .cw-dots { display: flex; justify-content: center; flex-wrap: wrap; gap: 6px; flex-shrink: 0; }
  .cw-dot { width: 18px; height: 6px; border-radius: 999px; background: color-mix(in srgb, var(--fg) 18%, transparent); }
  .cw-dot-active { background: var(--accent); width: 30px; }
  .cw-dot-done { background: #10b981; }
  .cw-dot-failed { background: #f59e0b; }
  .cw-dot-skipped { background: transparent; border: 1px solid var(--muted); }
  .cw-bedwrap { display: flex; flex-direction: column; align-items: center; gap: 6px; width: 100%; }
  .cw-bed { display: block; width: 100%; max-width: 300px; height: clamp(130px, 25vh, 230px); }
  .cw-frame { fill: var(--surface); stroke: color-mix(in srgb, var(--fg) 30%, transparent); stroke-width: 1.5; }
  .cw-pillow { fill: color-mix(in srgb, var(--fg) 12%, transparent); }
  .cw-mat { fill: none; stroke: color-mix(in srgb, var(--fg) 45%, transparent); stroke-width: 1.5; stroke-dasharray: 4 3; }
  .cw-person { fill: var(--p0); fill-opacity: 0.9; }
  .cw-person.cw-p1 { fill: var(--p1); }
  .cw-person.cw-out { fill-opacity: 0.18; stroke: var(--p0); stroke-width: 2; stroke-dasharray: 5 4; }
  .cw-person.cw-p1.cw-out { stroke: var(--p1); }
  .cw-legend { display: flex; justify-content: center; flex-wrap: wrap; gap: 4px 16px; font-size: 14px; font-weight: 600; }
  .cw-key { display: inline-flex; align-items: center; gap: 6px; }
  .cw-key i { width: 11px; height: 11px; border-radius: 999px; background: var(--p0); }
  .cw-key i.cw-p1 { background: var(--p1); }
  .cw-key small { font-size: 13px; font-weight: 500; color: var(--muted); }
  .cw-live { display: flex; align-items: center; justify-content: center; gap: 14px; margin-top: auto; }
  .cw-ring { position: relative; width: 92px; height: 92px; flex-shrink: 0; }
  .cw-ring svg { width: 100%; height: 100%; transform: rotate(-90deg); }
  .cw-ring circle { fill: none; stroke-width: 9; }
  .cw-ring-bg { stroke: color-mix(in srgb, var(--fg) 12%, transparent); }
  .cw-ring-fg { stroke: var(--accent); stroke-linecap: round; transition: stroke-dashoffset 500ms linear; }
  .cw-ring span { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; font-size: 30px; font-weight: 800; }
  .cw-pulse .cw-ring-bg { animation: cw-breathe 2s ease-in-out infinite; }
  .cw-status { font-size: 20px; line-height: 1.3; font-weight: 700; min-width: 0; }
  .cw-center-text { text-align: center; }
  p.cw-good, strong.cw-good { color: var(--good); }
  p.cw-bad, strong.cw-bad { color: var(--bad); }
  strong.cw-wait { color: var(--muted); }
  .cw-spinner { width: 54px; height: 54px; border-radius: 999px; border: 5px solid color-mix(in srgb, var(--fg) 12%, transparent); border-top-color: var(--accent); }
  .cw-spin { animation: cw-turn 1s linear infinite; }
  .cw-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }
  .cw-list li { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 4px 12px; padding: 12px 14px; border-radius: 12px; background: var(--surface); border: 1px solid var(--line); font-size: 16px; }
  .cw-check .cw-list { gap: 6px; }
  .cw-check li { padding: 6px 14px; }
  .cw-card { padding: 12px 14px; border-radius: 12px; background: var(--surface); border: 1px solid var(--line); display: flex; flex-direction: column; gap: 8px; }
  .cw-compare { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
  .cw-compare div { display: flex; flex-direction: column; }
  .cw-compare small { font-size: 13px; color: var(--muted); }
  .cw-compare strong { font-size: 24px; }
  @keyframes cw-turn { to { transform: rotate(360deg); } }
  @keyframes cw-breathe { 50% { opacity: 0.35; } }
  @media (max-width: 640px), (max-height: 520px) {
    .cw-back { padding: 0; }
    .cw-box { width: 100%; height: 100vh; height: 100dvh; border: 0; border-radius: 0; }
    header { padding-top: calc(8px + env(safe-area-inset-top, 0px)); }
  }
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { animation: none !important; transition: none !important; }
  }
`;

if (!customElements.get(TAG)) {
  customElements.define(TAG, OpenThingsCalibrationWizard);
}
