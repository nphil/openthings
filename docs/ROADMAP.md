# OpenThings Roadmap & Future Ideas

## Current Field Test and Open Items (state after 0.10.3)

Hardware under test on the reference two-mat bed (one firmware change per mat at a time, never with someone in bed). The public summary of this is the Firmware Status table in [ONBOARDING.md](ONBOARDING.md#firmware-status); change both together.

- **Right mat: firmware `v105`** (sleep-state push). Two nights (2026-12-14, 2026-12-15) good: `Likely asleep` 1 min after the report's onset, `Asleep` 10 to 11 min after (the 10 min confirm), both off at bed exit. Heart-rate coverage 86 % of asleep minutes on the second night (earlier nights 63 to 92 %).
- **Left mat: measurement build `108` since 2026-12-15 10:57** (the `107t` trap image plus idle-heap sampling). It was the first install through the `Firmware` update entity: `update.install` with `version: "108"`, image staged, fetched by the mat at its next check-in 3 min later, new version reported 4 min after the request, check-ins normal afterwards. Before that, two nights on trap build `107t` (reports version 107): v105 push, v106 measurements in the push (`a`, `w`, `hf`, `hm`, `mp`), and the dead-code holes filled with a fault instruction. `Detailed night data` is on for this mat only. Two nights clean. The second (2026-12-15) ran with info logging and no Home Assistant restart in bed: no reboot, CSV and debug uploads on their 6 h rhythm, push timing +1 / +10 min, heart-rate coverage 82 %.
- **Push evidence captured on the left mat (2026-12-15, three pushes):** `heap_free` 22,592 B and `heap_min_free` 12,928 B on every push (heap size 94,808 B), `mic_peak` 7,095,664 on getting into bed and 415,228 once asleep with a noise machine running (full scale 8,388,608). Consequences: `CLIP_SHIFT` 8 fits (the loudest reading is 85 % of 16-bit range after the shift; 7 would clip). The recorder does **not** fit as designed: the readings are taken during a sync, which is when a finished 34,108 B clip would still be held, and only 22,592 B is free then (12,928 B at the worst moment seen). Unverified: the three heap readings are identical to the byte, so they may not be a live counter; free heap while Wi-Fi is down has never been measured.
- **False `Likely asleep` at bed entry is systematic.** On every bed entry the mat pushes asleep for the entry minute (its own still-awake probability reads 0 %) and withdraws it 1 to 2 min later. `Asleep` ignores it, and from 0.10.2 the hub drops an asleep push stamped within 2 min of bed entry, so `Likely asleep` no longer blips.
- **No awake push before bed exit so far** (four mornings): on 2026-12-15 the report put the left sleeper's wake at 05:58, bed exit was 06:08, and no awake push came in between. Automations that should react to waking cannot rely on the push yet.
- **Left mat loses air faster.** Empty-bed pressure fell from 51 mmHg after the update reboot to 26 mmHg in 34 h (right mat holds about 41). It was about 31 before the update, so this is not new with the trap build; presence and heart rate were fine at 76 mmHg occupied. Watch it; a reboot re-inflates the mat.

Morning review after a night, in this order:

1. Both mats healthy (checking in, no repeated reboots, session count not jumping), presence correct, stored nights unchanged. With info logging on for `openthings`: a mat opens a new session after a Home Assistant restart and otherwise every 6 h (first sync after 6 h, seen 23:17 to 05:17 and 23:22 to 05:23), so only a `Session opened` that fits neither is a reboot. A reboot also re-inflates the mat (empty-bed pressure jumps) and sends the `/maint` CSV off its 6 h rhythm.
2. Push timing: `Likely asleep` / `Asleep` change times against the report's sleep onset and wake, per mat; count false flips.
3. Left mat only: the `sleep_push_evidence` list from `openthings/list_devices` (stored since 0.9.1; free heap `heap_free`, `heap_min_free`, microphone peak `mic_peak`, one entry per asleep/awake push). These set the recorder's heap margin (`CLIP_HEAP_MARGIN`, a guess of 24,576 B) and the 24-to-16-bit shift (`CLIP_SHIFT`, currently 8).
4. Heart-rate, HRV and snoring coverage on each mat against earlier nights (the 6-hourly detail upload must not cost data). Minutes after the mat's last `/maint` CSV upload are live-only (no microphone, mat temperature or AFib) until the next CSV, about 6 h later; judge coverage after it.
5. If the trap night is clean: flash `v105` or newer to the right mat only after its own night is good; then the recorder (below). Each flash needs the owner's OK. State 2026-12-15: both conditions hold, but the recorder is blocked by the heap finding above. Next firmware step: measurement build `108` (the trap image plus free heap sampled while Wi-Fi is down: push keys `fi` last and `mi` minimum, hub names `heap_idle_free` and `heap_idle_min`). It is on the left mat (see above). After a night, read `heap_idle_min` from the push at the next bed entry: it covers the whole previous night. Then design a clip that fits.

Must be done before the recorder is flashed:

- **Flash through the update entity.** From 0.10.1 every firmware change goes to a mat with `update.install` and `version` on its `Firmware` entity, after its recipe shipped in an integration release (steps in [ARCHITECTURE.md](ARCHITECTURE.md), Firmware Preparation and Update). The trap build and the recorder both report 107 today, so neither ships a recipe until they have their own numbers.
- **Renumber the recorder to 109.** The trap build reports 107 and the measurement build 108, so today the `Snoring clips` switch shows as available on those mats although nothing can record. Rebuild the `firmware/wsm02_v107` recorder as version 109 and raise `SNORE_CLIPS_MIN_FIRMWARE` (in `snore_clips.py`) to 109, with tests.
- **Images that are in no release** (a one-off test build) still go through `openthings.stage_wifi_ota`: give a file name inside `openthings_firmware/` and always its `sha256`. The upload endpoint stores an image as `wsm02_yow_<version>.bin`, so two builds with the same number overwrite each other.
- Consent for bedroom audio is given for both sleepers; the switch still stays off until the recorder is on a mat, and the microphone switch remains the master off.

Other open items:

- **Keep the mat's type 5 debug upload.** Right after a reboot the mat posts a small `/maint` type 5 body (3,152 B after the 108 update) that the hub acknowledges and drops. Store the last few: if a trap ever fires, the fault record is likely to arrive this way (not yet decoded).
- **Live heart/breathing view is unvalidated on a person.** Record 2 minutes with someone lying still and a pulse reference (`openthings/record_live_stream`), then tune or reject the estimator.
- **Detailed night data needs a week of nights** before its numbers are trusted: one night showed snoring intensity on 51 minutes against a much lower snoring count from the normal report, and 33 limb movements per hour.
- **Score formula review** (deferred by the owner): extra light sleep past 7.5 h lowers the Sleep Score; efficiency can read 100 % when sleep over time-in-bed is about 80 %; Recovery gives decent scores for missing data.
- The `Stage confidence` line wraps in the narrow score box (cosmetic; the owner asked for no further card changes for now).
- Calibration after moving the mats under the topper is not needed: empty versus occupied contrast is about 35 to 42 mmHg on factory defaults.

## Planned Next (in this order; one firmware change on a mat at a time)

1. **Prove firmware `v105` sleep-state push on one mat**, then flash the second. Compare push times with the morning report's onset and with heart-rate and snoring coverage on the unflashed mat.
2. **Night-report detail from the mat's debug streams**: done in `0.7.0` (capture, derivation, sensors, card) and measured on one mat. Remaining: run it on both mats for a week and check the 6-hourly uploads do not reduce snoring or heart-rate coverage; then consider using stage confidence in the scores.
3. **Live heart-rate and breathing view** (hub only): compute both in the hub from the existing on-demand UDP 8446 pressure stream while the card's live view is open. The snoring microphone is blanked while Wi-Fi stays awake, so the view is time-capped. Design: [FIRMWARE_AUDIO_LIVE_STUDY.md](FIRMWARE_AUDIO_LIVE_STUDY.md).
4. **Firmware `v106`** (built and emulator-tested, not flashed until `v105` is proven over a night): the sleep-state push now carries the mat's own asleep and woke-up probabilities (`a`, `w`) plus the audio study's step-0 numbers (free heap `hf`, minimum-ever free heap `hm`, microphone peak `mp`); the hub parser still has to be written. Still to do, separately: shorten the debug-stream upload period from 6 h to about 30-60 min so the morning report is complete (measure the effect of the extra Wi-Fi time on snoring data on one mat first). Not in v106: heart/breathing cross-check fields.
5. **Opt-in snoring clips** (firmware + hub + card): firmware `v107` now exists as two emulator-tested images (not flashed): `107t`, a trap build that fills the dead UART-console code with a permanent-fault instruction, and `107`, the recorder linked into that space (RAM only, off by default, mic-mute master kill, at most 6 clips per night, only while Wi-Fi is down, uploaded as `YSNC` IMA ADPCM through the stock binary uploader). Hardware order: v105 night, v106 night, trap night on the spare mat, then the recorder. Still to do: hub `/maint` type 9 receiver and decoder, retention and delete, the opt-in switch with auto-off, card timeline playback, tuning `CLIP_SHIFT`/`CLIP_HEAP_MARGIN` from v106 data. Optional local classifier to confirm true snoring afterwards.

Known no-op: the session flag `livezcr` has no reader in the firmware (see the audio/live study), so the hub's setting does nothing.

## Long-Term Direction: Fully Own Firmware

The goal is a firmware written from scratch for the mat's hardware, with no vendor code in it. Until then every image is the vendor's v6201 plus the OpenThings patch, which is why the integration ships recipes and builds the image inside Home Assistant.

- **When that exists, the updater gets simpler, not different.** An image that is entirely OpenThings code can be published as a release file on GitHub. `async_ensure_firmware` then downloads that file and checks its pinned SHA-256 instead of downloading the vendor image and applying a recipe. The `Firmware` update entity, the bed rule, the named-version install and the Wi-Fi delivery stay as they are.
- **The vendor stock image stays archived** (owner's local `firmware_archive/`, never published) as the reference for that work and to rebuild every patched image if the vendor download disappears.
- Not started. First steps would be the hardware map (MCU, pressure sensor, pump, microphone, Wi-Fi/BLE module) and which stock behaviours must be reproduced; see [FIRMWARE_RESEARCH.md](FIRMWARE_RESEARCH.md).

## Calibration & Dual-Mat Follow-Ups
- Compare under-mattress factory-default baseline vs under-top-layer calibrated placement (`dp_enter_min` + empty baseline anchor) using tonight's raw vs fused crosstalk telemetry.
- Migrate `device_registry.async_get_device` call in `websocket_api.py` to `async_get_device_by_identifier` ahead of HA 2027.8 deprecation.
