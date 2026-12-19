<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/dark_logo.svg" />
    <img src="docs/images/logo.svg" alt="OpenThings" width="520" />
  </picture>
</p>

<p align="center">
  <a href="https://github.com/nphil/openthings/actions/workflows/ci.yml">
    <img src="https://github.com/nphil/openthings/actions/workflows/ci.yml/badge.svg" alt="CI" />
  </a>
  <a href="https://github.com/nphil/openthings/releases">
    <img src="https://img.shields.io/github/v/release/nphil/openthings?include_prereleases" alt="Latest Release" />
  </a>
  <a href="https://hacs.xyz/">
    <img src="https://img.shields.io/badge/HACS-Custom-41BDF5.svg" alt="HACS Custom" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/github/license/nphil/openthings" alt="MIT License" />
  </a>
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=nphil&repository=openthings&category=integration">
    <img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open your Home Assistant instance and open a repository inside the Home Assistant Community Store." />
  </a>
</p>

# OpenThings for Home Assistant

**OpenThings** is a fully local Home Assistant integration and Lovelace card for custom-firmware Withings smart home and health devices. It replaces proprietary cloud polling with a local TLS/HTTP endpoint running inside Home Assistant, paired with guided Bluetooth onboarding via Home Assistant Bluetooth and a built-in historical statistics importer.

> [!WARNING]
> **Experimental.** I am still testing and tweaking the custom firmware to make sure everything works reliably, so expect rough edges and changes between releases. Bug reports are appreciated: use **Copy report for GitHub** in the setup wizard (or Settings > Firmware > Report a problem), which collects versions and logs with private details removed, and paste it into a [new issue](https://github.com/nphil/openthings/issues/new/choose). Focusing on the sleep mats for now, scales and other Withings stuff to come later.

> No proprietary firmware binaries, keys, or user telemetry are shipped in this repository. Only open-source binary patch sources, patch recipes, and verification tools are included.

## Preview

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/sleep-card-dark.png" />
    <img src="docs/images/sleep-card-light.png" alt="OpenThings Sleep Dashboard Card" width="900" />
  </picture>
</p>

| Guided Sleep Mat Onboarding | Hardware & Bed Controls |
| :---: | :---: |
| <img src="docs/images/onboarding-wizard.png" alt="OpenThings Onboarding Wizard" width="440" /> | <img src="docs/images/hardware-settings.png" alt="OpenThings Hardware Controls" width="440" /> |

## Highlights

- **100% Local Operation**: Local self-signed HTTPS (`8445`), HTTP (`8085`), and authenticated live calibration UDP (`8446`) hub with session HMAC + SipHash-2-4 verification, zero cloud round-trips, and non-blocking event-loop architecture.
- **Live Placement & Calibration Studio (firmware `v104` and newer)**:
  - Real-time `5 Hz` / `10 Hz` Wi-Fi UDP telemetry (`OTT1` / `OTL1`) streamed straight into Home Assistant WebSockets with zero Recorder history pollution.
  - Material and Z-height-agnostic placement scoring (`delta_mmHg`, BCG coupling, compression headroom `< 110 mmHg`, ML lock), in-session spot comparison, and non-volatile per-bed sensitivity calibration in mat NVRAM (`0x1F2`).
- **Guided Sleep Mat Onboarding Wizard**:
  - **Factory-New or Reset Mats (`NOAUTH`)**: Hold the side pinhole for 5 seconds and OpenThings discovers the mat, extracts its hardware secret over BLE, flashes the custom firmware (prepared automatically, `v105` today), configures Wi-Fi and local sync, provisions a fresh `kl_secret`, clears factory mode, and reboots with **zero USB replugging**.
  - **Clear when something goes wrong**: each failure names its cause and the next step, and **Copy report for GitHub** exports versions, the mat's state and recent logs with private details removed.
  - **Already-Paired Mats**: Keep an existing pairing by authenticating with `kl_secret` and following the guided replug checkpoint.
  - **Resumable Checkpoints**: Firmware flashing completion (`flash_completed`) is latched so fixing a Wi-Fi typo never re-flashes the mat.
- **Shared King Bed, Dual-Mat Fusion & Smart Sleep Analytics**:
  - Pair two mats under a shared bed (`left` and `right` sides) with unified Left/Right visualization, automatic HA area inheritance, and aggregated **`Anyone in bed`** / **`Both in bed`** binary sensors.
  - Non-destructive 6-rule hub-side cross-correlation fusion (snoring attribution, partner-motion dampening, ghost-HR rejection, partner-side drift bridging, 7-gate partner-cuddle HR-lockout recovery, and not counting the partner's sleep when a mat reads the wrong sleeper) plus persistent sleep-onset filtering, 0-minute sit-down pruning, and automatic overnight split merging (see [Architecture Overview](docs/ARCHITECTURE.md)).
  - Standalone mats keep individual separate-bed placement (`single`).
- **Sleep State, Health and Detail Sensors**:
  - **Instant sleep detection (firmware `v105`)**: `Likely asleep` changes the minute the mat decides you fell asleep or woke; `Asleep` confirms it after 10 minutes and is the one to use in automations. Older firmware reports sleep about 40 minutes late.
  - **`Bed state`** (one sensor per mat): `away`, `awake in bed` or `asleep`, from that mat's own data only. It reads `asleep` 3 minutes after the mat says you fell asleep (`Asleep` waits 10), says `awake in bed` whenever the evidence is missing or the mat is reading your partner, and keeps the same presence as `In bed`. Prefer it over `In bed` plus `Asleep` when you need one answer per sleeper; the older entities stay as they were.
  - Heart rate, breathing rate, HRV, snoring, apnea-hypopnea index, AFib probability (a screening hint, not a diagnosis), Sleep and Recovery scores, and mat pressure in mmHg.
  - **Detailed night data** (optional switch per mat): the mat's own stage confidence, snoring intensity and limb movements.
  - **Experimental**: a live heart rate and breathing view (not yet checked against a pulse reading), and opt-in snoring clips (hub and card ready; the firmware recorder is still under test, see [Firmware Status](docs/ONBOARDING.md#firmware-status)).
- **Redundant 365-Night Archive & Withings Importer**:
  - Stores up to 365 nights per mat in a gzip-compressed delta-columnar archive with SHA-256 checksums, rolling backup, daily snapshots, an interactive Weekly Sleep Calendar, and lossless ZIP/CSV/JSON export & import.
  - Pull long-term sleep history from **Home Assistant's native Cloud `withings` integration** (`Cloud API + Recorder`), from **HA Recorder history**, or from an uploaded **Withings GDPR `.zip` / `sleep.csv` / `.json` export**, writing Home Assistant Long-Term Statistics strictly for live enabled OpenThings entities (zero orphaned statistics).
- **Tested Hardware & Compatibility**:
  - **Verified End-to-End Hardware**: Withings Sleep / Sleep Analyzer (**`WSM02`**, model `63`, Bootloader 6) - end-to-end BLE onboarding, custom firmware flashing (`v103` to `v105`), dual-mat shared King bed pairing, daily local HTTPS telemetry, and `UDP 8446` live calibration have been **tested only on `WSM02`** hardware. WSM02 units exist with two Bluetooth layouts; both are supported, the second one confirmed on a user's mat. Which firmware builds are proven on a real mat: [Firmware Status](docs/ONBOARDING.md#firmware-status).
  - **Untested Protocol-Parity Models**: Withings Body+ Scale (**`WBS05`**, model `5`) and Withings Thermo (**`SCT01`**, model `70`) payload/entity handlers are included from shared WPP/HTTP protocol parity, but have **not yet been hardware-tested** inside OpenThings. Revisions using Bootloader 8 (such as newer `WBS05S`) are not supported by BL6 patches.
- **Trivial Rebranding**: Core constants live in [const.py](custom_components/openthings/const.py) and [openthings-brand.js](custom_components/openthings/www/openthings-brand.js).

## Installation

### Option 1: HACS / Home Assistant Marketplace (Recommended)
1. Ensure Home Assistant (2026.8 or newer) has its built-in **Bluetooth** integration active (via a local adapter, USB dongle, or any optional active ESPHome Bluetooth Proxy) and that ports `8445` (HTTPS), `8085` (HTTP), and `8446` (UDP, live calibration) on your Home Assistant host are reachable from your Wi-Fi LAN.
2. Nothing to build: for a stock mat the setup wizard prepares the custom firmware itself (it downloads the original image from the Withings server once and patches it), and later firmware updates are one click on the mat's **Firmware** update entity. Details: [Onboarding Guide](docs/ONBOARDING.md#how-the-firmware-is-prepared-and-updated).
3. Click the **Open in HACS** badge above, or manually add `https://github.com/nphil/openthings` as a custom **Integration** repository in HACS (or Home Assistant 2026.11+ Marketplace).
4. Download **OpenThings** and restart Home Assistant.
5. Add the **OpenThings** integration via **Settings > Devices & Services > Add Integration**, entering your Home Assistant LAN IP or hostname.
6. Add a `custom:openthings-sleep-card` card to a dashboard and click **+ Add Mat**. The setup wizard does the rest; the [Onboarding Guide](docs/ONBOARDING.md) walks through each step and what to do if one stops.

### Option 2: Manual Installation
1. Download `openthings.zip` from the [latest release](https://github.com/nphil/openthings/releases/latest) (or copy `custom_components/openthings` from this repository) into `<config>/custom_components/openthings`.
2. Restart Home Assistant.
3. Add the **OpenThings** integration via **Settings > Devices & Services > Add Integration**, add a `custom:openthings-sleep-card` card to any dashboard (no third-party cards required; see [Dashboard & Fallback Guide](docs/DASHBOARD.md)) and click **+ Add Mat**.

## Documentation

- [Onboarding & Shared Bed Guide](docs/ONBOARDING.md) (includes the firmware status table)
- [Sleep Dashboard & Fallback Guide](docs/DASHBOARD.md)
- [System Architecture & Local API](docs/ARCHITECTURE.md)
- [Roadmap: Current Field Test and Next Steps](docs/ROADMAP.md)
- [Changelog](CHANGELOG.md)
- [WSM02 Firmware & WPP Protocol Research](docs/FIRMWARE_RESEARCH.md), [Debug Streams](docs/FIRMWARE_DEBUG_STREAMS.md), [Audio & Live Vitals Study](docs/FIRMWARE_AUDIO_LIVE_STUDY.md)
- [Credits & Attribution](docs/CREDITS.md)
- [Troubleshooting Guide](docs/TROUBLESHOOTING.md)

## Credits & Attribution

OpenThings stands on the shoulders of community Withings reverse-engineering efforts:

- **Tom Anthony / [YourOwnWeigh](https://github.com/TomAnthony/YourOwnWeigh)** (MIT) for pioneering Bootloader 6 Withings firmware patches, the `YOW1` owner-server protocol (`WPP 0x0170`), and Unicorn BL6 validation.
- **[rworne/withings-ble-protocol-study](https://github.com/rworne/withings-ble-protocol-study)** for open documentation of Withings' BLE WPP framing and authentication flows.

See [CREDITS.md](docs/CREDITS.md) for the complete list of upstream libraries and tools.

## Disclaimer

Withings and Sleep Analyzer are trademarks of their respective owners. This project is an independent open-source interoperability effort for hardware you own and is not affiliated with or endorsed by Withings. Always verify local laws regarding firmware modification before flashing.
