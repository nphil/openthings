import { OT_BRAND } from "./openthings-brand.js";
import "./openthings-onboarding-wizard.js?v=0.2.3";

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
    case "gauge":
      return `<svg ${s}><path d="M4.93 18.07A9.5 9.5 0 1 1 19.07 18.07"/><path d="M12 13l4-4"/><circle cx="12" cy="13" r="1.4"/></svg>`;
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
    this._drawerTab = "bed"; // "bed" | "placement" | "import" | "device"
    this._calibTimer = null;
    this._lastSyncedSelect = null;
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

  disconnectedCallback() {
    this._stopCalibTimer();
  }

  _startCalibTimer() {
    this._stopCalibTimer();
    this._calibTimer = window.setInterval(() => {
      if (this._drawerOpen && this._drawerTab === "placement") {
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
    if (matched && matched.mac && matched.mac !== this._selectedMac) {
      this._selectedMac = matched.mac;
      this._selectedNightId = "";
      this._scrubIdx = null;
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
      if (this._config?.sync_select_entity && this._hass) {
        this._syncFromSelectEntity(this._hass);
      }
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
    const inBed = Boolean(snap?.in_bed ?? member?.in_bed);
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
    const pressMmhg =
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
    const online = Number(member?.last_seen || 0) > 0 || pressVal !== null;
    const snoring = Boolean(inBed && snap?.snoring_active);
    const asleep = Boolean(inBed && (snap?.asleep || stageRaw === "deep" || stageRaw === "rem" || stageRaw === "light"));
    return { inBed, asleep, snoring, online, stageMeta, hrVal, rrVal, pressVal, pressMmhg, hrDur, rrDur, pressScale };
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
      const { inBed, stageMeta, hrVal, rrVal, pressMmhg, pressScale, hrDur } = metrics;
      const subRow =
        inBed && hrVal !== null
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

    const validTrendScores = overview
      .map((n) => (this._scoreMode === "recovery" ? n.recovery_score : n.withings_score))
      .filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v)))
      .map(Number);
    const avgTrendScore = validTrendScores.length
      ? Math.round(validTrendScores.reduce((a, b) => a + b, 0) / validTrendScores.length)
      : null;

    const trendBars =
      overview.length >= 2
        ? overview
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
              const sel = (detail?.night_id || overview[0]?.night_id) === n.night_id;
              return `
                <button class="ot-trend-col ${sel ? "active" : ""}" data-select-night="${esc(n.night_id)}" title="${esc(fmtDateShort(n.end_ts))}: ${hasScore ? Math.round(numScore) : "--"} pts">
                  <span class="ot-trend-val num">${hasScore ? Math.round(numScore) : "--"}</span>
                  <div class="ot-trend-bar"><span style="height:${pct}%;background:${barColor}"></span></div>
                  <small class="num">${esc(fmtDateShort(n.end_ts).replace(/\s+/, "\n"))}</small>
                </button>`;
            })
            .join("")
        : "";

    const segStyle = (mins, color) => {
      const pct = ((mins || 0) / stageSum) * 100;
      return pct > 0 ? `<i style="width:${pct.toFixed(2)}%;background:${color}"></i>` : "";
    };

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
            <div class="ot-muted-text num">
              Asleep · ${activeNight ? `${fmtTime(activeNight.start_ts)} - ${fmtTime(activeNight.end_ts)}` : "--:--"} · ${effVal !== undefined && effVal !== null ? `${Math.round(effVal)}% eff` : "--"}${toSleepMin !== null && toSleepMin !== undefined ? ` · fell asleep in ${fmtDurMin(toSleepMin)}` : ""}
            </div>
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
               <div class="ot-trend-head">
                 <span>${this._scoreMode === "recovery" ? "Recovery Score Trend" : "Sleep Score Trend"} (${overview.length} nights)</span>
                 <span class="ot-muted-text num">${avgTrendScore !== null ? `Avg ${avgTrendScore} pts · ` : ""}Tap bar to view</span>
               </div>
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
      const rawPress = snap.bladder_pressure;
      const pressMmhg =
        snap.bladder_pressure_mmhg !== null &&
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
        snap.in_bed && pressMmhg !== null && baseMmhg !== null ? pressMmhg - baseMmhg : null;
      const statusMeta =
        pressMmhg === null
          ? { label: "Waiting", tone: "muted" }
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
      const stLabel = stLabels[stKey] || (snap.in_bed ? "In Bed" : "Away");
      const hrStr =
        snap.in_bed && snap.heart_rate && Number(snap.heart_rate) > 0
          ? `${Math.round(Number(snap.heart_rate))} bpm`
          : "--";
      const rrStr =
        snap.in_bed && snap.respiratory_rate && Number(snap.respiratory_rate) > 0
          ? `${Number(snap.respiratory_rate).toFixed(1)} br/m`
          : "--";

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
              <span>20-85 Ideal mmHg</span>
              <span>(&gt;95 Compressed) 110</span>
            </div>
          </div>
          <div class="ot-calib-grid num">
            <div class="ot-calib-card">
              <small>Occupancy & Stage</small>
              <strong>${snap.in_bed ? "In Bed" : "Out of Bed"}</strong>
              <span>Stage: ${esc(stLabel)}</span>
            </div>
            <div class="ot-calib-card">
              <small>Cardiac & Breath</small>
              <strong>${esc(hrStr)} · ${esc(rrStr)}</strong>
              <span>HR/RR Gain: ${snap.hrrr_gain !== null && snap.hrrr_gain !== undefined ? esc(snap.hrrr_gain) : "--"}</span>
            </div>
            <div class="ot-calib-card">
              <small>Acoustics & Quality</small>
              <strong>Mic ${snap.mic_sound_level !== null && snap.mic_sound_level !== undefined ? Math.round(Number(snap.mic_sound_level)) : "--"}</strong>
              <span>HRV Quality: ${snap.hrv_quality_score !== null && snap.hrv_quality_score !== undefined ? esc(snap.hrv_quality_score) : "--"}</span>
            </div>
            <div class="ot-calib-card">
              <small>Local Sync Health</small>
              <strong>${esc(fmtAgo(curFull.last_seen))}</strong>
              <span>Latency: ${curFull.last_sync_latency_ms ? `${Math.round(curFull.last_sync_latency_ms)} ms` : "--"}</span>
            </div>
          </div>
          <ul class="ot-checklist">
            <li>Install horizontally across chest level, directly below the pillow (centered on this sleeper's side).</li>
            <li>Place directly beneath the mattress on slats or box spring; avoid thick foam toppers between body and sensor.</li>
            <li>Lie still for ~15 seconds to trigger bed-entry detection and verify steady HR/RR gain and positive pressure delta.</li>
          </ul>
          <div class="ot-alert-mini ot-muted-text">
            Firmware v103 pushes occupancy events in ~15 seconds and vitals every 2 minutes over local HTTPS. Sub-second live BLE streaming is planned for a future firmware update.
          </div>
          <div class="ot-foot">
            <button class="ot-btn ot-btn-soft" data-action="calib-refresh">Refresh Now</button>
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
            <button class="ot-btn ot-btn-soft" data-action="cmd-ble">Enable BLE Mode (65s)</button>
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
              <button class="${this._drawerTab === "placement" ? "active" : ""}" data-drawer-tab="placement">Placement</button>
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
        this._closeDrawer();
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
      const pick = () => {
        const mac = btn.getAttribute("data-select-mac");
        this._selectedMac = mac;
        this._selectedNightId = "";
        this._scrubIdx = null;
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
        this._selectedNightId = btn.getAttribute("data-select-night");
        this._scrubIdx = null;
        this._fetchData(true);
        if (btn.closest(".ot-trend-strip")) {
          root.querySelector(".ot-night-bar")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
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
    root.querySelector('[data-action="cmd-ble"]')?.addEventListener("click", async () => {
      if (this._hass && this._selectedMac) {
        await this._hass.callService(OT_BRAND.domain, "send_command", { mac: this._selectedMac, command: "ble" });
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
        .ot-pill-status { font-size: 11px; font-weight: 700; padding: 3px 9px; border-radius: 999px; }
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
        .ot-score-meta { flex: 1; min-width: 0; width: 100%; }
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
        .ot-err-txt { color: #dc2626; border-color: #dc2626; }
        .ot-kv-list { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; font-size: 12px; }
        .ot-kv-list > div { display: flex; justify-content: space-between; padding: 6px 10px; border-radius: 8px; background: var(--ot-bg); }
        .ot-kv-list span { color: var(--ot-muted); }
        @media (max-width: 640px) {
          .ot-hero-grid, .ot-field-row, .ot-kv-list { grid-template-columns: 1fr; }
          .ot-bed-sides { gap: 8px; }
          .ot-side-pill { padding: 8px 9px; }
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
        <label>Linked Selector Helper (optional)<input id="ed-sync-sel" value="${esc(this._config.sync_select_entity || "")}" placeholder="input_select.sleep_dashboard_person" /></label>
        <label class="row"><input id="ed-hdr" type="checkbox" ${this._config.show_header !== false ? "checked" : ""} /> Show Header & Add/Import Actions</label>
      </div>
    `;
    this.shadowRoot.querySelector("#ed-title")?.addEventListener("input", (e) => this._update("title", e.target.value));
    this.shadowRoot.querySelector("#ed-mac")?.addEventListener("input", (e) => this._update("mac", e.target.value.trim()));
    this.shadowRoot.querySelector("#ed-bed")?.addEventListener("input", (e) => this._update("bed_id", e.target.value.trim()));
    this.shadowRoot.querySelector("#ed-sync-sel")?.addEventListener("input", (e) => this._update("sync_select_entity", e.target.value.trim()));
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
