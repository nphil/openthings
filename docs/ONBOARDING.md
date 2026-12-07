# Onboarding Guide

OpenThings provides a frictionless Bluetooth onboarding wizard directly inside the Sleep Card UI (`+ Add Mat`) so adding your first or second sleep mat takes a couple of minutes without CLI tools.

## 1. Prerequisites

> **Tested Hardware Scope:** End-to-end BLE onboarding, automated `v103` custom firmware flashing, and local HTTPS sync have been **tested and verified only on Withings Sleep / Sleep Analyzer (`WSM02`, model `63`, Bootloader 6)** hardware.

- **Home Assistant Bluetooth Integration**: Built-in/USB Bluetooth adapter configured in Home Assistant, or an optional ESPHome Bluetooth Proxy (`active: true`) within room range of the mat.
- **2.4 GHz Wi-Fi SSID**: Withings WSM02 hardware only supports 2.4 GHz 802.11b/g/n networks (do not select a 5 GHz-only SSID).
- **Local Network Reachability**: Your Home Assistant LAN IP and ports `8445` (HTTPS) / `8085` (HTTP) must be reachable from the mat's Wi-Fi subnet (if using Home Assistant Container/Docker, use `network_mode: host` or publish both ports).
- **Custom Firmware Image (`wsm02_yow_103.bin`)**:
  Only needed when flashing a stock mat for the first time (mats already running `fw >= 103` skip flashing automatically).

### Building `wsm02_yow_103.bin` from Your Stock Backup

For copyright hygiene, proprietary stock firmware binaries are not bundled in this repository. With `python3` and `zig` (0.13+) installed, build the patched image locally from your own WSM02 v6201 stock firmware dump (`WSM2` header):

```bash
python3 firmware/wsm02_v103/build.py \
  --stock /path/to/wsm02_6201_stock.bin \
  --recipe firmware/wsm02_v103/wsm02_yow_103.recipe.json \
  --out /path/to/wsm02_yow_103.bin
```

Click **Upload .bin** right inside Step 1 (**Find Mat**) of the OpenThings Setup Wizard to upload `wsm02_yow_103.bin` directly from your browser, or copy it into your Home Assistant configuration directory at:

```text
<ha_config>/openthings_firmware/wsm02_yow_103.bin
```

You can also verify the patch against the included ARM Unicorn emulator suite:

```bash
WSM02_STOCK_PATH=/path/to/wsm02_6201_stock.bin python3 firmware/wsm02_v103/test_v101.py
```

## 2. Two Onboarding Paths

Click **+ Add Mat** on the OpenThings Sleep Card header (or click an empty `+ Pair Side` slot on a King bed card):

### Path A: Factory-New or 5-Second Pinhole Reset (Recommended)
1. Hold the mat's side reset pinhole with a paperclip for **5 seconds** until the LED blinks (or plug in a factory-new mat).
2. Select the mat in **Find Mat**. OpenThings probes in `NOAUTH` factory mode, reads its hardware `secret` over BLE (`WPP 0x0101`), flashes `wsm02_yow_103.bin` (`0x0401..0x0403`), and lets the mat automatically reboot right back into `NOAUTH` with **zero USB replugging**.
3. Choose bed placement & enter Wi-Fi credentials. OpenThings writes your hub host (`WPP 0x0170`) and Wi-Fi (`WPP 0x0103`), verifies Wi-Fi saved cleanly, generates a fresh local `kl_secret` (`WPP 0x0134`), clears factory mode (`WPP 0x0113`), and reboots (`WPP 0x0151`).

### Path B: Already-Paired Mat (Keep Existing Pairing)
If you prefer not to reset the mat:
1. Select Option B during Pre-flight and paste the mat's 32-char hex `kl_secret`.
2. OpenThings flashes `wsm02_yow_103.bin` over authenticated BLE and pauses at a clear **"Unplug and replug USB power"** checkpoint.
3. Power-cycle the mat, click **Continue**, and OpenThings finishes provisioning without wiping your existing credentials.

## 3. Shared King Bed vs Separate Bed

During **Placement & Wi-Fi**:
- **Same bed (Shared Left/Right)**: Links the new mat to an existing bed (`bed_id` / `bed_name`), sets `bed_side` (`left` or `right`), automatically updates a `single` partner to the opposite side without touching the partner's secrets or entity IDs, copies the Home Assistant Area, and automatically unlocks **`Anyone in bed`** and **`Both in bed`** binary sensors.
- **Separate bed (Standalone)**: Creates an independent `single` bed entry suitable for another room.

You can rearrange any mat later inside **Settings > Bed & Area**.

## 4. Importing Historical Withings Sleep Data

Open **Import** on the Sleep Card header (or **Settings > Import Withings**):
- **From HA Withings Integration**: If you already configured the native Home Assistant `withings` cloud integration (or still have its historical Recorder statistics), choose **Cloud API + Recorder** or **Recorder history only**, click **Preview (Dry Run)** to inspect date spans and matched entities, then click **Import Statistics**.
- **From Withings Export File**: Upload your official Withings GDPR `.zip` archive (supporting `sleep.csv` plus minute-by-minute `raw_bed_*.csv`), standalone `sleep.csv`, or JSON summary file.
