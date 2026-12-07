# Changelog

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
