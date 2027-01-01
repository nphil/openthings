# Changelog

## 0.14.2

### Fixed
- **Two mats on one bed: the partner lying there first is no longer counted as you.** An empty mat finds the partner's pulse only for a few minutes and then a wrong one, or none. The night report wanted 10 minutes of it before it believed that nobody was there, so a night could begin while its sleeper was still up. Someone lying on the edge with a pulse of their own stays in bed, and later in the night nothing changes.
- **Learning from the nights finds a better limit for getting into bed.** It believed such a report and then found no safe limit at all. It also measured from the lightest night, so one odd night kept the limit low for all others. Now it starts from what each sleeper weighs on a usual night, and as before a limit must miss nobody on any stored night, with room to spare. Every mat gets its own; a mat on its own never gets one.
- After an update that changes how the nights are judged, such as this one, the mats learn from the stored nights again at once, not only after the next night.

## 0.14.1

### Added
- **The whole night is there a few minutes after getting up** (firmware `131`). A mat stores every minute, but sent the full data only about every 6 hours, a limit of the vendor's software. Now OpenThings asks for it once a stay is over. At any other time, the action `openthings.send_command` with `detail` asks for it; the mat answers at its next check-in.

### Fixed
- The live view works right after a mat has restarted. For its first 5 minutes every live reading was thrown away, because the mat's clock starts 5 minutes before zero.
- Shared bed: heart rate and breathing in minutes filled in from the partner's mat are smoothed like all others. Before, linking a watch changed them slightly on nights the watch had no readings for.

### Firmware
- Test build `131`: `130` that sends all its stored minutes when OpenThings asks. Who is in bed is decided exactly as on `130`. It is not offered as an update; install it by naming the version.

## 0.14.0

### Added
- **`Everyone asleep`, one sensor per shared bed**, for automations that wait for the last one to fall asleep (TV off, lights out). It is on when someone sleeps and nobody who was in bed tonight is awake, and it knows that **someone up for a snack or the bathroom is awake**: they count until they are back and asleep, for at most 2 hours, or 45 minutes once they have slept 4 hours. Its attribute `awake` names who keeps it off.
- **The mats learn from your nights.** On a bed with two mats, one mat can feel the partner through the mattress and keep someone "in bed" who has got up. Once a night is over, its report knows who was really there, so it now teaches the mats: after every finished night the stored nights are played through the mat's own rule with many settings, and each night is judged only by settings learned from the other nights. When that is clearly better on some night and worse on none, Settings > Placement > Calibrate this bed offers it. One tap sends it to the mats, nobody has to lie down. From then on it is checked again after every night: better settings follow by themselves, and settings that could miss someone in bed are switched off. On our own test bed the time wrongly shown "in bed" fell from 148 to 38 minutes over two weeks, and nobody in bed was missed. It needs firmware 125 or newer and the switch "Detailed night data" on both mats; the guided calibration stays for everyone else.
- **Link a watch or other sensors to a mat** (Settings > Devices & services > OpenThings > Configure > Link a watch or other sensors). Optional, for each mat. After a night, minutes in which the mat's heart rate is far from the watch's are corrected (a mat can miss heartbeats and read half the rate), and minutes in which the sleeper was certainly awake, such as a phone in use, no longer count as sleep. With LibreWatch, picking its heart rate sensor is enough. The mat's own data stays untouched: without the watch the night is what it was. Sleep stages of a watch are not used.

### Changed
- **The mat alone decides who is in bed** (firmware 111 or newer). Its minute records come from the vendor's classifier, which takes a partner lying close for the sleeper, and could put someone back "in bed" whom the mat had just reported out. They now count against the mat only with the sleeper's own weight on it. In a replay of 16 nights with learned limits, wrong "in bed" minutes fall from 83 to 14. The older rule that ended such a stay from the partner's heartbeat gained 2 minutes on those nights and is gone.
- **Before there is sleep to judge, the card says so.** A night that has just begun showed a score of 24 and "Rest Needed" with nobody asleep yet, because parts of the score, such as few interruptions, are full before the first minute of sleep. Now there is no Sleep Score or Recovery (card and sensors) until a running night holds 3 hours of sleep, and none for a finished night with less than 20 minutes. The card says "Not asleep yet" with the time in bed, then "Asleep" and the sleep so far; a verdict like "Good" comes once you are up.
- **Both sleepers' tiles show the same lines**: pulse and breathing (or "Waiting for pulse") and the pressure. Until now the pressure showed only while a mat had no pulse. On a narrow phone "Asleep since" no longer pushes the name out of the tile.
- **Limb movements are counted for the person who moved.** The mat's own counter also reacts to breathing and heartbeats, and a movement carries over to the partner's mat: with one sleeper in bed, the empty side counted just as many. Now a movement counts only when it stands out from how that sleeper lies still, and not when the partner's side moved more than twice as much, because then it was the partner. Expect far lower numbers, for example 9 to 17 an hour instead of 50. Stored nights are counted again.

### Fixed
- A mat that no longer shares its bed with another one gets its partner limits switched off.
- **No more "Falling asleep" right after lying down again.** The mat restarts its sleep detection whenever someone lies down and says "asleep" for the first minutes. That was ignored only after a bed entry the mat had reported; after a short trip it had missed, the message counted. Now "asleep" from the first 4 minutes shows only if it still stands afterwards, so a quick return to sleep is no longer lost either, and a message the mat itself is 90 % or more sure against counts as awake.

### Firmware
- **Test build `130`: getting up beside a partner is seen.** On a shared bed the mat could go on saying "in bed" after its sleeper got up, because the partner's faint heartbeat reached it through the mattress. Now a mat with little weight left asks the hub whether the other side is occupied, and only after a yes from the other mat does that heartbeat no longer count. It needs both mats on `130` and settings learned from the nights or a calibration. A mat on its own never asks and decides exactly as before. Known limit: someone on the very edge of the mat with a faint heartbeat, beside a partner in bed, can be taken for gone.
- `130` takes 496 bytes from a vendor test command that only works with a developer cable. About 21 KB more of such code was found for later builds.

## 0.13.5

### Added
- **The noise of the room is taken out of snoring clips.** A noise machine, a fan or a hum is turned down when you play a clip, and the snoring keeps its level: with recordings of real snoring next to nothing of it was lost. It works on the clips you already have. A switch under them plays the untouched "Original", which is what stays stored.
- **Snoring clips can be heard on a phone.** Through a mattress snoring is so low that the speaker of a phone does not play it, so it gets overtones that it does.
- Clips of 16 seconds, from mats on firmware 129 (see below). A line on the playing clip's button shows how far it is.

### Changed
- The integration now needs `numpy`. Home Assistant OS and the Home Assistant container already have it.
- For scripts: `?sound=clean`, `original` or `raw` on the address of a clip's audio replaces `?raw=1`.

### Firmware
- **Test build 129: snoring clips of about 16 seconds instead of 4.** The mat averages away most of the high hiss, which held no snoring, so the same memory holds about four breaths in a row: enough to tell snoring from a bump. Everything else works as in 128. Install it by naming version `129`; the recommended firmware stays `119`.

## 0.13.4

### Changed
- **Snoring clips are easy to pick.** Every clip has its own button with its time under the Snoring chart. Before, the play buttons sat on the time line and covered each other when clips were a few minutes apart. An orange play sign means the mat also detected snoring around that minute, and dots in the chart show where in the night the clips are.

### Fixed
- The chart tabs (Heart Rate, Resp Rate, HRV RMSSD, Snoring) no longer run off the card on narrow phones.

## 0.13.3

### Fixed
- **The bed calibration replays its recording at the mat's real pace.** A mat decides once a second, not every two seconds as assumed, so the replay counted every wait twice as long as the mat does.

### Firmware
- **Test build 128: getting up is noticed although the mat is still a little firm.** After a night an empty mat can keep some air for a while. One mat took that for its sleeper for 30 minutes. With 128, little weight without any heartbeat counts as nobody after about 3 minutes in a row; the faintest beat starts the 3 minutes over, and someone sitting up or propped up is kept as before.
- 128 also doubles how long a mat waits for a clear heartbeat before it ends a stay: a full hour. That was meant to be so in 127, where it is 30 minutes.
- 128 no longer overlooks someone who lies down very slowly while the mat pumps itself up at noon (calibrated beds only).
- 128 contains everything in 127. Install it by naming version `128`; the recommended firmware stays `119`.

## 0.13.2

### Firmware
- **Test build 127: a mat can no longer stay stuck "in bed".** After reporting someone by mistake, one mat went on believing it for almost 11 hours, until it was restarted. With 127, an hour without a clear heartbeat always ends it. Everything else works as in 126.

## 0.13.1

### Fixed
- `openthings.get_nights` no longer writes a deprecation warning to the Home Assistant log.

### Firmware
- **Test build 126: a mat no longer takes its own refill for a person.** When it is low on air, a mat pumps itself up around noon. One mat reported someone in an empty bed because of that, for an hour. With 126 the refill does not count as someone getting in, and it does not keep someone "in bed" who has just got up. Install it by naming version `126`; the recommended firmware stays `119`.

## 0.13.0

### Changed
Your stored nights are scored anew with these rules, so past scores change too. The scores in Home Assistant's own history graphs stay as they were recorded.
- **Naps no longer count as bedtimes.** A nap made the nights of the following week look irregular and cost them up to 11 points. A nap gets no regularity rating of its own either.
- **Short nights score lower.** Deep and REM sleep now count in minutes against a night of 7.5 hours, not as a share of the night, so two hours of sleep cannot get full marks for depth. Extra light sleep no longer lowers a long night. This applies to the Sleep Score and to Recovery.
- **Sleep efficiency is the time asleep divided by all time in bed.** It could read 100 % after hours awake in bed. Watching something in bed now lowers it, but it does not touch the Sleep Score.
- **Recovery leaves out breathing when the mat sent no result for it**, instead of counting it as perfect.

### Added
- **Your nights for other apps.** The new read-only service `openthings.get_nights` returns the stored nights of your sleep mats: sleep stages, heart rate, breathing, heart rate variability, snoring minutes and sleep score, corrected for a partner exactly as on the card. Use it in another app, a script or a template. It contains no sound and no hardware address, and OpenThings sends nothing anywhere by itself. The format is described in `docs/NIGHTS_SERVICE.md`.

## 0.12.0

### Added
- **Calibrate this bed.** A guided calibration in the sleep card (Settings > Placement) replaces the Placement Studio. It tells you what to do, one position at a time, with a chime for every change, checks each position live and repeats only what did not work. OpenThings then works out the limits of your mats, tries them on what it just recorded and on your stored nights, and only uses them when they do better than before. At the end each of you gets out once and the card shows how many seconds the mat took to notice.
  - One mat: one part of about 7 minutes. Two mats on one bed: one part each alone and one together; they can be done on different days.
  - It teaches the mats two things on a shared bed: that you got up although your partner still lies close, and that your partner getting in is not you.
  - Home Assistant does the recording, so a locked phone does not matter. While it runs, the bed sensors keep their value and no automation reacts, and it does not count as a night.
  - When a mat was moved or the weight on it has changed a lot, OpenThings switches the limits off by itself and asks for a new calibration.
  - It needs firmware 125 on every mat of the bed.

### Removed
- The Placement Studio with its sliders. Its entry limit could not tell a sleeper from a partner.

### Firmware
- **Test build 125**: sends every signal the calibration needs live, every 2 seconds, instead of up to 6 hours later, and can hold the limits a calibration sets. Until a bed is calibrated it decides exactly like 124. It is not offered; it is only installed when you name it.

## 0.11.8

### Fixed
- **Still shown in bed after getting up while your partner stays in bed.** A partner lying close to your side can be felt on your mat, which then goes on reporting you in bed, until they move. OpenThings now compares both mats: when hardly any weight is left on yours and the only heartbeat it reports is your partner's, you are shown out of bed. The mats send their minutes every half hour, so this takes 10 to 60 minutes. Lying close to your partner or sitting up in bed does not trigger it, and `Anyone in bed` is not affected.
- **The night report counted that time as awake in bed.** It now ends when you really got up, and starts when you really got in if your partner went to bed first and set off your mat too. Nights already stored are shown corrected.

## 0.11.7

### Changed
- **The note on a very firm mat now says how to fix it.** Unplug the mat for 10 seconds with nobody in the bed, plug it back in and stay off the bed for 10 minutes: its own firmware then lets the extra air out, down to about 40 mmHg. Tried on the test bed: 81 to 42 mmHg in under 5 minutes. Until now the note only said to wait.

### Fixed
- **`Bed state` said the wrong time for `away`.** Its `since` attribute moved forward with every upload of the empty mat. It now stays at the moment you got up.

### Firmware
- **Test build 124**: lying awake on the edge of the mat no longer counts as getting up. With little weight left on it, a mat now also has to stop feeling a heartbeat before it reports the bed empty, and OpenThings leaves that decision to it. Getting up works as before when the bed is then empty; while your partner is still in bed and lies close to your side, your side can take longer to show empty. Everything else is 123. It is not offered; it is only installed when you name it.

## 0.11.6

### Fixed
- **"No sleep mat found" although Home Assistant hears the mat** (GitHub issue 4). By default Home Assistant now only listens to Bluetooth devices and rarely asks for their names. OpenThings knew a mat by its name or by one of Withings' two address ranges, so a mat from the other range (`A4:7E:FA`) stayed invisible until the adapter was set to **Active**. The setup wizard now reads the model number every mat broadcasts by itself. A mat heard without its name is listed as "Sleep mat" with its address, **Show every Withings Bluetooth device** also shows devices heard without a name, and a Withings scale or watch heard that way is no longer offered as a sleep mat.

## 0.11.5

### Added
- **A mat with too much air says so.** Each restart of a mat pumps in about 10 mmHg on top of what is there, so several restarts add up. At 65 mmHg or more with the bed empty (30 to 50 is usual) the Placement tab shows "Very Firm" and, like the Firmware tab next to **Reboot Mat**, a note to leave the mat running: it loses about 1 mmHg an hour by itself. The support report lists each mat's empty pressure.

### Fixed
- **Still shown in bed after getting up (firmware 111 and newer).** A mat with a lot of air in it can stay firmer after a night than it was before, take that for a person and not report that you got up. `In bed` then stayed on, for up to an hour. OpenThings now also reads the mat's own minutes: when the pressure has dropped and nothing on the mat has moved for three minutes, the stay ends, about 5 minutes after you get up.
- **`Asleep` stayed on for up to two hours for someone lying awake in bed.** Most mornings a mat never reports waking, although its own minute data shows it. After 20 minutes awake without a break, `Asleep`, `Likely asleep` and `Bed state` now change to awake. The mat sends that data only every half hour, so it takes roughly 30 to 60 minutes after waking; shorter wake-ups still show as asleep.

### Firmware
- **Test build 123** (not flashed): snoring clips are meant to hold the snoring. So far a clip started about 3 minutes after the snoring did, and could miss it. 123 starts once the mat has rated the sound as snoring for about 45 seconds without a break (shorter spells are too often other noise), takes another after 10 minutes if it goes on (still at most 6 a night), and records quiet snoring louder, choosing the level for each clip. A start that has to wait (the mat is online, or the last clip was under 10 minutes ago) is tried again instead of lost. Whether real snoring triggers it as intended needs a night on a mat. Everything else is 122. It is not offered; it is only installed when you name it.
- **Test build 122** (not flashed): the mat no longer pumps itself harder at every restart. Stock runs the pump for 3 seconds after a restart to test the microphone, whatever the pressure, which adds about 10 mmHg each time. 122 skips that test once the mat is set up and its last test is settled, so **a mat no longer tests its microphone at every restart**: a broken microphone or pump is not noticed there, and a soft mat no longer gets that extra air (stock's own pressure control still fills it). A mat not yet set up, or with a failed test still to be confirmed, behaves as before. Everything else is 121. It is not offered; it is only installed when you name it. Going back to an older version brings the pump at restart back. A mat that is already hard is not softened by installing it.

## 0.11.4

### Before you update
- **Your mats are offered new firmware: `119` instead of `105`.** Nothing installs by itself. Press **Install** on the mat's `Firmware` update when nobody is in the bed; it takes a few minutes over Wi-Fi and the mat restarts. With two mats, update one and look at a night before the other. To go back, run the action `update.install` on that entity with version `105`.

### Firmware
- **`119` is now the recommended firmware.** It ran two nights on two mats without a restart, and moved a mat to another Wi-Fi network and back. New compared with `105`: getting up is judged by weight, so sitting still in bed no longer reads as out of bed; the mat can change Wi-Fi network from the card without Bluetooth and is built to return to the old network if the new one does not work (that fallback is tested in an emulator only); optional snoring clips (off by default); Bluetooth for setup changes starts within seconds; changes of the mat's keys and network are checked against its own hardware key.
- **New mats are still set up with `105`** and then offered `119` as an update. The step that joins Wi-Fi over Bluetooth was changed in later firmware and has not been tried on a freshly reset mat yet.
- **Test build 121** (not flashed; 120 was built and reviewed but never released): 119 with one change. On an empty bed the mat keeps Wi-Fi as before, and the radio now naps between transmissions (802.11 power save) instead of staying fully awake. It stays connected, so getting into bed still needs no new connection. The nap is switched on once, after a check-in with nobody in bed, and stays on until the mat drops Wi-Fi, so later check-ins (the one when you get into bed included), update downloads and live views can run with it on. It is not offered; it is only installed when you name it. What it does to the mat's temperature, and how quickly a napping radio answers, can only be measured on a mat.

## 0.11.3

### Fixed
- **Heart rate and breathing went missing for long stretches of the night.** OpenThings dropped both rates whenever the mat's amplifier was at its lowest step, taking that for "no signal". It is the opposite: the signal is so strong that it needs no amplification, as for a sleeper lying fully on the mat. On the test bed this hid 22 % and 12 % of all asleep minutes. Stored nights are recomputed at the next start, so their averages, minimum, maximum and the Recovery score can change. The rule that spots a mat picking up the partner's heartbeat read the same number wrongly and is corrected too.
- **Shown as away while still in bed (firmware 111 and newer).** A sleeper lying lightly on the mat could read as empty in the mat's minute records, and OpenThings then ended the stay although the mat itself still reported someone in bed. Getting up is now taken from the mat's own signal; the minute records only end a stay after an hour, in case that signal was lost.
- The log line for a mat's small debug upload no longer claims that the mat restarted; it can come without a restart.

## 0.11.2

### Fixed
- **Setup through a Bluetooth adapter of the Home Assistant computer: the Wi-Fi step failed with "Owner write op=3 rejected"** (GitHub issue 3). After the mat rebooted (for example after its firmware update), OpenThings skipped closing the old connection because the link was already down. With a local adapter that left bleak's D-Bus connection open, and BlueZ kept its notification subscription; since the mat is now paired, BlueZ turned that subscription back on at the next connection, so every reply arrived twice and the second "start saving the address" reply was read as the answer to the next command. Cleanup now always closes the connection, even after the mat dropped the link. A request also ignores replies that were queued before it was sent, and the address save accepts only the reply to the command it sent. Restart Home Assistant after updating, so a connection left open by 0.11.1 goes away.

## 0.11.1

### Fixed
- **Setup through a Bluetooth adapter of the Home Assistant computer: fix for the stall at "Turning on notifications"** (GitHub issue 3). The mat turns on its setup channel only on a paired link, and BlueZ pairs only when a pairing agent exists, which a Home Assistant Container host usually lacks. While OpenThings talks to a mat through a local adapter it now registers its own agent (Just Works, confirming only that mat; an agent the host already has stays the default), pairs before turning on notifications without marking the mat as trusted, and on the first check removes a key the computer kept from before the mat was reset if that key fails. If BlueZ refuses the agent, the wizard says so (`ble_pairing_off`). Connections through a proxy are unaffected, also when the adapter heard the mat first. Not yet confirmed on a real local adapter.

## 0.11.0

### Before you update
- **Each mat logs in again once** after the restart, by itself. Sessions saved by 0.10.19 and before are not carried over.
- **The live view, Wi-Fi changes and Bluetooth key changes need the mat's encrypted connection.** A mat that checks in over plain HTTP keeps everything else; the card and the support report say which connection each mat uses.
- **Hydration is now a sensor in kg** (`Hydration mass`). The old percent entity is removed; update any dashboard or automation that used it.
- **`openthings.stage_wifi_ota` with a `firmware_path` needs `sha256`**, and firmware you upload lives in `openthings_firmware/custom/` (pass `custom/<name>`).
- **The recommended firmware is unchanged (`105`).** Builds `106` to `116` and the test build `119` are only installed when you choose them.

### Security
- **Ended sessions stay ended; sessions have provenance.** Session ids carry an HMAC tag made with a key saved in the hub's storage. A mat's `delete` and a session dropped for newer ones are saved as ended, and no crash recovery brings them back (before, a recovery path could, and it also depended on the mat's address). A header-only binary `/maint` upload that is the first request after a restart is recognised too. Sessions stored by 0.10.19 and before are not imported (the log says how many); each mat logs in again once by itself.
- **Device keys stay out of logs and reprs.** The device record no longer prints its secret or live key.
- **Firmware download secrets stay out of the log.** The staging, offer and transfer lines show a 4-character id instead of the download token or an address containing it.
- **`openthings.stage_wifi_ota` with a `firmware_path` now always needs `sha256`.** Without a file name the recommended or local image is still staged as before (a shipped build's digest is known to the hub).

### Added
- **Uploading firmware again replaces the earlier upload.** Only the last file stays in `openthings_firmware/custom/`, so "Use my file" flashes exactly the file you uploaded last, whatever its version. The choice is cleared each time the wizard opens. To stage such a file on a set-up mat use `firmware_path: custom/<name>`.
- **A firmware file you uploaded is used only when you choose it.** The wizard's "Advanced" section stores it in `openthings_firmware/custom/`, checks it as strictly as an update does (complete image, checksums, an OpenThings version from 100 to 999) and offers a **Use my file** tick; `openthings/onboarding_start` takes `use_custom_firmware`.
- **Each mat's connection is visible.** `openthings/list_devices` and the diagnostics carry `last_secure` (true for TLS, false for plain HTTP, null before the first check-in), the support report's mat line says `connection TLS`, `plain HTTP` or `unknown`, and the "Session opened" log line ends in `tls=yes` or `tls=no`.

### Fixed
- **A firmware offer held for an occupied bed is not lost.** The mat is asked once to reopen its session; if that was used up before someone got into bed, or the offer was handed back by a refused download, the request is made again when the bed is empty, so the offer reaches the mat before the staged update expires.
- **A firmware download in progress is not cut off at the expiry.** The 60 s tick and the download itself now use one rule: a staged update older than 2 hours expires only when no part has been served in the last 10 minutes. Before, a transfer that began just before the deadline could get a 404 from the download while the tick would have left it alone.
- **"Wake instantly" is offered only to builds that can be woken.** The check compared only a lower bound, so the vendor image (version 6201) counted; it now uses the same gate as the other features.
- **Restoring a backup keeps a night and its nap apart.** A restore used to treat sessions within 45 minutes of each other as the same night, so a nap 37 minutes after a night could be skipped or could replace the night just restored. A backup's sessions now conflict only with nights that were on the mat before the restore, and come back as they were (also with "overwrite").
- **A damaged archive cannot bring the microphone back.** A recovered archive is no longer copied over the primary file before the privacy settings are checked; the safe state is saved first, and an interrupted start just repeats the check. If archive files exist but none can be read, the snoring microphone, clips and debug streams start off even when the Home Assistant copy has them on. A damaged primary file is kept as `hub_state.corrupt.json.gz`.
- **A CSV or live upload that touches the oldest night while starting a new one no longer fails.** At 365 stored nights the new night used to remove the oldest one before the upload had finished with it. Old nights are removed once, after the whole upload.
- **A delayed scale or thermometer upload after an update cannot overwrite a newer reading.** Values saved before the update get the time of their last measurement.
- **Setup always uses the recommended firmware unless you choose your own.** A build that another mat's update cached (for example 116) was picked automatically by a later setup; now only the recommended build is, and discovery and the first check no longer download or build firmware (that could hold them for up to a minute).
- **The first check of a mat has one real deadline: 85 s from the click.** The wait for an earlier check, the mat's lock, the advertisement wait, connecting, the Wi-Fi scan and the cleanup all count, the last 10 s are kept for disconnecting, and the server always answers before the wizard's own 100 s limit. Discovery no longer waits for the firmware to be prepared.
- **The first check cannot lose an identified mat to a slow Wi-Fi scan.** The scan has its own time slice and its own hard stop, outside the limit on connecting, so nothing can cut it off and discard the mat; it is skipped when under 5 s are left. In both cases the wizard asks for the network name.
- **Cancel followed by an immediate retry waits for the Bluetooth link to come down.** Each link has one bounded cleanup that a second cancel cannot interrupt, and the mat's lock is handed on only after the disconnect.
- **A rejected first-check call no longer shows "Mat checked".** The wizard clears the old result before each attempt, treats a failed call as a failed check and shows Retry and Back.
- **A timeout names the step that stalled, and an adapter error is not hidden by a later "mat not seen".** The first attempt's Bluetooth error is reported when the second attempt finds no advertisement.
- **The support report shows snoring-clip and bed-occupancy lines without times.** Warnings about recordings (rejected clips, retention) are grouped into untimed counts instead of carrying a timestamp. Package versions and the BlueZ version are read in one executor job.
- **A remembered sensor value is not shown for a mat that never checked in.** Sensors report unknown until the mat's first real check-in, as the bed sensors already did.
- **The live calibration view says when it ended.** The hub ends a live stream after its time limit; the card now shows "Live view ended" with a "Start again" button instead of leaving the last frame on screen, and a spot recording cut short by it is not scored.
- **Hardware switches show the saved value and cannot double-send.** The card keeps one settings object per mat; a switch is locked while its change is saving, and an older refresh can no longer flip it back.
- **A late reply never shows the wrong night or mat.** Replies are matched to the selection (a mat configured with an upper-case or separator-free address still works); the chart shows "Loading this night..." instead of another night. Calibration answers are applied only to the studio session and mat that asked.
- **Mats that are not reporting say so.** A stale mat shows offline with its last-seen time and no vitals; a never-seen mat shows "Not seen yet". Imported history no longer counts as the mat having been seen, the live bed, sleep stage and measurement sensors stay unknown for such a mat (the historical score sensors still show imported nights), heart and breathing rate expire when stale, and a mat out of bed reports no heart or breathing rate instead of last night's value.
- **Irregular rhythm uses asleep minutes only** in the card (marks, peak and duration; a warning band ends at a gap in the recording); a night with no asleep AFib data shows nothing instead of the raw maximum.
- **Charts position by time and show gaps.** Gaps in the recording break the lines; the Snoring tab separates detected snoring, sound level and missing data, and the readout no longer calls a loud or missing minute snoring or quiet.
- **Placement and calibration.** The empty-bed reference is the real empty-bed reading or unknown; calibration state belongs to one mat; a spot needs at least 5 live samples (the card needs 8 recent ones) and is never scored from a silent stream or a cached frame.
- **A reordered live UDP packet is dropped** instead of being treated as a reboot of the mat.
- **Scale and thermometer measurements are applied in time order** (for values received since this version stamps each field with its measurement time; earlier stored values are not back-dated), and "last measurement" is separate from "last contact".
- Fused heart-rate variability is part of the shared-bed current snapshot.
- **The device list no longer claims OpenThings features for a mat on the vendor's own firmware** (live view, snoring clips and sleep push were offered for version 6201 too).
- **A pending Wi-Fi change always ends.** Every change has an absolute limit (about 25 minutes) that does not depend on which hub serves it, it is checked before anything is offered to the mat, and a job that ends while no hub is serving (during a reload) still discards the pending change and its password.
- **A Wi-Fi result is found whenever the card asks within an hour.** A finished change (changed, or failed with the mat's report codes, time and address) is handed to a card that was not watching, whether the mat's report came before or after the card asked; a change dropped at a restart keeps its first time across further restarts.
- **A Bluetooth Wi-Fi trial is "delivered", not "unsent".** The job waits for the mat's report at once, no longer says nothing was sent when the bed becomes occupied, and the check-in wait follows the hub that replaces a reloaded one.

### Changed
- **Faster card refresh.** A refresh no longer recomputes a year of fused nights: the card gets the newest 14 nights with the current data and loads older ones separately (`get_sleep_history` with `skip`, only when `history_rev` changes). A history page is built from one fixed list of nights with its revision and rebuilt if the history changes meanwhile; the card only adopts a page of the revision it asked for, and Last Night follows the backend's main night, not a nap after it. Fused nights are cached per revision and heavy work runs off the event loop. On a synthetic 365-night, two-mat dataset with detailed data a refresh went from about 2.6 s on the event loop to about 15 ms warm.
- **The export download no longer holds up Home Assistant.** The hub copies a mat's nights a few at a time, computes the overview off the event loop, and packs the file in the background; a night that changes during the copy is copied again. Before, up to 365 nights were processed in one go on the event loop.
- **Shutdown saves last.** When the integration stops, the hub first stops taking requests and lets running ones finish, cancels the pending save timer, waits for a save in progress, and then saves once. A save is no longer queued after the final one.
- **The CSV export is a summary, not a backup.** The CSV download has one row per night (the ZIP adds a short minute table). Only the backup JSON restores nights as they were.
- **Hydration is now a mass sensor in kg** (`Hydration mass`, device class weight). The old percent entity `{mac}_hydration` is removed from the registry on start; its statistics stay in the database under the old id.

### Firmware
- **Test build 119** (not flashed; 117 and 118 were built and reviewed but never released) keeps everything in 116 and fixes what the reviews found: a rollback never deletes or zero-fills the saved networks (a failed move demotes the new one, and a power cut at any write is recovered), a Bluetooth move to an already saved network returns to the old primary if the hub cannot be reached, a finished move cannot be rolled back because the trial record could not be erased, Wi-Fi and re-key headers split across two reads are read and the reader's state ends with its response, a report that failed to upload three times no longer blocks the next one, a failed radio request is reported as its own result (`radio_busy` on the card), a completed request cannot be replayed after a reboot (and an unreadable history is never overwritten), a write that could not be read back is settled by the table, and a trial left armed by 116 is settled safely, with its Bluetooth correlation stamp read from the 116 record so a tested Bluetooth password survives an unreachable hub. A finished or rolled-back trial keeps its outcome and its request's stamp until the record is confirmed erased, and the offer headers are ignored while the replay history cannot be read.

## 0.10.19

Beta for testing: everything below is in; firmware 119 and the remaining card fixes follow in the next release.

### Security
- **A mat's requests now need a session the hub issued.** Events, measurements, uploads and activity requests with no session, or with an unknown one, are refused (`2555`, the mat just logs in again) and change nothing, with one exception: after a Home Assistant crash a mat may continue a session the hub lost, but only from that mat's own last authenticated address and only when the request names that mat; a MAC or user id alone no longer identifies a mat. `/once` hands out only a nonce, so a queued command or Wi-Fi offer can no longer be spent by whoever asks. Login nonces are single-use and kept per address, and the session table is capped (8 per mat, 128 in all).
- **The live key is sent only over TLS.** A mat that checks in over plain HTTP gets no live view (the card says so, and Home Assistant logs it once) instead of receiving its live key in the clear.
- **Firmware staging is strict.** `openthings.stage_wifi_ota` now accepts only a complete, checksummed WSM02 image of an OpenThings build (not the vendor image) whose SHA-256 is known: given by you, or a build Home Assistant ships a recipe for. A file with no digest, a truncated or modified file, or one for another device is refused.
- **Snoring clip statistics are no longer in the normal log.** The line with duration, loudness and clipping per clip is written at debug level only.

### Added
- **Cancel on "Checking the mat"**, with the seconds so far. Closing the wizard cancels the check on the server. Answers for a closed, re-opened or other-mat wizard are ignored.
- **Support report:** a step-by-step record of the newest Bluetooth task (also while it is still running, with the last step and how long ago it was), the adapter type, the bleak, bleak-retry-connector and habluetooth versions, the BlueZ version, and the age of the service table. Snoring clip log lines are counted, not listed.

### Fixed
- **A nap after a short break is its own session.** Out of bed 30 min or more after a stay of 6 h or more with 4 h of sleep, then 20 min or more of sleep, used to join the night (the new-night gap is 45 min), so last night's totals and score included the nap. It is now cut at the break, and a night already stored that way is repaired when the hub starts. Breaks that are not a nap (a bathroom trip, 27 min out of bed, a break before 6 h) leave the night whole. (B21)
- **Coverage of the last hours of a night no longer reads too high.** Minutes that came only from the live upload have no gain column and always counted as valid heart rate. They are now marked pending, and the night detail reports `vitals_coverage` on the minutes the 6-hourly CSV has confirmed, with the pending minutes counted separately. Heart rate and breathing values are unchanged. (B6)
- **Someone back in bed awake no longer shows asleep at once.** A stay that started or ended from sample rows or a completed activity did not clear the previous visit's asleep state like the in-bed and out-of-bed events do; all sources now share one start and one end of a stay. A lost asleep push is also healed only from rows after the entry settling period of the current stay.
- **An overwrite import no longer deletes a finished night and then skips the import** when the range also reaches the night in progress.
- **A delayed upload older than the 365 kept nights no longer raises an error.** Its rows are dropped.
- **A split night keeps firmware sleep totals that exist only in the night events.** The merge guard now reads the totals the way scoring does.
- **The `Stage confidence` line no longer wraps in a narrow score box.** The text column moves under the ring when the box is too narrow for it (a small dashboard column), not only on phone-wide screens. (B16)
- **The session reply no longer carries the `livezcr` flag**, which no firmware reads. (B15)
- **A firmware update waits for an empty bed.** The service used to bypass the entity's bed check, and an offer could be made while someone slept. The check now runs when staging, offering and starting the download, on both sides of the bed; a held offer is not used up, and a transfer already under way is finished.
- **A staged update no longer lingers.** One the mat has not fetched within 2 hours is dropped, and the update entity says `expired`.
- **A wrong clock on a mat can no longer freeze the bed state.** An in-bed or out-of-bed event stamped in the future is now treated as "now", and a future stamp already stored is corrected when Home Assistant starts, so real events are accepted again.
- **A mat that never checked in shows unknown.** Its in-bed and asleep sensors no longer present a state Home Assistant remembered as a live reading.
- **Firmware gates no longer count the vendor image as new.** A stock mat (firmware 6201) is not treated as supporting live calibration, snoring clips, the sleep push or a Bluetooth key change.
- **Setup no longer hangs on "Checking the mat" with a plain USB Bluetooth adapter (issue 3).** Turning on notifications (15 s), pairing (30 s) and reading the packet size (5 s) each have a time limit, and the whole first check has one deadline (90 s). When one is hit the wizard says which step stalled and that a plain USB adapter may not support the pairing the mat asks for; an ESPHome Bluetooth proxy is the tested way. Cancelling or hitting the deadline always drops the Bluetooth link.
- **Bluetooth errors are judged by their type before any words in their text.** A pairing refusal, a stalled step or a connector error is no longer reported as "firmware missing" or an account-key problem. A second task for the same mat is refused after 30 s instead of waiting forever.
- **Packet size on a local adapter.** BlueZ says 23 until asked; the real size is now read first, and the 20-byte writes stay as the fallback.
- **The Wi-Fi scan can no longer fail the whole first check.** The mat is still identified, the wizard says the scan did not finish, lets you type the network name and offers to check again. Networks that arrived before a missing end marker are kept.
- **Write modes.** The setup channel and the firmware upload only use write modes the characteristic really has.
- **Firmware images** in `openthings_firmware` are found by the name pattern `wsm02_yow_<number>.bin` and by their header, and the highest version wins. The "no firmware" message names the recommended version.
- **Safer setup session.** The Wi-Fi password and the keys are kept out of the session's printout and dropped when setup completes. The wizard waits for the real reload instead of a fixed 1.5 s. Plain HTTP is not offered, and is refused, when it is switched off. `user_id` must be 1 or more.
- **Services** that talk to a mat or import data (`send_command`, `stage_wifi_ota`, `flash_ble_firmware`, `scan_wifi`, `configure_wifi`, `configure_owner_target`, `import_withings_sleep`) now need an administrator. The data export download does too, and copies the nights on the event loop before packing them.
- **A hub that fails to start is not published** to services, the wizard or the cards. Home Assistant stopping cancels running checks and setups, so no mat is left on a Bluetooth link.
- **Live streams** always end by themselves (default 5 minutes, also without the heart-rate view) and when the integration unloads. Mat keys are hidden from Home Assistant's websocket debug log. Diagnostics no longer include the firmware download address with its token. Firmware files are written through a private temp file.
- **Change Wi-Fi no longer ends blind (B32).** The first encrypted Wi-Fi change ended as "No result arrived" with nothing in the log to say which step had failed. The hub now logs every step at INFO (offer put on a response, with its request path; why an offer is withheld; every report that arrives, with its codes; a report ignored and why) and `change_wifi_status` says how far the change got (`step`, `offers`, `offered_at`, `report_at`). Neither the network name nor the password is ever logged. A report uploaded over plain HTTP or in an unknown session is no longer dropped silently.
- **A Wi-Fi change survives an integration reload and a Home Assistant restart.** The job used to hold the stopped hub after a reload, and the pending change lived in memory only. The job now asks for the serving hub every second and the change moves to the new hub with its password (memory only). After a restart, a change that was already offered is waited for (report only, no password kept), and one that was not is dropped with a plain message. The password is still never written to a file.
- **A damaged sleep archive now recovers the newest good copy.** Before, a damaged primary file brought back the previous save even when today's snapshot was newer, which could roll back a day of sleep history. Every save now has a revision number and loading picks the highest valid one.
- **Audio settings can no longer come back on by accident.** If the archive can only be recovered from an older copy, the snoring microphone, snoring clips and debug streams load as off and you switch them on again. Hardware settings also remember when they were changed, so the newest choice wins between the archive and Home Assistant's own copy.
- **Saving is serialized.** Two saves can no longer run at the same time, they write to uniquely named temp files, and each save works on a stable copy of the data. Leftover temp files from a crash are cleaned at start.
- **Imported nights are kept.** Withings imports stored their numbers under names the sleep engine did not read, so an imported night showed zero stage minutes and one with only a total was deleted as empty. Imports now use the mat's own names, a night with only a total keeps that total (its stage scores are left out, not scored as zero), and nights saved the old way are converted at start.
- **Restoring an OpenThings backup restores all of it.** It used to keep only the newest 60 nights and rebuild each from summary numbers, dropping minute events and activity ids. It now restores up to 365 nights as exported, refuses a file whose checksum does not match, and reports nights skipped because they overlap existing ones or fall beyond the 365-night limit.
- **Snoring clips expire for removed mats and damaged files.** The hourly clean-up now covers every clip folder, including a mat you removed, deletes files it cannot read once they are older than 7 days, and removes empty folders.

### Changed
- The card demo (`tools/card_demo/serve.py`) has `--detail` for made-up detailed night data, and its page narrows with the browser window.

### Docs
- README rewritten in plain terms: what OpenThings does, supported hardware, the tested Bluetooth path (an ESPHome proxy; a local adapter is supported but less tested), requirements and installation.
- New README sections: **Not a medical device** (readings are not validated and must not be used for diagnosis) and **Legal and interoperability** (for hardware you own; no Withings firmware, code, keys or logos are in the repository; the stock image is downloaded by your own Home Assistant from Withings and patched there; trademarks).
- The setup wizard and settings screenshots in the README now come in light and dark versions that follow the reader's theme.
- Firmware notes and credits describe the owner-server change as what it is (the mat trusts the owner's own server) instead of "bypass" wording.

## 0.10.18

### Added
- **Change Wi-Fi without Bluetooth.** In Settings > Firmware, enter the network details. Firmware 115 and newer can receive them on the next encrypted check-in and report whether the move succeeded or rolled back. Bluetooth remains available for recovery and older mats.

### Firmware
- **Test build 115** adds the encrypted Wi-Fi change with rollback and uses a device-derived key, not the live-stream key, to verify Wi-Fi and Bluetooth key changes.
- **Test build 116** also checks the configured hub instead of a factory address during Bluetooth setup, verifies the saved network, and protects both kinds of move with rollback. A signed wake-up packet can bring the next check-in forward while the bed is empty. Neither build has been flashed or promoted to recommended.

### Fixed
- **Change Wi-Fi** now distinguishes failure to look up the test address from failure to contact Home Assistant. It shows the mat's actual result code and no longer treats the test target as the mat's address.
- **Snoring minutes from Detailed night data are no longer overcounted.** The hub counted every minute with any sound as snoring. A minute now counts, and keeps its loudness on the curve and in the snoring peak, only when the mat's own snoring detector rates it 50 % or more. A week of real nights had 354 "snoring" minutes, of which only 37 passed; those matched the normal report. Stored nights are recalculated, so earlier nights change too.

## 0.10.17

### Fixed
- **A failed Change Wi-Fi now says what the mat itself found**: the codes of the mat's test join (join, address, the check of Home Assistant from the new network, the address it got) are logged and shown in the job status instead of being reduced to one sentence. No network name or password is ever included.

## 0.10.16

### Fixed
- **Change Wi-Fi no longer gives up on a stale Bluetooth signal.** A join after a scan used the scan's cached advertisement (up to 25 s old) through the same weak proxy and failed 46 s after the click while a stronger proxy existed. The join and the scan now connect only on an advertisement seen after they asked the mat to wake, through the proxy with the best recent signal (the scan's proxy is kept when nearly as strong), and a failed connect wakes the mat again and retries, up to 3 connects within 5 minutes.
- **Honest Change Wi-Fi errors.** The message says which step failed (no answer to the wake, could not connect through any proxy, login rejected, the mat refused the network), how long it really waited and what to do next, without repeating itself. The button reads "Join network" and the panel says "The mat restarts by itself to switch networks."
- **A confirmed Bluetooth key no longer reloads the integration.** Saving it used to make every OpenThings entity, including the bed sensors, unavailable for about 30 seconds. The entry's update listener now reloads only when something other than a device's stored Bluetooth key changed.

## 0.10.15

### Safety
- **A Bluetooth key change stops after 6 offers the mat never answers** (about 15 minutes of check-ins), so a mat that restarted while applying it can never be held in a restart loop. Any report from the mat resets the count; an administrator can start the change again.

### Fixed
- **A mat that lost its Bluetooth login account can be repaired.** Offline analysis of the stock firmware explains the "no account" result of firmware 113 on a test mat: the mat deletes every Bluetooth login account whose id is not in the `accountids` the hub sends, and it keeps demanding a login while it has a user. The Bluetooth key change now explains the new "no user yet" outcome and points the 113 failures at firmware 114.

### Firmware
- **Test build `114`: account heal.** `113` plus the account of the mat's current user is written with the new key, and created when missing, so the mat's own cleanup keeps it. Other accounts are never edited; a mat with no user writes nothing. Tested offline against the real stock account getter, login check and cleanup code, not flashed. Builds 109 through 113 are byte-identical to before. The hardware-secret proof (B27) is planned as 115.

## 0.10.14

### Fixed
- **The Bluetooth key change now reaches the mat**: 0.10.13 offered the new key only when a mat closed its session, but a mat keeps one session open across many check-ins, so the offer never left Home Assistant. The offer now goes out on any encrypted reply, at most once every 2.5 minutes, never over plain HTTP.

## 0.10.13

### Fixed
- **A Bluetooth key change no longer reports success without updating the login key.** Firmware 113 verifies the new key in the existing account before confirming. The hub no longer asks firmware 112 to change keys, and a rejected login can trigger at most one automatic change per mat per Home Assistant run, never within an hour of a confirmation. An administrator can still request one explicitly.

### Firmware
- **Test build `113`: verified Bluetooth login key change.** Leaves the user ID and the rest of the account record alone. Stops without guessing if the account is missing or ambiguous. Tested offline, not flashed; builds 109 through 112 are byte-identical.

## 0.10.12

### Added
- **Instant Bluetooth wake for mats on firmware 112**: Change Wi-Fi, the Wi-Fi scan and other admin tasks now send the mat one signed UDP packet that turns its Bluetooth on within seconds (about 10 s end to end) when the bed is empty and the mat is on firmware 112 or newer. The `ble` check-in command stays queued as the fallback, so a mat that does not answer still wakes at its next check-in (up to 4 minutes); mats on older firmware behave as before. The card's waiting text says which of the two applies.
- **Change a mat's Bluetooth key from Home Assistant (firmware 112)**: when a Bluetooth login fails with WPP error -6 (the mat holds a key OpenThings does not have, for example the original account pairing), OpenThings queues a key change. An administrator can also start it with the `openthings.rekey_bluetooth` service or the `openthings/rekey_bluetooth` websocket command. The new random key travels over the mat's encrypted check-in with a proof the mat checks (it rejects corrupted or replayed headers; trust is the hub the mat checks in with, as for firmware updates); OpenThings keeps the old key until the mat reports it took the new one, retries safely and never logs or shows the key. The support report shows only `Bluetooth key change pending/failed/confirmed`.

### Firmware (source in `firmware/`; nothing is flashed automatically)
- **Test build `112`: instant Bluetooth wake and Bluetooth key change.** `111` plus two admin features (fixes B25 and B24). A signed UDP packet, operation 6 (no secret in it, replay-checked, ignored while someone is in bed), starts the mat's normal Bluetooth window within seconds through the same stock path as the `ble` command, and the mat answers with one telemetry frame. A new `X-Yow-Kl` header on the encrypted check-in carries a new Bluetooth key and a SipHash proof; the mat checks the proof and its clock, writes the key with the stock setter the Bluetooth key command uses, and reports the outcome at its next check-in. Built and tested in the emulator only, not flashed; `109`, `110` and `111` build byte-identical. See `docs/FIRMWARE_RESEARCH.md`.

## 0.10.11

### Fixed
- **Change Wi-Fi no longer hangs on "Scanning over Bluetooth"**: a set-up mat only turns on Bluetooth for about a minute after it powers on or after the hub asks it to, and the request reaches the mat at its next check-in. Scanning and joining now ask the mat first and wait up to 5 minutes, and the card shows a clock and the quick way: unplug the mat's power for 3 seconds and plug it back in.
- **The Enable BLE Mode and Reboot Mat buttons work**: the `openthings.send_command` service only accepted commands the hub does not have, so both buttons were refused. It now takes `reboot`, `ble` and `live`, refuses `reboot` while anyone is in that mat's bed, and the buttons say whether the command was sent.

## 0.10.10

### New
- **`Bed state` sensor, one per mat**: `away`, `awake in bed` or `asleep`, decided from the mat's own data only. It turns `asleep` 3 minutes after the mat's asleep message (the `Asleep` entity waits 10), turns off at once when a message is withdrawn within 10 minutes, stays `awake in bed` while the mat reads the partner, and uses the same presence as `In bed`. Its attributes `since` and `reason` say when and why it changed. On stored nights it showed 13 % fewer wrong minutes than `In bed` plus `Asleep` over the nights since the push firmware (353 against 405 in the replay) and cut the delay from 11 to 4 minutes at the 9 sleep onsets where `Asleep` came late; it does not detect waking up any sooner, because the mat does not report that in time, and it showed 11 more minutes of false asleep (see [docs/BED_STATE.md](docs/BED_STATE.md)). `In bed`, `Likely asleep` and `Asleep` are unchanged; use `Bed state` when one answer per sleeper is wanted.
- The bed-state scorecard replay (`--replay`) now also scores the `Bed state` sensor next to the existing entities.

## 0.10.9

### New
- **Change Wi-Fi for a mat that is already set up**: Settings > Firmware > **Change Wi-Fi** scans the networks the mat can see over Bluetooth (or you type the name), asks for the password, joins the mat to the new network, restarts it and waits up to 3 minutes for it to check in again. The mat keeps reporting to this Home Assistant. It is refused, in the card and again in the hub (`openthings/change_wifi`), while anyone is in that mat's bed or its partner's, because the mat restarts. A wrong password or an unreachable network leaves the mat as it was and says so in plain words, with the usual **Copy report for GitHub** below. The Wi-Fi password is never logged, stored or put in the support report.
- **The live view says why it is empty**: when a mat was told to send live data and nothing arrives within 15 seconds, the live view now says that the mat's network does not let it send live data to Home Assistant (UDP port 8446), shows which network each is on (for example "192.0.2.x" and "198.51.100.x"), and offers the two fixes: move the mat with Change Wi-Fi, or allow that port. Before the mat has been told, it shows "waiting for the mat's next check-in" instead of a blank view.
- **Bed-state scorecard** (`tools/bed_state_score.py`, `docs/BED_STATE.md`): scores the live Away / In bed awake / Asleep state against the mat's own rows from a read-only export, with a replay of the hub's presence and sleep code. Developer tool; nothing changes in Home Assistant.

### Fixed
- **Getting back into bed after a break no longer shows you away 3 minutes later**: after more than 5 minutes out of bed, the mat's first minutes back in are uploaded as empty (its own presence check lags about 2 minutes behind), and the hub took those as leaving the bed. It also made a mat look unavailable, because the hub then expected the frequent check-ins of an empty bed. Empty minutes now end a stay only after an occupied minute of that stay or 5 minutes after getting in.
- The support report now also removes a Wi-Fi password written as `password: x`, `"password": "x"`, `psk=x` or `passphrase=x`, not only `password=x`.

### Firmware (source in `firmware/`; nothing is flashed automatically)
- **Test build `111`: a mat that sits up awake is no longer called out of bed.** A mat reported `out_of_bed` while its sleeper lay propped on an elbow (and an `asleep` push followed). Cause: the mat's fast presence code ended a stay after about 24 to 32 s without a strong heartbeat score, whatever weight was on the mat. `111` ends a stay only when the weight is gone: it learns the empty level of the mat while nobody is in bed and compares the load with it; weight without a heartbeat counts as in bed and awake (the asleep push is held back too). A real exit is expected to be reported about 1.5 to 2 min after standing up (the weight takes about 1 min to fall, then 24 to 32 s are counted; the old rule took about 70 s in total). If the weight never falls under the limit, the hold ends after 60 min. Emulator tests only, not on a mat yet; the recommended build is unchanged.

## 0.10.8

### New
- **A mat that restarts on its own now leaves evidence**: right after a restart a mat sends a small debug file, which OpenThings used to acknowledge and throw away. The newest five per mat are now kept in `openthings_data/mat_reports/`, the log says when one arrives, and "Copy report for GitHub" states how many a mat has and how old the newest is (never their contents).
- **Quiet snoring clips can be heard**: a clip is played back louder than it was recorded (the stored file is not changed), and each clip now carries its recorded loudness (`peak`, `rms`, share of clipped samples, recording level) in `openthings/list_snore_clips` and in the log.

### Firmware (source in `firmware/`; nothing is flashed automatically)
- **Test build `110`: snoring clips recorded 8 times louder.** The first clip from a real mat (build `109`) was close to silent: the recording level had been sized for the thump of getting into bed, which is about a hundred times louder than snoring. `110` is `109` with that one value changed (`CLIP_SHIFT` 8 to 5); samples that are too loud are limited, not wrapped. Installable by name from a mat's `Firmware` update entity, like `109`. The recommended build is unchanged.

## 0.10.7

### Fixed
- **The support report said more than it should**: a mat's Withings account number (`user_id`) and the log lines that show when someone got into bed or fell asleep could appear in "Copy report for GitHub". Both are now removed, together with the `in_bed` value on upload lines. Warnings and errors are still always included. Found on the first report from a real home, before anyone had posted one.

## 0.10.6

Needs Home Assistant 2026.8 or newer.

### New
- **Copy report for GitHub**: the setup wizard (on every step and next to every error) and Settings > Firmware > Report a problem show a ready-to-paste report: OpenThings and Home Assistant versions, each mat's model and firmware, the setup step and error, the Bluetooth services the mat offered, and the newest OpenThings log entries. Device and network addresses, names of mats, people, beds, rooms and Wi-Fi networks, and anything that looks like a key are replaced before the text is shown. **Copy** also works on plain http pages; **Open GitHub issue** opens the new bug form. Nothing is sent by OpenThings itself.
- **Clearer setup wizard**: the steps are now Find mat, Check mat, Bed and Wi-Fi, Install, Done, with plain wording throughout and no protocol terms. Since the firmware is prepared automatically, uploading your own image moved to an "Advanced" section. A cancelled setup can be started again from the wizard.
- Firmware build `109` (the redesigned snoring clip recorder, see Firmware below) can be installed by name through the mat's `Firmware` entity. It is a test build and is never offered by itself.

### Fixed
- **Setup failed on some Withings Sleep mats with "Characteristic 00000004-... was not found"** ([#2](https://github.com/nphil/openthings/issues/2)). WSM02 units exist with two Bluetooth layouts and only one was known. The setup channel is now found on the mat itself: both known layouts, then anything in a Withings service that takes writes and notifies. The second layout is not on the project's own mats, so this fix relies on the reporter's finding.
- **Setup errors name the real cause.** A missing Bluetooth channel, a mat out of range, or a Wi-Fi password rejected by the router were all reported as "BLE authentication failed" with the advice to reset the mat. Each now has its own message and next step, the reset options only appear when the mat really is linked to a Withings account, and every failure is written to the log.
- **"Check with this key" did nothing** in the wizard when keeping a mat's Withings pairing: only the first of the two buttons was wired up.
- **Withings history import failed with "Unsupported unit_of_measurement 'None' for unit_class 'duration'"** as soon as a target sensor already had long-term statistics. The importer read the wrong field of Home Assistant's statistics description. Import failures are now also logged.
- Replaced `device_registry.async_get_device`, which stops working in Home Assistant 2027.8.
- An unreadable reply from the mat during the first check could put the mat's hardware key into the error text; it no longer does.

### Firmware (source in `firmware/`; nothing is flashed automatically)
- **v109, the snoring clip recorder, redesigned around the real memory** (builder variant `109` in `firmware/wsm02_v107`, replacing the never-flashed first recorder `107`; 121 emulator tests; built, not flashed). A clip now takes the memory that is actually free: 8 to 56 blocks, 14 blocks (4.1 s) at the 24,152 B idle memory measured on a test mat, instead of a fixed 34 KB block that needed 58 KB free. Clips are recorded at 4,076 Hz (pairs of microphone samples averaged). The mat measures the largest cost of a sync itself and keeps that much memory free, and drops a held clip rather than risk a sync when memory is short at its start. The asleep/awake push carries `sc` (that measured cost) instead of `mi`; the hub shows it as `heap_sync_cost`. The `Snoring clips` switch is offered from firmware 109 (was 107). Details and the list of what only a real mat can confirm: [FIRMWARE_RESEARCH.md](docs/FIRMWARE_RESEARCH.md).

## 0.10.5

### Fixed
- **The night report no longer counts the partner's sleep as yours**: when a mat spent 10 minutes or more reading the partner (its sleeper sat up or lay off the mat), those minutes now show as awake with no heart rate, sleep onset and totals are recalculated, and the night's insights say how many minutes were not counted. Shorter stretches and lying on the partner's side are left alone. Stored data is not changed, so earlier nights are corrected too when they qualify.

## 0.10.4

### Fixed
- **No more "asleep" while sitting up next to a sleeping partner**: on a two-mat bed, a mat that carries little of its sleeper's weight picks up the partner's heartbeat and used to report the partner's sleep as its own. The hub now notices this (same heart and breathing rate as the partner's mat while the mat is under half its usual load) and keeps `Asleep` and `Likely asleep` off for that sleeper, shows `Sleep stage` awake and no live heart rate, and marks both sensors with `reading_partner`. Sleep counts again only from evidence newer than the episode. The night report is unchanged.
- The `Firmware` update entity now shows "installing" (with a percentage) from the moment Install is pressed until the mat reports the new version. Before, it went back to idle at once although the update was still on its way.

## 0.10.3

### New
- **Test firmware 108 can be installed by name** (`update.install` with `version: "108"` on a mat's `Firmware` entity; never offered automatically). It is the trap build plus a measurement of free memory while Wi-Fi is idle, which decides how large a snoring clip may be. The hub shows the two readings as `heap_idle_free` and `heap_idle_min` in `sleep_push_evidence`.

### Firmware (source in `firmware/`; nothing is flashed automatically)
- **v108**: builder variant `108` in `firmware/wsm02_v107` (104 emulator tests). Details: [FIRMWARE_RESEARCH.md](docs/FIRMWARE_RESEARCH.md).

## 0.10.2

### Fixed
- **`Likely asleep` no longer blips on for a minute or two when someone gets into bed**: the mat sends a false "asleep" for the minute of bed entry; the hub now ignores an asleep message in the first 2 minutes after getting into bed. `Asleep` was never affected.

## 0.10.1

### New
- **Install a specific firmware build from the update entity**: the action `update.install` on a mat's `Firmware` entity accepts `version`, for experimental builds that ship with the integration and for going back to the recommended one. Such builds are never offered automatically. The entity lists `recommended_version` and `installable_versions`.

## 0.10.0

### New
- **No more building firmware by hand**: the setup wizard prepares the custom firmware itself. Home Assistant downloads the original image from the Withings firmware server once, applies the OpenThings patch and checks the result against a pinned SHA-256. No firmware binary is shipped.
- **One-click firmware updates**: every mat has a `Firmware` update entity. When a newer recommended firmware exists, press Install and the mat updates over Wi-Fi at its next check-in. It never installs by itself, refuses while anyone is in that bed, and never offers a downgrade to a mat on an experimental build.

### Fixed
- `openthings.stage_wifi_ota` accepts a plain file name inside `openthings_firmware/`.

## 0.9.2

### Fixed
- **A Home Assistant restart during the night no longer leaves `Asleep` wrong for hours**: if the mat's "fell asleep" message is missed, the next half-hourly upload now corrects it (within about 30 to 45 minutes, before: up to 6 hours). A missed "woke up" message is still corrected by the 6-hourly upload or by leaving the bed.

### Docs
- Onboarding guide: official download link and SHA-256 for the stock WSM02 v6201 image, and a Firmware Status table showing which firmware builds are proven on a real mat.
- README brought up to date (current firmware, sleep and health sensors, experimental features, full docs list); new troubleshooting entries for late overnight data, the `Asleep` delay and Wi-Fi firmware updates.

## 0.9.1

### Fixed
- **Overnight AFib and movement readings**: the hub read the mat's half-hourly live upload with the wrong labels, so until the 6-hourly full upload arrived the `AFib probability` sensor showed heart-rhythm quality (75-99 instead of 0), and movement, breathing, apnea and HRV values were swapped among themselves. The labels now come from the mat's own firmware and were checked minute by minute against the full upload. The live upload has no AFib value, so those minutes wait for the full upload.
- **Snoring detected now updates during the night** from the live upload (it carries a snoring flag the hub used to drop), instead of only every 6 hours.
- **Firmware v106+ memory and microphone readings survive a Home Assistant restart**: the last 48 asleep/awake readings per mat are stored, and `sleep_push_evidence` in the device list is now that list.

### Firmware (source in `firmware/`; nothing is flashed automatically)
- **v107, two emulator-tested images**: `107t`, a trap build that replaces unused console code with a fault instruction to prove that space is never reached, and `107`, the opt-in snoring clip recorder linked into that space (RAM only, off by default, stops when the microphone is muted, at most 6 clips per night, only while Wi-Fi is idle). The builder can now patch several code gaps in one image. Status on real mats: [Firmware Status](docs/ONBOARDING.md#firmware-status).

## 0.9.0

### Changed
- **Mat pressure is a real pressure sensor**: it now reports mmHg (for example 40.5) with the pressure device class instead of a raw number (4054). Home Assistant can convert it to psi, kPa or other units in the entity's settings. Dashboards or templates that divided the old value by 100 must drop the division, and the sensor's old statistics should be cleared once. Limb movements now reads `events/h`.

### New
- **Snoring clips, hub and card side (inactive until firmware v107)**: opt-in per mat, off by default, obeys the microphone switch, kept 7 days and at most 60 clips, admin-only playback from the Snoring chart tab and a delete action. The switch is unavailable on older firmware and nothing new shows on the card until a clip exists.

## 0.8.0

### New
- **Live heart rate and breathing (experimental)**: a small Live button in the card header opens a view with heart rate, breathing rate, confidence and moving traces for the selected sleeper, worked out in the hub from the mat's on-demand pressure stream. It shows a number only when the signal is clear, stops by itself after 2 minutes and pauses snore detection while it runs. Not yet checked against a pulse reading. Admin command `openthings/record_live_stream` saves a raw recording for that check.
- **Firmware v106 support (image built, not required)**: the hub reads the mat's own asleep and woke-up probabilities, free memory and microphone peak that v106 attaches to its asleep/awake pushes (`sleep_push_evidence` in the device list).

## 0.7.0

### New
- **Detailed night data** (per-mat switch, off by default): the mat's own minute-by-minute detail on the Sleep Card and as sensors. Stage confidence (strip under the sleep stages, "Stage confidence 82%"), snoring intensity (chart bars and peak), limb movements (count and per hour), and fuller heart-rhythm numbers (pNN50, SDNN, quality). New sensors `Sleep stage confidence`, `Snoring intensity`, `Limb movements`. Sleep totals and scores are unchanged by it.

### Fixes
- **Mat settings apply within minutes**: changing a mat switch (microphone, sensitive presence, apnea, high-frequency sync, detailed night data) used to wait until the mat happened to open a new session, which could take hours. The hub now asks the mat to reopen its session once.

## 0.6.0

### New
- **Debug stream capture (off by default)**: per-mat `debug_streams` setting lets the hub receive and store the mat's own per-minute sleep-confidence, HRV-detail, snoring-intensity, movement and presence streams (14 days kept) and inspect them with `openthings/get_debug_streams`. No entities yet.

## 0.5.1

### Fixes
- **Firmware upload accepts real images**: the wizard's **Upload .bin** (and `POST /api/openthings/upload_firmware`) rejected every genuine WSM02 image because it looked for a text marker only test files carry. It now checks the container's own length word.
- **Docs**: setup guide updated to firmware v105 with the correct build command, plus the steps for updating an already set-up mat over Wi-Fi.

## 0.5.0

### New
- **Instant sleep detection (mat firmware v105)**: the mat now tells Home Assistant the minute it thinks you fell asleep or woke, instead of the data arriving about 40 minutes later. New `Likely asleep` sensor (instant) per mat; `Asleep` now means confirmed (asleep for 10 steady minutes, awake for 5, or out of bed). New shared-bed `Anyone asleep` and `Both asleep` sensors. Mats on older firmware behave as before.
- **AFib probability**: new sensor and a heart-rhythm line on the Sleep Card ("No irregular rhythm signs" or the flagged minutes). A screening hint from the mat, not a diagnosis.
- **Sleep Card**: live status per sleeper (Away, In bed, Falling asleep, Asleep since ...), and sleep minutes the software inferred are drawn as "Estimated".
- **Firmware v105** build, tests and analysis tools (`firmware/wsm02_v105/`, `firmware/tools/fwdis.py`); firmware research documents why live sleep data is late and which mat signals are still unused.

## 0.4.0

### Reliability
- **Stale mats go unavailable, never stay "in bed"**: a mat silent for more than 45 min while occupied (10 min while empty) turns `In bed`, `Asleep`, `Snoring detected`, `Sleep stage` and the shared-bed sensors `unavailable` instead of freezing their last value. A never-seen mat reports unknown.
- **Presence ordering**: both upload formats share one rule, explicit bed events win timestamp ties, and delayed historical uploads can no longer take over the live night. Startup restores the newer presence state from the storage mirror.
- **No lost sleep on restart**: load-time cleanup never deletes minutes containing sleep.
- **History accuracy**: delayed maintenance summaries go to the night they describe; overnight merging no longer wipes firmware totals when minute data is sparse; rejected sleep attempts are not counted; Regularity only compares with earlier nights (stored scores may shift by a few points once).
- **Dual-mat fusion**: Rule 5 windows use elapsed time and require movement coverage, recounts wake-ups after recovery, and the live `Time to sleep` sensor now matches the report. Rules 1-3 no longer treat missing breathing or movement data as evidence.

## 0.3.13

### Highlights
- **Dual-Mat Fusion Rule 5 (Partner-Cuddle HR-Lockout Recovery)**: Recovers calm `Awake` epochs conservatively as `Light` sleep when a sleeping partner shifts weight onto the other mat and dual-body ballistocardiogram overlap blanks out HR/RR extraction. Protected by seven independent physical gates (10-90m HR/RR lockout, partner asleep `>= 80%`, mirrored opposite-direction `>= 3 mmHg` pressure shift, flat posture & calm movement, quiet acoustics, confirmed sleep immediately after, and sleep or calm stillness beforehand) so awake lounging, TV watching, or restless tossing never trigger false positives.
- **Documentation Update**: Updated `docs/ARCHITECTURE.md` and `README.md` to document all five dual-mat fusion rules, sleep-engine onset/merging/filtering behavior, redundant 365-night archive storage, and shared-bed placement guidance.

## 0.3.12

### Fixes
- **Protect Merged Nights From Partial Firmware Summaries**: Ignores delayed single-chunk `activity_summary` payloads covering only part of a merged overnight session (both on ingest and when loading stored history), deriving complete sleep metrics from the merged minute-level samples instead.

## 0.3.11

### Fixes
- **Auto-Merge Overnight Sleep Splits**: Automatically stitches adjacent sleep sessions separated by up to 3 hours (within a 14-hour overnight window) into one consolidated night so mid-night breaks or rolling back onto the mat in the morning never let a short chunk replace the whole night's sleep score, while keeping daytime naps separate.

## 0.3.10

### Fixes
- **Filter Completed 0-Minute Awake Sit-Downs**: Excludes completed or stale daytime sit-down and mat-adjustment sessions with zero sleep from sleep history, the Weekly Calendar, and latest-night selection, and automatically prunes them once finished or on reload while keeping live in-bed awake sessions visible.

## 0.3.9

### Fixes
- **Tighter Cuddle-Gap Detection**: Caps shared-bed partner-side drift bridging to continuous gaps (`<= 25 min`, no `> 5 min` upload holes) and requires the partner's pressure not to drop below pre-gap baseline, preventing real out-of-bed snack/bathroom breaks from ever being bridged.
- **Ignore Restless Pre-Exit Trying-to-Sleep**: Resets persistent sleep onset past an extended (`>= 20 min`) out-of-bed break when the prior stretch was only a short (`< 30 min`) Light-only restless try, while preserving genuine early Deep/REM sleep cycles.
- **Protect Finished Nights From Daytime Mat Handling**: Guards `EVENT_OUT_OF_BED` so moving or unplugging a mat hours later never stretches a completed or prior night's `end_ts`.
- **Marketplace Metadata**: Added `"categories": ["health_wellbeing"]` to `manifest.json` so HACS/Marketplace release validation passes with zero warnings.

## 0.3.8

### Fixes
- **Duplicate Sleep Card Lovelace Resource**: Home Assistant loads the Lovelace resource list lazily, so at startup OpenThings saw an empty list and added a second copy of the Sleep Card on every restart. The list is now loaded before it is checked, and any existing duplicate copies are removed automatically (one copy kept, at the current version). Other resources are never touched.
- **Cleaner Sleep Onset With Pre-Sleep Lounging**: Cleaned post-onset samples are now preferred over the firmware summary when pre-sleep flickers or lounging are detected.
- **Release Checks**: `pyproject.toml` version was out of sync with `manifest.json`, which failed the CI repository audit and the Release workflow; they are aligned again.

## 0.3.3

### Fixes
- **Accurate WSM02 Morning Summary & AHI Scaling**: Unified `_derive_night_metrics()` lookups across both `night_events` and `activity_summary` (populated by `maint?action=store&type=1`), respected `-1` insufficient-data sentinels for `apnea_hypopnea_index` and `breathing_event_probability`, fixed the per-minute asleep AHI fallback scale (`1/60`-event units matching `apnea_medical_result`), synced `completed`/`in_progress` on `maint` summaries, and mirrored summary adjustments in `dual_mat_fusion.py`.

## 0.3.2

### Fixes
- **Stuck `In Bed` Occupancy on `storewamhf` Exit**: Fixed `SleepEngine.ingest_storewamhf` failing to clear `in_bed = False` when a trailing `stage=15` (out-of-bed) row matched an existing night session, plus automatic load-time reconciliation for any stuck session.
- **Stop Idle `stage=15` Session Creep**: Bounded trailing `stage=15` attachment to `300s` after the last real occupied epoch so empty daytime/evening frames stop stretching prior brief sessions indefinitely.
- **No Stale HR/RR Fallback While In Bed**: Prevented `current_snapshot()` and dual-mat fusion snapshots from leaking an earlier session's average HR/RR into live `heart_rate` / `respiratory_rate` before fresh in-bed vitals arrive.

## 0.3.1

### Highlights
- **Hub-Side Non-Destructive Dual-Mat Cross-Correlation Fusion**:
  - Automatically pairs `Left` + `Right` `WSM02` sleep mats sharing a `bed_id` in `OpenThingsHub` (`dual_mat_fusion.py`), applying three read-only cross-correlation filters without altering stored raw `MinuteSample` data or requiring a firmware flash:
    - **Snoring Attribution**: Compares acoustic energy (`mic_rms`) plus breathing/coupling tie-breakers across both mats during overlapping snoring minutes so snoring is attributed to the primary snorer rather than penalizing both sleepers (`snoring_active`, `snoring_duration`, `snoring_episodes`, and `breathing_acoustics`).
    - **Partner-Motion Crosstalk Dampening**: Smooths isolated 1-minute `awake` interruptions and suppresses single-epoch HR/RR glitch spikes on a calm sleeper when the partner mat registers a sharp movement burst (`mvt_score`), preserving genuine mutual motion and sustained wakeups.
    - **Ghost Heartbeat / Bleed-Through Rejection**: Filters consecutive off-axis / weak-coupling (`hrrr_gain >= 240`) epochs whose HR (`+-1.5 bpm`) and RR (`+-1.0 br/m`) mirror a strongly coupled partner.
  - Exposes quantified per-night and live `crosstalk` counters (`partner_motion_epochs`, `shared_snore_reassigned_min`, `ghost_hr_epochs`, `raw_snoring_s` vs `fused_snoring_s`, `raw_wakeup_count` vs `fused_wakeup_count`, `raw_hr_avg` vs `fused_hr_avg`) in `openthings/get_sleep_data`, `openthings/get_night_detail`, `openthings/get_sleep_history`, sensor attributes (`recovery_score`, `snoring_duration`, `snoring_active`), diagnostics, and Recovery insights.

## 0.3.0

### Highlights
- **Low-Latency Live Placement & Calibration Studio (`UDP 8446` + WebSocket)**:
  - Upgraded custom `WSM02` firmware to `wsm02_v104` (`fw 104`) with SipHash-2-4 authenticated control (`OTL1`) and 64-byte raw telemetry frames (`OTT1`) at `5 Hz` / `10 Hz` over LAN UDP (`8446`), zero BLE round-trips, `10s` dead-man timeout, automatic `/session` wakeup (`X-Yow-Cmd: live`), and non-volatile calibration storage in NVRAM slot `0x1F2`.
  - Isolated all live calibration frames in `OpenThingsHub` memory so real-time calibration streams **never write Home Assistant state changes or pollute the Recorder database**.
- **Material & Z-Height-Agnostic Calibration**:
  - Evaluates transfer physics directly (`P_empty`, occupied load contrast `delta_mmHg`, compression headroom `< 110 mmHg`, BCG coupling `bcg_amp`, and ML lock `p_forest`), tuning entry pressure threshold (`1.5 - 7.0 mmHg`), ML threshold, exit hold (`Fast 12s`, `Balanced 18s`, `Anti-Roll 25s`), and an empty baseline anchor without altering factory pressure calibration (`0x83C0`).
  - Interactive Studio UI adds a live 20-second waveform canvas, cross-section coupling diagram, 3-step guided calibration flow (`1 Empty -> 2 Lie Down -> 3 Tune & Save`), in-session multi-spot comparison table (`Spot 1`, `Spot 2`, ...), and instant threshold tuning + reset.
  - Onboarding wizard and HTTP upload (`wsm02_yow_104.bin`) updated for `fw 104`, with graceful snapshot fallback in the Studio for `fw 103` mats until upgraded.

## 0.2.3

### Fixes & Improvements
- **Authentic King & Single Bed Proportions + Clean mmHg Pressure**: Expanded the King/Single bed illustrations (`360x332` / `248x332` viewBoxes) with taller upholstered proportions, larger pillow portraits (`r=18`), richer folded duvet drape lines, and replaced raw `Press` integer text in side selector pills with a crisp pressure gauge glyph, load bar, and scaled `mmHg` units (`bladder_pressure_mmhg = press_mmhg100 / 100`).
- **Two-Way Dashboard Selector Sync (`sync_select_entity`)**: Linked the Bed Hero card with an HA `input_select` or `select` helper in both directions so selecting a sleeper anywhere switches the bed visual and all conditional companion cards/graphs together, backed by the new [Dashboard & Fallback Guide](docs/DASHBOARD.md) covering both stock built-in HA cards (zero third-party dependencies) and Mushroom templates.
- **Placement & Calibration Tool + Firmware Command Fix**: Added a dedicated `Placement` calibration tab inside Sleep Card Settings featuring a color-zoned `0-110 mmHg` needle gauge (`Loose`, `Ideal`, `Over-compressed`), baseline delta readout, cardiac/respiratory gain & HRV quality tiles, and interactive placement checklist (`v103` sync cadence); replaced the non-functional `maint` button with `ble` (`Enable BLE Mode (65s)`) in `services.yaml` and Settings.
- **Inline Onboarding Withings Migration & Clean Removal**: Enhanced Step 5 of the Setup Wizard to detect existing Home Assistant `withings` entries, preview/import sleep history right inside onboarding, and optionally remove the native `withings` integration with automatic orphaned Recorder statistics cleanup (`openthings/remove_withings_entry`).

## 0.2.2

### Fixes & Improvements
- **Sculpted Vector Bed Hero & Chest Mats**: Replaced the rectangular bed strip with a dual-theme vector King/Single bed illustration showing 3D pillows, curved duvet folds, horizontal quilted `WSM02` chest mats with live bladder pressure fill and HR/RR/snore animations, clean side-selector pills, and removed uninformative MCU die temperature from the Bed Hero.
- **Home Assistant Person Linking & Pillow Portraits**: Added optional `person.*` entity linking across the Onboarding Wizard, Sleep Card settings drawer (`Bed & Area`), integration Options Flow, and binary sensor attributes, rendering crisp circular profile portraits (or monogram fallback) directly on each bed pillow.
- **Aligned Sleep Stages & Intuitive Trend View**: Added segmented bar spacing with a color-swatched 2x2 stage grid (Deep, REM, Light, Awake with %), formatted sleep-onset latency in hours/minutes, hid the Recent Nights box until at least 2 nights exist, and fixed trend bars to use tier colors, scores, averages, and tap-to-scroll selection.
- **Telemetry Fallbacks & Hypnogram Outlier Filtering**: Added a reverse-scan fallback in `SleepEngine.current_snapshot()` so `storewamhf` updates preserve `mat_temperature`, `mic_rms`, and `bladder_pressure`, and gated `get_night_detail()` series through HR/RR/HRV validators to prevent corrupted `0` / `4241` vertical spikes.

## 0.2.1

### Fixes & Improvements
- **Animated Dual-Mat King Bed Visual**: Replaced the compact shared-bed tiles with a calm, spacious top-down King bed illustration placing each `WSM02` sensor strip horizontally across the chest zone below each pillow, featuring live pressure fill, breathing aura, and heart-rate wave animations when in bed (with `prefers-reduced-motion` support and side-by-side mobile layout).
- **Reliable BLE Onboarding & Checkpoints**: Fixed stock 4-digit firmware detection (`6201` now triggers custom `v103` flashing instead of skipping), fixed monotonic vs wall-clock reboot timestamp comparison during post-flash boot checks, preserved the active onboarding manager across config entry reloads, and kept the setup modal mounted during Sleep Card refreshes.
- **Mobile Onboarding UX**: Fixed horizontal stepper and vertical dialog scroll snap-back during live flashing updates via in-place DOM patching, prevented flex crush on the overall setup bar, and clarified overall setup progress vs BLE firmware stream percentage.
- **Hardware Model Readout & Tested Scope**: Surfaced real `WSM02` (`PID 63`), bootloader (`BL6`), and hardware `mfg_id` telemetry from the mat into Home Assistant `DeviceInfo` (`model_id` / `hw_version`), Card Settings, Wizard Placement summary, and documentation (noting tested verification covers `WSM02` only).
- **Empty-Bed Safety & Resource Cache-Busting**: Guarded `stage=15` idle frames from creating phantom `0`-minute sleep nights and appended `?v=0.2.1` to the registered Lovelace card resource URL.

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
