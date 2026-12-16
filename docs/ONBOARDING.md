# Onboarding Guide

OpenThings provides a frictionless Bluetooth onboarding wizard directly inside the Sleep Card UI (`+ Add Mat`) so adding your first or second sleep mat takes a couple of minutes without CLI tools.

## 1. Prerequisites

> **Tested Hardware Scope:** End-to-end BLE onboarding, automated custom firmware flashing (`v103` to `v105`), and local HTTPS sync have been **tested and verified only on Withings Sleep / Sleep Analyzer (`WSM02`, model `63`, Bootloader 6)** hardware.

- **Home Assistant Bluetooth Integration**: Built-in/USB Bluetooth adapter configured in Home Assistant, or an optional ESPHome Bluetooth Proxy (`active: true`) within room range of the mat.
- **2.4 GHz Wi-Fi SSID**: Withings WSM02 hardware only supports 2.4 GHz 802.11b/g/n networks (do not select a 5 GHz-only SSID).
- **Local Network Reachability**: Your Home Assistant LAN IP and ports `8445` (HTTPS) / `8085` (HTTP) must be reachable from the mat's Wi-Fi subnet (if using Home Assistant Container/Docker, use `network_mode: host` or publish both ports).
- **Custom Firmware Image**: prepared automatically. The first time it is needed, Home Assistant downloads the original v6201 image from the Withings firmware server (about 0.9 MB, needs internet once), applies the OpenThings patch and checks the result against a pinned SHA-256. Nothing to build or upload. Mats already running the custom firmware skip flashing. See [Firmware Status](#firmware-status) for what each build adds and how far it has been tested.
  Only needed when flashing a stock mat for the first time (mats already running the custom firmware skip flashing automatically). `v105` is the current image; `v104` and `v103` builds are still accepted. See [Firmware Status](#firmware-status) for what each build adds and how far it has been tested.

### Firmware Status

Use `v105`. Newer builds are experiments in a field test on a two-mat bed: one change per mat at a time, with a night watched before the next step. This table is updated as results come in; details and next steps are in [ROADMAP.md](ROADMAP.md).

| Build | What it adds | Tested on a real mat | Use it? |
|---|---|---|---|
| `v103`, `v104` | Local sync; `v104` adds the live placement and calibration stream (UDP `8446`) | Yes, on both mats until 2026-12-13 | Superseded by `v105` |
| `v105` | Instant sleep state push (`Likely asleep` / `Asleep`) | Yes, from the night of 2026-12-13: sleep onset within 1 minute of the morning report on both mats, two reviewed nights | **Recommended** |
| `v106` | `v105` plus the mat's own asleep and woke-up probabilities, free memory and microphone peak on each push | Emulator only as its own image; its push fields run inside `107t` below and were captured from a mat on 2026-12-15 | Not yet |
| `107t` (reports 107) | `v106` plus unused console code replaced by a fault trap, to prove that space is never reached | Two nights clean (to 2026-12-15), no reboot | Test only; its `Snoring clips` switch is no longer offered (clips need 109) |
| `108` | `107t` plus a measurement: free memory while Wi-Fi is idle, sent with each asleep/awake push | On one mat since 2026-12-15 (installed through the update entity). First night clean: no reboot, readings received (about 24 KB free while idle). Installable by name from OpenThings 0.10.3 | Test only |
| `109` recorder | Opt-in snoring clips: each clip is sized to the free memory (about 4 s at the idle memory measured on the left mat, up to 16.5 s), recorded at half the microphone rate (4,076 Hz), and dropped rather than risked if memory is short at sync start. Also measures the largest sync cost (push key `sc`) | Emulator only, built but never flashed | Not yet: flash on one mat first, after the owner's OK |

### How the Firmware Is Prepared and Updated

No firmware binary ships with OpenThings. The integration carries a small recipe per recommended build (`custom_components/openthings/firmware_recipes/`): the bytes OpenThings adds or changes, and where they go. `firmware_images.py` applies it to the stock image:

1. Download the stock v6201 image from `https://cdnfw.withings.net/wsm02/wsm02_6201_ecJHuz.bin` (cached as `<ha_config>/openthings_firmware/wsm02_6201_stock.bin`) and require SHA-256 `d33481f3a0f6987c8e3f28182ccd5ecb87c6cea471e8ae21e6baf22716a413a3`.
2. Apply the recipe; every patched range is checked against the stock bytes it expects.
3. Require the result to match the recipe's pinned SHA-256, then store it as `<ha_config>/openthings_firmware/wsm02_yow_105.bin`.

This runs by itself when the setup wizard needs an image and when you install a firmware update. If Home Assistant has no internet access, put the stock file (same SHA-256) in that folder yourself.

### Updating a Mat That Is Already Set Up

Each mat has a **Firmware** update entity (on its device page and under Settings > Updates). When the mat runs an older custom firmware than the recommended one it shows an update; press **Install** and:

1. The image is prepared as above.
2. On its next check-in (within about 2 minutes on an empty bed) the mat downloads it over Wi-Fi in chunks from the hub's `/fw/<token>` endpoint, verifies it and reboots. Bootloader 6 only switches to an image whose checksums validate, so a broken download leaves the old firmware running.
3. The entity shows the new version once the mat reports it.

To install a build that is not the recommended one (an experimental build that ships with your OpenThings version, or going back to the recommended one), call the action `update.install` on that entity with `version` set to the build number. The entity's `installable_versions` attribute lists what your OpenThings version can build.

Rules built in: it never installs by itself; it refuses while anyone is in that bed (either side of a shared bed), because the mat reboots; only the recommended build is offered, and a mat on a newer experimental build is never offered a downgrade. Update one mat first and watch a night before doing the next.

If a firmware ever boots but cannot reach Home Assistant, it cannot be replaced over Wi-Fi: recover with the Bluetooth setup wizard after a 5-second pinhole reset (Path A below).

### Building or Modifying the Firmware Yourself (optional)

To change the patch or try an experimental build you need Python 3.12+, `zig`, `capstone` and `pyelftools`, and the stock image from the URL above (914,360 bytes; the file starts with its own length, not a text marker). The build checks the size, SHA-256 and SHA-1 of the source and refuses any other file.

```bash
python3 firmware/wsm02_v105/build.py \
  --source /path/to/wsm02_6201_stock.bin \
  --output /path/to/wsm02_yow_105.bin
```

Give Home Assistant your own image by clicking **Upload .bin** in Step 1 (**Find Mat**) of the setup wizard (admin only; `POST /api/openthings/upload_firmware`, multipart field `file`), or copy it into `<ha_config>/openthings_firmware/`. A local image at or above the recommended version is used instead of the automatic one. To send a specific image to a mat that is already set up, call `openthings.stage_wifi_ota` with the mat's `mac`, `firmware_path` (a file name inside `openthings_firmware/` is enough) and its `sha256`; do it with the bed empty.

You can also verify the patch against the included ARM Unicorn emulator suite (also needs `unicorn`):

```bash
WSM02_STOCK_PATH=/path/to/wsm02_6201_stock.bin python3 firmware/wsm02_v105/test_v105.py
```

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
