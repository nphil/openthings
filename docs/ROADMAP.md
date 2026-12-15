# OpenThings Roadmap & Future Ideas

## Current Field Test and Open Items (state after 0.9.2)

Hardware under test on the reference two-mat bed (one firmware change per mat at a time, never with someone in bed). The public summary of this is the Firmware Status table in [ONBOARDING.md](ONBOARDING.md#firmware-status); change both together.

- **Right mat: firmware `v105`** (sleep-state push). First night (2026-12-14) good: `Likely asleep` came on 1 min after the report's onset, `Asleep` 11 min after (the 10 min confirm), both off at bed exit; four 1-3 min `Likely asleep` blips, each a minute after getting into bed, none reached `Asleep`.
- **Left mat: trap build `107t`** (reports version 107): v105 push, v106 measurements in the push (`a`, `w`, `hf`, `hm`, `mp`), and the dead-code holes filled with a fault instruction. `Detailed night data` is on for this mat only. First night (2026-12-14): push timing as on the right mat (+1 / +11 min); 30 min syncs all night, CSV and debug uploads on their 6 h rhythm, no sign of a reboot (info logging was off, so a reboot is not proven absent). The `heap`/`mic_peak` numbers were lost: before 0.9.1 they were memory-only and Home Assistant restarted three times during the night. Needs a second night on 0.9.1 for them.

Morning review after a night, in this order:

1. Both mats healthy (checking in, no repeated reboots, session count not jumping), presence correct, stored nights unchanged. With info logging on for `openthings`, a reboot shows as `Session opened` with no Home Assistant restart before it.
2. Push timing: `Likely asleep` / `Asleep` change times against the report's sleep onset and wake, per mat; count false flips.
3. Left mat only: the `sleep_push_evidence` list from `openthings/list_devices` (stored since 0.9.1; free heap `heap_free`, `heap_min_free`, microphone peak `mic_peak`, one entry per asleep/awake push). These set the recorder's heap margin (`CLIP_HEAP_MARGIN`, a guess of 24,576 B) and the 24-to-16-bit shift (`CLIP_SHIFT`, currently 8).
4. Heart-rate, HRV and snoring coverage on each mat against earlier nights (the 6-hourly detail upload must not cost data). Minutes after the mat's last `/maint` CSV upload are live-only (no microphone, mat temperature or AFib) until the next CSV, about 6 h later; judge coverage after it.
5. If the trap night is clean: flash `v105` or newer to the right mat only after its own night is good; then the recorder (below). Each flash needs the owner's OK.

Must be done before the recorder is flashed:

- **Renumber the recorder to 108.** The trap build already reports 107, so today the `Snoring clips` switch shows as available on the trap mat although nothing can record. Rebuild `firmware/wsm02_v107` recorder as version 108 and raise `SNORE_CLIPS_MIN_FIRMWARE` (in `snore_clips.py`) to 108, with tests.
- **Fix `openthings.stage_wifi_ota` file selection.** A bare file name in `firmware_path` is rejected (it is resolved against the process directory; only the full path under the config directory's `openthings_firmware/` works), and the default pick only knows a fixed list of names ending at v105 (`FIRMWARE_CANDIDATE_FILENAMES`). The upload endpoint stores an image as `wsm02_yow_<version>.bin`, so `107t` is stored as `wsm02_yow_107.bin`. Always pass `sha256`; it is what stopped a wrong image being staged.
- Consent for bedroom audio is given for both sleepers; the switch still stays off until the recorder is on a mat, and the microphone switch remains the master off.

Other open items:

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

## Calibration & Dual-Mat Follow-Ups
- Compare under-mattress factory-default baseline vs under-top-layer calibrated placement (`dp_enter_min` + empty baseline anchor) using tonight's raw vs fused crosstalk telemetry.
- Migrate `device_registry.async_get_device` call in `websocket_api.py` to `async_get_device_by_identifier` ahead of HA 2027.8 deprecation.
