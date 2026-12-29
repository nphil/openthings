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

OpenThings runs Withings sleep mats fully locally in Home Assistant. A custom firmware makes the mat send its data to a small server inside your Home Assistant instead of the Withings cloud, and a dashboard card shows your nights. Setup, firmware updates and Wi-Fi changes all happen from the card.

> [!WARNING]
> **Experimental.** I am still testing and tweaking the custom firmware to make sure everything works reliably, so expect rough edges and changes between releases. Bug reports are appreciated: use **Copy report for GitHub** in the setup wizard (or Settings > Firmware > Report a problem), which collects versions and logs with addresses, names and keys removed (log lines that would show when someone slept or was in bed are shown without times), and paste it into a [new issue](https://github.com/nphil/openthings/issues/new/choose). The sleep mat comes first; scales and other Withings devices come later.

> [!IMPORTANT]
> **Not a medical device.** The numbers OpenThings shows are not for diagnosing or treating anything. See [Not a medical device](#not-a-medical-device).

## Preview

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/sleep-card-dark.png" />
    <img src="docs/images/sleep-card-light.png" alt="OpenThings sleep dashboard card" width="900" />
  </picture>
</p>

| Guided setup | Mat settings |
| :---: | :---: |
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/onboarding-wizard-dark.png" /><img src="docs/images/onboarding-wizard-light.png" alt="OpenThings setup wizard" width="440" /></picture> | <picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/hardware-settings-dark.png" /><img src="docs/images/hardware-settings-light.png" alt="OpenThings mat settings" width="440" /></picture> |

All screenshots come from the built-in demo with made-up sleepers, never from a real home.

## What It Does

- **Local only.** The mat talks to Home Assistant over your own network: HTTPS on port `8445`, HTTP on `8085`, live data on UDP `8446`. After setup nothing is sent to Withings.
- **Sleep and presence.** Per mat: `In bed`, `Asleep` (confirmed after 10 minutes, the one to use in automations), `Likely asleep` (the mat's own decision, the minute it happens, firmware 105 and newer) and `Bed state` (away, awake in bed or asleep, from that mat's data only). Sleep stages, sleep onset and wake, Sleep and Recovery scores.
- **Body signals.** Heart rate, breathing rate, HRV, snoring minutes, apnea-hypopnea index, AFib probability and mat pressure.
- **Shared beds.** Two mats on one bed (left and right) with `Anyone in bed` and `Both in bed` sensors. When one mat picks up the partner (their heartbeat, snoring or movement), the hub notices and does not count it for the wrong person.
- **Guided setup.** The card finds the mat over Bluetooth, prepares and installs the firmware, connects the mat to Wi-Fi and adds it to Home Assistant. It is built to work with factory-reset mats and with mats still linked to a Withings account (with that mat's key). When a step fails it says why and what to do, and **Copy report for GitHub** collects what is needed for a bug report.
- **Updates and Wi-Fi from Home Assistant.** Each mat has a `Firmware` update entity, and Settings > Firmware > Change Wi-Fi moves a mat to another network. Both refuse while someone is in that bed.
- **History.** Up to 365 nights per mat, with export and import. Earlier history can be imported from Home Assistant's Withings integration, from Recorder history, or from a Withings data export (`.zip`, `sleep.csv` or `.json`).
- **Optional and experimental.** Detailed night data (the mat's stage confidence, snoring intensity and limb movements), a live heart and breathing view, and snoring clips. With detailed night data on, two mats on one bed learn from your nights to tell the sleeper from the partner. A watch or other sensors can be linked to check and correct a night. Snoring clips are off by default, follow the microphone switch and are kept for 7 days; when you play one, the steady noise of the room (a noise machine, a fan) is turned down.

## Supported Hardware

| Device | Status |
| --- | --- |
| Withings Sleep / Sleep Analyzer (`WSM02`, model 63, bootloader 6) | Supported and tested. Units come with one of two Bluetooth layouts; setup recognises both. A complete setup through a plain USB adapter on the Home Assistant host has not been independently confirmed on either layout. |
| Withings Body+ (`WBS05`, model 5) and Thermo (`SCT01`, model 70) | Code is included but not yet tested on real hardware. |
| Bootloader 8 revisions (for example newer `WBS05S`) | Not supported. |

Which firmware builds are proven on a real mat: [Firmware Status](docs/ONBOARDING.md#firmware-status).

**Bluetooth for setup.** An ESPHome Bluetooth proxy near the mat is the tested path. A Bluetooth adapter plugged into the Home Assistant host works too, confirmed by two users: OpenThings switches on the pairing the mat needs for the length of the setup. If setup stalls, use **Copy report for GitHub** and open an issue.

## Requirements

- Home Assistant 2026.8 or newer with its built-in **Bluetooth** integration working (an ESPHome Bluetooth proxy or a local adapter).
- A 2.4 GHz Wi-Fi network for the mat, from which it can reach your Home Assistant host on ports `8445` and `8085` (TCP) and `8446` (UDP). With Home Assistant in Docker, use host networking or publish these ports.
- Internet access once during setup: Home Assistant downloads the original firmware from Withings and prepares the custom firmware from it.

## Installation

### Option 1: HACS or the Home Assistant Marketplace (recommended)

1. Click the **Open in HACS** badge above, or add `https://github.com/nphil/openthings` as a custom **Integration** repository in HACS (or the Home Assistant Marketplace from 2026.11).
2. Download **OpenThings** and restart Home Assistant.
3. Add the integration in **Settings > Devices & Services > Add Integration > OpenThings** and enter your Home Assistant LAN IP or hostname.
4. Add a `custom:openthings-sleep-card` card to a dashboard and click **+ Add Mat**. The setup wizard does the rest; the [Onboarding Guide](docs/ONBOARDING.md) walks through each step and what to do if one stops.

### Option 2: Manual

1. Download `openthings.zip` from the [latest release](https://github.com/nphil/openthings/releases/latest) and unpack it into `<config>/custom_components/openthings`.
2. Restart Home Assistant, then continue with steps 3 and 4 above. The card needs no other custom cards ([Dashboard Guide](docs/DASHBOARD.md)).

Nothing has to be built by hand: the wizard prepares the firmware, and later updates are one click on the mat's `Firmware` entity ([how firmware is prepared and updated](docs/ONBOARDING.md#how-the-firmware-is-prepared-and-updated)).

## Documentation

- [Onboarding Guide](docs/ONBOARDING.md), including shared beds and the firmware status table
- [Dashboard Guide](docs/DASHBOARD.md)
- [Nights for other apps: the `openthings.get_nights` service](docs/NIGHTS_SERVICE.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Roadmap: current field test and next steps](docs/ROADMAP.md)
- [Changelog](CHANGELOG.md)
- Firmware notes: [research](docs/FIRMWARE_RESEARCH.md), [debug streams](docs/FIRMWARE_DEBUG_STREAMS.md), [audio and live vitals](docs/FIRMWARE_AUDIO_LIVE_STUDY.md)
- [Credits](docs/CREDITS.md)

## Not a Medical Device

The Withings Sleep Analyzer is sold as a medical device in some countries. **OpenThings is not one.** Its readings, including the apnea-hypopnea index, AFib probability, heart rate, breathing rate and sleep stages, come from modified firmware and community software. They are not validated or cleared by any regulator and may be wrong. Do not use them to diagnose, treat or monitor any health condition, or instead of medical advice. Installing custom firmware may remove any medical certification the device had.

## Legal and Interoperability

- **For hardware you own.** OpenThings exists so that people who own a Withings mat can use it with their own Home Assistant. It is an independent interoperability project and is not affiliated with, endorsed by or supported by Withings.
- **No Withings files in this repository.** It contains no Withings firmware, source code, keys, logos or user data. During setup your own Home Assistant downloads the original firmware from Withings' public download server and applies OpenThings' changes on your machine. This repository holds only OpenThings' own patch code, the list of changes with checksums ("recipes"), tools and documentation. The original firmware and finished images are never distributed here.
- **How the mat is pointed at your server.** The firmware is configured to send to a server you run inside Home Assistant and to accept that server's certificate instead of Withings' cloud. OpenThings does not contact Withings' servers on your behalf, apart from the one firmware download and, if you choose to import history, Home Assistant's official Withings integration using your own account.
- **Research notes.** The firmware documents record what was learned by examining the firmware so it can work with Home Assistant. They describe behaviour and addresses; they do not reproduce Withings code.
- **Your risk.** Custom firmware may void the warranty, the mat stops sending data to the Withings app and cloud, and a failed update could leave a mat unusable. Use OpenThings at your own risk and check the law where you live before installing custom firmware.
- **Trademarks.** Withings, Sleep Analyzer, Body+ and Thermo are trademarks of Withings, used here only to say which devices OpenThings works with.
- **License.** [MIT](LICENSE).

## Credits

OpenThings builds on community work on Withings devices:

- **Tom Anthony / [YourOwnWeigh](https://github.com/TomAnthony/YourOwnWeigh)** (MIT) for the first Bootloader 6 Withings firmware patches, the `YOW1` owner-server protocol (`WPP 0x0170`) and emulator-based bootloader validation.
- **[rworne/withings-ble-protocol-study](https://github.com/rworne/withings-ble-protocol-study)** for open documentation of the Withings Bluetooth (WPP) framing and authentication.

The complete list of upstream libraries and tools is in [CREDITS.md](docs/CREDITS.md).
