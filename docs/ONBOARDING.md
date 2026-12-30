# Onboarding Guide

Adding a sleep mat is done in the browser, from the OpenThings Sleep Card. No command line, nothing to build. Plan about 15 minutes for the first mat.

## 1. What You Need

- **A Withings Sleep or Sleep Analyzer** (`WSM02`). This is the only hardware the whole path has been tested on. These mats exist with two Bluetooth layouts; OpenThings finds the right one by itself (the second layout is confirmed on a user's mat, not on the project's own).
- **Bluetooth near the mat**: a Bluetooth adapter on the Home Assistant machine, or an ESPHome Bluetooth proxy (with `active: true`) in the same room.
- **2.4 GHz Wi-Fi**: the mat cannot use a 5 GHz-only network.
- **The mat must be able to reach Home Assistant** on ports `8445` (HTTPS) and `8085` (HTTP). With Home Assistant Container/Docker use `network_mode: host` or publish both ports.
- **Internet access once**: Home Assistant downloads the mat's original firmware from Withings (about 0.9 MB) and prepares the OpenThings firmware from it. There is nothing to build or upload. See [How the Firmware Is Prepared and Updated](#how-the-firmware-is-prepared-and-updated).

## 2. Set Up a Mat

1. **Reset the mat** (recommended): with the mat plugged in, hold the small reset hole on its side for **5 seconds** with a paperclip until the light blinks. A factory-new mat needs no reset. To keep an existing Withings pairing instead, see [Keeping the Withings Pairing](#keeping-the-withings-pairing).
2. On the OpenThings Sleep Card click **+ Add Mat** (or the empty side of a bed). The setup wizard opens with five steps.
3. **Find mat**: choose your mat from the list. Not listed? Click **Rescan**, and check that the mat is powered and close to the Bluetooth adapter or proxy.
4. **Check mat**: OpenThings connects over Bluetooth and reads the mat's model and firmware. This usually takes a few seconds. If the mat or the Bluetooth adapter does not answer, the check ends by itself after 85 seconds and says which step stalled. If the mat is still linked to a Withings account, the wizard says so and offers the reset (step 1) or the key.
5. **Bed and Wi-Fi**: name the mat, choose its bed (a bed of its own, or the left or right side of a bed that already has a mat), the person and the room, then pick your 2.4 GHz network and type its password. Click **Start setup**.
6. **Install**: the wizard works through its checklist by itself: Bluetooth link, firmware prepared, firmware running on the mat, Wi-Fi set up, added to Home Assistant, first data received. Sending the firmware over Bluetooth is the long part. Keep the mat plugged in; there is nothing to do unless a message appears.
7. **Done**: the mat is on the card and its entities exist. Sleep data appears after the first night.

### If Setup Stops

- The wizard names what went wrong and what to do next. **Retry from where it stopped** keeps the steps that are finished: a firmware that is already on the mat is not sent again, and a Wi-Fi typo can be corrected in place.
- **Copy report for GitHub** is on every step and next to every error. It shows a text with the versions, the mat's model and firmware, the step and error, the mat's Bluetooth services and the newest OpenThings log entries, with addresses, names and keys already removed. Click **Copy**, then **Open GitHub issue**, and paste it. Details: [Troubleshooting, Reporting a Problem](TROUBLESHOOTING.md#reporting-a-problem).
- **Checking the mat** shows the seconds so far and a **Cancel** button. Closing the wizard cancels the check. The first check ends by itself after about 85 seconds (waiting, connecting and the Wi-Fi scan included); see [Troubleshooting](TROUBLESHOOTING.md) for a stalled adapter (a plain USB adapter, versus an ESPHome Bluetooth proxy, the tested way).
- Common causes are listed in the [Troubleshooting Guide](TROUBLESHOOTING.md).

### Keeping the Withings Pairing

If you do not want to reset the mat, choose **Option B** in **Check mat** and paste the mat's 32-character key (`kl_secret`, the private password the mat shares with its Withings account). OpenThings then installs the firmware over the authenticated link and stops once at **"Unplug and replug the Sleep Mat USB power"**: pull the USB cable for 3 seconds, plug it back in and click **I replugged it, continue**. Your existing credentials are kept.

### What the Wizard Does to the Mat

For a reset or new mat: it probes the mat in factory mode (`NOAUTH`), reads its hardware `secret` over Bluetooth (`WPP 0x0101`), sends the firmware (`0x0401` to `0x0403`), and the mat restarts into it with no replugging. It then writes the Home Assistant address (`WPP 0x0170`) and the Wi-Fi details (`WPP 0x0103`), checks that Wi-Fi was saved, creates a fresh local `kl_secret` (`WPP 0x0134`), ends factory mode (`WPP 0x0113`) and restarts the mat (`WPP 0x0151`).

## 3. Shared Bed vs Separate Bed

In the **Bed and Wi-Fi** step:
- **Same bed (Shared Left/Right)**: Links the new mat to an existing bed (`bed_id` / `bed_name`), sets `bed_side` (`left` or `right`), automatically updates a `single` partner to the opposite side without touching the partner's secrets or entity IDs, copies the Home Assistant Area, and automatically unlocks the shared-bed **`Anyone in bed`**, **`Both in bed`**, **`Anyone asleep`** and **`Both asleep`** binary sensors.
- **Separate bed (Standalone)**: Creates an independent `single` bed entry suitable for another room.

You can move any mat later in **Settings** (the gear on the card) **> Bed & Display**.

## 4. Importing Historical Withings Sleep Data

Open **Import** on the Sleep Card header (or **Settings > Backup & Import**):
- **From HA Withings Integration**: If you already configured the native Home Assistant `withings` cloud integration (or still have its historical Recorder statistics), choose **Cloud API + Recorder** or **Recorder history only**, click **Preview (Dry Run)** to inspect date spans and matched entities, then click **Import Statistics**.
- **From Withings Export File**: Upload your official Withings GDPR `.zip` archive (supporting `sleep.csv` plus minute-by-minute `raw_bed_*.csv`), standalone `sleep.csv`, or JSON summary file.

## 5. Firmware

### Firmware Status

Use `v105`. Newer builds are experiments in a field test on a two-mat bed: one change per mat at a time, with a night watched before the next step. This table is updated as results come in; details and next steps are in [ROADMAP.md](ROADMAP.md).

| Build | What it adds | Tested on a real mat | Use it? |
|---|---|---|---|
| `v103`, `v104` | Local sync; `v104` adds the live placement and calibration stream (UDP `8446`) | Yes, on two mats | Superseded by `v105` |
| `v105` | Instant sleep state push (`Likely asleep` / `Asleep`) | Yes: sleep onset within 1 minute of the morning report on two mats; set up from a reset mat over Bluetooth, also by an outside user | **New mats are set up with it** |
| `v106` | `v105` plus the mat's own asleep and woke-up probabilities, free memory and microphone peak on each push | Emulator only as its own image; its push fields run inside `107t` below | Not yet |
| `107t` (reports 107) | `v106` plus unused console code replaced by a fault trap, to prove that space is never reached | Clean nights, no reboot | Test only; its `Snoring clips` switch is no longer offered (clips need 109) |
| `108` | `107t` plus a measurement: free memory while Wi-Fi is idle, sent with each asleep/awake push | Yes, on one mat: clean nights, no reboot, readings received (about 24 KB free while idle). Installable by name from OpenThings 0.10.3 | Test only |
| `109` recorder | Opt-in snoring clips: each clip is sized to the free memory (about 4 s at the idle memory measured on one mat, up to 16.5 s), recorded at half the microphone rate (4,076 Hz), and dropped rather than risked if memory is short at sync start. Also measures the largest sync cost (push key `sc`) | Yes, on two mats: stable, sync cost measured (10,872 and 11,320 B), clips recorded, held through the sync, uploaded and stored. They are close to silent: the recording level is far too low for snoring | Test only; clips are too quiet to be useful until the level is raised |
| `110` recorder | `109` with the recording level raised 8 times (`CLIP_SHIFT` 5 instead of 8); nothing else changed | Yes, on one mat: stable. Installable by name from OpenThings 0.10.8 | Test only |
| `111` presence | `110` with a new bed-exit rule: the mat ends a stay only when the weight left (measured against the empty level it learned while the bed was empty), not when it merely stops seeing a heartbeat. Fixes the false `out_of_bed` while someone sits propped up awake (B17). Everything else is `110` | Emulator only as its own image; its exit rule is part of every later build | Test only |
| `112` instant wake | `111` plus instant Bluetooth wake (B25). Its first attempt at key rotation updates the discovery key, not the one used for login | Yes, on one mat: Bluetooth connected in 8 s; login still rejected the new key | Test only; use `113` to change the login key |
| `113` Bluetooth login key | `112` plus a verified write to the mat's existing Bluetooth login account (B24). Refuses to change a missing or ambiguous account and does not require a reboot for the key to take effect | Yes, on one mat: it reported no account row (status 6), so no key was changed. The hub will not try to re-key a mat on `112` | Test only; superseded by `114` |
| `114` account heal | `113` plus the account of the mat's current user is written, and created when the account table lost it (B24). A mat with a user but no account row cannot log in over Bluetooth until this | Yes, on one mat: the key change rebuilt the empty account table and Bluetooth login works (Wi-Fi scan in 12.4 s) | Test only |
| `115` Wi-Fi over the check-in | Encrypted network change and device-derived admin key (B27, B31) | Emulator only, not flashed. Superseded by 116 | Test only |
| `116` owner join test | `115` plus the owner address in the Bluetooth test, rollback for Bluetooth moves and password changes, and a signed check-in request while empty (B30, B31) | Yes, on one mat: it moved to another network over the encrypted check-in (offer to signed report in 3 minutes, no Bluetooth). [Image and recipe hashes](FIRMWARE_RESEARCH.md) | Test only; install by version with permission and the bed empty |
| `117` superseded | Built and reviewed, never released or flashed; replaced by 118 before release | Superseded | Not shipped |
| `118` superseded | Built and reviewed, never released or flashed; replaced by 119 before release | Superseded | Not shipped |
| `119` durable rollback | `116` plus a rollback that never deletes or zero-fills the saved networks, headers split across reads, report slots that cannot block, a status for a failed radio request, replay stamps kept across a reboot, a trial that cannot be undone once the new network is proven, and a Bluetooth move to a saved secondary network that returns to the old primary if the hub cannot be reached, and a decided trial that keeps its outcome and request stamp until the record is erased (B32 review). [Image and recipe hashes](FIRMWARE_RESEARCH.md) | Yes, on two mats: no restart, presence and bed exit correct, all sessions over TLS, encrypted Wi-Fi change to another network and back. The fallback after a failed move is emulator-tested only | **Recommended**: offered as an update since OpenThings 0.11.4. Not used for setup: joining Wi-Fi over Bluetooth is unproven on a reset mat |
| `120` superseded | Built and reviewed, never released or flashed; replaced by 121 before release | Superseded | Not shipped |
| `121` radio nap | `119` plus Wi-Fi power save while the mat keeps Wi-Fi: it stays connected, so bed entry needs no new join, and the radio naps between transmissions. It is switched on once per connection, after an empty-bed check-in. Meant to let the mat run cooler. [Findings and hashes](FIRMWARE_RESEARCH.md) | Yes, on one mat: about 15 °F cooler than `119` at bed entry, heart rate and minute data complete. The radio naps (replies take about 75 ms instead of 9), check-ins and the live view are as on `119`. **Fault found:** a napping mat answers no broadcast (0 of 60 address requests, `119` answers all), so a device that has forgotten its address cannot start contact until its next check-in; right after any traffic it hears them (30 of 30) | Do not use; trial only |
| `122` no pump at restart | `121` with one change: the microphone self test, which runs the pump after every restart, is skipped once the mat is set up and its last test is settled. [Findings and hashes](FIRMWARE_RESEARCH.md) | Yes, on one mat, after 855 emulator tests and a review: back online 49 s after the download, the restart added no air, no gap in the minute data, heart rate in every confirmed asleep minute, bed entry at the hub within 2 s | Test only; needs permission and the bed empty |
| `123` live snoring clips | `122` with one change to snoring clips: a clip starts once the mat's snoring estimate has stayed at 50 % or more for about 45 s (instead of about 3 minutes after snoring starts), another after 10 minutes if it lasts, at a level chosen for each clip. [Findings and hashes](FIRMWARE_RESEARCH.md) | Yes, on one mat, after 995 emulator tests and a review: no restart, no gap, heart rate in every asleep minute. It reported a sleeper on the edge of the mat as out of bed (the exit rule is the same since `111`) | Test only; needs permission and the bed empty |
| `124` edge of the mat | `123` with one change: with little weight left on it, the mat also has to stop feeling a heartbeat before it reports the bed empty. [Findings and hashes](FIRMWARE_RESEARCH.md) | Yes, on one mat, after 1,160 emulator tests and a review: no restart, no gap in the minute data, heart rate in every asleep minute, nobody reported out of bed too early. Getting up was reported after about 4 minutes. The change itself is not confirmed in bed yet | Test only; needs permission and the bed empty |
| `125` live signals and calibration | `124` whose live stream carries every signal the bed calibration needs, and which can hold the limits a calibration sets (someone who left while the partner lies close, the partner getting in first). Without a calibration it decides like `124`. [Findings and hashes](FIRMWARE_RESEARCH.md) | Yes, on two mats, after 1,345 emulator tests and a review: live readings of both signals at 10 a second, no gap in the minute data, heart rate in every asleep minute, bed entry at once, getting up reported after 40 seconds and 2.5 minutes. **Fault found:** at noon a mat took its own refill for a person and showed an empty bed as occupied | Test only; needs permission and the bed empty |
| `126` the mat's own refill | `125` with one change: when the mat pumps itself up at noon, that no longer counts as someone getting in, and the new air no longer keeps someone "in bed" who just got up. [Findings and hashes](FIRMWARE_RESEARCH.md) | Yes, on one mat, after 1,551 emulator tests and a review: no gap in the minute data, nobody reported out while in bed, but a sleeper was still shown in bed for 30 minutes after getting up (B34), which `128` fixes | Test only; needs permission and the bed empty |
| `127` a stay always ends | `126` with one change: half an hour in bed without one clear heartbeat ends the stay (meant to be an hour, see `128`). An empty mat on `125` believed in a person for almost 11 hours. Until then it decides exactly like `126`. [Findings and hashes](FIRMWARE_RESEARCH.md) | Never on a mat: `128` replaced it | Test only; needs permission and the bed empty |
| `128` leftover air | `127` with three changes: little weight without any heartbeat holds a stay for about 3 minutes instead of half an hour, any faint beat starts those 3 minutes over; the limit of `127` is a real hour; the refill rule keeps pace with the pump. [Findings and hashes](FIRMWARE_RESEARCH.md) | On two mats now, after 1,981 emulator tests and a review: back online within a minute of the download, no air added by the restart, the noon refill reported nobody. Its nights are being watched (what they have to show: [ROADMAP.md](ROADMAP.md)) | Test only; needs permission and the bed empty |
| `129` 16 second clips | `128` with one change to snoring clips: they last about 16 seconds instead of 4 in the same memory, because the mat averages away most of the high hiss, which held no snoring. Needs OpenThings 0.13.5 or newer. [Findings and hashes](FIRMWARE_RESEARCH.md) | On no mat yet. 2,132 emulator tests and the review are done | Test only; needs permission and the bed empty |
| `130` getting up beside a partner | `128` (not `129`) with one change: with little weight left on it, a mat with partner limits asks the hub whether the other side of the bed is occupied, and only then stops taking the partner's faint heartbeat for its own sleeper. Needs OpenThings 0.14.0 and `130` on both mats of the bed; a mat on its own decides like `128`. [Findings and hashes](FIRMWARE_RESEARCH.md) | One night on two mats of one bed, now followed by `131`; 2,363 emulator tests and a review in two rounds: back online within a minute of the download, settings kept, empty bed read as empty. `131` decides the same, so its nights count too (what they have to show: [ROADMAP.md](ROADMAP.md)) | Test only; needs permission and the bed empty |
| `131` stored minutes on request | `130` with one change: the mat sends all its stored minutes when OpenThings asks, for example a few minutes after getting up, instead of only about every 6 hours. Who is in bed is decided exactly as on `130`. [Findings and hashes](FIRMWARE_RESEARCH.md) | On the two test mats. Asked on an empty bed, they delivered up to the current minute in 1.5 to 2.5 minutes; settings and empty bed unchanged after the update. Not yet used for a night | Test only; needs permission and the bed empty |

### How the Firmware Is Prepared and Updated

No firmware binary ships with OpenThings. The integration carries a small recipe per recommended build (`custom_components/openthings/firmware_recipes/`): the bytes OpenThings adds or changes, and where they go. `firmware_images.py` applies it to the stock image:

1. Download the stock v6201 image from `https://cdnfw.withings.net/wsm02/wsm02_6201_ecJHuz.bin` (cached as `<ha_config>/openthings_firmware/wsm02_6201_stock.bin`) and require SHA-256 `d33481f3a0f6987c8e3f28182ccd5ecb87c6cea471e8ae21e6baf22716a413a3`.
2. Apply the recipe; every patched range is checked against the stock bytes it expects.
3. Require the result to match the recipe's pinned SHA-256, then store it as `<ha_config>/openthings_firmware/wsm02_yow_105.bin`.

This runs by itself when the setup wizard needs an image and when you install a firmware update. If Home Assistant has no internet access, put the stock file (same SHA-256) in that folder yourself.

### Updating a Mat That Is Already Set Up

Each mat has a **Firmware** update entity (on its device page and under Settings > Updates). When the mat runs an older custom firmware than the recommended one it shows an update (a mat you just set up does too: setup installs `105`, the recommended build is `119`); press **Install** and:

1. The image is prepared as above.
2. On its next check-in (within about 2 minutes on an empty bed) the mat downloads it over Wi-Fi in chunks from the hub's `/fw/<token>` endpoint, verifies it and reboots. Bootloader 6 only switches to an image whose checksums validate, so a broken download leaves the old firmware running.
3. The entity shows the new version once the mat reports it.

To install a build that is not the recommended one (an experimental build that ships with your OpenThings version, or going back to the recommended one), call the action `update.install` on that entity with `version` set to the build number. The entity's `installable_versions` attribute lists what your OpenThings version can build.

Rules built in: it never installs by itself; it refuses while anyone is in that bed (either side of a shared bed), because the mat reboots; only the recommended build is offered, and a mat on a newer experimental build is never offered a downgrade. Update one mat first and watch a night before doing the next.

If a firmware ever boots but cannot reach Home Assistant, it cannot be replaced over Wi-Fi: recover with the Bluetooth setup wizard after a 5-second pinhole reset ([Set Up a Mat](#2-set-up-a-mat)).

### Building or Modifying the Firmware Yourself (optional)

To change the patch or try an experimental build you need Python 3.12+, `zig`, `capstone` and `pyelftools`, and the stock image from the URL above (914,360 bytes; the file starts with its own length, not a text marker). The build checks the size, SHA-256 and SHA-1 of the source and refuses any other file.

```bash
python3 firmware/wsm02_v105/build.py \
  --source /path/to/wsm02_6201_stock.bin \
  --output /path/to/wsm02_yow_105.bin
```

Give Home Assistant your own image under **Advanced: use your own firmware file** in the first step (**Find mat**) of the setup wizard (admin only; `POST /api/openthings/upload_firmware`, multipart field `file`), or copy it into `<ha_config>/openthings_firmware/custom/` (an upload keeps only the newest file there). The file must be a complete, intact WSM02 image with an OpenThings version number (100 to 999). It is used only when you tick **Use my file** in that section (uploading selects it). Builds that another mat's update left in `openthings_firmware/` are never picked for a new setup: the wizard always prepares the recommended build unless you chose your own file. To send a specific image to a mat that is already set up, call `openthings.stage_wifi_ota` with the mat's `mac`, `firmware_path` and its `sha256`; do it with the bed empty. The path is relative to `openthings_firmware/`: a build OpenThings prepared is a bare file name (`wsm02_yow_116.bin`), a file you uploaded is `custom/<name>` (`custom/wsm02_yow_110.bin`). Uploading a new file replaces the earlier upload: only the last one stays in `custom/`. If the bed is occupied the update is held and offered at the first check-in after both sides are empty (the update entity says `waiting_for_empty_bed`); if the mat does not fetch it within 2 hours, or Home Assistant restarts, it expires (`expired`) and you start it again.

You can also verify the patch against the included ARM Unicorn emulator suite (also needs `unicorn`):

```bash
WSM02_STOCK_PATH=/path/to/wsm02_6201_stock.bin python3 firmware/wsm02_v105/test_v105.py
```
