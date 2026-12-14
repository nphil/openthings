# Onboarding Guide

OpenThings provides a frictionless Bluetooth onboarding wizard directly inside the Sleep Card UI (`+ Add Mat`) so adding your first or second sleep mat takes a couple of minutes without CLI tools.

## 1. Prerequisites

> **Tested Hardware Scope:** End-to-end BLE onboarding, automated custom firmware flashing (`v103` to `v105`), and local HTTPS sync have been **tested and verified only on Withings Sleep / Sleep Analyzer (`WSM02`, model `63`, Bootloader 6)** hardware.

- **Home Assistant Bluetooth Integration**: Built-in/USB Bluetooth adapter configured in Home Assistant, or an optional ESPHome Bluetooth Proxy (`active: true`) within room range of the mat.
- **2.4 GHz Wi-Fi SSID**: Withings WSM02 hardware only supports 2.4 GHz 802.11b/g/n networks (do not select a 5 GHz-only SSID).
- **Local Network Reachability**: Your Home Assistant LAN IP and ports `8445` (HTTPS) / `8085` (HTTP) must be reachable from the mat's Wi-Fi subnet (if using Home Assistant Container/Docker, use `network_mode: host` or publish both ports).
- **Custom Firmware Image (`wsm02_yow_105.bin`)**:
  Only needed when flashing a stock mat for the first time (mats already running the custom firmware skip flashing automatically). `v105` is the current image; `v104` and `v103` builds are still accepted. See [Firmware Status](#firmware-status) for what each build adds and how far it has been tested.

### Firmware Status

Use `v105`. Newer builds are experiments in a field test on a two-mat bed: one change per mat at a time, with a night watched before the next step. This table is updated as results come in; details and next steps are in [ROADMAP.md](ROADMAP.md).

| Build | What it adds | Tested on a real mat | Use it? |
|---|---|---|---|
| `v103`, `v104` | Local sync; `v104` adds the live placement and calibration stream (UDP `8446`) | Yes, on both mats until 2026-12-13 | Superseded by `v105` |
| `v105` | Instant sleep state push (`Likely asleep` / `Asleep`) | Yes, from the night of 2026-12-13: sleep onset within 1 minute of the morning report on both mats | **Recommended** |
| `v106` | `v105` plus the mat's own asleep and woke-up probabilities, free memory and microphone peak on each push | Emulator only; its push fields run inside `107t` below and have not been captured from a mat yet | Not yet |
| `107t` (reports 107) | `v106` plus unused console code replaced by a fault trap, to prove that space is never reached | First night (2026-12-13 to 14) clean; more nights running | Test only; its `Snoring clips` switch shows but does nothing |
| `107` recorder | Opt-in snoring clips (will be renumbered `108` before it is flashed) | Emulator only, never flashed | Not yet |

### Building `wsm02_yow_105.bin` from the Stock Image

For copyright hygiene, proprietary stock firmware binaries are not bundled in this repository. With Python 3.12+, `zig`, `capstone` and `pyelftools` installed, build the patched image locally from the WSM02 v6201 stock firmware (914,360 bytes; the file starts with its own length, not a text marker).

Download the stock image from Withings' own firmware server:

```text
https://cdnfw.withings.net/wsm02/wsm02_6201_ecJHuz.bin
SHA-256 d33481f3a0f6987c8e3f28182ccd5ecb87c6cea471e8ae21e6baf22716a413a3
```

The build checks the size, SHA-256 and SHA-1 of the source and refuses any other file, so a changed or missing download cannot produce a bad image. If the link stops working, any copy with this SHA-256 is the same file.

```bash
python3 firmware/wsm02_v105/build.py \
  --source /path/to/wsm02_6201_stock.bin \
  --output /path/to/wsm02_yow_105.bin
```

Click **Upload .bin** right inside Step 1 (**Find Mat**) of the OpenThings Setup Wizard to upload `wsm02_yow_105.bin` directly from your browser (admin only; `POST /api/openthings/upload_firmware`, multipart field `file`), or copy it into your Home Assistant configuration directory at:

```text
<ha_config>/openthings_firmware/wsm02_yow_105.bin
```

You can also verify the patch against the included ARM Unicorn emulator suite (also needs `unicorn`):

```bash
WSM02_STOCK_PATH=/path/to/wsm02_6201_stock.bin python3 firmware/wsm02_v105/test_v105.py
```

### Updating a Mat That Is Already Set Up (Wi-Fi, no Bluetooth, no reset)

1. Put the new image on Home Assistant (upload or copy, as above). Do it with the bed empty: the mat reboots at the end.
2. Call the service `openthings.stage_wifi_ota` with the mat's `mac` (optional `firmware_path` inside `openthings_firmware/`, optional `sha256` to pin the exact image). With no path it takes the newest local image.
3. On its next check-in (within about 2 minutes on an empty bed) the mat is told to reopen its session, downloads the image in chunks from the hub's `/fw/<token>` endpoint, verifies it and reboots. Bootloader 6 only switches to an image whose checksums validate, so a broken download leaves the old firmware running.
4. Confirm: the mat's device page (and `openthings/list_devices`) shows the new firmware version, and `In bed` keeps updating. Update one mat first and watch a night before doing the next.

## 2. Two Onboarding Paths

Click **+ Add Mat** on the OpenThings Sleep Card header (or click an empty `+ Pair Side` slot on a King bed card):

### Path A: Factory-New or 5-Second Pinhole Reset (Recommended)
1. Hold the mat's side reset pinhole with a paperclip for **5 seconds** until the LED blinks (or plug in a factory-new mat).
2. Select the mat in **Find Mat**. OpenThings probes in `NOAUTH` factory mode, reads its hardware `secret` over BLE (`WPP 0x0101`), flashes the custom firmware image (`0x0401..0x0403`), and lets the mat automatically reboot right back into `NOAUTH` with **zero USB replugging**.
3. Choose bed placement & enter Wi-Fi credentials. OpenThings writes your hub host (`WPP 0x0170`) and Wi-Fi (`WPP 0x0103`), verifies Wi-Fi saved cleanly, generates a fresh local `kl_secret` (`WPP 0x0134`), clears factory mode (`WPP 0x0113`), and reboots (`WPP 0x0151`).

### Path B: Already-Paired Mat (Keep Existing Pairing)
If you prefer not to reset the mat:
1. Select Option B during Pre-flight and paste the mat's 32-char hex `kl_secret`.
2. OpenThings flashes the custom firmware image over authenticated BLE and pauses at a clear **"Unplug and replug USB power"** checkpoint.
3. Power-cycle the mat, click **Continue**, and OpenThings finishes provisioning without wiping your existing credentials.

## 3. Shared King Bed vs Separate Bed

During **Placement & Wi-Fi**:
- **Same bed (Shared Left/Right)**: Links the new mat to an existing bed (`bed_id` / `bed_name`), sets `bed_side` (`left` or `right`), automatically updates a `single` partner to the opposite side without touching the partner's secrets or entity IDs, copies the Home Assistant Area, and automatically unlocks the shared-bed **`Anyone in bed`**, **`Both in bed`**, **`Anyone asleep`** and **`Both asleep`** binary sensors.
- **Separate bed (Standalone)**: Creates an independent `single` bed entry suitable for another room.

You can rearrange any mat later inside **Settings > Bed & Area**.

## 4. Importing Historical Withings Sleep Data

Open **Import** on the Sleep Card header (or **Settings > Import Withings**):
- **From HA Withings Integration**: If you already configured the native Home Assistant `withings` cloud integration (or still have its historical Recorder statistics), choose **Cloud API + Recorder** or **Recorder history only**, click **Preview (Dry Run)** to inspect date spans and matched entities, then click **Import Statistics**.
- **From Withings Export File**: Upload your official Withings GDPR `.zip` archive (supporting `sleep.csv` plus minute-by-minute `raw_bed_*.csv`), standalone `sleep.csv`, or JSON summary file.
