# Troubleshooting Guide

## Reporting a Problem

OpenThings can write the report for you, so you do not have to dig through logs:

1. In the setup wizard click **Copy report for GitHub** (it is offered on every step and next to every error). For a mat that is already set up, open **Settings** (the gear on the Sleep Card) > **Firmware** > **Report a problem**.
2. Read the text that appears. It holds the OpenThings and Home Assistant versions, each mat's model and firmware, the setup step and error, the Bluetooth services the mat offered, and the newest OpenThings log entries.
3. Click **Copy**, then **Open GitHub issue**, paste it and describe what you did.

Private details are replaced before the text is shown: device and network addresses (the same device always gets the same placeholder, such as `[mat 1]`), account numbers, names of mats, people, beds, rooms and Wi-Fi networks, and anything that looks like a key. The routine log lines that say when someone got into bed or fell asleep are left out. Nothing is sent anywhere by OpenThings; you decide what to post. The log part only contains what Home Assistant's log level lets through; for more detail set `custom_components.openthings` to `info` or `debug` under `logger:` and repeat the step that failed.

## Home Assistant Bluetooth Cannot Find or Connect to Sleep Mat

1. **Check Home Assistant Bluetooth**: Confirm Home Assistant's built-in **Bluetooth** integration is configured and healthy under **Settings > Devices & Services**. If you are using an optional ESPHome Bluetooth proxy, ensure its YAML sets `bluetooth_proxy: { active: true }` so GATT connections succeed.
2. **Distance & RSSI**: Values weaker than `-85 dBm` frequently stall during large BLE OTA transfers. Move the adapter or mat within the same room during initial flashing.
3. **Clear Busy Connection Slots**: Bluetooth stacks only allow a few simultaneous active GATT links. If a connection stalls or reports slots full after an interrupted flash, wait 30 seconds for the GATT timeout to clear (or power-cycle the mat / Bluetooth dongle / ESPHome proxy), then click **Retry**.

## "This Mat Does Not Offer a Bluetooth Setup Channel That OpenThings Knows" (`ble_channel_missing`)

The mat answered, but none of its Bluetooth services is one OpenThings can talk to. Two layouts of the Withings Sleep are known and both are tried, and an unknown one is still used when it looks right, so this means a hardware version nobody has reported yet. Resetting the mat does not change it. Please send the report (see above): the list of services in it is what is needed to add support.

## "Device Is Paired With an Existing Account" (`auth_required`)

- If you do not have the mat's `kl_secret`: hold the side pinhole with a paperclip for **5 seconds** until the LED blinks, then click **Check again**. OpenThings reads the hardware secret automatically in `NOAUTH`.
- If you do have the mat's `kl_secret` and entered Option B: double-check it is the 32-character hex string (`16` bytes) matching the mat's Wi-Fi MAC, not the 64-char `secret` hardware token.

## Wi-Fi Provisioning Failed (`wifi_failed` / `ap_not_found`)

- Confirm the selected SSID broadcasts on **2.4 GHz** (`802.11b/g/n`) with WPA2-PSK (or open). 5 GHz-only SSIDs and WPA3-only enterprise SSIDs are not supported by WSM02 hardware.
- If onboarding already completed the BLE firmware flash, OpenThings preserves `flash_completed` internally and writes `kl_secret`/`setup_ok` **only after** Wi-Fi saves successfully, so you can fix the SSID/password and click **Try Wi-Fi again** immediately without re-flashing or resetting.

## Stuck After Firmware Flash in `kl_secret` Mode

When flashing a paired mat without a 5-second pinhole reset (`auth_mode == "kl_secret"`), the bootloader waits for a cold power cycle before loading the new slot. Unplug the mat's USB-C cable for 3 full seconds, plug it back in, wait 5 seconds for the BLE beacon, and click **I replugged it, continue**.

## No Historical Data Appearing After Withings Import

- **Run Dry Preview First**: Check `entities_matched` in the Preview box. Disabled sensors in Home Assistant are intentionally excluded so Recorder never accumulates orphaned statistics.
- **Native Withings OAuth Expired**: If `Cloud API` mode reports an auth error, re-authenticate your native HA `withings` integration first or switch Import Mode to **Recorder history only** / **GDPR `.zip` upload**.
- **Check Graph Time Range**: Imported summary points appear on your Sleep Score / Duration / HR / HRV sensor History & Statistics graphs at their historical timestamps (`min`, `max`, `mean`), while the Sleep Card overview displays the most recent 30 nights.

## Sleep Data and Sensors

### The End of Last Night Has No Microphone, Temperature or AFib Values

While you sleep, the mat sends a short live update every 30 to 33 minutes and its full minute data only about every 6 hours (and after a reboot). Microphone level, mat temperature and AFib probability exist only in the full data, so the last hours of a night fill in later in the day. Sleep stages, heart rate and breathing are there from the live updates. Versions before `0.9.1` showed a false AFib reading of 75 to 99 in those minutes; update OpenThings.

### `Asleep` Turns On About 10 Minutes After `Likely asleep`

This is by design (firmware `v105` and newer). `Likely asleep` is the mat's own call the minute it changes; `Asleep` waits 10 minutes so short dozes do not count, turns off 5 minutes after waking, and turns off at once when you leave the bed. Use `Asleep` in automations.

### `Asleep` Stays Off, With `reading_partner` Set

On a bed with two mats, a mat that carries little of its sleeper's weight (sitting up against the headboard, lying mostly on the other side) picks up the partner's heartbeat. OpenThings then keeps `Asleep` and `Likely asleep` off for that sleeper instead of reporting the partner's sleep, and sets the attribute `reading_partner` on both sensors. It clears by itself once the sleeper lies on their own mat again; `Asleep` then needs new evidence, which can take up to about 40 minutes. The night report treats such a stretch of 10 minutes or more as awake and says so in the night's insights ("N min not counted as sleep: the mat was reading your partner"). A mat cannot tell someone lying still and awake from someone asleep, so automations that switch things off should allow a manual override.

### A Mat Restarted on Its Own

Signs: the mat pumps itself up while the bed is empty, a night has a gap of a few minutes, or the log shows `Debug upload kept ... type=5`. After every restart (a firmware update included) the mat sends a small debug file, and OpenThings keeps the last five per mat in `openthings_data/mat_reports/`. One file right after an update is normal. A file at any other time means the mat crashed or lost power: use **Copy report for GitHub** (it states how many files exist and how old the newest is, never their contents) and attach the newest `.bin` file to the issue if you are comfortable sharing it. If it started after a firmware update, install the previous build again from the mat's `Firmware` update entity.

### A Snoring Clip Is Silent or Very Faint

Clips are played back louder than they were recorded, so a clip that still sounds like soft hiss holds almost no sound. `openthings/list_snore_clips` gives each clip's recorded `peak` and `rms` (of 32,768): a peak below about 100 is near silence. Firmware `109` records much too quietly for snoring; a build with a higher recording level is under test (see Firmware Status in [ONBOARDING.md](ONBOARDING.md#firmware-status)).

### Firmware Could Not Be Prepared, or the Firmware Update Will Not Install

- **"Someone is in the bed"**: the mat reboots during an update, so Install is refused until both sides of that bed are empty.
- **Download failed**: Home Assistant needs internet access once to fetch the original image from `cdnfw.withings.net`. After a failure it waits 5 minutes before trying again. Without internet, copy the stock file into `<ha_config>/openthings_firmware/wsm02_6201_stock.bin` (SHA-256 in the [Onboarding Guide](ONBOARDING.md#how-the-firmware-is-prepared-and-updated)).
- **Update stays "installing"**: the mat fetches the image at its next check-in, about 2 minutes on an empty bed and up to 33 minutes while someone sleeps on it. After three unanswered offers the update is withdrawn and can be started again.
- **`openthings.stage_wifi_ota` with your own image**: `firmware_path` may be a file name inside `openthings_firmware/`; always pass `sha256` so only that exact image can be staged. An image uploaded in the setup wizard is stored as `wsm02_yow_<version>.bin`.
