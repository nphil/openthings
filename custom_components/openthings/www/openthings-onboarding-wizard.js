import { OT_BRAND } from "./openthings-brand.js?v=0.10.19";
import { createSupportReport, SUPPORT_REPORT_CSS } from "./openthings-support-report.js?v=0.10.19";

// The server ends a first check at 85 s from the click (waits, scan and cleanup included) and answers then;
// wait a little longer than that for its answer.
const PROBE_LIMIT_S = 100;

const STAGE_INDEX = Object.freeze({
  idle: 0,
  discover: 0,
  preflight: 1,
  auth: 1,
  placement: 2,
  flashing: 3,
  action_needed: 3,
  waiting_reboot: 3,
  provisioning: 3,
  registering: 3,
  verifying_sync: 3,
  complete: 4,
  failed: 3,
  cancelled: 3,
});

const CHECK_ORDER = [
  { key: "ble_reachable", label: "Bluetooth link to the mat" },
  { key: "auth_ready", label: "Mat unlocked for setup" },
  { key: "firmware_file", label: "Firmware prepared" },
  { key: "firmware_ready", label: "Firmware running on the mat" },
  { key: "wifi_provisioned", label: "Wi-Fi set up (2.4 GHz)" },
  { key: "hub_registered", label: "Added to Home Assistant" },
  { key: "first_sync", label: "First data received" },
];

function escHtml(v) {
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

function fmtBytes(n) {
  const v = Number(n || 0);
  if (v < 1024) return `${v} B`;
  if (v < 1048576) return `${(v / 1024).toFixed(1)} KB`;
  return `${(v / 1048576).toFixed(2)} MB`;
}

function svgIcon(name, size = 18) {
  const common = `width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"`;
  switch (name) {
    case "close":
      return `<svg ${common}><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>`;
    case "bt":
      return `<svg ${common}><path d="m7 7 10 10-5 5V2l5 5L7 17"/></svg>`;
    case "check":
      return `<svg ${common}><circle cx="12" cy="12" r="9"/><path d="m8.5 12.5 2.5 2.5 4.5-5"/></svg>`;
    case "warn":
      return `<svg ${common}><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>`;
    case "err":
      return `<svg ${common}><circle cx="12" cy="12" r="9"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/></svg>`;
    case "spin":
      return `<svg ${common} class="ot-spin"><path d="M21 12a9 9 0 1 1-6.22-8.56"/></svg>`;
    case "bed-shared":
      return `<svg ${common}><path d="M3 18v-5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v5"/><path d="M3 16h18"/><path d="M5 11V7a2 2 0 0 1 2-2h3v6"/><path d="M14 11V5h3a2 2 0 0 1 2 2v4"/><path d="M12 5v11"/></svg>`;
    case "bed-single":
      return `<svg ${common}><path d="M3 18v-5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v5"/><path d="M3 16h18"/><path d="M6 11V7a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v4"/></svg>`;
    case "wifi":
      return `<svg ${common}><path d="M5 12.6a10 10 0 0 1 14 0"/><path d="M8.5 16.1a5 5 0 0 1 7 0"/><path d="M2 9a15 15 0 0 1 20 0"/><circle cx="12" cy="19" r="1"/></svg>`;
    case "refresh":
      return `<svg ${common}><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M21 21v-5h-5"/></svg>`;
    case "upload":
      return `<svg ${common}><path d="M12 15V4"/><path d="m7 9 5-5 5 5"/><path d="M5 20h14"/></svg>`;
    default:
      return `<svg ${common}><circle cx="12" cy="12" r="9"/></svg>`;
  }
}

export class OpenThingsOnboardingWizard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._open = false;
    this._step = 0; // 0: discover, 1: preflight/auth, 2: placement & wifi, 3: progress, 4: complete
    this._loading = false;
    this._error = "";
    this._candidates = [];
    this._beds = [];
    this._areas = [];
    this._persons = [];
    this._firmwareInfo = null;
    this._firmwareReady = false;
    this._fwUploading = false;
    this._fwNotice = "";
    this._customFw = null;
    this._useCustomFw = false;
    this._includeAllBle = false;

    this._selectedAddr = "";
    this._klSecret = "";
    this._probe = null;
    this._probeToken = 0;
    this._probeStartedAt = 0;
    this._probeTick = null;
    this._httpEnabled = true;

    this._form = {
      name: "",
      userName: "",
      personEntityId: "",
      userId: 1,
      bedMode: "separate", // "shared" | "separate"
      partnerMac: "",
      bedId: "",
      bedName: "",
      bedSide: "single",
      areaId: "",
      ssid: "",
      password: "",
      transport: "https",
    };

    this._job = null;
    this._unsubEvent = null;
    this._pollTimer = null;
    this._importSources = null;
    this._importBusy = false;
    this._importResult = null;
    this._importError = "";
    this._selectedWithingsEntry = "";
    this._importLookback = 365;
    this._removeConfirm = false;
    this._clearOrphanStats = true;
    this._removeResult = "";
    this._prefillContext = null;
    this._lastScrolledStep = -1;
    this._lastRenderedStep = -1;
    this._boundKeyDown = this._onKeyDown.bind(this);
    this._report = createSupportReport({
      getHass: () => this._hass,
      getParams: () => ({ ble_address: this._selectedAddr }),
      wsPrefix: OT_BRAND.wsPrefix,
    });
  }

  set hass(val) {
    const first = !this._hass && val;
    this._hass = val;
    if (first && this._open) {
      this._subscribeEvents();
    }
  }

  get hass() {
    return this._hass;
  }

  open(prefill = null) {
    this._open = true;
    this._probeToken += 1; // an answer to a check from an earlier opening is never shown
    this._stopProbeTick();
    this._step = 0;
    this._error = "";
    this._probe = null;
    this._job = null;
    this._klSecret = "";
    this._fwNotice = "";
    this._useCustomFw = false; // a file chosen in an earlier opening is never used silently
    this._hideReport();
    this._importSources = null;
    this._importBusy = false;
    this._importResult = null;
    this._importError = "";
    this._selectedWithingsEntry = "";
    this._importLookback = 365;
    this._removeConfirm = false;
    this._clearOrphanStats = true;
    this._removeResult = "";
    this._lastScrolledStep = -1;
    this._lastRenderedStep = -1;
    this._prefillContext = prefill ? { ...prefill } : null;
    this._form = {
      name: prefill?.suggestedName || "",
      userName: prefill?.userName || "",
      personEntityId: prefill?.personEntityId || "",
      userId: Number(prefill?.userId || 2),
      bedMode: prefill?.bedMode || "separate",
      partnerMac: prefill?.partnerMac || "",
      bedId: prefill?.bedId || "",
      bedName: prefill?.bedName || "",
      bedSide: prefill?.bedSide || (prefill?.bedMode === "shared" ? "right" : "single"),
      areaId: prefill?.areaId || "",
      ssid: "",
      password: "",
      transport: "https",
    };
    window.addEventListener("keydown", this._boundKeyDown);
    this._subscribeEvents();
    this._render();
    this._discover();
  }

  close() {
    this._open = false;
    this._abortProbe();
    this._hideReport();
    this._lastScrolledStep = -1;
    this._lastRenderedStep = -1;
    window.removeEventListener("keydown", this._boundKeyDown);
    this._stopPolling();
    if (this._unsubEvent) {
      try {
        this._unsubEvent();
      } catch (_e) {
        // ignore unsubscribe race
      }
      this._unsubEvent = null;
    }
    this._render();
    this.dispatchEvent(new CustomEvent("wizard-closed", { bubbles: true, composed: true }));
  }

  disconnectedCallback() {
    window.removeEventListener("keydown", this._boundKeyDown);
    this._abortProbe();
    this._stopPolling();
    if (this._unsubEvent) {
      try {
        this._unsubEvent();
      } catch (_e) {
        // ignore
      }
      this._unsubEvent = null;
    }
  }

  _onKeyDown(ev) {
    if (ev.key === "Escape" && this._open) {
      this.close();
    }
  }

  _syncReportLink() {
    const link = this.shadowRoot?.querySelector('[data-action="report-toggle"]');
    if (link) link.textContent = this._report.isOpen ? "Hide report" : "Problem? Copy a report for GitHub";
  }

  _openReport() {
    this._report.start();
    this._syncReportLink();
  }

  _hideReport() {
    this._report.hide();
    this._syncReportLink();
  }

  _reportButton() {
    return `<button class="ot-btn ot-btn-ghost" data-action="report-open">Copy report for GitHub</button>`;
  }

  async _subscribeEvents() {
    if (!this._hass?.connection || this._unsubEvent) return;
    try {
      this._unsubEvent = await this._hass.connection.subscribeEvents(
        (ev) => this._onOnboardingEvent(ev.data),
        OT_BRAND.onboardingEvent
      );
    } catch (_e) {
      // Poll fallback covers setups where event subscription isn't allowed
    }
  }

  _onOnboardingEvent(data) {
    if (!data || !this._selectedAddr) return;
    if (String(data.ble_address || "").toUpperCase() !== this._selectedAddr.toUpperCase()) return;
    this._job = data;
    if (data.stage === "complete") {
      this._step = 4;
      this._stopPolling();
      if (!this._importSources && !this._importBusy) {
        this._loadImportSources();
      }
      this.dispatchEvent(
        new CustomEvent("mat-onboarded", { detail: data, bubbles: true, composed: true })
      );
    } else if (data.stage === "flashing" || data.stage === "waiting_reboot" || data.stage === "provisioning" || data.stage === "registering" || data.stage === "verifying_sync" || data.stage === "action_needed" || data.stage === "failed" || data.stage === "cancelled") {
      this._step = STAGE_INDEX[data.stage] ?? 3;
      if (data.stage === "failed" || data.stage === "cancelled") {
        this._stopPolling();
      }
    }
    this._render();
  }

  _startPolling() {
    this._stopPolling();
    this._pollTimer = window.setInterval(async () => {
      if (!this._open || !this._hass || !this._selectedAddr) return;
      try {
        const res = await this._hass.callWS({
          type: `${OT_BRAND.wsPrefix}/onboarding_status`,
          ble_address: this._selectedAddr,
        });
        if (res?.session) {
          this._onOnboardingEvent(res.session);
        }
      } catch (_e) {
        // keep polling quietly
      }
    }, 1500);
  }

  _stopPolling() {
    if (this._pollTimer) {
      window.clearInterval(this._pollTimer);
      this._pollTimer = null;
    }
  }

  async _uploadFirmwareFile(file) {
    if (!this._hass || !file) return;
    this._fwUploading = true;
    this._fwNotice = "";
    this._error = "";
    this._render();
    try {
      const fd = new FormData();
      fd.append("file", file, file.name);
      const token = this._hass.auth?.data?.access_token;
      const resp = await fetch(OT_BRAND.firmwareUploadUrl, {
        method: "POST",
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        body: fd,
      });
      const res = await resp.json();
      if (!resp.ok || !res?.ok) {
        throw new Error(res?.error || `Upload failed (HTTP ${resp.status})`);
      }
      this._fwNotice = `Uploaded ${res.filename} (v${res.version}, ${fmtBytes(res.size)}). It will be used for this setup.`;
      await this._discover();
      this._useCustomFw = Boolean(this._customFw);
    } catch (err) {
      this._error = err?.message || "Firmware upload failed.";
    } finally {
      this._fwUploading = false;
      this._render();
    }
  }

  // Ask Home Assistant, but never wait forever: the answer must come within `ms`.
  _callWS(msg, ms = 60000) {
    let timer;
    const limit = new Promise((_, reject) => {
      timer = window.setTimeout(
        () => reject(new Error(`Home Assistant did not answer within ${Math.round(ms / 1000)} seconds.`)),
        ms
      );
    });
    return Promise.race([this._hass.callWS(msg), limit]).finally(() => window.clearTimeout(timer));
  }

  _stopProbeTick() {
    if (this._probeTick) {
      window.clearInterval(this._probeTick);
      this._probeTick = null;
    }
  }

  // Stop a running first check: the server drops the Bluetooth link; a late answer is ignored.
  _abortProbe() {
    const running = this._loading && this._step === 1 && this._selectedAddr;
    this._probeToken += 1;
    this._stopProbeTick();
    if (running && this._hass) {
      this._hass
        .callWS({ type: `${OT_BRAND.wsPrefix}/onboarding_cancel_probe`, ble_address: this._selectedAddr })
        .catch(() => {});
    }
  }

  _cancelProbe() {
    this._abortProbe();
    this._loading = false;
    this._step = 0;
    this._probe = null;
    this._render();
  }

  async _discover() {
    if (!this._hass) return;
    this._loading = true;
    this._error = "";
    this._render();
    try {
      const res = await this._callWS({
        type: `${OT_BRAND.wsPrefix}/onboarding_discover`,
        include_all: this._includeAllBle,
      });
      this._httpEnabled = res?.http_enabled !== false;
      if (!this._httpEnabled && this._form.transport === "http") this._form.transport = "https";
      this._candidates = res?.candidates || [];
      this._beds = res?.beds || [];
      this._areas = res?.areas || [];
      this._persons = res?.persons || [];
      this._firmwareReady = Boolean(res?.firmware_ready);
      this._firmwareInfo = res?.firmware || null;
      this._customFw = res?.custom_firmware || null;
      if (!this._customFw) this._useCustomFw = false;

      // Auto-select first unconfigured bed partner if shared mode wasn't explicit
      if (!this._prefillContext && this._beds.length > 0 && !this._form.partnerMac) {
        const openBed = this._beds.find((b) => b.members && b.members.length === 1);
        if (openBed) {
          this._form.bedMode = "shared";
          this._form.bedId = openBed.bed_id;
          this._form.bedName = openBed.bed_name;
          this._form.partnerMac = openBed.members[0].mac;
          this._form.bedSide = openBed.members[0].bed_side === "right" ? "left" : "right";
          this._form.areaId = openBed.area_id || this._form.areaId;
        }
      }
    } catch (err) {
      this._error = err?.message || "Could not scan for sleep mats. Check that Bluetooth works in Home Assistant.";
    } finally {
      this._loading = false;
      this._render();
    }
  }

  async _selectCandidate(addr) {
    this._selectedAddr = addr;
    this._klSecret = "";
    this._error = "";
    await this._probeCandidate();
  }

  async _probeCandidate() {
    if (!this._hass || !this._selectedAddr) return;
    this._step = 1;
    this._loading = true;
    this._error = "";
    this._probe = null; // an earlier attempt's answer must never be shown for this one
    const token = ++this._probeToken;
    const addr = this._selectedAddr;
    const stale = () => token !== this._probeToken || addr !== this._selectedAddr || !this._open;
    this._probeStartedAt = Date.now();
    this._stopProbeTick();
    this._probeTick = window.setInterval(() => {
      const el = this.shadowRoot?.querySelector("#ot-probe-elapsed");
      if (el) el.textContent = this._probeElapsedText();
    }, 1000);
    this._render();
    try {
      const res = await this._callWS(
        {
          type: `${OT_BRAND.wsPrefix}/onboarding_probe`,
          ble_address: addr,
          kl_secret: this._klSecret.trim(),
          scan_wifi: true,
        },
        PROBE_LIMIT_S * 1000
      );
      if (stale()) return; // cancelled, closed or re-opened while waiting: the answer is not for this screen
      this._probe = res;
      if (res?.ok) {
        this._beds = res.beds || this._beds;
        if (res.saved_ssid && !this._form.ssid) {
          this._form.ssid = res.saved_ssid;
        } else if (!this._form.ssid && res.aps?.length) {
          this._form.ssid = res.aps[0].ssid;
        }
        const cand = this._candidates.find((c) => c.ble_address === this._selectedAddr);
        if (!this._form.personEntityId && cand?.configured_person_entity_id) {
          this._form.personEntityId = cand.configured_person_entity_id;
        }
        if (!this._form.name) {
          this._form.name = cand?.configured_name || `Sleep Mat ${this._selectedAddr.slice(-5)}`;
        }
        this._step = 2;
      }
    } catch (err) {
      if (stale()) return;
      // A failed call is a failed check: Retry and Back are shown, never "Mat checked".
      this._probe = {
        ok: false,
        needs_auth: false,
        ble_address: addr,
        error_code: "transport",
        error: err?.message || "The mat check failed.",
        action_hint: "Check again. If it keeps failing, copy the report below into an issue.",
      };
      this._hass
        .callWS({ type: `${OT_BRAND.wsPrefix}/onboarding_cancel_probe`, ble_address: addr })
        .catch(() => {});
    } finally {
      if (!stale()) {
        this._stopProbeTick();
        this._loading = false;
        this._render();
      }
    }
  }

  _probeElapsedText() {
    const s = Math.max(0, Math.round((Date.now() - this._probeStartedAt) / 1000));
    return s < 8 ? "Connecting..." : `Still trying, ${s} s (it gives up after about 85 s)`;
  }

  async _startOnboarding(forceReflash = false) {
    if (!this._hass || !this._selectedAddr) return;
    if (!this._form.ssid.trim()) {
      this._error = "Choose or type your Wi-Fi name (2.4 GHz).";
      this._render();
      return;
    }
    this._error = "";
    this._step = 3;
    this._loading = true;
    this._render();
    try {
      const isShared = this._form.bedMode === "shared" && this._beds.length > 0;
      const bedName = isShared
        ? this._form.bedName.trim() || "Shared Bed"
        : this._form.bedName.trim() || this._form.name.trim();
      const job = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/onboarding_start`,
        ble_address: this._selectedAddr,
        wifi_mac: this._probe?.wifi_mac || "",
        name: this._form.name.trim(),
        user_id: Number(this._form.userId || 1),
        user_name: (this._form.userName || this._form.name || "User").trim(),
        person_entity_id: this._form.personEntityId || "",
        bed_mode: isShared ? "shared" : "separate",
        bed_id: isShared ? this._form.bedId : "",
        bed_name: bedName,
        bed_side: isShared ? this._form.bedSide : "single",
        partner_mac: isShared ? this._form.partnerMac : "",
        area_id: this._form.areaId,
        ssid: this._form.ssid.trim(),
        password: this._form.password,
        kl_secret: this._klSecret.trim(),
        preferred_source: this._probe?.source || "",
        owner_transport: this._form.transport,
        force_reflash: forceReflash,
        use_custom_firmware: Boolean(this._useCustomFw && this._customFw),
      });
      this._job = job;
      this._startPolling();
    } catch (err) {
      this._error = err?.message || "Could not start setup.";
    } finally {
      this._loading = false;
      this._render();
    }
  }

  async _resumeJob(updates = {}) {
    if (!this._hass || !this._selectedAddr) return;
    this._error = "";
    try {
      const job = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/onboarding_resume`,
        ble_address: this._selectedAddr,
        ...updates,
      });
      this._job = job;
      this._startPolling();
      this._render();
    } catch (err) {
      this._error = err?.message || "Could not resume setup.";
      this._render();
    }
  }

  async _cancelJob() {
    if (!this._hass || !this._selectedAddr) return;
    try {
      const job = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/onboarding_cancel`,
        ble_address: this._selectedAddr,
      });
      this._job = job;
      this._stopPolling();
      this._render();
    } catch (_e) {
      // ignore
    }
  }

  _bindShellHandlers(root) {
    if (!root) return;
    root.querySelector('[data-action="close"]')?.addEventListener("click", () => this.close());
    root.querySelector('[data-action="report-toggle"]')?.addEventListener("click", () => {
      if (this._report.isOpen) this._hideReport();
      else this._openReport();
    });
    root.querySelector(".ot-backdrop")?.addEventListener("click", (ev) => {
      if (ev.target === ev.currentTarget) this.close();
    });
  }

  _bindBodyHandlers(root) {
    if (!root) return;

    root.querySelectorAll('[data-action="report-open"]').forEach((el) => {
      el.addEventListener("click", () => this._openReport());
    });
    root.querySelector('[data-action="rescan"]')?.addEventListener("click", () => this._discover());
    root.querySelector("#ot-fw-custom")?.addEventListener("change", (ev) => {
      this._useCustomFw = Boolean(ev.target.checked);
    });
    root.querySelector("#ot-fw-upload")?.addEventListener("change", (ev) => {
      const file = ev.target.files?.[0];
      if (file) this._uploadFirmwareFile(file);
    });
    root.querySelector("#ot-all-ble")?.addEventListener("change", (ev) => {
      this._includeAllBle = Boolean(ev.target.checked);
      this._discover();
    });

    root.querySelectorAll("[data-select-ble]").forEach((btn) => {
      btn.addEventListener("click", () => this._selectCandidate(btn.getAttribute("data-select-ble")));
    });

    root.querySelector("#ot-kl-input")?.addEventListener("input", (ev) => {
      this._klSecret = ev.target.value;
    });
    root.querySelectorAll('[data-action="retry-probe"]').forEach((el) => {
      el.addEventListener("click", () => this._probeCandidate());
    });
    root.querySelector('[data-action="back-discover"]')?.addEventListener("click", () => {
      this._step = 0;
      this._probe = null;
      this._error = "";
      this._render();
    });

    // Step 2 bindings
    root.querySelectorAll('input[name="ot-bed-mode"]').forEach((el) => {
      el.addEventListener("change", (ev) => {
        this._form.bedMode = ev.target.value;
        if (this._form.bedMode === "shared" && this._beds.length > 0) {
          const b = this._beds.find((x) => x.bed_id === this._form.bedId) || this._beds[0];
          this._form.bedId = b.bed_id;
          this._form.bedName = b.bed_name;
          if (b.members?.length) {
            this._form.partnerMac = b.members[0].mac;
            this._form.bedSide = b.members[0].bed_side === "right" ? "left" : "right";
          }
        } else {
          this._form.bedSide = "single";
          this._form.partnerMac = "";
        }
        this._render();
      });
    });

    root.querySelector("#ot-partner-bed")?.addEventListener("change", (ev) => {
      const b = this._beds.find((x) => x.bed_id === ev.target.value);
      if (b) {
        this._form.bedId = b.bed_id;
        this._form.bedName = b.bed_name;
        this._form.partnerMac = b.members?.[0]?.mac || "";
        this._form.bedSide = b.members?.[0]?.bed_side === "right" ? "left" : "right";
        this._render();
      }
    });

    root.querySelectorAll("[data-bed-side]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._form.bedSide = btn.getAttribute("data-bed-side");
        this._render();
      });
    });

    const bindInput = (sel, key) => {
      root.querySelector(sel)?.addEventListener("input", (ev) => {
        this._form[key] = ev.target.value;
      });
      root.querySelector(sel)?.addEventListener("change", (ev) => {
        this._form[key] = ev.target.value;
      });
    };
    bindInput("#ot-mat-name", "name");
    bindInput("#ot-bed-name", "bedName");
    bindInput("#ot-area", "areaId");
    bindInput("#ot-wifi-ssid", "ssid");
    bindInput("#ot-wifi-pass", "password");
    bindInput("#ot-transport", "transport");

    root.querySelector("#ot-person")?.addEventListener("change", (ev) => {
      const eid = String(ev.target.value || "").trim();
      this._form.personEntityId = eid;
      const picked = this._listPersons().find((p) => p.entity_id === eid) || null;
      if (picked?.name) {
        this._form.userName = picked.name;
        const firstWord = picked.name.trim().split(/\s+/)[0];
        if (
          firstWord &&
          (!this._form.name.trim() || /^Sleep Mat [0-9a-f:]{5}$/i.test(this._form.name.trim()))
        ) {
          this._form.name = `${firstWord}'s Sleep Mat`;
          const nameInput = root.querySelector("#ot-mat-name");
          if (nameInput) nameInput.value = this._form.name;
        }
      } else {
        this._form.userName = "";
      }
      const prevEl = root.querySelector("#ot-wizard-person-preview");
      if (prevEl) {
        prevEl.innerHTML = this._renderPersonAvatarHtml(picked, this._form.userName || this._form.name);
      }
    });

    root.querySelector("#ot-wifi-pick")?.addEventListener("change", (ev) => {
      if (ev.target.value) {
        this._form.ssid = ev.target.value;
        const txt = root.querySelector("#ot-wifi-ssid");
        if (txt) txt.value = ev.target.value;
      }
    });

    root.querySelector('[data-action="start-setup"]')?.addEventListener("click", () => {
      this._startOnboarding(false);
    });
    root.querySelector('[data-action="resume-setup"]')?.addEventListener("click", () => {
      this._resumeJob();
    });
    root.querySelector('[data-action="retry-wifi"]')?.addEventListener("click", () => {
      const newSsid = root.querySelector("#ot-retry-ssid")?.value;
      const newPass = root.querySelector("#ot-retry-pass")?.value;
      this._resumeJob({
        ...(newSsid ? { ssid: newSsid } : {}),
        ...(newPass !== undefined ? { password: newPass } : {}),
      });
    });
    root.querySelector('[data-action="edit-placement"]')?.addEventListener("click", () => {
      this._step = 2;
      this._render();
    });
    root.querySelector('[data-action="cancel-probe"]')?.addEventListener("click", () => this._cancelProbe());
    root.querySelector('[data-action="cancel-setup"]')?.addEventListener("click", () => {
      this._cancelJob();
    });
    root.querySelector('[data-action="open-importer"]')?.addEventListener("click", () => {
      const mac = this._job?.wifi_mac || "";
      this.close();
      this.dispatchEvent(
        new CustomEvent("open-importer", { detail: { mac }, bubbles: true, composed: true })
      );
    });
    root.querySelector("#ot-wiz-ha-entry")?.addEventListener("change", (ev) => {
      this._selectedWithingsEntry = ev.target.value;
      this._removeConfirm = false;
      this._render();
    });
    root.querySelector("#ot-wiz-ha-days")?.addEventListener("change", (ev) => {
      this._importLookback = Number(ev.target.value || 365);
    });
    root.querySelector('[data-action="wiz-import-preview"]')?.addEventListener("click", () => {
      this._runWizardImport(true);
    });
    root.querySelector('[data-action="wiz-import-run"]')?.addEventListener("click", () => {
      this._runWizardImport(false);
    });
    root.querySelector("#ot-wiz-clear-orphans")?.addEventListener("change", (ev) => {
      this._clearOrphanStats = Boolean(ev.target.checked);
    });
    root.querySelector('[data-action="wiz-remove-ask"]')?.addEventListener("click", () => {
      this._removeConfirm = true;
      this._render();
    });
    root.querySelector('[data-action="wiz-remove-cancel"]')?.addEventListener("click", () => {
      this._removeConfirm = false;
      this._render();
    });
    root.querySelector('[data-action="wiz-remove-confirm"]')?.addEventListener("click", () => {
      this._removeWithingsEntry();
    });
    root.querySelector('[data-action="done"]')?.addEventListener("click", () => {
      this.close();
    });
  }

  async _loadImportSources() {
    if (!this._hass) return;
    try {
      const res = await this._hass.callWS({ type: `${OT_BRAND.wsPrefix}/import_sources` });
      this._importSources = res;
      const entries = res?.withings_entries || [];
      if (entries.length && (!this._selectedWithingsEntry || !entries.some((e) => e.entry_id === this._selectedWithingsEntry))) {
        const hint = String(this._form.userName || this._form.name || "").trim().split(/\s+/)[0].toLowerCase();
        const matched = hint ? entries.find((e) => String(e.title || "").toLowerCase().includes(hint)) : null;
        this._selectedWithingsEntry = (matched || entries[0]).entry_id;
      }
      this._render();
    } catch (_e) {
      // keep completion screen usable even if source scan fails
    }
  }

  async _runWizardImport(dryRun) {
    const mac = this._job?.wifi_mac || "";
    if (!this._hass || !mac) return;
    this._importBusy = true;
    this._importError = "";
    this._importResult = null;
    this._render();
    try {
      const res = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/import_from_ha_withings`,
        mac,
        ...(this._selectedWithingsEntry ? { withings_entry_id: this._selectedWithingsEntry } : {}),
        mode: "cloud_and_recorder",
        lookback_days: Number(this._importLookback || 365),
        dry_run: Boolean(dryRun),
        overwrite_existing: false,
      });
      this._importResult = res;
      if (!dryRun && this._job) {
        this.dispatchEvent(
          new CustomEvent("mat-onboarded", { detail: this._job, bubbles: true, composed: true })
        );
      }
    } catch (err) {
      this._importError = err?.message || "Withings history import failed.";
    } finally {
      this._importBusy = false;
      this._render();
    }
  }

  async _removeWithingsEntry() {
    if (!this._hass || !this._selectedWithingsEntry) return;
    this._importBusy = true;
    this._importError = "";
    this._render();
    try {
      const res = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/remove_withings_entry`,
        entry_id: this._selectedWithingsEntry,
        clear_orphaned_statistics: Boolean(this._clearOrphanStats),
      });
      this._removeConfirm = false;
      this._removeResult = `Removed '${res.removed_title || "Withings"}' and cleared ${Number(res.cleared_statistics || 0)} statistics.`;
      this._selectedWithingsEntry = "";
      await this._loadImportSources();
    } catch (err) {
      this._importError = err?.message || "Failed to remove native Withings integration.";
    } finally {
      this._importBusy = false;
      this._render();
    }
  }

  _renderStepDiscover() {
    const fwBadge = this._firmwareReady
      ? `<span class="ot-pill ot-ok">${svgIcon("check", 14)} Firmware ready</span>`
      : `<span class="ot-pill ot-warn">${svgIcon("warn", 14)} Firmware not prepared yet</span>`;
    const fwUploadLabel = this._fwUploading ? "Uploading..." : this._customFw ? "Replace my firmware file" : "Choose firmware file";
    const customHtml = this._customFw
      ? `<label class="ot-toggle-line"><input id="ot-fw-custom" type="checkbox" ${this._useCustomFw ? "checked" : ""} /><span>Use my file (${escHtml(this._customFw.filename)}, version ${escHtml(String(this._customFw.version))}) instead of the recommended firmware</span></label>`
      : "";

    const listHtml = this._loading
      ? `<div class="ot-empty">${svgIcon("spin", 22)}<span>Looking for nearby sleep mats over Bluetooth...</span></div>`
      : this._candidates.length === 0
      ? `<div class="ot-empty">
           ${svgIcon("bt", 22)}
           <div>
             <strong>No sleep mat found</strong>
             <p>Plug the mat into USB power and keep it close to a Home Assistant Bluetooth adapter or proxy. Then press Rescan.</p>
           </div>
         </div>`
      : `<div class="ot-list">
          ${this._candidates
            .map((c) => {
              const rssi = c.rssi !== null && c.rssi !== undefined ? `signal ${c.rssi} dBm` : "signal unknown";
              const tag = c.already_configured
                ? `<span class="ot-pill ot-muted">Already set up: ${escHtml(c.configured_name)}</span>`
                : `<span class="ot-pill ot-accent">New</span>`;
              return `
                <button class="ot-list-row" data-select-ble="${escHtml(c.ble_address)}">
                  <div class="ot-row-main">
                    <div class="ot-row-title">${escHtml(c.name || "Withings Sleep")}</div>
                    <div class="ot-row-sub num">${escHtml(c.ble_address)} · seen by ${escHtml(c.proxy_name || c.source || "this Home Assistant")} · ${escHtml(rssi)}</div>
                  </div>
                  <div class="ot-row-right">
                    ${tag}
                    <span class="ot-btn-inline">Select</span>
                  </div>
                </button>`;
            })
            .join("")}
        </div>`;

    return `
      <div class="ot-sec-head">
        <div>
          <h3>Choose your sleep mat</h3>
          <p class="ot-muted-text">Works with new mats and with mats that are already linked to a Withings account.</p>
        </div>
        <div class="ot-head-actions">
          ${fwBadge}
          <button class="ot-btn ot-btn-ghost" data-action="rescan">${svgIcon("refresh", 16)} Rescan</button>
        </div>
      </div>
      ${this._fwNotice ? `<div class="ot-alert ot-alert-info"><div class="ot-alert-head">${svgIcon("check", 16)} <strong>${escHtml(this._fwNotice)}</strong></div></div>` : ""}
      ${!this._firmwareReady ? `<p class="ot-muted-text">The firmware is prepared for you when setup starts. Home Assistant downloads the original file from Withings once, applies the OpenThings changes and checks the result. This needs internet access. If it fails, copy a report with the link below.</p>` : ""}
      ${listHtml}
      <label class="ot-toggle-line">
        <input id="ot-all-ble" type="checkbox" ${this._includeAllBle ? "checked" : ""} />
        <span>Show every Withings Bluetooth device (only if your mat is missing)</span>
      </label>
      <details class="ot-details" ${this._fwUploading || this._fwNotice ? "open" : ""}>
        <summary>Advanced: use your own firmware file</summary>
        <div class="ot-details-body">
          <p class="ot-muted-text">Not needed normally. Only a file you upload here and tick below replaces the recommended firmware; builds other updates prepared are never picked for you.</p>
          ${customHtml}
          <label class="ot-btn ot-btn-secondary ot-upload-btn">
            ${svgIcon("upload", 15)} ${fwUploadLabel}
            <input id="ot-fw-upload" type="file" accept=".bin" ${this._fwUploading ? "disabled" : ""} />
          </label>
        </div>
      </details>
    `;
  }

  _renderStepPreflight() {
    if (this._loading) {
      return `
        <div class="ot-empty">
          ${svgIcon("spin", 24)}
          <div>
            <strong>Checking the mat</strong>
            <p>Connecting over Bluetooth to ${escHtml(this._selectedAddr)}. This shows which firmware it runs and whether it is locked.</p>
            <p class="ot-muted-text" id="ot-probe-elapsed">${escHtml(this._probeElapsedText())}</p>
            <button class="ot-btn ot-btn-ghost" data-action="cancel-probe">Cancel</button>
          </div>
        </div>
      `;
    }
    const p = this._probe;
    if (!p || !p.ok) {
      const needsAuth = Boolean(p?.needs_auth);
      return `
        <div class="ot-alert ${needsAuth ? "ot-alert-info" : "ot-alert-err"}">
          <div class="ot-alert-head">${svgIcon(needsAuth ? "bt" : "err", 20)} <strong>${escHtml(needsAuth ? "This mat is already linked to a Withings account" : "The mat check did not work")}</strong></div>
          ${p.error_code === "auth_required" ? "" : `<p>${escHtml(p?.error || "The mat did not answer.")}</p>`}
          ${p?.action_hint && !needsAuth ? `<p class="ot-muted-text">${escHtml(p.action_hint)}</p>` : ""}
          ${
            needsAuth
              ? `<p class="ot-muted-text">Choose one way to continue:</p>
          <div class="ot-two-paths">
            <div class="ot-path-card ot-path-rec">
              <div class="ot-path-title">Option A: Reset the mat (recommended)</div>
              <p>Hold the small reset hole on the side of the mat for <strong>5 seconds</strong> with a paperclip, until the light blinks. Then press Check again. The mat unlocks by itself and you do not need to unplug it.</p>
              <button class="ot-btn ot-btn-primary" data-action="retry-probe">Check again</button>
            </div>
            <div class="ot-path-card">
              <div class="ot-path-title">Option B: Keep the current link</div>
              <p>Paste the mat's 32-character key (called <code>kl_secret</code>, the mat's private password). You will be asked to unplug and replug its USB power once.</p>
              <input id="ot-kl-input" class="ot-input num" type="password" placeholder="32 characters: 0-9 and a-f" value="${escHtml(this._klSecret)}" />
              <button class="ot-btn ot-btn-secondary" data-action="retry-probe">Check with this key</button>
            </div>
          </div>`
              : ""
          }
          <div class="ot-foot-left">
            <button class="ot-btn ot-btn-ghost" data-action="back-discover">Back</button>
            ${needsAuth ? "" : `<button class="ot-btn ot-btn-primary" data-action="retry-probe">Check again</button>`}
            ${this._reportButton()}
          </div>
        </div>
      `;
    }
    return `<div class="ot-empty"><span>Mat checked. Next: bed and Wi-Fi.</span></div>`;
  }

  _listPersons() {
    const byId = new Map();
    for (const p of this._persons || []) {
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

  _renderPersonAvatarHtml(person, fallbackName) {
    const pic = safeImgUrl(person?.entity_picture || "");
    if (pic) {
      return `<span class="ot-avatar-mini"><img src="${escHtml(pic)}" alt="" /></span>`;
    }
    const label = String(person?.name || fallbackName || "").trim();
    const initial = label ? label.charAt(0).toUpperCase() : "?";
    return `<span class="ot-avatar-mini is-mono">${escHtml(initial)}</span>`;
  }

  _renderStepPlacement() {
    const p = this._probe || {};
    const aps = p.aps || [];
    const needsFlashText = p.needs_flash
      ? `OpenThings firmware v${p.target_firmware_version} will be installed (the mat runs ${p.firmware_version ?? "an unknown version"} now)`
      : `OpenThings firmware ${p.firmware_version} is already on the mat, so it will not be installed again`;
    const authText =
      p.auth_mode === "noauth"
        ? "Mat is in reset mode and unlocks by itself"
        : "Unlocked with your key (you will unplug and replug USB once)";

    const bedOptions = this._beds
      .map((b) => `<option value="${escHtml(b.bed_id)}" ${this._form.bedId === b.bed_id ? "selected" : ""}>${escHtml(b.bed_name)} (${b.members?.length || 1} mat)</option>`)
      .join("");

    const areaOptions = [
      `<option value="">Not set</option>`,
      ...this._areas.map((a) => `<option value="${escHtml(a.id)}" ${this._form.areaId === a.id ? "selected" : ""}>${escHtml(a.name)}</option>`),
    ].join("");

    const persons = this._listPersons();
    const selPerson = persons.find((item) => item.entity_id === this._form.personEntityId) || null;
    const personOptions = [
      `<option value="">No one</option>`,
      ...persons.map((item) => `<option value="${escHtml(item.entity_id)}" ${this._form.personEntityId === item.entity_id ? "selected" : ""}>${escHtml(item.name)}</option>`),
    ].join("");

    const apOptions = aps.length
      ? [
          `<option value="">Pick a network...</option>`,
          ...aps.map((ap) => `<option value="${escHtml(ap.ssid)}" ${this._form.ssid === ap.ssid ? "selected" : ""}>${escHtml(ap.ssid)} (${ap.rssi} dBm)</option>`),
        ].join("")
      : "";

    return `
      <div class="ot-summary-bar">
        <span>${svgIcon("check", 15)} Wi-Fi address (MAC) <strong class="num">${escHtml(p.wifi_mac || "")}</strong></span>
        <span>Model <strong class="num">${escHtml(p.model_code || "WSM02")}${p.bootloader_version ? ` (bootloader ${escHtml(p.bootloader_version)})` : ""}</strong></span>
        <span>${escHtml(authText)}</span>
        <span>${escHtml(needsFlashText)}</span>
      </div>

      <div class="ot-grid-2">
        <div class="ot-panel">
          <h4>Bed and name</h4>
          <div class="ot-radio-cards">
            <label class="ot-radio-card ${this._form.bedMode === "shared" ? "active" : ""} ${this._beds.length === 0 ? "disabled" : ""}">
              <input type="radio" name="ot-bed-mode" value="shared" ${this._form.bedMode === "shared" ? "checked" : ""} ${this._beds.length === 0 ? "disabled" : ""} />
              ${svgIcon("bed-shared", 20)}
              <div>
                <strong>Same bed as another mat</strong>
                <small>Goes next to a mat you already set up. Adds the "Anyone in bed" and "Both in bed" sensors.</small>
              </div>
            </label>
            <label class="ot-radio-card ${this._form.bedMode === "separate" ? "active" : ""}">
              <input type="radio" name="ot-bed-mode" value="separate" ${this._form.bedMode === "separate" ? "checked" : ""} />
              ${svgIcon("bed-single", 20)}
              <div>
                <strong>Separate bed</strong>
                <small>A guest room, a second bed, or any bed on its own</small>
              </div>
            </label>
          </div>

          ${
            this._form.bedMode === "shared" && this._beds.length > 0
              ? `
            <div class="ot-field">
              <label>Bed to join</label>
              <select id="ot-partner-bed" class="ot-input">${bedOptions}</select>
            </div>
            <div class="ot-field">
              <label>Which side of the bed is this mat on?</label>
              <div class="ot-seg">
                <button type="button" class="${this._form.bedSide === "left" ? "active" : ""}" data-bed-side="left">Left side</button>
                <button type="button" class="${this._form.bedSide === "right" ? "active" : ""}" data-bed-side="right">Right side</button>
              </div>
            </div>`
              : `
            <div class="ot-field">
              <label>Bed name</label>
              <input id="ot-bed-name" class="ot-input" placeholder="Guest bed" value="${escHtml(this._form.bedName)}" />
            </div>`
          }

          <div class="ot-field">
            <label>Person who sleeps here (optional)</label>
            <div class="ot-person-row">
              <span id="ot-wizard-person-preview">${this._renderPersonAvatarHtml(selPerson, this._form.userName || this._form.name)}</span>
              <select id="ot-person" class="ot-input">${personOptions}</select>
            </div>
          </div>

          <div class="ot-field-row">
            <div class="ot-field">
              <label>Mat name</label>
              <input id="ot-mat-name" class="ot-input" placeholder="Master bedroom sleep mat" value="${escHtml(this._form.name)}" />
            </div>
            <div class="ot-field">
              <label>Room (area)</label>
              <select id="ot-area" class="ot-input">${areaOptions}</select>
            </div>
          </div>
        </div>

        <div class="ot-panel">
          <h4>Wi-Fi for the mat</h4>
          <p class="ot-muted-text">The mat only works on 2.4 GHz Wi-Fi. It sends its data to Home Assistant on your home network, not to the Withings cloud.</p>
          ${
            p.scan_warning
              ? `<div class="ot-alert ot-alert-info">
                   <p>${escHtml(p.scan_warning)}</p>
                   <button class="ot-btn ot-btn-secondary" data-action="retry-probe">Check again</button>
                 </div>`
              : ""
          }
          ${
            aps.length
              ? `<div class="ot-field">
                   <label>Networks the mat can see</label>
                   <select id="ot-wifi-pick" class="ot-input">${apOptions}</select>
                 </div>`
              : ""
          }
          <div class="ot-field">
            <label>Wi-Fi name (2.4 GHz only)</label>
            <input id="ot-wifi-ssid" class="ot-input" placeholder="Network name" value="${escHtml(this._form.ssid)}" />
          </div>
          <div class="ot-field">
            <label>Wi-Fi password</label>
            <input id="ot-wifi-pass" class="ot-input" type="password" placeholder="Leave empty if there is no password" value="${escHtml(this._form.password)}" />
          </div>
          <div class="ot-field">
            <label>How the mat talks to Home Assistant</label>
            <select id="ot-transport" class="ot-input">
              <option value="https" ${this._form.transport === "https" ? "selected" : ""}>Secure HTTPS, port 8445 (recommended)</option>
              ${this._httpEnabled ? `<option value="http" ${this._form.transport === "http" ? "selected" : ""}>Plain HTTP (only if the secure way fails)</option>` : ""}
            </select>
          </div>
        </div>
      </div>

      <p class="ot-muted-text">Keep the mat plugged in and near your Bluetooth adapter or proxy until setup is finished.</p>
      <div class="ot-foot">
        <button class="ot-btn ot-btn-ghost" data-action="back-discover">Back</button>
        <button class="ot-btn ot-btn-primary" data-action="start-setup">Start setup</button>
      </div>
    `;
  }

  _checkIconHtml(status) {
    if (status === "pass") return svgIcon("check", 16);
    if (status === "running") return svgIcon("spin", 16);
    if (status === "fail") return svgIcon("err", 16);
    if (status === "warn") return svgIcon("warn", 16);
    return `<span class="ot-dot"></span>`;
  }

  _formatCkptText(job) {
    if (job.stage === "cancelled") {
      return "Setup was cancelled. Nothing more was changed on the mat.";
    }
    if (job.stage === "waiting_reboot") {
      return `Firmware v${job.target_fw || 105} sent. Waiting for the mat to restart and run it...`;
    }
    if (job.flash_completed && job.stage !== "flashing") {
      return `Firmware v${job.target_fw || 105} is running on the mat`;
    }
    return "";
  }

  _progressMeta(job) {
    const uiMode =
      job.stage === "action_needed" && job.action_needed
        ? "action_needed"
        : job.stage === "failed"
        ? "failed"
        : "running";
    const flashVis =
      job.stage === "flashing" || (job.bytes_total > 0 && !job.flash_completed) ? "1" : "0";
    const errKey =
      uiMode === "failed"
        ? `${job.error_code || ""}:${job.error || ""}`
        : uiMode === "action_needed"
        ? `${job.action_needed?.kind || ""}:${job.action_needed?.title || ""}`
        : "";
    // A cancelled setup gets its own key, so the view is drawn again with the Start again button.
    const runKey = job.running ? "1" : job.stage === "cancelled" ? "c" : "0";
    const gerrKey = this._error || "";
    return { uiMode, flashVis, errKey, runKey, gerrKey };
  }

  _patchProgressInPlace(progView) {
    const job = this._job || {};
    const overall = Number(job.overall_pct || 0);
    const checks = job.checks || {};

    const titleEl = progView.querySelector("#ot-prog-title");
    if (titleEl) titleEl.textContent = job.status_label || "Setting up Sleep Mat";
    const pctEl = progView.querySelector("#ot-prog-pct");
    if (pctEl) pctEl.textContent = `${overall}%`;
    const mainFill = progView.querySelector("#ot-prog-main-fill");
    if (mainFill) mainFill.style.width = `${overall}%`;

    const flashBytes = progView.querySelector("#ot-flash-bytes");
    if (flashBytes) {
      flashBytes.textContent = `${fmtBytes(job.bytes_sent)} / ${fmtBytes(job.bytes_total)} (${Number(job.flash_pct || 0).toFixed(1)}%)`;
    }
    const flashFill = progView.querySelector("#ot-flash-fill");
    if (flashFill) flashFill.style.width = `${Number(job.flash_pct || 0)}%`;

    CHECK_ORDER.forEach((item) => {
      const row = progView.querySelector(`[data-check-key="${item.key}"]`);
      if (!row) return;
      const st = checks[item.key] || { status: "pending", detail: "Waiting" };
      if (row.dataset.status !== st.status) {
        row.dataset.status = st.status;
        row.className = `ot-check-row st-${st.status}`;
        const ico = row.querySelector(".ot-check-ico");
        if (ico) ico.innerHTML = this._checkIconHtml(st.status);
      }
      const det = row.querySelector(".ot-check-detail");
      if (det) det.textContent = st.detail || "";
    });

    const ckptEl = progView.querySelector("#ot-prog-ckpt");
    if (ckptEl) ckptEl.textContent = this._formatCkptText(job);
  }

  _renderStepProgress() {
    const job = this._job || {};
    const overall = Number(job.overall_pct || 0);
    const checks = job.checks || {};
    const meta = this._progressMeta(job);

    const checksHtml = CHECK_ORDER.map((item) => {
      const st = checks[item.key] || { status: "pending", detail: "Waiting" };
      const icon = this._checkIconHtml(st.status);
      return `
        <div class="ot-check-row st-${escHtml(st.status)}" data-check-key="${escHtml(item.key)}" data-status="${escHtml(st.status)}">
          <span class="ot-check-ico">${icon}</span>
          <span class="ot-check-label">${escHtml(item.label)}</span>
          <span class="ot-check-detail">${escHtml(st.detail || "")}</span>
        </div>
      `;
    }).join("");

    const flashBar =
      meta.flashVis === "1"
        ? `<div id="ot-flash-box" class="ot-flash-box">
             <div class="ot-bar-head">
               <span>Sending firmware over Bluetooth</span>
               <span id="ot-flash-bytes" class="num">${fmtBytes(job.bytes_sent)} / ${fmtBytes(job.bytes_total)} (${Number(job.flash_pct || 0).toFixed(1)}%)</span>
             </div>
             <div class="ot-progress-track"><div id="ot-flash-fill" class="ot-progress-fill" style="width:${Number(job.flash_pct || 0)}%"></div></div>
           </div>`
        : "";

    const actionCard =
      meta.uiMode === "action_needed"
        ? `<div class="ot-alert ot-alert-warn">
             <div class="ot-alert-head">${svgIcon("warn", 20)} <strong>${escHtml(job.action_needed.title)}</strong></div>
             <p>${escHtml(job.action_needed.detail)}</p>
             <div class="ot-foot-left">
               <button class="ot-btn ot-btn-primary" data-action="resume-setup">I replugged it, continue</button>
               ${this._reportButton()}
             </div>
           </div>`
        : "";

    const errorCard =
      meta.uiMode === "failed"
        ? `<div class="ot-alert ot-alert-err">
             <div class="ot-alert-head">${svgIcon("err", 20)} <strong>${escHtml(job.error || "Setup failed")}</strong></div>
             <p>${escHtml(job.action_hint || "")}</p>
             ${
               job.error_code === "wifi_failed" || job.error_code === "ap_not_found"
                 ? `<div class="ot-retry-wifi">
                      <input id="ot-retry-ssid" class="ot-input" placeholder="Wi-Fi name" value="${escHtml(this._form.ssid)}" />
                      <input id="ot-retry-pass" class="ot-input" type="password" placeholder="Wi-Fi password" value="${escHtml(this._form.password)}" />
                      <button class="ot-btn ot-btn-primary" data-action="retry-wifi">Try Wi-Fi again</button>
                    </div>
                    <div class="ot-foot-left">${this._reportButton()}</div>`
                 : `<div class="ot-foot-left">
                      <button class="ot-btn ot-btn-primary" data-action="resume-setup">Retry from where it stopped</button>
                      <button class="ot-btn ot-btn-ghost" data-action="edit-placement">Change settings</button>
                      ${this._reportButton()}
                    </div>`
             }
           </div>`
        : "";

    return `
      <div id="ot-prog-view" class="ot-prog-view"
        data-ui-mode="${escHtml(meta.uiMode)}"
        data-flash-vis="${escHtml(meta.flashVis)}"
        data-err-key="${escHtml(meta.errKey)}"
        data-run-key="${escHtml(meta.runKey)}"
        data-gerr-key="${escHtml(meta.gerrKey)}">
        <div class="ot-prog-header">
          <div>
            <h3 id="ot-prog-title">${escHtml(job.status_label || "Setting up your sleep mat")}</h3>
            <p id="ot-prog-sub" class="ot-muted-text">${escHtml([this._form.name || this._selectedAddr, this._form.bedMode === "shared" ? `${this._form.bedName} (${this._form.bedSide})` : this._form.bedName].filter(Boolean).join(" · "))}</p>
          </div>
          <div class="ot-pct-stack">
            <span id="ot-prog-pct" class="ot-pct-big num">${overall}%</span>
            <span class="ot-pct-lbl">Done so far</span>
          </div>
        </div>
        <div class="ot-progress-track ot-progress-main"><div id="ot-prog-main-fill" class="ot-progress-fill" style="width:${overall}%"></div></div>
        ${flashBar}
        ${job.running && meta.uiMode === "running" ? `<p class="ot-muted-text">Keep the mat plugged in. There is nothing to do here unless a message appears.</p>` : ""}
        ${actionCard}
        ${errorCard}
        <div class="ot-checks-list">${checksHtml}</div>
        <div class="ot-foot">
          <span id="ot-prog-ckpt" class="ot-muted-text num">${escHtml(this._formatCkptText(job))}</span>
          ${job.running ? `<button class="ot-btn ot-btn-ghost" data-action="cancel-setup">Cancel setup</button>` : ""}
          ${job.stage === "cancelled" ? `<button class="ot-btn ot-btn-primary" data-action="edit-placement">Start again</button>` : ""}
        </div>
      </div>
    `;
  }

  _renderStepComplete() {
    const job = this._job || {};
    const src = this._importSources;
    const entries = src?.withings_entries || [];
    const hasHaWithings = Boolean(src?.has_withings_integration) || (src?.recorder_stat_count || 0) > 0;
    const selEntry = entries.find((e) => e.entry_id === this._selectedWithingsEntry) || entries[0] || null;
    const nonSleepCount = selEntry ? Math.max(0, Number(selEntry.total_entities || 0) - Number(selEntry.sleep_entities || 0)) : 0;
    const imp = this._importResult;
    const impYearSpan = imp?.earliest_epoch
      ? `(${new Date(imp.earliest_epoch * 1000).getFullYear()} - ${new Date((imp.latest_epoch || imp.earliest_epoch) * 1000).getFullYear()})`
      : "";

    const migratePanel = hasHaWithings
      ? `<div class="ot-panel ot-wizard-migrate">
           <h4>Bring over your old Withings sleep history (optional)</h4>
           <p class="ot-muted-text">Found ${entries.length} Withings account${entries.length === 1 ? "" : "s"} in Home Assistant and ${src?.recorder_stat_count || 0} stored sleep entries. Copy the past nights into OpenThings before you disconnect Withings.</p>
           ${
             entries.length
               ? `<div class="ot-field-row">
                    <div class="ot-field">
                      <label>Withings account</label>
                      <select id="ot-wiz-ha-entry" class="ot-input" ${this._importBusy ? "disabled" : ""}>
                        ${entries.map((e) => `<option value="${escHtml(e.entry_id)}" ${selEntry?.entry_id === e.entry_id ? "selected" : ""}>${escHtml(e.title)} (${e.cloud_api_available ? "online and stored data" : "stored data"})</option>`).join("")}
                      </select>
                    </div>
                    <div class="ot-field">
                      <label>How far back</label>
                      <select id="ot-wiz-ha-days" class="ot-input" ${this._importBusy ? "disabled" : ""}>
                        <option value="365" ${Number(this._importLookback) === 365 ? "selected" : ""}>Last year</option>
                        <option value="1825" ${Number(this._importLookback) === 1825 ? "selected" : ""}>Last 5 years</option>
                        <option value="3650" ${Number(this._importLookback) === 3650 ? "selected" : ""}>Up to 10 years</option>
                      </select>
                    </div>
                  </div>`
               : `<div class="ot-field">
                    <label>How far back</label>
                    <select id="ot-wiz-ha-days" class="ot-input" ${this._importBusy ? "disabled" : ""}>
                      <option value="365" ${Number(this._importLookback) === 365 ? "selected" : ""}>Last year</option>
                      <option value="1825" ${Number(this._importLookback) === 1825 ? "selected" : ""}>Last 5 years</option>
                      <option value="3650" ${Number(this._importLookback) === 3650 ? "selected" : ""}>Up to 10 years</option>
                    </select>
                  </div>`
           }
           ${this._importError ? `<div class="ot-alert ot-alert-err"><p>${escHtml(this._importError)}</p></div>` : ""}
           ${
             imp
               ? `<div class="ot-wiz-preview num">
                    <strong>${imp.dry_run ? "Preview (nothing saved yet)" : "Import finished"}</strong>
                    <span>Nights found: <b>${imp.nights_found}</b> · Merged: <b>${imp.nights_merged}</b> · Data points: <b>${imp.dry_run ? imp.statistics_planned : imp.statistics_written}</b> ${escHtml(impYearSpan)}</span>
                  </div>`
               : ""
           }
           <div class="ot-foot">
             <button class="ot-btn ot-btn-secondary" data-action="wiz-import-preview" ${this._importBusy ? "disabled" : ""}>Preview</button>
             <button class="ot-btn ot-btn-primary" data-action="wiz-import-run" ${this._importBusy ? "disabled" : ""}>${this._importBusy ? "Importing..." : "Import history"}</button>
           </div>
           ${
             selEntry
               ? `<div class="ot-danger-box">
                    <div class="ot-row-main">
                      <strong>Remove the old Withings integration</strong>
                      <p class="ot-muted-text">${escHtml(selEntry.title)} has ${selEntry.total_entities} entities (${selEntry.sleep_entities} for sleep).</p>
                      ${nonSleepCount > 0 ? `<p class="ot-warn-txt">Careful: this account also has ${nonSleepCount} entities that are not sleep (for example a scale or a blood pressure monitor). Removing it removes those too.</p>` : ""}
                    </div>
                    <label class="ot-toggle-line">
                      <input id="ot-wiz-clear-orphans" type="checkbox" ${this._clearOrphanStats ? "checked" : ""} />
                      <span>Also delete the old Withings statistics Home Assistant stored (leaves nothing behind)</span>
                    </label>
                    <div class="ot-foot-left">
                      ${
                        this._removeConfirm
                          ? `<button class="ot-btn ot-btn-danger" data-action="wiz-remove-confirm" ${this._importBusy ? "disabled" : ""}>Yes, remove it</button>
                             <button class="ot-btn ot-btn-ghost" data-action="wiz-remove-cancel" ${this._importBusy ? "disabled" : ""}>Cancel</button>`
                          : `<button class="ot-btn ot-btn-secondary" data-action="wiz-remove-ask" ${this._importBusy ? "disabled" : ""}>Remove Withings integration</button>`
                      }
                    </div>
                  </div>`
               : ""
           }
         </div>`
      : "";

    return `
      <div class="ot-complete-box">
        <div class="ot-complete-ico">${svgIcon("check", 34)}</div>
        <h3>${escHtml(job.name || this._form.name)} is ready</h3>
        <p class="ot-muted-text">
          Added to Home Assistant. Wi-Fi address <span class="num">${escHtml(job.wifi_mac || "")}</span>, firmware <span class="num">v${escHtml(job.current_fw || job.target_fw || "")}</span>.
          ${job.bed_mode === "shared" ? `Set as the <strong>${escHtml(job.bed_side)}</strong> side of <strong>${escHtml(job.bed_name)}</strong>.` : ""}
        </p>
        ${(job.warnings || []).map((w) => `<div class="ot-alert ot-alert-warn">${escHtml(w)}</div>`).join("")}
        ${this._removeResult ? `<div class="ot-alert ot-alert-info"><p>${escHtml(this._removeResult)}</p></div>` : ""}
        ${migratePanel}
        <div class="ot-complete-actions">
          <button class="ot-btn ot-btn-secondary" data-action="open-importer">Import a Withings export file (.zip / .csv)</button>
          <button class="ot-btn ot-btn-primary" data-action="done">Done</button>
        </div>
      </div>
    `;
  }

  _render() {
    if (!this.shadowRoot) return;
    if (!this._open) {
      this.shadowRoot.innerHTML = "";
      this._lastScrolledStep = -1;
      this._lastRenderedStep = -1;
      return;
    }

    const steps = ["Find mat", "Check mat", "Bed and Wi-Fi", "Install", "Done"];
    if (!this.shadowRoot.querySelector(".ot-dialog")) {
      const stepperHtml = steps
        .map(
          (label, i) => `
            <div class="ot-step ${i === this._step ? "active" : i < this._step ? "done" : ""}" data-step-idx="${i}">
              <span class="ot-step-num num">${i + 1}</span>
              <span>${label}</span>
            </div>`
        )
        .join("");

      this.shadowRoot.innerHTML = `
      <style>
        :host {
          --ot-bg: var(--card-background-color, #ffffff);
          --ot-surface: var(--secondary-background-color, #f4f6f9);
          --ot-fg: var(--primary-text-color, #0f172a);
          --ot-muted: var(--secondary-text-color, #475569);
          --ot-border: var(--divider-color, rgba(15, 23, 42, 0.12));
          --ot-accent: var(--primary-color, #0284c7);
          --ot-accent-solid: #0369a1;
          --ot-ok: #059669;
          --ot-warn: #d97706;
          --ot-err: #dc2626;
          font-family: var(--ha-card-font-family, Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
          color: var(--ot-fg);
        }
        * { box-sizing: border-box; }
        .num { font-variant-numeric: tabular-nums; }
        .ot-backdrop {
          position: fixed; inset: 0; z-index: 9999;
          background: rgba(2, 6, 23, 0.62);
          display: flex; align-items: center; justify-content: center;
          padding: 16px;
        }
        .ot-dialog {
          width: min(760px, 100%);
          max-height: 92vh;
          overflow: hidden;
          display: flex; flex-direction: column;
          background: var(--ot-bg);
          color: var(--ot-fg);
          border-radius: 16px;
          border: 1px solid var(--ot-border);
          box-shadow: 0 24px 54px rgba(2, 6, 23, 0.34);
        }
        .ot-dlg-head {
          display: flex; align-items: center; justify-content: space-between;
          padding: 16px 20px; border-bottom: 1px solid var(--ot-border);
          flex-shrink: 0;
        }
        .ot-dlg-title { font-size: 18px; font-weight: 700; letter-spacing: -0.02em; }
        .ot-icon-btn {
          background: transparent; border: 1px solid transparent; color: var(--ot-muted);
          width: 34px; height: 34px; border-radius: 8px; cursor: pointer;
          display: inline-flex; align-items: center; justify-content: center;
        }
        .ot-icon-btn:hover { background: var(--ot-surface); color: var(--ot-fg); }
        .ot-stepper {
          display: flex; gap: 6px; padding: 10px 20px;
          background: var(--ot-surface); border-bottom: 1px solid var(--ot-border);
          overflow-x: auto; flex-shrink: 0;
          -webkit-overflow-scrolling: touch; touch-action: pan-x; scrollbar-width: none;
        }
        .ot-stepper::-webkit-scrollbar { display: none; }
        .ot-step {
          display: inline-flex; align-items: center; gap: 6px; flex-shrink: 0;
          font-size: 12px; font-weight: 600; color: var(--ot-muted);
          padding: 4px 10px; border-radius: 999px; white-space: nowrap;
        }
        .ot-step.active { background: color-mix(in srgb, var(--ot-accent) 16%, transparent); color: var(--ot-accent); }
        .ot-step.done { color: var(--ot-ok); }
        .ot-step-num {
          width: 18px; height: 18px; border-radius: 999px; font-size: 11px;
          display: inline-flex; align-items: center; justify-content: center;
          background: rgba(128,128,128,0.16);
        }
        .ot-step.active .ot-step-num { background: var(--ot-accent-solid); color: #fff; }
        .ot-step.done .ot-step-num { background: var(--ot-ok); color: #fff; }
        .ot-dlg-body {
          flex: 1 1 auto; min-height: 0;
          padding: 20px; overflow-y: auto;
          -webkit-overflow-scrolling: touch; overscroll-behavior: contain;
          display: flex; flex-direction: column; gap: 16px;
        }
        h3 { margin: 0 0 4px; font-size: 17px; font-weight: 700; letter-spacing: -0.02em; }
        h4 { margin: 0 0 12px; font-size: 14px; font-weight: 700; }
        p { margin: 0; line-height: 1.5; font-size: 13px; }
        .ot-muted-text { color: var(--ot-muted); font-size: 13px; }
        .ot-sec-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
        .ot-head-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
        .ot-pill {
          display: inline-flex; align-items: center; gap: 5px;
          font-size: 12px; font-weight: 600; padding: 4px 10px; border-radius: 999px;
        }
        .ot-ok { background: color-mix(in srgb, var(--ot-ok) 15%, transparent); color: var(--ot-ok); }
        .ot-warn { background: color-mix(in srgb, var(--ot-warn) 15%, transparent); color: var(--ot-warn); }
        .ot-accent { background: color-mix(in srgb, var(--ot-accent) 15%, transparent); color: var(--ot-accent); }
        .ot-muted { background: var(--ot-surface); color: var(--ot-muted); }
        .ot-btn {
          display: inline-flex; align-items: center; gap: 6px; cursor: pointer;
          border-radius: 10px; font-size: 13px; font-weight: 600; padding: 9px 14px;
          border: 1px solid transparent; transition: filter 140ms ease;
        }
        .ot-btn:hover { filter: brightness(0.95); }
        .ot-btn-primary { background: var(--ot-accent-solid); color: #fff; }
        .ot-btn-secondary { background: var(--ot-surface); color: var(--ot-fg); border-color: var(--ot-border); }
        .ot-btn-ghost { background: transparent; color: var(--ot-muted); border-color: var(--ot-border); }
        .ot-upload-btn input { display: none; }
        .ot-list { display: flex; flex-direction: column; gap: 8px; }
        .ot-list-row {
          width: 100%; text-align: left; cursor: pointer; background: var(--ot-surface);
          border: 1px solid var(--ot-border); border-radius: 12px; padding: 12px 14px;
          display: flex; justify-content: space-between; align-items: center; gap: 12px;
          color: var(--ot-fg);
        }
        .ot-list-row:hover { border-color: var(--ot-accent); }
        .ot-row-title { font-size: 14px; font-weight: 600; }
        .ot-row-sub { font-size: 12px; color: var(--ot-muted); margin-top: 2px; }
        .ot-row-right { display: flex; align-items: center; gap: 10px; }
        .ot-btn-inline { font-size: 12px; font-weight: 700; color: var(--ot-accent); white-space: nowrap; flex-shrink: 0; }
        .ot-empty {
          padding: 28px 18px; border-radius: 12px; background: var(--ot-surface);
          border: 1px solid var(--ot-border); display: flex; align-items: center; gap: 14px;
        }
        .ot-toggle-line { display: flex; align-items: center; gap: 8px; font-size: 12px; color: var(--ot-muted); cursor: pointer; }
        .ot-two-paths { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 12px; margin-top: 12px; }
        .ot-path-card {
          background: var(--ot-bg); border: 1px solid var(--ot-border); border-radius: 12px;
          padding: 14px; display: flex; flex-direction: column; gap: 10px;
        }
        .ot-path-rec { border-color: var(--ot-accent); }
        .ot-path-title { font-size: 13px; font-weight: 700; }
        .ot-alert {
          border-radius: 12px; padding: 14px; display: flex; flex-direction: column; gap: 8px;
          border: 1px solid var(--ot-border); background: var(--ot-surface); flex-shrink: 0;
        }
        .ot-alert-info { border-color: var(--ot-accent); }
        .ot-alert-warn { border-color: var(--ot-warn); }
        .ot-alert-err { border-color: var(--ot-err); }
        .ot-alert-head { display: flex; align-items: center; gap: 8px; font-size: 14px; }
        .ot-alert-head svg, .ot-check-ico svg, .ot-summary-bar svg { flex-shrink: 0; }
        .ot-summary-bar {
          display: flex; flex-wrap: wrap; gap: 12px; padding: 10px 14px;
          border-radius: 10px; background: var(--ot-surface); font-size: 12px;
          align-items: center;
        }
        .ot-summary-bar > span { display: inline-flex; align-items: center; gap: 5px; }
        .ot-grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 14px; }
        .ot-panel { background: var(--ot-surface); border: 1px solid var(--ot-border); border-radius: 12px; padding: 14px; display: flex; flex-direction: column; gap: 10px; }
        .ot-radio-cards { display: flex; flex-direction: column; gap: 8px; }
        .ot-radio-card {
          display: flex; align-items: flex-start; gap: 10px; padding: 10px; border-radius: 10px;
          background: var(--ot-bg); border: 1px solid var(--ot-border); cursor: pointer;
        }
        .ot-radio-card.active { border-color: var(--ot-accent); }
        .ot-radio-card.disabled { opacity: 0.48; cursor: not-allowed; }
        .ot-radio-card strong { display: block; font-size: 13px; }
        .ot-radio-card small { font-size: 12px; color: var(--ot-muted); line-height: 1.35; display: block; }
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
          border: 1px solid var(--ot-border); background: var(--ot-bg); color: var(--ot-fg);
          font-size: 13px; font-family: inherit;
        }
        .ot-input:focus { outline: 2px solid var(--ot-accent); outline-offset: 1px; }
        .ot-seg { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }
        .ot-seg button {
          padding: 8px; border-radius: 8px; border: 1px solid var(--ot-border);
          background: var(--ot-bg); color: var(--ot-fg); font-weight: 600; font-size: 12px; cursor: pointer;
        }
        .ot-seg button.active { background: var(--ot-accent-solid); color: #fff; border-color: var(--ot-accent-solid); }
        .ot-foot { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-top: 4px; flex-shrink: 0; }
        .ot-foot-left { display: flex; gap: 8px; margin-top: 6px; flex-wrap: wrap; }
        .ot-prog-view { display: flex; flex-direction: column; gap: 16px; }
        .ot-prog-header { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-shrink: 0; }
        .ot-pct-stack { display: flex; flex-direction: column; align-items: flex-end; line-height: 1.05; flex-shrink: 0; }
        .ot-pct-big { font-size: 24px; font-weight: 800; color: var(--ot-accent); }
        .ot-pct-lbl { font-size: 11px; font-weight: 600; color: var(--ot-muted); margin-top: 2px; white-space: nowrap; }
        .ot-progress-track { width: 100%; height: 8px; border-radius: 999px; background: var(--ot-surface); overflow: hidden; border: 1px solid var(--ot-border); flex-shrink: 0; }
        .ot-progress-main { height: 11px; }
        .ot-progress-fill { height: 100%; background: var(--ot-accent); transition: width 260ms ease-out; }
        .ot-flash-box { padding: 10px 12px; border-radius: 10px; background: var(--ot-surface); display: flex; flex-direction: column; gap: 6px; flex-shrink: 0; }
        .ot-bar-head { display: flex; justify-content: space-between; font-size: 12px; font-weight: 600; gap: 8px; }
        .ot-checks-list { display: flex; flex-direction: column; gap: 6px; flex-shrink: 0; }
        .ot-check-row {
          display: grid; grid-template-columns: 20px 1fr auto; align-items: center; gap: 10px;
          padding: 8px 10px; border-radius: 8px; background: var(--ot-surface); font-size: 12px;
        }
        .ot-check-ico { display: inline-flex; justify-content: center; }
        .ot-check-row.st-pass .ot-check-ico { color: var(--ot-ok); }
        .ot-check-row.st-running .ot-check-ico { color: var(--ot-accent); }
        .ot-check-row.st-fail .ot-check-ico { color: var(--ot-err); }
        .ot-check-row.st-warn .ot-check-ico { color: var(--ot-warn); }
        .ot-check-label { font-weight: 600; }
        .ot-check-detail { color: var(--ot-muted); text-align: right; }
        .ot-dot { width: 8px; height: 8px; border-radius: 999px; background: var(--ot-border); display: inline-block; }
        .ot-retry-wifi { display: grid; grid-template-columns: 1fr 1fr auto; gap: 8px; margin-top: 6px; }
        .ot-complete-box { text-align: center; padding: 18px 8px; display: flex; flex-direction: column; align-items: center; gap: 12px; }
        .ot-complete-ico {
          width: 60px; height: 60px; border-radius: 999px;
          background: color-mix(in srgb, var(--ot-ok) 16%, transparent); color: var(--ot-ok);
          display: inline-flex; align-items: center; justify-content: center;
        }
        .ot-complete-actions { display: flex; gap: 10px; flex-wrap: wrap; justify-content: center; margin-top: 6px; }
        .ot-wizard-migrate { width: 100%; text-align: left; }
        .ot-wiz-preview { padding: 9px 11px; border-radius: 9px; background: var(--ot-bg); border: 1px solid var(--ot-accent); display: flex; flex-direction: column; gap: 3px; font-size: 12px; }
        .ot-danger-box { margin-top: 4px; padding-top: 10px; border-top: 1px solid var(--ot-border); display: flex; flex-direction: column; gap: 8px; }
        .ot-warn-txt { color: var(--ot-warn); font-size: 12px; font-weight: 600; margin-top: 3px; }
        .ot-btn-danger { background: var(--ot-err); color: #fff; }
        .ot-spin { animation: ot-rot 0.9s linear infinite; }
        @keyframes ot-rot { to { transform: rotate(360deg); } }
        .ot-dlg-foot {
          flex-shrink: 0; display: flex; flex-direction: column; gap: 8px;
          padding: 6px 20px 8px; border-top: 1px solid var(--ot-border);
          max-height: 55vh; overflow-y: auto; overscroll-behavior: contain;
        }
        .ot-link {
          align-self: flex-start; min-height: 32px; padding: 4px 0; background: none; border: 0;
          color: var(--ot-muted); font: inherit; font-size: 12px; font-weight: 600; cursor: pointer;
          text-decoration: underline; text-underline-offset: 3px;
        }
        .ot-link:hover { color: var(--ot-fg); }
        .ot-details { font-size: 12px; color: var(--ot-muted); }
        .ot-details summary { cursor: pointer; font-weight: 600; padding: 4px 0; }
        .ot-details-body { display: flex; flex-direction: column; gap: 8px; align-items: flex-start; padding: 6px 0; }
        ${SUPPORT_REPORT_CSS}
        @media (max-width: 560px) {
          .ot-dlg-foot { padding: 4px 12px 8px; }
          .ot-link { min-height: 36px; }
          .ot-stepper { padding: 8px 12px; gap: 4px; }
          .ot-step { padding: 4px 8px; font-size: 11px; }
          .ot-field-row, .ot-retry-wifi { grid-template-columns: 1fr; }
          .ot-check-row { grid-template-columns: 20px 1fr; }
          .ot-check-detail { grid-column: 2; text-align: left; }
        }
      </style>
      <div class="ot-backdrop" role="dialog" aria-modal="true" aria-label="${OT_BRAND.brandName} Sleep Mat Setup">
        <div class="ot-dialog">
          <div class="ot-dlg-head">
            <span class="ot-dlg-title">${OT_BRAND.brandName} Sleep Mat Setup</span>
            <button class="ot-icon-btn" data-action="close" aria-label="Close">${svgIcon("close", 18)}</button>
          </div>
          <div class="ot-stepper">${stepperHtml}</div>
          <div class="ot-dlg-body"></div>
          <div class="ot-dlg-foot">
            <div id="ot-report-slot"></div>
            <button type="button" class="ot-link" data-action="report-toggle">Problem? Copy a report for GitHub</button>
          </div>
        </div>
      </div>
      `;
      this._bindShellHandlers(this.shadowRoot);
      this._report.mount(this.shadowRoot.querySelector("#ot-report-slot"));
    }

    // Update stepper active/done states in-place without destroying scroll position.
    this.shadowRoot.querySelectorAll(".ot-stepper .ot-step").forEach((el) => {
      const idx = Number(el.getAttribute("data-step-idx"));
      el.classList.toggle("active", idx === this._step);
      el.classList.toggle("done", idx < this._step);
    });
    if (this._step !== this._lastScrolledStep) {
      this._lastScrolledStep = this._step;
      const activeStep = this.shadowRoot.querySelector(".ot-stepper .ot-step.active");
      if (activeStep?.scrollIntoView) {
        activeStep.scrollIntoView({ behavior: "smooth", inline: "center", block: "nearest" });
      }
    }

    const bodyEl = this.shadowRoot.querySelector(".ot-dlg-body");
    if (!bodyEl) return;

    // Fast path during Step 3 live updates: mutate in-place so vertical scroll & touch swipes never reset.
    if (this._step === 3) {
      const existingProg = bodyEl.querySelector("#ot-prog-view");
      const meta = this._progressMeta(this._job || {});
      if (
        existingProg &&
        existingProg.dataset.uiMode === meta.uiMode &&
        existingProg.dataset.flashVis === meta.flashVis &&
        existingProg.dataset.errKey === meta.errKey &&
        existingProg.dataset.runKey === meta.runKey &&
        existingProg.dataset.gerrKey === meta.gerrKey
      ) {
        this._patchProgressInPlace(existingProg);
        return;
      }
    }

    const bodyHtml =
      this._step === 0
        ? this._renderStepDiscover()
        : this._step === 1
        ? this._renderStepPreflight()
        : this._step === 2
        ? this._renderStepPlacement()
        : this._step === 3
        ? this._renderStepProgress()
        : this._renderStepComplete();

    const prevScrollTop = bodyEl.scrollTop;
    const sameStep = this._step === this._lastRenderedStep;
    bodyEl.innerHTML = `
      ${this._error ? `<div class="ot-alert ot-alert-err"><div class="ot-alert-head">${svgIcon("err", 18)} <strong>Something went wrong</strong></div><p>${escHtml(this._error)}</p><div class="ot-foot-left">${this._reportButton()}</div></div>` : ""}
      ${bodyHtml}
    `;
    this._bindBodyHandlers(bodyEl);
    this._lastRenderedStep = this._step;
    bodyEl.scrollTop = sameStep ? prevScrollTop : 0;
  }
}

if (!customElements.get(OT_BRAND.wizardTag)) {
  customElements.define(OT_BRAND.wizardTag, OpenThingsOnboardingWizard);
}
