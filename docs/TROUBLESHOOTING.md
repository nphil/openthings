# Troubleshooting Guide

## Home Assistant Bluetooth Cannot Find or Connect to Sleep Mat

1. **Check Home Assistant Bluetooth**: Confirm Home Assistant's built-in **Bluetooth** integration is configured and healthy under **Settings > Devices & Services**. If you are using an optional ESPHome Bluetooth proxy, ensure its YAML sets `bluetooth_proxy: { active: true }` so GATT connections succeed.
2. **Distance & RSSI**: Values weaker than `-85 dBm` frequently stall during large BLE OTA transfers. Move the adapter or mat within the same room during initial flashing.
3. **Clear Busy Connection Slots**: Bluetooth stacks only allow a few simultaneous active GATT links. If a connection stalls or reports slots full after an interrupted flash, wait 30 seconds for the GATT timeout to clear (or power-cycle the mat / Bluetooth dongle / ESPHome proxy), then click **Retry**.

## "Device Is Paired With an Existing Account" (`auth_required`)

- If you do not have the mat's `kl_secret`: hold the side pinhole with a paperclip for **5 seconds** until the LED blinks, then click **Re-check in Reset Mode**. OpenThings reads the hardware secret automatically in `NOAUTH`.
- If you do have the mat's `kl_secret` and entered Option B: double-check it is the 32-character hex string (`16` bytes) matching the mat's Wi-Fi MAC, not the 64-char `secret` hardware token.

## Wi-Fi Provisioning Failed (`wifi_failed` / `ap_not_found`)

- Confirm the selected SSID broadcasts on **2.4 GHz** (`802.11b/g/n`) with WPA2-PSK (or open). 5 GHz-only SSIDs and WPA3-only enterprise SSIDs are not supported by WSM02 hardware.
- If onboarding already completed the BLE firmware flash, OpenThings preserves `flash_completed` internally and writes `kl_secret`/`setup_ok` **only after** Wi-Fi saves successfully, so you can fix the SSID/password and click **Retry Wi-Fi Setup** immediately without re-flashing or resetting.

## Stuck After Firmware Flash in `kl_secret` Mode

When flashing a paired mat without a 5-second pinhole reset (`auth_mode == "kl_secret"`), the bootloader waits for a cold power cycle before loading the new slot. Unplug the mat's USB-C cable for 3 full seconds, plug it back in, wait 5 seconds for the BLE beacon, and click **I Replugged It - Continue**.

## No Historical Data Appearing After Withings Import

- **Run Dry Preview First**: Check `entities_matched` in the Preview box. Disabled sensors in Home Assistant are intentionally excluded so Recorder never accumulates orphaned statistics.
- **Native Withings OAuth Expired**: If `Cloud API` mode reports an auth error, re-authenticate your native HA `withings` integration first or switch Import Mode to **Recorder history only** / **GDPR `.zip` upload**.
- **Check Graph Time Range**: Imported summary points appear on your Sleep Score / Duration / HR / HRV sensor History & Statistics graphs at their historical timestamps (`min`, `max`, `mean`), while the Sleep Card overview displays the most recent 30 nights.
