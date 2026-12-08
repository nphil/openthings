# OpenThings Roadmap & Future Ideas

## Planned Next
- **Opt-In Snoring Clip Recording, Playback UI, and Local AI Verification (`wsm02_v105` + Sleep Card)**:
  - **Firmware (`wsm02_v105`)**: Opt-in ring buffer inside `yow_mic_block(int32_t *samples, int32_t count)` capturing short 5-10 second downsampled/ADPCM audio clips in RAM **while Wi-Fi is asleep** (avoiding Wi-Fi TX RF buzz on the mic frontend) whenever the on-device snoring detector triggers above an energy threshold.
  - **Hub Upload & Local Retention**: Upload buffered clips on the next regular HTTPS sync (or dedicated local endpoint) with strict configurable retention (for example, auto-prune after 7 days or cap total MB) and explicit per-mat opt-in switch (off by default for privacy).
  - **Sleep Card Playback UI**: Show timestamped snoring clip markers directly on the night timeline/hypnogram with an inline mini-waveform audio player (plus side attribution from dual-mat fusion so shared-bed users can verify which side snored).
  - **Optional Local Audio / LLM Verification**: Optionally pass recorded snoring clips through a user-configured local audio classifier or local multimodal/LLM endpoint to confirm true snoring vs ambient noise (HVAC, talking, movement, pets) and refine snoring duration/episode accuracy.

## Calibration & Dual-Mat Follow-Ups
- Compare under-mattress factory-default baseline vs under-top-layer calibrated placement (`dp_enter_min` + empty baseline anchor) using tonight's raw vs fused crosstalk telemetry.
- Migrate `device_registry.async_get_device` call in `websocket_api.py` to `async_get_device_by_identifier` ahead of HA 2027.8 deprecation.
