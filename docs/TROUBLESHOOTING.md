# Troubleshooting Guide

## Reporting a Problem

OpenThings can write the report for you, so you do not have to dig through logs:

1. In the setup wizard click **Copy report for GitHub** (it is offered on every step and next to every error). For a mat that is already set up, open **Settings** (the gear on the Sleep Card) > **Firmware** > **Report a problem**.
2. Read the text that appears. It holds the OpenThings and Home Assistant versions, each mat's model and firmware, the setup step and error, the Bluetooth services the mat offered, and the newest OpenThings log entries. For a Bluetooth task it also holds a step-by-step record with times, which is kept at any log level and shows where a check that never finished is stuck.
3. Click **Copy**, then **Open GitHub issue**, paste it and describe what you did.

Private details are replaced before the text is shown: device and network addresses (the same device always gets the same placeholder, such as `[mat 1]`), account numbers, names of mats, people, beds, rooms and Wi-Fi networks, and anything that looks like a key. The routine log lines that say when someone got into bed or fell asleep are left out. Nothing is sent anywhere by OpenThings; you decide what to post. The log part only contains what Home Assistant's log level lets through; for more detail set `custom_components.openthings` to `info` or `debug` under `logger:` and repeat the step that failed.

## Home Assistant Bluetooth Cannot Find or Connect to Sleep Mat

1. **Check Home Assistant Bluetooth**: Confirm Home Assistant's built-in **Bluetooth** integration is configured and healthy under **Settings > Devices & Services**. If you are using an optional ESPHome Bluetooth proxy, ensure its YAML sets `bluetooth_proxy: { active: true }` so GATT connections succeed. The adapter's scanning mode can stay on automatic: OpenThings recognises the mat from what it broadcasts by itself, and lists it as "Sleep mat" when the adapter did not ask for its name.
2. **Distance & RSSI**: Values weaker than `-85 dBm` frequently stall during large BLE OTA transfers. Move the adapter or mat within the same room during initial flashing.
3. **Clear Busy Connection Slots**: Bluetooth stacks only allow a few simultaneous active GATT links. If a connection stalls or reports slots full after an interrupted flash, wait 30 seconds for the GATT timeout to clear (or power-cycle the mat / Bluetooth dongle / ESPHome proxy), then click **Retry**.

## Setup Stops at "Checking the Mat" or Says the Bluetooth Adapter Stalled (`ble_stalled`, `ble_pairing_off`, `ble_adapter_refused`, `ble_adapter_error`)

The mat was seen, but the Bluetooth adapter of the computer did not finish a step: turning on notifications, pairing, or reading the packet size. The wizard gives up after about 85 seconds from the click (the wait for the mat, connecting, the Wi-Fi scan and the cleanup all come out of that), names the step that stalled, and drops the link; **Cancel** does the same sooner.

- This is not a problem with the mat or its key. Resetting the mat does not help.
- The mat turns on its setup channel only on a paired (bonded) Bluetooth link. Through an adapter of the Home Assistant computer (BlueZ), OpenThings handles that pairing itself: it registers a pairing agent with BlueZ while it talks to the mat, pairs first, and on the first check removes a pairing key the computer kept from before the mat was reset. The report's step list shows `connected through local adapter hci0; pairing agent on (adapter allows bonding: yes)` and then `paired` when that worked.
- `ble_pairing_off` means OpenThings could not register the agent with BlueZ (the report names the error). Check that Home Assistant can reach the host's D-Bus system bus and may register a Bluetooth agent there, as the official container can; then restart Home Assistant and **Retry**.
- An **ESPHome Bluetooth proxy** (`bluetooth_proxy: { active: true }`) within a few metres of the mat needs none of this; it is the path the project tests on its own mats.
- To keep the adapter: use a USB 2 port with an extension cable away from USB 3 devices and Wi-Fi dongles, restart Bluetooth on the host, then **Retry**.
- Click **Copy report for GitHub**. The report lists every Bluetooth step with its time (also for a check that is still running), the adapter type, the bleak, bleak-retry-connector and habluetooth versions and the BlueZ version when it can be read.
- `ble_busy` means an earlier task for the same mat is still running; wait a minute.
- If the Wi-Fi scan does not finish, the mat is still identified: type the network name, or **Check again**.

## "This Mat Does Not Offer a Bluetooth Setup Channel That OpenThings Knows" (`ble_channel_missing`)

The mat answered, but none of its Bluetooth services is one OpenThings can talk to. Two layouts of the Withings Sleep are known and both are tried, and an unknown one is still used when it looks right, so this means a hardware version nobody has reported yet. Resetting the mat does not change it. Please send the report (see above): the list of services in it is what is needed to add support.

## "Device Is Paired With an Existing Account" (`auth_required`)

- If you do not have the mat's `kl_secret`: hold the side pinhole with a paperclip for **5 seconds** until the LED blinks, then click **Check again**. OpenThings reads the hardware secret automatically in `NOAUTH`.
- If you do have the mat's `kl_secret` and entered Option B: double-check it is the 32-character hex string (`16` bytes) matching the mat's Wi-Fi MAC, not the 64-char `secret` hardware token.

## Wi-Fi Provisioning Failed (`wifi_failed` / `ap_not_found`)

- Confirm the selected SSID broadcasts on **2.4 GHz** (`802.11b/g/n`) with WPA2-PSK (or open). 5 GHz-only SSIDs and WPA3-only enterprise SSIDs are not supported by WSM02 hardware.
- If onboarding already completed the BLE firmware flash, OpenThings preserves `flash_completed` internally and writes `kl_secret`/`setup_ok` **only after** Wi-Fi saves successfully, so you can fix the SSID/password and click **Try Wi-Fi again** immediately without re-flashing or resetting.

## Moving a Mat to Another Wi-Fi Network

Open **Settings > Firmware > Change Wi-Fi** as an administrator, with both sides of the bed empty.

**Firmware 115 or later with a device secret:** type the 2.4 GHz network name and password and choose **Change Wi-Fi**. Leave the power connected. Allow 5 minutes for an encrypted check-in and up to 15 more for the mat to test the network and confirm the result. A change never stays pending longer than about 25 minutes, whichever hub serves it; if the card was closed or Home Assistant restarted when the mat reported, the next time the card asks it shows that result (changed, or the mat's failure code and the time). It normally needs no restart. A missed wake-up packet only means waiting for the next check-in.

- **No encrypted check-in:** nothing was sent. Check that the mat can still reach the hub over HTTPS, or use **Use Bluetooth recovery**.
- **No result:** the request was offered but the move is unconfirmed. Check which network the router shows before retrying. Do not start a second move while a trial is running. The message says how far it got ("Offered 1 time(s), last 14 minutes ago; no report reached Home Assistant"), and the same facts are in `change_wifi_status` (`step`, `offers`, `offered_at`, `report_at`) and in the log (below).
- **Reading the log of a move (B32):** search the Home Assistant log for `Wi-Fi change` and `Wi-Fi report`. In order, a healthy move shows `queued`, `offered mat=... offer=1 ts=... via=<path>`, `report received ... outcome=moved(1)` and `finished state=moved`. No `offered` line means the hub never put the offer on a response; the line before it, `offer withheld ... reason=` names why (`bed_occupied`, `waiting_for_report`, `interval`, `no_admin_key`, `resumed_report_only`). An `offered` line with no `report received` line means the mat never uploaded a report that reached this hub: look for `Wi-Fi report ... ignored` (not over TLS, unknown session, not signed by this mat, a time stamp this hub did not offer). The log never contains the network name or password.
- **After a Home Assistant restart:** a change that was already offered is waited for (status `resumed`, up to 15 minutes, no further offer); a change that was not yet offered stops with "Home Assistant restarted before the mat took the change. Nothing was changed; start it again." Reloading the integration does not interrupt a change.
- **Mat reply 6 / 7:** join / address failed. Join 2 points to the key; join 3 can mean network not found or authentication failure. **8 / 9:** the hub could not be reached / the new network was lost. The mat attempted rollback. **10:** interrupted, for instance someone got into bed.
- **Lookup 1:** the mat got an address but never tested Home Assistant. Earlier Bluetooth firmware first looks up a factory address. On 116 the test uses the configured hub. Check that the owner address is a reachable local IPv4 address. **Probe 1 / 2** means the hub test ran and failed; check routing and the configured port, not the Wi-Fi password.

**Older firmware or Bluetooth recovery:** OpenThings needs the mat's Bluetooth address and login key from setup.

1. Keep the mat within a few metres of a Home Assistant Bluetooth adapter or proxy. A set-up mat only turns on Bluetooth when asked: scanning and joining ask it, and it answers at its next check-in, usually within 4 minutes (the card shows a clock). To skip the wait, unplug the mat's power for 3 seconds and plug it back in; it answers within about 20 seconds. You can also skip the scan and type the network name.
2. Pick the network from the list or type its name (2.4 GHz only), enter the password and click **Join network**. The mat restarts by itself to switch networks; you do not restart it.
3. Older firmware gets 3 minutes to check in again. A 116 move waits for the signed result as above. The card shows the address from the check-in, not the test target.

- **"The mat did not answer the wake request: no Bluetooth signal from it in N seconds"**: the mat never started advertising after the request. Unplug its power for 3 seconds, plug it back in and try again within a minute.
- **"Home Assistant saw the mat's Bluetooth signal but could not connect ... best signal was -81 dBm (weak)"**: the signal reached Home Assistant but a connection did not hold, even after 3 tries that each woke the mat again. Move the mat closer to a Bluetooth adapter or proxy (the log line `connecting through source=... rssi=...` shows which one was used), then try again within a minute.
- **"... rejected the Bluetooth login"**: OpenThings holds a different key than the mat. Run the Setup Wizard for this mat again.
- **"The Bluetooth link dropped ... before the mat confirmed the change"**: the mat was connected and may have switched network anyway. Wait 3 minutes and see whether it appears again; if not, try again.
- **The button is greyed out because the bed is occupied:** either mat on the same bed can block a change. Try again with both sides empty.
- **"The Wi-Fi password was not accepted" / "cannot see that Wi-Fi network"**: the mat tried the network before saving it and was not restarted, so it is still on its old network. Check the name, the password and that it is a 2.4 GHz network.
- **"Cannot reach Home Assistant from there"**: the mat joined but could not reach this Home Assistant from the new network (often a guest or isolated network). Pick the network Home Assistant is on.
- **"Has not checked in for 3 minutes"**: the mat joined the new network but did not report. It may still be starting up and checks in by itself. If it never appears, copy the report and open an issue; as a last resort run the Setup Wizard again.

The Wi-Fi password is sent to the mat over Bluetooth, or, on firmware 115 or later, encrypted inside the TLS check-in. Either way it is not logged, written to disk or included in the report; it is kept in Home Assistant's memory only while the change is pending.

**What the mat itself reported.** Every Change Wi-Fi attempt logs the mat's own result of its test join as `Wi-Fi change for mat ...: mat reported wifi_rc=... dhcp_rc=... dns_rc=... ip=... probe_rc=... ws_rc=... http_status=... owner_updated=...` (no network name or password), and the card's job status carries the same fields as `mat_report`. Non-zero `wifi_rc` means the network or password was refused, `dhcp_rc` no address, and `dns_rc`/`probe_rc`/`ws_rc` a failed check of Home Assistant from the new network; `ip` is the address the mat got there. The lines are part of Copy report for GitHub.

## Live View Is Empty ("The Mat's Network Does Not Let It Send Live Data")

The live view needs the mat to send data to Home Assistant on **UDP port 8446**. The command to start only reaches the mat when it next checks in (about every 2 minutes on an empty bed; not measured exactly), so the view first says "Waiting for the mat's next check-in". If the mat was told to stream and nothing arrives within 15 seconds, the view says the mat's network does not let it send live data and names both networks (for example "mat on 192.0.2.x, Home Assistant on 198.51.100.x").

- **Different networks (a guest or IoT Wi-Fi, a separate VLAN)**: move the mat to Home Assistant's network with **Change Wi-Fi**, or allow UDP port 8446 from the mat to Home Assistant in the router or firewall.
- **Same network**: something blocks that port, or the Wi-Fi keeps devices apart (client isolation or guest mode). Allow UDP 8446 or turn the isolation off for the mat.
- **Mat powered off or not on Wi-Fi**: after the wait the view says the mat has not checked in; check that the mat has power and Wi-Fi.
- **"Needs the encrypted port" (`needs_tls`)**: the mat checks in over plain HTTP (port 8085), and the live key is only ever sent over TLS, so the live view stays off for that mat. Home Assistant logs "checks in over plain HTTP" once for it. Wi-Fi changes delivered over the check-in and Bluetooth key changes also need the encrypted port, so they are refused for that mat until it uses it. Set the mat up to use the encrypted port (8445).

Normal sleep data uses the hub's HTTPS or HTTP port, which is why a mat on such a network still reports every night while only the live view stays empty.

## Stuck After Firmware Flash in `kl_secret` Mode

When flashing a paired mat without a 5-second pinhole reset (`auth_mode == "kl_secret"`), the bootloader waits for a cold power cycle before loading the new slot. Unplug the mat's USB-C cable for 3 full seconds, plug it back in, wait 5 seconds for the BLE beacon, and click **I replugged it, continue**.

## No Historical Data Appearing After Withings Import

- **Run Dry Preview First**: Check `entities_matched` in the Preview box. Disabled sensors in Home Assistant are intentionally excluded so Recorder never accumulates orphaned statistics.
- **Native Withings OAuth Expired**: If `Cloud API` mode reports an auth error, re-authenticate your native HA `withings` integration first or switch Import Mode to **Recorder history only** / **GDPR `.zip` upload**.
- **Check Graph Time Range**: Imported summary points appear on your Sleep Score / Duration / HR / HRV sensor History & Statistics graphs at their historical timestamps (`min`, `max`, `mean`), while the Sleep Card loads the newest 14 nights with every refresh and the older nights (up to a year) as a separate history page, fetched again only when an older night changes.

## Sleep Data and Sensors

### The End of Last Night Has No Microphone, Temperature or AFib Values

While you sleep, the mat sends a short live update every 30 to 33 minutes and its full minute data only about every 6 hours (and after a reboot). Microphone level, mat temperature and AFib probability exist only in the full data, so the last hours of a night fill in later in the day. With firmware `131` or newer OpenThings asks for them a few minutes after getting up. Sleep stages, heart rate and breathing are there from the live updates. Versions before `0.9.1` showed a false AFib reading of 75 to 99 in those minutes; update OpenThings.

### `Asleep` Turns On About 10 Minutes After `Likely asleep`

This is by design (firmware `v105` and newer). `Likely asleep` is the mat's own call the minute it changes; `Asleep` waits 10 minutes so short dozes do not count, turns off 5 minutes after waking, and turns off at once when you leave the bed. Use `Asleep` in automations.

### `Bed state` Says `asleep` After I Woke Up, or `awake in bed` While I Slept

`Bed state` turns `asleep` 3 minutes after the mat's asleep message and back to `awake_in_bed` 5 minutes after the mat's awake message (at once when the asleep message was less than 10 minutes old). The mat usually does not send an awake message, and it holds its minute data for 10 to 40 minutes, so a short wake-up while you stay in bed keeps showing `asleep`. Once the minute data shows 20 minutes awake without a break, `Bed state` and `Asleep` both change to awake (`reason` reads `awake_rows`), roughly 30 to 60 minutes after waking. That is a limit of the mat, not a setting. The other way round, `awake_in_bed` while you slept is most often the mat reading your partner (the same cause as `Asleep` staying off, see below): `reason` reads `partner`. The attributes `since` and `reason` say which rule made the last change.

### `Asleep` Stays Off, With `reading_partner` Set

**Still shown in bed after getting up while your partner is in bed.** A partner lying close to your side can be felt on your mat, which then goes on reporting you in bed. OpenThings ends that when both mats' minutes show it: hardly any weight left and only your partner's heartbeat for 10 minutes. The mats send their minutes every half hour, so it takes 10 to 60 minutes. `Anyone in bed` is right all along, and the night report uses the time you really got up. If you come back meanwhile, your side shows in bed again with the next minutes.

On a bed with two mats, a mat that carries little of its sleeper's weight (sitting up against the headboard, lying mostly on the other side) picks up the partner's heartbeat. OpenThings then keeps `Asleep` and `Likely asleep` off for that sleeper instead of reporting the partner's sleep, and sets the attribute `reading_partner` on both sensors. It clears by itself once the sleeper lies on their own mat again; `Asleep` then needs new evidence, which can take up to about 40 minutes. The night report treats such a stretch of 10 minutes or more as awake and says so in the night's insights ("N min not counted as sleep: the mat was reading your partner"). A mat cannot tell someone lying still and awake from someone asleep, so automations that switch things off should allow a manual override.

### Shown in Bed Before Getting In or After Getting Up, While the Partner Is in Bed

On one mattress a mat also feels the partner. The finished night corrects that, because it compares both mats; live, a mat decides alone. Two ways teach it to tell its sleeper from the partner (firmware 125 or newer on both mats):

- **From your nights:** switch on `Detailed night data` for both mats. After 7 nights look at Settings > Placement > **Calibrate this bed**. It offers better settings once your nights prove them. "Your nights have not shown better settings yet" means that the mats were hardly ever wrong in the last two weeks, or that no setting was safe on every night.
- **By hand:** the same window guides you through three parts of about 7 minutes.

If the window says that a mat could miss someone in bed with its settings, they have been switched off already, and the mat works as it did before. Wait for the next offer or calibrate by hand.

### A Mat Restarted on Its Own

Signs: the mat pumps itself up while the bed is empty, a night has a gap of a few minutes, or the log shows `Debug upload kept ... type=5`. After every restart (a firmware update included) the mat sends a small debug file, and OpenThings keeps the last five per mat in `openthings_data/mat_reports/`. One file right after an update is normal. A file at any other time means the mat crashed or lost power: use **Copy report for GitHub** (it states how many files exist and how old the newest is, never their contents) and attach the newest `.bin` file to the issue if you are comfortable sharing it. If it started after a firmware update, install the previous build again from the mat's `Firmware` update entity.

### The Card Says a Mat Is "Very Firm"

The mat holds much more air than usual: 65 mmHg or more with the bed empty, where 30 to 50 is normal. The usual reason is several restarts close together. After a firmware update or a reboot the mat runs its air pump for 3 seconds to test its microphone, whatever the pressure already is, and that adds about 10 mmHg each time (firmware before `122`). With 88 mmHg empty, the highest seen so far, the test bed still detected people, heart rate and breathing normally. The mat's own firmware also has limits: around noon it lets air out above 100 mmHg with nobody on it, and above 200 mmHg it opens its valve at any time.

A very firm mat can miss that you got up, because it stays firmer after a night than it was before. OpenThings then sees it in the mat's minute data, about 5 minutes later.

To let the extra air out, with nobody in the bed: unplug the mat for 10 seconds, plug it back in and stay off the bed for 10 minutes. When power returns, the mat's own firmware checks the level and, above 45 mmHg, lets air out in short pulses down to about 40. On the test bed this took a mat from 81 to 42 mmHg in under 5 minutes (firmware `122`). Stay off the bed meanwhile, because weight on the mat makes it let out more.

**Reboot Mat** does not do this, and before firmware `122` it adds air. You can also just wait: the mat loses about 1 mmHg an hour with nobody on it. Below 30 mmHg at noon it refills itself to about 40. If the card shows someone in an empty bed right after 12:00, that refill is the likely reason (seen once, on firmware `125`). Home Assistant ends it by itself after an hour, but the mat may go on believing it and then not announce the next person who lies down. So press **Reboot Mat** that day, with nobody in the bed. Firmware `126` is built not to make this mistake.

### A Snoring Clip Is Silent or Very Faint

Choose "Original" under the clips: it plays the recording with nothing taken out, only louder. If the snoring is there and missing under "Noise removed", that clip has no pause in which the noise of the room could be heard alone; please report it. If "Original" sounds like soft hiss too, the clip holds almost no sound. `openthings/list_snore_clips` gives each clip's recorded `peak` and `rms` (of 32,768): a peak below about 100 is near silence. Firmware `109` records much too quietly for snoring; a build with a higher recording level is under test (see Firmware Status in [ONBOARDING.md](ONBOARDING.md#firmware-status)).

### Firmware Could Not Be Prepared, or the Firmware Update Will Not Install

- **"Someone is in the bed"**: the mat reboots during an update, so Install (and `openthings.stage_wifi_ota`) is refused until both sides of that bed are empty. An update staged earlier waits: the entity attribute `install_status` reads `waiting_for_empty_bed` and the mat is offered it at the first check-in after the bed is empty.
- **`install_status: expired`**: the mat did not fetch a staged update within 2 hours (or Home Assistant restarted, which also drops it). Start the update again.
- **"This image is not a build OpenThings ships, so its SHA-256 is required"** / **"not an OpenThings build"** / **"damaged"**: `openthings.stage_wifi_ota` only takes a complete WSM02 image of an OpenThings build whose `sha256` you pass (a file that is not a recipe build always needs it). The vendor image cannot be staged this way.
- **Download failed**: Home Assistant needs internet access once to fetch the original image from `cdnfw.withings.net`. After a failure it waits 5 minutes before trying again. Without internet, copy the stock file into `<ha_config>/openthings_firmware/wsm02_6201_stock.bin` (SHA-256 in the [Onboarding Guide](ONBOARDING.md#how-the-firmware-is-prepared-and-updated)).
- **Update stays "installing"**: the mat fetches the image at its next check-in, about 2 minutes on an empty bed and up to 33 minutes while someone sleeps on it. After three unanswered offers the update is withdrawn and can be started again.
- **`openthings.stage_wifi_ota` with your own image**: `firmware_path` is relative to `openthings_firmware/`; always pass `sha256` so only that exact image can be staged. An image uploaded in the setup wizard is stored as `custom/wsm02_yow_<version>.bin` (each upload replaces the earlier one), so pass `custom/wsm02_yow_<version>.bin`; a bare file name only finds builds OpenThings prepared.
