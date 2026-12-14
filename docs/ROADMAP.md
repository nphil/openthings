# OpenThings Roadmap & Future Ideas

## Planned Next (in this order; one firmware change on a mat at a time)

1. **Prove firmware `v105` sleep-state push on one mat**, then flash the second. Compare push times with the morning report's onset and with heart-rate and snoring coverage on the unflashed mat.
2. **Night-report detail from the mat's debug streams** (hub only, no firmware): per-mat `ind.stp = 16`, a `format=bin` branch on `/maint` keyed by the `Session-Id` header that always answers `{"status":0,"body":{}}`, a parser for the seven CSV sections, then sleep-confidence, HRV detail and snoring intensity on the Sleep Card and as a few primary sensors. Units are unknown until real uploads are seen, so capture first, design second. Procedure and risks: [FIRMWARE_DEBUG_STREAMS.md](FIRMWARE_DEBUG_STREAMS.md).
3. **Live heart-rate and breathing view** (hub only): compute both in the hub from the existing on-demand UDP 8446 pressure stream while the card's live view is open. The snoring microphone is blanked while Wi-Fi stays awake, so the view is time-capped. Design: [FIRMWARE_AUDIO_LIVE_STUDY.md](FIRMWARE_AUDIO_LIVE_STUDY.md).
4. **Firmware `v106`**: carry the mat's own asleep-confidence number in the sleep-state push (instant, no extra uploads); shorten the debug-stream upload period from 6 h to about 30-60 min so the morning report is complete (measure the effect of the extra Wi-Fi time on snoring data on one mat first); add the small measurement fields the audio study needs (free heap, microphone amplitude).
5. **Opt-in snoring clips** (firmware + hub + card): needs code space first. v105 leaves 440 bytes; the study proposes reclaiming UART-only debug-console code and teaching the patch builder to use scattered holes, proven unreachable with a one-night trap build. Then a capped number of short ADPCM clips per night, recorded only while Wi-Fi is down, uploaded through the stock binary uploader; off by default, with retention limits and timeline playback. Optional local classifier to confirm true snoring afterwards.

Known no-op: the session flag `livezcr` has no reader in the firmware (see the audio/live study), so the hub's setting does nothing.

## Calibration & Dual-Mat Follow-Ups
- Compare under-mattress factory-default baseline vs under-top-layer calibrated placement (`dp_enter_min` + empty baseline anchor) using tonight's raw vs fused crosstalk telemetry.
- Migrate `device_registry.async_get_device` call in `websocket_api.py` to `async_get_device_by_identifier` ahead of HA 2027.8 deprecation.
