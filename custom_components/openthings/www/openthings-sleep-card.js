import { OT_BRAND } from "./openthings-brand.js";
import "./openthings-onboarding-wizard.js?v=0.2.1";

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

function fmtDateShort(epoch) {
  if (!epoch || epoch <= 0) return "--";
  const d = new Date(Number(epoch) * 1000);
  return d.toLocaleDateString([], { month: "short", day: "numeric" });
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
    default:
      return `<svg ${s}><circle cx="12" cy="12" r="9"/></svg>`;
  }
}

export class OpenThingsSleepCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this._hass = null;
    this._data = null;
    this._deviceList = null;
    this._selectedMac = "";
    this._selectedBedId = "";
    this._selectedNightId = "";
    this._scoreMode = "withings"; // "withings" | "recovery"
    this._curveMetric = "hr"; // "hr" | "rr" | "hrv" | "snoring"
    this._scrubIdx = null;
    this._scrubRaf = null;
    this._drawerOpen = false;
    this._drawerTab = "bed"; // "bed" | "import" | "device"
    this._importTab = "ha"; // "ha" | "file"
    this._importSources = null;
    this._importPreview = null;
    this._importLoading = false;
    this._importError = "";
    this._hwNotice = "";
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
      this._selectedMac = config.mac;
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

  set hass(hass) {
    const first = !this._hass && hass;
    this._hass = hass;
    const wiz = this.shadowRoot?.querySelector(OT_BRAND.wizardTag);
    if (wiz) wiz.hass = hass;
    const isVisible = typeof document === "undefined" || document.visibilityState !== "hidden";
    const modalOpen = this._drawerOpen || Boolean(wiz?._open);
    if (first || (isVisible && !modalOpen && Date.now() - this._lastFetch > 15000 && !this._loading)) {
      this._fetchData(first);
    }
  }

  getCardSize() {
    return 7;
  }

  async _fetchData(force = false) {
    if (!this._hass || (this._loading && !force)) return;
    this._loading = true;
    this._lastFetch = Date.now();
    try {
      const res = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/get_sleep_data`,
        ...(this._selectedMac ? { mac: this._selectedMac } : {}),
        ...(this._selectedBedId && !this._selectedMac ? { bed_id: this._selectedBedId } : {}),
        ...(this._selectedNightId ? { night_id: this._selectedNightId } : {}),
      });
      this._data = res;
      this._error = "";
      if (res?.device?.mac && !this._selectedMac) {
        this._selectedMac = res.device.mac;
      }
      if (res?.bed?.bed_id && !this._selectedBedId) {
        this._selectedBedId = res.bed.bed_id;
      }
    } catch (err) {
      this._error = err?.message || "Could not load OpenThings sleep telemetry.";
    } finally {
      this._loading = false;
      this._render();
    }
  }

  async _fetchDevicesAndAreas() {
    if (!this._hass) return;
    try {
      this._deviceList = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/list_devices`,
      });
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
    try {
      await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/update_bed_assignment`,
        mac: this._selectedMac,
        ...(name ? { name } : {}),
        bed_mode: bedMode,
        ...(bedName ? { bed_name: bedName } : {}),
        bed_side: bedSide,
        area_id: areaId,
      });
      await this._fetchData(true);
      await this._fetchDevicesAndAreas();
    } catch (err) {
      this._error = err?.message || "Failed to update bed placement.";
      this._render();
    }
  }

  async _toggleHardwareSetting(setting, nextValue) {
    if (!this._hass || !this._selectedMac) return;
    const dev = this._data?.device;
    const prev = Boolean(dev?.hardware_settings?.[setting]);
    if (dev?.hardware_settings) {
      dev.hardware_settings[setting] = nextValue;
    }
    this._hwNotice = "";
    this._render();
    try {
      const res = await this._hass.callWS({
        type: `${OT_BRAND.wsPrefix}/set_hardware_setting`,
        mac: this._selectedMac,
        setting,
        value: Boolean(nextValue),
      });
      if (dev && res?.hardware_settings) {
        dev.hardware_settings = res.hardware_settings;
      }
      this._hwNotice = "Saved. Takes effect on the mat's next session check-in.";
    } catch (err) {
      if (dev?.hardware_settings) {
        dev.hardware_settings[setting] = prev;
      }
      this._hwNotice = err?.message || "Failed to update hardware setting.";
    } finally {
      this._render();
    }
  }

  _renderHeader(dev, beds) {
    if (this._config.show_header === false) return "";
    const statusPill = dev
      ? dev.in_bed
        ? `<span class="ot-live-pill on"><i class="ot-dot-live"></i> In Bed · ${fmtAgo(dev.last_seen)}</span>`
        : `<span class="ot-live-pill"><i class="ot-dot-live"></i> Out of Bed · fw ${dev.firmware_version ?? "--"} · synced ${fmtAgo(dev.last_seen)}</span>`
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
          <button class="ot-btn ot-btn-soft" data-action="open-wizard">${svgIco("plus", 15)} Add Mat</button>
          <button class="ot-btn ot-btn-soft" data-action="open-import">${svgIco("import", 15)} Import</button>
          <button class="ot-btn-ico" data-action="open-settings" title="Settings">${svgIco("gear", 17)}</button>
        </div>
      </header>
    `;
  }

  _shortBedPersonName(member, bed) {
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

  _renderSharedBedStrip(dev, partner, bed) {
    if (!bed || !dev) return "";
    if (bed.layout !== "king" && bed.members?.length < 2) return "";

    const stageConfig = {
      deep: { label: "Deep", color: "#4338ca" },
      rem: { label: "REM", color: "#8b5cf6" },
      light: { label: "Light", color: "#0ea5e9" },
      awake: { label: "Awake", color: "#f59e0b" },
    };

    const renderSlot = (sideLabel, member, snap, emptySide) => {
      if (!member) {
        return `
          <button type="button" class="ot-bed-half ot-bed-empty" data-pair-side="${esc(emptySide)}">
            <div class="ot-bed-pillow ot-pillow-ghost">
              <span class="ot-bed-person">${sideLabel} Side</span>
              <span class="ot-bed-status">Open</span>
            </div>
            <div class="ot-bed-mat ot-mat-ghost" aria-hidden="true"></div>
            <div class="ot-bed-duvet ot-duvet-empty">
              <span class="ot-btn-inline">+ Pair ${sideLabel} Side</span>
            </div>
          </button>`;
      }

      const isSelected = member.mac === dev.mac;
      const inBed = Boolean(snap?.in_bed ?? member.in_bed);
      const stageRaw = String(snap?.sleep_stage || (inBed ? "awake" : "not_in_bed")).toLowerCase();
      const stageMeta = !inBed
        ? { label: "Away", color: "#64748b" }
        : stageConfig[stageRaw] || { label: "In Bed", color: "#0ea5e9" };

      const hrRaw = Number(snap?.heart_rate);
      const hrVal = Number.isFinite(hrRaw) && hrRaw > 0 ? hrRaw : null;
      const rrRaw = Number(snap?.respiratory_rate);
      const rrVal = Number.isFinite(rrRaw) && rrRaw > 0 ? rrRaw : null;
      const pressVal =
        snap?.bladder_pressure !== null &&
        snap?.bladder_pressure !== undefined &&
        Number.isFinite(Number(snap.bladder_pressure))
          ? Number(snap.bladder_pressure)
          : null;
      const tempVal =
        snap?.mat_temperature !== null &&
        snap?.mat_temperature !== undefined &&
        Number.isFinite(Number(snap.mat_temperature))
          ? Number(snap.mat_temperature)
          : null;

      const hrClamp = Math.max(42, Math.min(130, hrVal || 64));
      const rrClamp = Math.max(8, Math.min(28, rrVal || 15));
      const hrDur = (60 / hrClamp).toFixed(2);
      const rrDur = (60 / rrClamp).toFixed(2);
      const pressScale =
        pressVal !== null ? Math.max(0.08, Math.min(1, (pressVal - 1000) / 11000)) : 0;

      const shortName = this._shortBedPersonName(member, bed);
      const wavePath =
        "M0,15 L22,15 L30,15 L35,11 L40,19 L45,4 L51,25 L57,12 L64,15 L122,15 L130,15 L135,11 L140,19 L145,4 L151,25 L157,12 L164,15 L200,15";

      const leftVital = inBed
        ? `<span class="ot-vital-main num"><span class="ot-heart-ico">${svgIco("heart", 12)}</span><b>${hrVal !== null ? Math.round(hrVal) : "--"}</b><small>bpm</small></span>`
        : `<span class="ot-vital-main muted num"><small>Press</small><b>${pressVal !== null ? Math.round(pressVal).toLocaleString() : "--"}</b></span>`;
      const rightVital = inBed
        ? rrVal !== null
          ? `<span class="ot-vital-sub num"><b>${rrVal.toFixed(0)}</b><small>br/m</small></span>`
          : pressVal !== null
          ? `<span class="ot-vital-sub num"><small>Press</small><b>${Math.round(pressVal).toLocaleString()}</b></span>`
          : ""
        : tempVal !== null
        ? `<span class="ot-vital-sub num">${tempVal.toFixed(1)}°C</span>`
        : "";

      const matTip = `Under-mattress horizontal chest mat (${sideLabel} side)${pressVal !== null ? `, pressure ${Math.round(pressVal)}` : ""}`;

      return `
        <button
          type="button"
          class="ot-bed-half ${isSelected ? "active" : ""} ${inBed ? "occupied" : "away"}"
          data-select-mac="${esc(member.mac)}"
          style="--ot-stage-col:${stageMeta.color};--ot-hr-dur:${hrDur}s;--ot-rr-dur:${rrDur}s;--ot-press-scale:${pressScale.toFixed(3)};"
          aria-pressed="${isSelected ? "true" : "false"}"
        >
          <div class="ot-bed-pillow">
            <span class="ot-bed-person">${esc(shortName)}</span>
            <span class="ot-bed-status ${inBed ? "live" : ""}"><i class="ot-pulse-dot"></i>${esc(stageMeta.label)}</span>
          </div>
          <div class="ot-bed-mat" title="${esc(matTip)}">
            <div class="ot-mat-aura" aria-hidden="true"></div>
            <svg class="ot-mat-wave" viewBox="0 0 200 28" preserveAspectRatio="none" aria-hidden="true">
              ${
                inBed
                  ? `<path d="${wavePath}" fill="none" stroke="var(--ot-stage-col)" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" opacity="0.22" />
                     <path d="${wavePath}" fill="none" stroke="var(--ot-stage-col)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="56 144" class="ot-wave-glide" />`
                  : `<line x1="0" y1="15" x2="200" y2="15" stroke="currentColor" stroke-width="1.4" stroke-dasharray="3 4" opacity="0.22" />`
              }
            </svg>
            <div class="ot-press-bar" aria-hidden="true">
              <div class="ot-press-fill"></div>
            </div>
          </div>
          <div class="ot-bed-duvet">
            ${leftVital}
            ${rightVital}
          </div>
        </button>`;
    };

    const byMac = {
      [dev.mac]: { member: { mac: dev.mac, name: dev.name, user_name: dev.user_name, bed_side: dev.bed_side, in_bed: dev.in_bed }, snap: this._data?.current },
      ...(partner ? { [partner.mac]: { member: partner, snap: partner.current } } : {}),
    };
    const leftObj = bed.left_mac ? byMac[bed.left_mac] : null;
    const rightObj = bed.right_mac ? byMac[bed.right_mac] : null;

    return `
      <div class="ot-bed-hero" role="region" aria-label="Shared bed live view">
        <div class="ot-bed-headboard" aria-hidden="true"></div>
        <div class="ot-bed-mattress">
          ${renderSlot("Left", leftObj?.member, leftObj?.snap, "left")}
          ${renderSlot("Right", rightObj?.member, rightObj?.snap, "right")}
        </div>
        <div class="ot-bed-footboard" aria-hidden="true"></div>
      </div>
    `;
  }

  _formatScrubReadout(series, idx, valsRaw, defaultText) {
    if (idx === null || idx < 0 || idx >= (series?.t?.length || 0)) {
      return defaultText;
    }
    const stLabel = STAGE_META[series.stage[idx]]?.label || "Away";
    const valNow = valsRaw[idx];
    const unit =
      this._curveMetric === "rr"
        ? "br/m"
        : this._curveMetric === "hrv"
        ? "ms"
        : this._curveMetric === "snoring"
        ? ""
        : "bpm";
    const valTxt =
      this._curveMetric === "snoring"
        ? Number(valNow) > 0
          ? "Snoring"
          : "Quiet"
        : valNow !== null && valNow !== undefined
        ? `${Number(valNow).toFixed(this._curveMetric === "rr" ? 1 : 0)} ${unit}`
        : `-- ${unit}`;
    return `${fmtTime(series.t[idx])} · ${stLabel} · ${valTxt}`;
  }

  _getCurveSeries(series) {
    if (!series) return [];
    if (this._curveMetric === "rr") return series.rr || [];
    if (this._curveMetric === "hrv") return series.hrv_rmssd || [];
    if (this._curveMetric === "snoring") {
      return (series.snoring || []).some((v) => v !== null && v !== undefined)
        ? series.snoring
        : series.mic_rms || [];
    }
    return series.hr || [];
  }

  _renderHypnogramSvg(detail) {
    const series = detail?.series;
    if (!series?.t?.length) {
      return `<div class="ot-chart-empty">Minute-by-minute telemetry appears here after the mat uploads sleep epochs.</div>`;
    }
    const len = series.t.length;
    const W = 720;
    const H = 196;
    const stageTop = 8;
    const stageH = 70;
    const curveTop = 98;
    const curveH = 84;

    const bars = [];
    const bw = Math.max(1.2, W / len);
    for (let i = 0; i < len; i++) {
      const st = series.stage[i];
      const meta = STAGE_META[st];
      if (!meta) continue;
      const x = (i / len) * W;
      const bandH = stageH / 4;
      const y = stageTop + meta.row * bandH;
      bars.push(`<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${(bw + 0.4).toFixed(1)}" height="${(bandH - 1.5).toFixed(1)}" rx="1.5" fill="${meta.color}" opacity="0.92" />`);
    }

    const valsRaw = this._getCurveSeries(series);
    const valid = valsRaw.filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v))).map(Number);
    let curvePath = "";
    let curveRange = "";
    if (valid.length >= 2) {
      const lo = Math.min(...valid);
      const hi = Math.max(...valid);
      const span = Math.max(1, hi - lo);
      const pts = [];
      for (let i = 0; i < len; i++) {
        const v = valsRaw[i];
        if (v === null || v === undefined || !Number.isFinite(Number(v))) continue;
        const x = (i / Math.max(1, len - 1)) * W;
        const y = curveTop + curveH - ((Number(v) - lo) / span) * (curveH - 10) - 5;
        pts.push(`${pts.length ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`);
      }
      curvePath = pts.join(" ");
      curveRange = this._curveMetric === "snoring" ? "Snoring / Sound" : `${Math.round(lo)} - ${Math.round(hi)}`;
    }

    const curveColor =
      this._curveMetric === "rr"
        ? "#0ea5e9"
        : this._curveMetric === "hrv"
        ? "#10b981"
        : this._curveMetric === "snoring"
        ? "#f59e0b"
        : "#f43f5e";
    const defaultText = `${fmtTime(series.t[0])} - ${fmtTime(series.t[len - 1])} · ${curveRange}`;
    const scrubX =
      this._scrubIdx !== null && this._scrubIdx >= 0 && this._scrubIdx < len
        ? (this._scrubIdx / Math.max(1, len - 1)) * W
        : 0;
    const scrubVis = this._scrubIdx !== null ? "visible" : "hidden";
    const scrubReadout = this._formatScrubReadout(series, this._scrubIdx, valsRaw, defaultText);
    const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => {
      const i = Math.min(len - 1, Math.round(f * (len - 1)));
      return fmtTime(series.t[i]);
    });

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
        <line id="ot-scrub-line" x1="${scrubX.toFixed(1)}" y1="4" x2="${scrubX.toFixed(1)}" y2="${H - 4}" stroke="currentColor" stroke-opacity="0.65" stroke-dasharray="3 3" style="visibility:${scrubVis}" />
      </svg>
      <div class="ot-time-axis num">${ticks.map((tk) => `<span>${esc(tk)}</span>`).join("")}</div>
      <div class="ot-legend">
        <span><i style="background:#4338ca"></i>Deep</span>
        <span><i style="background:#8b5cf6"></i>REM</span>
        <span><i style="background:#0ea5e9"></i>Light</span>
        <span><i style="background:#f59e0b"></i>Awake</span>
      </div>
    `;
  }

  _renderNightDashboard() {
    const d = this._data;
    const snap = d?.current || {};
    const detail = d?.night_detail;
    const overview = d?.overview?.nights || [];
    const activeNight = overview.find((n) => n.night_id === detail?.night_id) || overview[0];

    const scoreObj =
      this._scoreMode === "recovery"
        ? detail?.recovery_score || { score: activeNight?.recovery_score ?? snap.recovery_score, pillars: activeNight?.recovery_pillars || snap.recovery_pillars, insights: activeNight?.recovery_insights || snap.recovery_insights }
        : detail?.withings_score || { score: activeNight?.withings_score ?? snap.sleep_score, pillars: activeNight?.withings_pillars || snap.withings_pillars };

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
    const deepMin = activeNight ? activeNight.deep_s / 60 : snap.deep_sleep_minutes;
    const remMin = activeNight ? activeNight.rem_s / 60 : snap.rem_sleep_minutes;
    const lightMin = activeNight ? activeNight.light_s / 60 : snap.light_sleep_minutes;
    const awakeMin = activeNight ? activeNight.awake_s / 60 : snap.awake_minutes;
    const stageSum = Math.max(1, (deepMin || 0) + (remMin || 0) + (lightMin || 0) + (awakeMin || 0));
    const pctOf = (m) => `${Math.round(((m || 0) / stageSum) * 100)}%`;

    const effVal = activeNight?.efficiency ?? snap.sleep_efficiency;
    const toSleepMin = snap.time_to_sleep_minutes;
    const hrAvg = activeNight?.hr_avg ?? snap.average_heart_rate;
    const hrMin = activeNight?.hr_min ?? snap.minimum_heart_rate;
    const hrMax = snap.maximum_heart_rate;
    const hrDip = snap.hr_dip_pct;
    const rrAvg = activeNight?.rr_avg ?? snap.average_respiratory_rate;
    const hrvVal = activeNight?.hrv_rmssd ?? snap.hrv_rmssd;
    const snoreMin = activeNight ? activeNight.snoring_s / 60 : snap.snoring_minutes;
    const snoreEp = activeNight?.snoring_episodes ?? snap.snoring_episodes;
    const ahiVal = activeNight?.ahi ?? snap.apnea_hypopnea_index;
    const insights = scoreObj?.insights || snap.recovery_insights || [];

    const nightPills = overview
      .slice(0, 7)
      .map(
        (n) => `
          <button class="ot-chip ${(detail?.night_id || overview[0]?.night_id) === n.night_id ? "active" : ""}" data-select-night="${esc(n.night_id)}">
            ${esc(fmtDateShort(n.end_ts || n.start_ts))}
          </button>`
      )
      .join("");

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

    const trendBars = overview
      .slice()
      .reverse()
      .map((n) => {
        const val = this._scoreMode === "recovery" ? n.recovery_score : n.withings_score;
        const pct = Math.max(8, Math.min(100, Number(val || 0)));
        const sel = (detail?.night_id || overview[0]?.night_id) === n.night_id;
        return `
          <button class="ot-trend-col ${sel ? "active" : ""}" data-select-night="${esc(n.night_id)}" title="${esc(fmtDateShort(n.end_ts))}: ${val ?? "--"} pts">
            <div class="ot-trend-bar"><span style="height:${pct}%"></span></div>
            <small class="num">${esc(fmtDateShort(n.end_ts).replace(/\s+/, "\n"))}</small>
          </button>`;
      })
      .join("");

    return `
      <div class="ot-night-bar">
        <div class="ot-night-pills">${nightPills || `<span class="ot-muted-text">No recorded nights yet</span>`}</div>
        <div class="ot-seg-inline">
          <button class="${this._scoreMode === "withings" ? "active" : ""}" data-score-mode="withings">Sleep Score</button>
          <button class="${this._scoreMode === "recovery" ? "active" : ""}" data-score-mode="recovery">Recovery</button>
        </div>
      </div>

      <section class="ot-hero-grid">
        <div class="ot-score-box">
          <svg width="112" height="112" viewBox="0 0 112 112" aria-label="Score ring">
            <circle cx="56" cy="56" r="44" fill="none" stroke="currentColor" stroke-opacity="0.1" stroke-width="10" />
            <circle cx="56" cy="56" r="44" fill="none" stroke="${ringColor}" stroke-width="10" stroke-linecap="round"
              stroke-dasharray="${circ.toFixed(1)}" stroke-dashoffset="${dashOffset.toFixed(1)}"
              transform="rotate(-90 56 56)" />
            <text x="56" y="62" text-anchor="middle" fill="currentColor" class="num" font-size="28" font-weight="800">${esc(scoreVal)}</text>
          </svg>
          <div>
            <div class="ot-score-top-row">
              <div class="ot-metric-big num">${fmtDurMin(totalSleepMin)}</div>
              <span class="ot-tier-badge">${esc(scoreTier)}</span>
            </div>
            <div class="ot-muted-text num">
              Asleep · ${activeNight ? `${fmtTime(activeNight.start_ts)} - ${fmtTime(activeNight.end_ts)}` : "--:--"} · ${effVal !== undefined && effVal !== null ? `${Math.round(effVal)}% eff` : "--"}${toSleepMin !== null && toSleepMin !== undefined ? ` · fell asleep in ${Math.round(toSleepMin)}m` : ""}
            </div>
            <div class="ot-stage-stack" title="Deep / REM / Light / Awake">
              <i style="width:${((deepMin || 0) / stageSum) * 100}%;background:#4338ca"></i>
              <i style="width:${((remMin || 0) / stageSum) * 100}%;background:#8b5cf6"></i>
              <i style="width:${((lightMin || 0) / stageSum) * 100}%;background:#0ea5e9"></i>
              <i style="width:${((awakeMin || 0) / stageSum) * 100}%;background:#f59e0b"></i>
            </div>
            <div class="ot-stage-nums num">
              <span>Deep ${fmtDurMin(deepMin)} (${pctOf(deepMin)})</span>
              <span>REM ${fmtDurMin(remMin)} (${pctOf(remMin)})</span>
              <span>Light ${fmtDurMin(lightMin)} (${pctOf(lightMin)})</span>
              <span>Awake ${fmtDurMin(awakeMin)}</span>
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
          <span>${hrMin ? `Low ${Math.round(hrMin)}` : "--"}${hrMax ? ` - High ${Math.round(hrMax)}` : ""}${hrDip ? ` · ${Math.round(hrDip)}% dip` : ""}</span>
        </div>
        <div class="ot-kpi">
          <small>Resp Rate</small>
          <strong>${rrAvg ? `${Number(rrAvg).toFixed(1)} br/m` : "--"}</strong>
          <span>Live ${snap.respiratory_rate ? Number(snap.respiratory_rate).toFixed(1) : "--"} · AHI ${ahiVal !== null && ahiVal !== undefined ? Number(ahiVal).toFixed(1) : "--"}</span>
        </div>
        <div class="ot-kpi">
          <small>HRV RMSSD</small>
          <strong>${hrvVal ? `${Math.round(hrvVal)} ms` : "--"}</strong>
          <span>Rebound ${snap.hrv_recovery_delta !== null && snap.hrv_recovery_delta !== undefined ? `${snap.hrv_recovery_delta > 0 ? "+" : ""}${Math.round(snap.hrv_recovery_delta)} ms` : "--"}</span>
        </div>
        <div class="ot-kpi">
          <small>Snoring & Rest</small>
          <strong>${fmtDurMin(snoreMin)}</strong>
          <span>${snoreEp !== null && snoreEp !== undefined ? `${snoreEp} episodes` : "Quiet"} · ${snap.wakeup_count ?? 0} wakeups</span>
        </div>
      </section>

      <section class="ot-chart-box">${this._renderHypnogramSvg(detail)}</section>

      ${
        trendBars
          ? `<section class="ot-trend-section">
               <div class="ot-trend-head"><span>Recent Nights (${overview.length})</span><span class="ot-muted-text num">Click any bar to inspect night</span></div>
               <div class="ot-trend-strip">${trendBars}</div>
             </section>`
          : ""
      }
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
      const hw = curFull.hardware_settings || dev.hardware_settings || {};
      const hwDefs = [
        { key: "microphone_snoring", title: "Snoring Microphone", desc: "Detect snoring duration and episodes acoustically" },
        { key: "sensitive_presence", title: "Sensitive Bed Presence", desc: "Improve light-sleeper occupancy and partner edge rejection" },
        { key: "apnea_detection", title: "Sleep Apnea Detection", desc: "Compute nocturnal breathing disturbance & AHI scores" },
        { key: "high_frequency_sync", title: "High-Frequency Telemetry", desc: "Capture richer minute-by-minute HRV & cardiac data" },
      ];
      body = `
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
                    <button type="button" class="ot-switch ${on ? "on" : ""}" role="switch" aria-checked="${on ? "true" : "false"}" data-hw-toggle="${item.key}" data-hw-val="${on ? "true" : "false"}">
                      <span></span>
                    </button>
                  </div>`;
              })
              .join("")}
          </div>
        </div>
        <div class="ot-panel">
          <h4>Bed Placement & Area</h4>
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

      body = `
        <div class="ot-subtabs">
          <button class="${this._importTab === "ha" ? "active" : ""}" data-import-tab="ha">From HA Withings Integration</button>
          <button class="${this._importTab === "file" ? "active" : ""}" data-import-tab="file">Upload Withings Export (.zip / .csv)</button>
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
                 <h4>Upload Official Withings Data Export</h4>
                 <p class="ot-muted-text">Supports full Withings GDPR <code>.zip</code> archives (including <code>sleep.csv</code> and <code>raw_bed_*.csv</code>), standalone <code>sleep.csv</code>, or JSON sleep exports.</p>
                 <label class="ot-upload-box">
                   ${svgIco("upload", 20)}
                   <span>${this._uploadFile ? `${esc(this._uploadFile.name)} (${Math.round(this._uploadFile.size / 1024)} KB)` : "Choose .zip, sleep.csv, or .json file"}</span>
                   <input id="ot-file-input" type="file" accept=".zip,.csv,.json" />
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
          <div class="ot-foot">
            <button class="ot-btn ot-btn-soft" data-action="cmd-maint">Request Telemetry Sync</button>
            <button class="ot-btn ot-btn-soft" data-action="cmd-reboot">Reboot Mat</button>
            <button class="ot-btn ot-btn-primary" data-action="open-wizard">Re-run Setup Wizard</button>
          </div>
        </div>
      `;
    }

    return `
      <div class="ot-drawer-backdrop" role="dialog" aria-modal="true" aria-label="OpenThings Settings">
        <div class="ot-drawer">
          <div class="ot-drawer-head">
            <div class="ot-subtabs">
              <button class="${this._drawerTab === "bed" ? "active" : ""}" data-drawer-tab="bed">Bed & Area</button>
              <button class="${this._drawerTab === "import" ? "active" : ""}" data-drawer-tab="import">Import Withings</button>
              <button class="${this._drawerTab === "device" ? "active" : ""}" data-drawer-tab="device">Firmware</button>
            </div>
            <button class="ot-btn-ico" data-action="close-drawer" aria-label="Close">${svgIco("close", 17)}</button>
          </div>
          <div class="ot-drawer-body">${body}</div>
        </div>
      </div>
    `;
  }

  _bindEvents(root = null) {
    if (!root) {
      root = this.shadowRoot?.querySelector("#ot-card-root") || this.shadowRoot;
    }
    if (!root) return;

    root.querySelectorAll('[data-action="open-wizard"]').forEach((el) => {
      el.addEventListener("click", () => {
        this._drawerOpen = false;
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
      this._drawerOpen = false;
      this._render();
    });
    root.querySelector(".ot-drawer-backdrop")?.addEventListener("click", (ev) => {
      if (ev.target === ev.currentTarget) {
        this._drawerOpen = false;
        this._render();
      }
    });

    root.querySelectorAll("[data-select-bed]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._selectedBedId = btn.getAttribute("data-select-bed");
        this._selectedMac = "";
        this._selectedNightId = "";
        this._scrubIdx = null;
        this._fetchData(true);
      });
    });

    root.querySelectorAll("[data-select-mac]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._selectedMac = btn.getAttribute("data-select-mac");
        this._selectedNightId = "";
        this._scrubIdx = null;
        this._fetchData(true);
      });
    });

    root.querySelectorAll("[data-pair-side]").forEach((btn) => {
      btn.addEventListener("click", () => {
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
      });
    });

    root.querySelectorAll("[data-select-night]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._selectedNightId = btn.getAttribute("data-select-night");
        this._scrubIdx = null;
        this._fetchData(true);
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
        this._render();
      });
    });

    const svgEl = root.querySelector("#ot-hypno-svg");
    const series = this._data?.night_detail?.series;
    if (svgEl && series?.t?.length) {
      const len = series.t.length;
      const W = 720;
      const valsRaw = this._getCurveSeries(series);
      const valid = valsRaw.filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v))).map(Number);
      const curveRange = valid.length >= 2 ? (this._curveMetric === "snoring" ? "Snoring / Sound" : `${Math.round(Math.min(...valid))} - ${Math.round(Math.max(...valid))}`) : "";
      const defaultText = `${fmtTime(series.t[0])} - ${fmtTime(series.t[len - 1])} · ${curveRange}`;
      const lineEl = root.querySelector("#ot-scrub-line");
      const pillEl = root.querySelector("#ot-scrub-text");

      const applyScrub = (idx) => {
        this._scrubIdx = idx;
        if (!lineEl || !pillEl) return;
        if (idx === null) {
          lineEl.style.visibility = "hidden";
          pillEl.textContent = defaultText;
        } else {
          const x = ((idx / Math.max(1, len - 1)) * W).toFixed(1);
          lineEl.setAttribute("x1", x);
          lineEl.setAttribute("x2", x);
          lineEl.style.visibility = "visible";
          pillEl.textContent = this._formatScrubReadout(series, idx, valsRaw, defaultText);
        }
      };

      const scheduleScrub = (clientX) => {
        const rect = svgEl.getBoundingClientRect();
        const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
        const idx = Math.round(ratio * (len - 1));
        if (this._scrubRaf) window.cancelAnimationFrame(this._scrubRaf);
        this._scrubRaf = window.requestAnimationFrame(() => applyScrub(idx));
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
        const cur = btn.getAttribute("data-hw-val") === "true";
        this._toggleHardwareSetting(key, !cur);
      });
    });

    root.querySelectorAll("[data-drawer-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tab = btn.getAttribute("data-drawer-tab");
        this._drawerTab = tab;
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

    root.querySelector('[data-action="cmd-maint"]')?.addEventListener("click", async () => {
      if (this._hass && this._selectedMac) {
        await this._hass.callService(OT_BRAND.domain, "send_command", { mac: this._selectedMac, command: "maint" });
      }
    });
    root.querySelector('[data-action="cmd-reboot"]')?.addEventListener("click", async () => {
      if (this._hass && this._selectedMac) {
        await this._hass.callService(OT_BRAND.domain, "send_command", { mac: this._selectedMac, command: "reboot" });
      }
    });
  }

  _render() {
    if (!this.shadowRoot) return;
    const d = this._data;
    const dev = d?.device || null;
    const partner = d?.partner || null;
    const bed = d?.bed || null;
    const beds = d?.beds || [];

    const mainBody = !d && this._loading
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
        .ot-bed-hero {
          border-radius: 16px;
          border: 1px solid var(--ot-border);
          background: color-mix(in srgb, var(--ot-surface) 88%, var(--ot-bg));
          overflow: hidden;
          display: flex;
          flex-direction: column;
        }
        .ot-bed-headboard {
          height: 11px;
          background: color-mix(in srgb, var(--ot-fg) 6%, var(--ot-surface));
          border-bottom: 1px solid var(--ot-border);
        }
        .ot-bed-footboard {
          height: 8px;
          background: color-mix(in srgb, var(--ot-fg) 5%, var(--ot-surface));
          border-top: 1px solid var(--ot-border);
        }
        .ot-bed-mattress {
          display: grid;
          grid-template-columns: 1fr 1fr;
          min-height: 248px;
          position: relative;
        }
        .ot-bed-mattress::after {
          content: "";
          position: absolute;
          top: 12px;
          bottom: 12px;
          left: 50%;
          border-left: 1px dashed color-mix(in srgb, var(--ot-fg) 14%, transparent);
          pointer-events: none;
        }
        .ot-bed-half {
          appearance: none;
          border: none;
          background: transparent;
          color: var(--ot-fg);
          font-family: inherit;
          text-align: left;
          cursor: pointer;
          padding: 14px 14px 12px;
          display: flex;
          flex-direction: column;
          gap: 11px;
          position: relative;
          min-width: 0;
          transition: background 220ms ease;
        }
        .ot-bed-half:hover {
          background: color-mix(in srgb, var(--ot-fg) 3%, transparent);
        }
        .ot-bed-half:focus-visible {
          outline: 2px solid var(--ot-accent);
          outline-offset: -2px;
        }
        .ot-bed-half.active {
          background: color-mix(in srgb, var(--ot-accent) 7%, var(--ot-bg));
        }
        .ot-bed-half.active::after {
          content: "";
          position: absolute;
          bottom: 4px;
          left: 50%;
          transform: translateX(-50%);
          width: 44px;
          height: 3px;
          border-radius: 999px;
          background: var(--ot-accent);
        }
        .ot-bed-pillow {
          background: var(--ot-bg);
          border: 1px solid color-mix(in srgb, var(--ot-fg) 10%, var(--ot-border));
          border-radius: 11px 11px 15px 15px;
          padding: 10px 13px;
          box-shadow: 0 2px 6px rgba(15, 23, 42, 0.05);
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 8px;
          min-width: 0;
        }
        .ot-pillow-ghost {
          border-style: dashed;
          box-shadow: none;
          opacity: 0.72;
        }
        .ot-bed-person {
          font-size: 14px;
          font-weight: 700;
          letter-spacing: -0.01em;
          white-space: nowrap;
          overflow: hidden;
          text-overflow: ellipsis;
          min-width: 0;
        }
        .ot-bed-status {
          display: inline-flex;
          align-items: center;
          gap: 5px;
          font-size: 11px;
          font-weight: 600;
          color: var(--ot-muted);
          white-space: nowrap;
          flex-shrink: 0;
        }
        .ot-bed-status.live {
          color: var(--ot-stage-col, var(--ot-accent));
        }
        .ot-pulse-dot {
          width: 6px;
          height: 6px;
          border-radius: 999px;
          background: currentColor;
          opacity: 0.45;
          display: inline-block;
        }
        .ot-bed-half.occupied .ot-pulse-dot {
          opacity: 1;
          animation: ot-dot-pulse var(--ot-rr-dur, 4s) ease-in-out infinite;
        }
        .ot-bed-mat {
          position: relative;
          width: 100%;
          height: 54px;
          border-radius: 9px;
          border: 1px dashed color-mix(in srgb, var(--ot-stage-col, #64748b) 30%, var(--ot-border));
          background: color-mix(in srgb, var(--ot-bg) 62%, transparent);
          overflow: hidden;
          display: flex;
          flex-direction: column;
          justify-content: space-between;
          padding: 7px 10px 6px;
        }
        .ot-bed-half.occupied .ot-bed-mat {
          border-style: solid;
          border-color: color-mix(in srgb, var(--ot-stage-col, var(--ot-accent)) 44%, var(--ot-border));
        }
        .ot-mat-ghost {
          opacity: 0.35;
        }
        .ot-mat-aura {
          position: absolute;
          inset: 0;
          background: radial-gradient(ellipse at 50% 45%, color-mix(in srgb, var(--ot-stage-col, #0ea5e9) 22%, transparent), transparent 74%);
          opacity: 0;
          pointer-events: none;
        }
        .ot-bed-half.occupied .ot-mat-aura {
          animation: ot-breathe var(--ot-rr-dur, 4s) ease-in-out infinite;
        }
        .ot-mat-wave {
          width: 100%;
          height: 28px;
          position: relative;
          z-index: 1;
          display: block;
          color: var(--ot-muted);
        }
        .ot-wave-glide {
          animation: ot-wave-glide calc(var(--ot-hr-dur, 0.94s) * 2) linear infinite;
        }
        .ot-press-bar {
          position: relative;
          z-index: 1;
          width: 100%;
          height: 4px;
          border-radius: 999px;
          background: color-mix(in srgb, var(--ot-fg) 8%, transparent);
          overflow: hidden;
        }
        .ot-press-fill {
          width: 100%;
          height: 100%;
          border-radius: 999px;
          background: color-mix(in srgb, var(--ot-stage-col, var(--ot-accent)) 72%, var(--ot-accent));
          transform-origin: left center;
          transform: scaleX(var(--ot-press-scale, 0));
          transition: transform 650ms cubic-bezier(0.16, 1, 0.3, 1);
        }
        .ot-bed-duvet {
          margin-top: auto;
          padding-top: 14px;
          border-top: 1px solid color-mix(in srgb, var(--ot-fg) 7%, transparent);
          display: flex;
          align-items: baseline;
          justify-content: space-between;
          gap: 8px;
          min-height: 54px;
          min-width: 0;
        }
        .ot-duvet-empty {
          justify-content: center;
          align-items: center;
        }
        .ot-vital-main, .ot-vital-sub {
          display: inline-flex;
          align-items: baseline;
          gap: 4px;
          white-space: nowrap;
        }
        .ot-vital-main b { font-size: 16px; font-weight: 700; color: var(--ot-fg); }
        .ot-vital-main small { font-size: 11px; color: var(--ot-muted); font-weight: 600; }
        .ot-vital-main.muted b { font-size: 14px; color: var(--ot-muted); }
        .ot-vital-sub { font-size: 12px; color: var(--ot-muted); }
        .ot-vital-sub b { font-weight: 600; color: var(--ot-fg); }
        .ot-vital-sub small { font-size: 10px; color: var(--ot-muted); }
        .ot-heart-ico {
          display: inline-flex;
          align-items: center;
          color: #f43f5e;
          transform-origin: center;
          animation: ot-heartbeat var(--ot-hr-dur, 0.94s) ease-in-out infinite;
        }
        @keyframes ot-heartbeat {
          0%, 100% { transform: scale(1); opacity: 0.86; }
          14% { transform: scale(1.26); opacity: 1; }
          26% { transform: scale(0.96); opacity: 0.9; }
          38% { transform: scale(1.12); opacity: 0.96; }
          56% { transform: scale(1); opacity: 0.86; }
        }
        @keyframes ot-breathe {
          0%, 100% { opacity: 0.28; transform: scale(0.98); }
          50% { opacity: 0.72; transform: scale(1.02); }
        }
        @keyframes ot-wave-glide {
          from { stroke-dashoffset: 200; }
          to { stroke-dashoffset: 0; }
        }
        @keyframes ot-dot-pulse {
          0%, 100% { opacity: 1; transform: scale(1); }
          50% { opacity: 0.45; transform: scale(0.84); }
        }
        @media (prefers-reduced-motion: reduce) {
          .ot-bed-half.occupied .ot-pulse-dot,
          .ot-bed-half.occupied .ot-mat-aura,
          .ot-wave-glide,
          .ot-heart-ico {
            animation: none !important;
          }
          .ot-bed-half.occupied .ot-mat-aura { opacity: 0.45; }
          .ot-press-fill { transition: none; }
        }
        .ot-btn-inline { font-size: 12px; font-weight: 700; color: var(--ot-accent); white-space: nowrap; flex-shrink: 0; }
        .ot-night-bar { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
        .ot-seg-inline { display: inline-flex; background: var(--ot-surface); border-radius: 10px; padding: 3px; border: 1px solid var(--ot-border); }
        .ot-seg-inline button {
          border: none; background: transparent; color: var(--ot-muted); font-size: 12px; font-weight: 600;
          padding: 5px 10px; border-radius: 7px; cursor: pointer;
        }
        .ot-seg-inline button.active { background: var(--ot-bg); color: var(--ot-fg); }
        .ot-hero-grid { display: grid; grid-template-columns: 1.35fr 1fr; gap: 14px; }
        .ot-score-box, .ot-pillars-box, .ot-chart-box, .ot-trend-section {
          background: var(--ot-surface); border-radius: 12px; padding: 14px; border: 1px solid var(--ot-border);
        }
        .ot-score-box { display: flex; align-items: center; gap: 16px; }
        .ot-metric-big { font-size: 26px; font-weight: 800; letter-spacing: -0.02em; }
        .ot-muted-text { font-size: 12px; color: var(--ot-muted); line-height: 1.45; }
        .ot-stage-stack { height: 10px; border-radius: 999px; overflow: hidden; display: flex; margin: 10px 0 6px; background: rgba(128,128,128,0.15); }
        .ot-stage-stack i { display: block; height: 100%; }
        .ot-stage-nums { display: flex; flex-wrap: wrap; gap: 10px; font-size: 11px; color: var(--ot-muted); }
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
          display: flex; justify-content: space-between; align-items: center; gap: 12px;
          padding: 9px 10px; border-radius: 10px; background: var(--ot-bg); border: 1px solid var(--ot-border);
        }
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
        .ot-legend { display: flex; gap: 14px; font-size: 11px; color: var(--ot-muted); margin-top: 8px; }
        .ot-legend span { display: inline-flex; align-items: center; gap: 5px; }
        .ot-legend i { width: 9px; height: 9px; border-radius: 2px; display: inline-block; }
        .ot-trend-head { display: flex; justify-content: space-between; font-size: 12px; font-weight: 600; margin-bottom: 10px; }
        .ot-trend-strip { display: grid; grid-template-columns: repeat(auto-fit, minmax(30px, 1fr)); gap: 6px; align-items: end; }
        .ot-trend-col { background: transparent; border: none; color: var(--ot-muted); padding: 0; cursor: pointer; display: flex; flex-direction: column; align-items: center; gap: 4px; }
        .ot-trend-bar { width: 100%; height: 54px; background: var(--ot-bg); border-radius: 6px; display: flex; align-items: flex-end; overflow: hidden; border: 1px solid transparent; }
        .ot-trend-bar span { width: 100%; background: color-mix(in srgb, var(--ot-accent) 60%, transparent); display: block; }
        .ot-trend-col.active .ot-trend-bar { border-color: var(--ot-accent); }
        .ot-trend-col.active .ot-trend-bar span { background: var(--ot-accent); }
        .ot-trend-col small { font-size: 10px; white-space: pre-line; text-align: center; }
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
        .ot-drawer-body { padding: 18px; overflow-y: auto; display: flex; flex-direction: column; gap: 14px; }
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
        .ot-err-txt { color: #dc2626; border-color: #dc2626; }
        .ot-kv-list { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; font-size: 12px; }
        .ot-kv-list > div { display: flex; justify-content: space-between; padding: 6px 10px; border-radius: 8px; background: var(--ot-bg); }
        .ot-kv-list span { color: var(--ot-muted); }
        @media (max-width: 640px) {
          .ot-hero-grid, .ot-field-row, .ot-kv-list { grid-template-columns: 1fr; }
          .ot-bed-mattress { min-height: 214px; }
          .ot-bed-half { padding: 10px 9px 10px; gap: 8px; }
          .ot-bed-pillow { padding: 8px 9px; border-radius: 9px 9px 12px 12px; }
          .ot-bed-person { font-size: 13px; }
          .ot-bed-status { font-size: 10px; gap: 4px; }
          .ot-bed-mat { height: 46px; padding: 5px 8px; }
          .ot-bed-duvet { padding-top: 10px; min-height: 42px; gap: 6px; }
          .ot-vital-main b { font-size: 14px; }
          .ot-kpi-grid { grid-template-columns: 1fr 1fr; }
          .ot-score-box { flex-direction: column; align-items: flex-start; }
        }
      </style>
      <div id="ot-card-root"></div>
      <${OT_BRAND.wizardTag}></${OT_BRAND.wizardTag}>
      `;
      const wiz = this.shadowRoot.querySelector(OT_BRAND.wizardTag);
      if (wiz) {
        wiz.hass = this._hass;
        wiz.addEventListener("mat-onboarded", () => this._fetchData(true));
        wiz.addEventListener("open-importer", (ev) => {
          if (ev.detail?.mac) this._selectedMac = ev.detail.mac;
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
      ${this._renderDrawer()}
    `;
    this._bindEvents(cardRoot);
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
        input { padding: 8px; border-radius: 6px; border: 1px solid var(--divider-color, #cbd5e1); background: var(--card-background-color, #fff); color: inherit; }
        .row { display: flex; flex-direction: row; align-items: center; gap: 8px; }
      </style>
      <div class="ed">
        <label>Card Title Override<input id="ed-title" value="${esc(this._config.title || "")}" placeholder="Sleep Insights" /></label>
        <label>Target Mat MAC (optional)<input id="ed-mac" value="${esc(this._config.mac || "")}" placeholder="aa:bb:cc:dd:ee:ff" /></label>
        <label>Target Bed ID (optional)<input id="ed-bed" value="${esc(this._config.bed_id || "")}" placeholder="master_bed" /></label>
        <label class="row"><input id="ed-hdr" type="checkbox" ${this._config.show_header !== false ? "checked" : ""} /> Show Header & Add/Import Actions</label>
      </div>
    `;
    this.shadowRoot.querySelector("#ed-title")?.addEventListener("input", (e) => this._update("title", e.target.value));
    this.shadowRoot.querySelector("#ed-mac")?.addEventListener("input", (e) => this._update("mac", e.target.value.trim()));
    this.shadowRoot.querySelector("#ed-bed")?.addEventListener("input", (e) => this._update("bed_id", e.target.value.trim()));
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
