# Changelog

## 0.2.1

### Fixes & Improvements
- **Animated Dual-Mat King Bed Visual**: Replaced the compact shared-bed tiles with a calm, spacious top-down King bed illustration placing each `WSM02` sensor strip horizontally across the chest zone below each pillow, featuring live pressure fill, breathing aura, and heart-rate wave animations when in bed (with `prefers-reduced-motion` support and side-by-side mobile layout).
- **Reliable BLE Onboarding & Checkpoints**: Fixed stock 4-digit firmware detection (`6201` now triggers custom `v103` flashing instead of skipping), fixed monotonic vs wall-clock reboot timestamp comparison during post-flash boot checks, preserved the active onboarding manager across config entry reloads, and kept the setup modal mounted during Sleep Card refreshes.
- **Mobile Onboarding UX**: Fixed horizontal stepper and vertical dialog scroll snap-back during live flashing updates via in-place DOM patching, prevented flex crush on the overall setup bar, and clarified overall setup progress vs BLE firmware stream percentage.
- **Hardware Model Readout & Tested Scope**: Surfaced real `WSM02` (`PID 63`), bootloader (`BL6`), and hardware `mfg_id` telemetry from the mat into Home Assistant `DeviceInfo` (`model_id` / `hw_version`), Card Settings, Wizard Placement summary, and documentation (noting tested verification covers `WSM02` only).
- **Empty-Bed Safety & Resource Cache-Busting**: Guarded `stage=15` idle frames from creating phantom `0`-minute sleep nights and appended `?v=0.2.1` to the registered Lovelace card resource URL.

## 0.2.0

### Highlights
- **OpenThings Brand & Repository**: Renamed domain to `openthings` with vector and transparent PNG brand assets (`brand/`), centralized rebranding tokens (`const.py`, `openthings-brand.js`), public GitHub documentation (`docs/`), Hassfest/HACS CI workflows, and zero bundled proprietary firmware binaries.
- **Guided Sleep Mat Onboarding (`+ Add Mat`)**:
  - 5-step BLE onboarding wizard supporting both factory-new / 5-second pinhole reset (`NOAUTH`, zero USB replug) and already-paired (`kl_secret`) Sleep Mats.
  - One-click browser upload (`/api/openthings/upload_firmware`) for validated `wsm02_yow_103.bin` images right inside Step 1.
  - Resumable `flash_completed` checkpoints and shared King bed (`left`/`right`) vs standalone bed placement.
- **Built-in Withings Sleep Statistics Importer (`Import Withings`)**:
  - Supports pulling sleep history from Home Assistant's native `withings` Cloud integration (`Cloud API + Recorder`), from historical HA Recorder statistics, or from uploaded Withings GDPR `.zip` / `sleep.csv` / `.json` exports (`/api/openthings/import_withings`).
  - Strictly binds Recorder long-term statistics to enabled OpenThings entities (`disabled_by is None`) so zero orphaned statistics are created.
- **Withings-App-Replacement Dashboard & Platinum Hardening**:
  - Morning sleep summary hero with score tier, stage percentages, recovery insights, 60fps pointer-scrubbed hypnogram + 4 telemetry overlays (`Heart Rate`, `Resp Rate`, `HRV RMSSD`, `Snoring`), 14-night trend bars, and live hardware switches in Settings.
  - Non-blocking executor offload for storage/certs/firmware/ZIP I/O, mutation-cached `SleepEngine` snapshots, `reconfigure` flow, redacted diagnostics, HTTP upload caps, and Wi-Fi OTA token expiry + format guards.
