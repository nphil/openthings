# Architecture Overview

OpenThings follows Home Assistant Quality Scale **Platinum** design practices: zero event-loop blocking I/O, explicit concurrency limits (`PARALLEL_UPDATES = 0`), typed `ConfigEntry[OpenThingsHub]`, redacted diagnostics, clean device removal, and strict Recorder statistics integrity.

## Components

```text
WSM02 / WBS05 / SCT01 (Wi-Fi)
        │  TLS 8445 / HTTP 8085 (/once, /v2/session, /v2/event, /v2/maint, /v2/activity, /v2/measure)
        │  UDP 8446 (WSM02 v104 SipHash-2-4 OTL1 control <-> OTT1 live calibration telemetry)
        ▼
  OpenThingsHub (hub.py)
   ├── Nonce/HMAC session validation (constant-time hmac.compare_digest)
   ├── Per-device SleepEngine (sleep_engine.py) with mutation _rev snapshot cache
   ├── Dual-Mat Cross-Correlation Fusion (dual_mat_fusion.py) for shared Left/Right beds
   ├── Isolated UDP Calibration Buffer (zero SleepEngine / HA state / Recorder writes)
   ├── Shared-bed grouping (list_beds -> left/right/single)
   └── Chunked Wi-Fi OTA endpoint (/fw/<token>)
        │
        ├──► Entities (binary_sensor.py, sensor.py, switch.py, button.py)  [HTTPS events/syncs only]
        ├──► WebSocket API (websocket_api.py) & Calibration Stream (subscribe_calibration)
        └──► Sleep Card, Placement Studio & Onboarding Wizard (www/*.js)
```

## Non-Blocking Startup & CPU Efficiency

- **Executor Offload**: Certificate generation (`certs.py`), firmware binary scanning (`onboarding.py`), static `www/` directory checks (`__init__.py`), and GDPR ZIP/CSV parsing (`importers/withings_sleep.py`) execute off the Home Assistant event loop via `hass.async_add_executor_job`.
- **Versioned Snapshot Cache**: Each mat exposes ~35 entities updated simultaneously on every check-in. `SleepEngine._rev` caches `current_snapshot()` per mutation so all entity reads share one calculation.
- **Persistent Redundant Archive (`storage.py`)**: Device history (up to 365 nights per mat), minute-level columnar samples, hardware settings, and UI preferences persist in a gzip-compressed delta-columnar archive under `<config>/openthings_data/hub_state.json.gz` with SHA-256 integrity checks, rolling `.bak1` backup, and 7 daily snapshots. Corrupt primary files auto-heal from backup or snapshots on load, and data exports/imports losslessly in standard ZIP, CSV, and JSON formats.

## Sleep Engine Analytics (`sleep_engine.py`)

`SleepEngine` derives sleep stages, latency, efficiency, Withings-equivalent Sleep Score, and Recovery Score from WSM02 minute-level biometric epochs (`MinuteSample`) and firmware summaries:

- **Persistent Sleep Onset & Pre-Sleep Lounging Separation**: Requires at least 15 sustained asleep minutes before marking sleep onset, ignoring brief 2-8 minute false Light-sleep flickers while sitting still watching TV/projector or during pre-sleep activity. Pre-sleep lounging (`> 30 min` before sustained onset) is tracked separately (`pre_sleep_s`) so it does not crush sleep-window efficiency or wakeups.
- **Pre-Exit Restless Try Reset**: If a short (`< 30 min`) restless Light-only attempt is immediately followed by an extended (`>= 20 min`) out-of-bed break (such as getting up for water or snacks), sleep onset resets past the break while preserving genuine early Deep/REM cycles.
- **Zero-Sleep Awake Sit-Down Filtering**: Completed or stale daytime sit-downs and mat-adjustment sessions with zero sleep are excluded from sleep history, Weekly Calendar views, and latest-night selection (and pruned automatically once finalized or on load), while an active live `in_bed` awake session remains visible in real time.
- **Overnight Split Merging**: Adjacent sleep sessions with minute samples separated by `<= 3 hours` within a `<= 14 hour` window are automatically consolidated into one night so mid-night breaks or rolling back onto the mat in the morning do not let a short morning stretch replace the night's score. Daytime naps (`> 3h` gap) and summary-only cloud imports remain separate. The merge is skipped when either session's firmware sleep total exceeds its minute-sample sleep by more than 15 min, so sparse minute data never wipes a recorded total.
- **Partial Firmware Summary Protection**: Delayed single-chunk firmware `activity_summary` updates covering only part of a merged night (or reporting substantially less sleep than complete minute-level samples) are ignored in favor of the full minute-sample derivation, and `EVENT_OUT_OF_BED` events hours after a finished night never stretch `end_ts`. Maintenance (type 1) summaries carrying `startdate`/`enddate` are routed to the night they describe and dropped when none matches.
- **No Rejected Sleep**: When no sustained onset is found, no minutes count as sleep.
- **Restart Safety**: Load-time cleanup never removes a sample cluster that contains Light/Deep/REM, and never trims the active night while someone is in bed.
- **Stable Regularity**: The Regularity pillar compares a night only with earlier nights, so stored scores do not change when later nights arrive.

## Live Presence Ordering & Staleness

- **One presence rule for both upload formats** (`/maint` CSV and `storewamhf`): an empty (`stage=15`) row only clears `in_bed` after occupied minutes since the last event or 3 min after it, and an explicit `in_bed`/`out_of_bed` event wins over a sample with the same timestamp.
- **Delayed historical uploads never become the live night**: a night is only made active when it starts at or after `last_presence_ts - 45 min`.
- **Stale mats read `unavailable`, never `off`** (`presence.py`): after more than 45 min without contact while occupied (a sleeping WSM02 only reports every 30-33 min) or 10 min while empty, the `In bed`, `Asleep`, `Snoring detected` and `Sleep stage` entities and both shared-bed sensors go unavailable. A 60 s hub timer rewrites state when this flips. Score and history sensors stay available. A never-seen mat reports unknown.
- **Sample-driven sleep is slow by firmware design** (traced in [FIRMWARE_RESEARCH.md](FIRMWARE_RESEARCH.md) section 7): the mat assigns each minute's sleep stage 10 min late, then holds sleep minutes for up to 30 min before releasing them, so anything derived from minute samples (the `Sleep stage` sensor, and `Asleep` on firmware <= 104) trails real sleep onset by about 40 min. This is a hold on the data, not an upload timer; syncing more often does not shorten it. History is unaffected.

## Live Sleep State (push events, firmware v105+)

- **Signal**: firmware `v105` sends `v2/event` type `76` (asleep) / `77` (awake again) the minute the mat's real-time `still_awake` flag changes while in bed. `SleepEngine.ingest_sleep_event` keeps the latest state; events older than the last one, or received while not in bed, are ignored. Bed entry and exit clear it.
- **`Likely asleep`** (binary sensor, per mat): the push state, instant. An asleep push stamped less than `BED_ENTRY_SETTLE_S` (120 s) after the in-bed event is dropped: the mat sends one for the minute someone gets into bed and withdraws it 1 to 2 min later. Unavailable on firmware < 105 or when the mat is stale.
- **`Asleep`** (binary sensor, per mat) is a confirmed latch: on once the push has said asleep for `ASLEEP_CONFIRM_S` (600 s), off once it has said awake for `AWAKE_CONFIRM_S` (300 s), off at once on bed exit. `SleepEngine.tick(now)` advances it from the hub's 60 s timer and after each ingest. The numbers come from 13 stored nights: the flag turned asleep at exactly the reported onset every night, and withdrawn asleep runs of 3 and 7 min occurred (plus 22-33 min dozes that no short delay can filter).
- **Lost-push self-heal**: a push the hub missed (for example during a Home Assistant restart) is recovered from the newest occupied minute sample newer than the last push. A sleep stage (light, deep, REM) sets the state to asleep, so a missed asleep push is repaired by the next live `storewamhf` upload, within about 30 to 45 min. Only `still_awake == 1` sets it to awake; that flag exists only in the `/maint` CSV (about every 6 h), because an awake stage alone is not proof (in stored nights it also appears in 6 to 12 min runs while the flag still says asleep). So a missed awake push is repaired by the next CSV or by leaving the bed, whichever comes first.
- **A mat must read its own sleeper (shared beds)**: on a two-mat bed a sleeper who sits up or moves off their mat leaves it lightly loaded, and it then picks up the partner's heartbeat through the mattress; its firmware reports the partner's sleep as its own. `dual_mat_fusion.live_partner_signal` (run by the hub for both mats after every upload and on the 60 s timer) raises `partner_signal` on a mat when the newest 3 minutes that both mats have (no older than 15 min) all show heart rate within 3 bpm and breathing rate within 1.5 of the partner's while the mat carries under half its lying load and relatively less than the partner's mat. It ends when the rates differ in 2 of those minutes or the load is back in all 3. Load is pressure above the empty-bed pressure seen just before the stay (`stay_empty_press`); lying load is the highest 5-minute median of the stay, or the median of the last long stays if that is higher (`load_ref_hist`, so sitting up from the start is still seen). While it is raised the mat reports `Likely asleep` and `Asleep` off (`sleep_signal: "partner"`, attribute `reading_partner` on both sensors), `Sleep stage` awake and no live heart or breathing rate; asleep pushes are ignored, and afterwards only a sleep-stage minute or a push newer than the episode can turn `Asleep` on again. Limits: the per-minute rows reach the hub about 10 min late, so it acts within about 10 to 15 min of sitting up, in time for the 10 min confirm when sleep was not already confirmed; the night report still counts those minutes as the mat wrote them; a sleeper lying still and awake on their own mat cannot be told from one asleep by the mat alone.
- **Shared bed**: `Anyone asleep` / `Both asleep` use the confirmed value and the same availability rule as the in-bed pair.
- **Older firmware**: mats on <= 104 keep the sample-based `Asleep` unchanged (`sleep_signal: "samples"` in the snapshot, `"push"` otherwise).

**Push evidence (firmware 106+)**: asleep/awake pushes may carry a JSON `data` body `{a, w, hf, hm, mp}`: still-awake and woke-up forest probabilities (0..1024, exposed as percent), free heap now and minimum ever (bytes), and microphone peak (raw 24-bit magnitude). Firmware 108 adds `fi` and `mi`, the free heap at the last sample taken with Wi-Fi down and the smallest such sample since boot (exposed as `heap_idle_free` and `heap_idle_min`; left out while the mat reports 0, meaning not sampled yet). `parse_sleep_push_evidence` decodes it; the last 48 pushes per mat (oldest first, each with `event` and `epoch`) are stored with the device, so a Home Assistant restart keeps them, and returned as the `sleep_push_evidence` list by `openthings/list_devices`. The `Event ingested` info log line shows each one. It does not change the sleep state logic.

## Firmware Preparation and Update (`firmware_images.py`, `update.py`)

- **No binary is shipped.** `firmware_recipes/wsm02_yow_<version>.recipe.json` (format `YOW-recipe-v1`, written by the firmware builder next to each image) lists the byte ranges OpenThings changes, each with the SHA-256 of the stock bytes it replaces, plus the SHA-256 of the stock image and of the finished image. The integration ships a recipe for the recommended build (`TARGET_YOW_FIRMWARE_VERSION`) and for test builds that are installable by name (today `108`).
- **`async_ensure_firmware`** returns `<config>/openthings_firmware/wsm02_yow_<version>.bin` if it already has the pinned hash; otherwise it takes the stock image from the same folder or downloads it once from the vendor firmware server, applies the recipe and writes the result. Any hash mismatch raises `FirmwareBuildError`; a failed download is not retried for 5 minutes.
- **Where it is used**: `async_find_local_firmware` (setup wizard, BLE flash, `stage_wifi_ota` without a path) prefers a local image at or above the recommended version and builds the recommended one otherwise.
- **`Firmware` update entity** (per mat): installed version is what the mat reports, latest is the recommended build (never lower than installed). Install is refused while any mat on the same bed reports someone in bed, then stages the Wi-Fi OTA with the pinned SHA-256; the entity shows in progress while an OTA is staged.
- **Every firmware change is delivered through this entity** (the owner's own test mats included). A build that ships a recipe but is not the recommended one, an experiment or an older build for a rollback, is never offered; it is installed by naming it: action `update.install` on the mat's `Firmware` entity with `version: "<number>"`. The same bed rule and pinned hash apply. The entity's attributes list `recommended_version` and `installable_versions`. Each build therefore needs its own version number (two different images must never report the same number).
- **Shipping a new or changed firmware**: give it a new version number, run its `build.py`, copy the `.recipe.json` (compact JSON) into `firmware_recipes/`, run `tests/test_firmware_images.py`, and release the integration. It is then installable by name. `openthings.stage_wifi_ota` with a file and `sha256` remains for images that are not in a release.
- **One seam for where an image comes from**: everything above only asks `async_ensure_firmware(version)` for verified bytes. Today that means stock download plus recipe. A future firmware that contains no vendor code can be fetched as a published release file with a pinned hash through the same function, with no change to the entity or the delivery ([ROADMAP.md](ROADMAP.md), Long-Term Direction).
- **Changing the recommended build**: raise `TARGET_YOW_FIRMWARE_VERSION`, run that version's `build.py`, copy its `.recipe.json` (compact JSON) into `firmware_recipes/`, and run `tests/test_firmware_images.py` with `WSM02_STOCK_PATH` set so the real image is rebuilt and compared.

## AFib Probability

The mat's per-minute `afib_proba` (0-100, `/maint` CSV only) is reduced per night to `afib_max` and `afib_high_minutes` (>= 50), counting asleep minutes only. Minutes that so far arrived only in the live `storewamhf` upload have no AFib value until the 6-hourly CSV fills them in. Exposed as the `AFib probability` sensor (attribute `high_minutes`), in overview rows, and per minute as `series.afib`. It is a screening hint, not a diagnosis.

## Live Heart Rate and Breathing (`live_vitals.py`, on demand, experimental)

The Live view in the card shows heart rate and breathing computed in the hub from the pressure stream the mat already sends during a calibration subscription. No firmware change, no new entities, nothing stored.

- **Opt-in**: `openthings/subscribe_calibration` takes `vitals: true` (default false) and `max_s` (10 to 300 s, default 300). Only then does the hub create a `LiveVitalsEstimator` for that mat; the Placement Studio pays nothing. The estimator is dropped with the last vitals subscriber.
- **Output**: about once a second the `frame` event carries `frame.vitals`: `state`, per-signal `hr_state` / `rr_state` (`ok`, `measuring`, `no_signal`, `moving`, `empty_bed`, `rate_too_low`), `hr_bpm`, `rr_bpm`, a 0-100 confidence each, and a 100-point `wave` (breathing) and `pulse` trace with `wave_end_idx` on a 10 Hz grid. Vitals are not kept in the frame history.
- **Method**: pressure is resampled to a 10 Hz grid and split into a breathing band (6-30 per min, 30 s window) and a heart band (42-150 bpm, 20 s window, breathing harmonics projected out). The rate is the shortest-lag autocorrelation peak within 85% of the best, parabolic interpolation. A value shows only when its confidence passes a gate (heart 58, breathing 80), at least 3 of the last 5 estimates agree (within 8% / 12%), and the signal is above a small amplitude floor. Large swings give `moving` (held 6 s, then a settle time); a gap over 1 s or a clock reset restarts the windows. Frame rates below 4.5 Hz give `rate_too_low`.
- **Cost**: about 2 to 3 microseconds per frame and about 0.5 ms for the once-per-second estimate.
- **Limits**: the hub ends a vitals subscription after `max_s` (`{event: "ended", reason: "time_limit"}`), so a forgotten card never keeps the mat streaming. While streaming, the mat pauses its snore detection. Needs firmware 104 or newer.
- **Validation status**: tuned and tested on synthetic signals only (rates recovered within about 0.6 bpm heart and 0.1 per min breathing; no false values in about 35,000 noise-only updates). Accuracy on a real sleeper against a pulse reference is NOT validated, which is why the card calls it experimental. Admin command `openthings/record_live_stream` (`mac`, `seconds` 10 to 300) writes the raw frames to `openthings_data/live_recording_<mac>_<unix>.json.gz` (newest 5 kept) so the estimator can be replayed against a reference later.

## Debug Stream Capture (`debug_streams.py`, per mat, default off)

The mat records seven per-minute debug streams (PRESENCE, PSG, SNORING, ASLEEP, LM, HRV, MOV) in a ~20 h ring whether or not anyone reads them; protocol in [FIRMWARE_DEBUG_STREAMS.md](FIRMWARE_DEBUG_STREAMS.md). The per-mat hardware setting `debug_streams` (set with `openthings/set_hardware_setting`) makes the session response send `ind.stp = 16`, which only switches the upload on (at most once per 6 h on stock timing). `/maint` recognises `format=bin` / `application/x-binary` before the sleep-CSV path, resolves the mat from the `Session-Id` header and always answers `{"status":0,"body":{}}` so a mat can never loop on a 150 KB retry. Parsed rows are merged by timestamp into `openthings_data/debug_streams_<mac>.json.gz` (same checksummed envelope as the sleep archive, executor I/O, 14 days kept). `openthings/get_debug_streams` (admin) returns counts, time ranges and rows.

**Detailed night data (0.7.0)**: the switch `Detailed night data` (per mat, `debug_streams`) turns the capture on. `debug_streams.derive_night_detail` turns the stored rows into per-minute series aligned with the night (`confidence` = the winning stage score as a share of the four, `p_awake/light/deep/rem`, `wake_probability`, `snore_intensity`, `snore_probability`, `limb_movements`) and a `detail` summary over the asleep window (`confidence_avg`, `low_confidence_minutes`, `snore_intensity_max`, `snore_minutes`, `limb_movements` and per hour, HRV medians `sdnn/sdann/rmssd/pnn50/quality` from uncensored minutes with quality >= 50). The hub keeps a trimmed in-memory copy per mat (loaded in the executor at start, swapped on each ingest) and adds the result to night detail, overview rows and the snapshot in its wrapper functions, never inside the sleep engine: totals and scores are identical with or without it. Entities: `Sleep stage confidence`, `Snoring intensity`, `Limb movements` (per hour), plus `pnn50`, `sdann`, `quality` attributes on HRV RMSSD. Measured scales: [FIRMWARE_DEBUG_STREAMS.md](FIRMWARE_DEBUG_STREAMS.md) section 8.

**Settings reach the mat on a new session only.** A mat reuses its session for a long time, so after any hardware-setting change the hub answers that mat's next sub-request with `2555` once (`_session_nudge_status`, the same mechanism the Wi-Fi update uses), which makes it reopen the session and read the new `ind` values. The debug upload route is never nudged.

## Snoring Sound Clips (`snore_clips.py`, per mat, default off, firmware 107+)

Opt-in short audio clips taken while a mat hears snoring, so the owner can listen to what was detected. This is bedroom audio and can contain speech, so everything below is a requirement, not a preference. The feature is inert and invisible until a clip arrives: no card element appears for a mat that never sent one.

- **Two settings, both required.** The per-mat hardware setting `snore_clips` (switch "Snoring clips", default off, only available when the mat reports firmware 107 or newer) AND the existing `microphone_snoring`. The hub sends the effective value to the mat as a command header: `clips_on` only when both are on, otherwise `clips_off`. The command rides a separate slot (`_pending_clips`) so it never replaces a reboot, Bluetooth or live command, and it is re-asserted at every new session of a 107+ mat, so a mat that rebooted or missed a command converges without help. Mats below 107 are never sent it.
- **Wire format.** The mat POSTs `maint?action=store&source=1&type=9&format=bin` with the `Session-Id` header. Body, little endian: bytes 0-3 magic `YSNC`; 4 version (1); 5 codec (1 = IMA ADPCM, 4 bits per sample); 6 shift; 7 flags (bit 0 = clip was cut short); 8-9 sample rate (about 8152 Hz); 10-11 samples per block (1200); 12-15 start time (Unix seconds). Then blocks of `int16 predictor, uint8 step index, uint8 0` followed by `samples_per_block / 2` bytes, low nibble first; the predictor and index are the decoder state before the block. Up to 56 blocks (about 34 KB, about 8 s). The hub decodes to 16 bit mono and stores a WAV. A trailing partial block is dropped; a bad magic, version, codec, rate, block size, step index, block count or size (limits in `snore_clips.py`) rejects the whole clip.
- **Always status 0.** `/maint` answers `{"status":0,"body":{}}` to every clip upload (an unknown session gives `2555`, as for debug uploads), whatever the hub did with the body, so the mat can never loop on a retry. Gate: type 9, magic `YSNC`, both settings on and a valid clip; otherwise the body is dropped without being stored, with one log line that carries byte counts only, never contents.
- **Storage.** `openthings_data/snore_clips/<mac without colons>/<unix start>.wav` plus a small `index.json` per mat that is reconciled with the folder (a missing or damaged index is rebuilt from the files). Writes are atomic. Retention is 7 days and at most 60 clips per mat, oldest first, applied on every ingest, at startup and once an hour, so clips expire without any new upload. Memory holds only the small list of `epoch, duration` per mat; audio is read from disk on request.
- **Reading.** Admin only everywhere. WebSocket `openthings/list_snore_clips` (`mac`, optional `start_ts`, `end_ts`; returns `clips: [{epoch, duration_s, aborted, size}]`) and `openthings/delete_snore_clips` (`mac`, optional `epoch`; no `epoch` deletes all of that mat's clips; returns `deleted`). Audio is served by `GET /api/openthings/snore_clip/{mac}/{epoch}` (`audio/wav`, `Cache-Control: no-store`; 403 for non-admins, 400 for anything that is not a MAC plus a 1 to 10 digit number, 404 for an unknown clip). The view is registered by `async_register_websocket_api`.
- **Surfaces.** Night detail (`get_sleep_data` -> `night_detail`) gets `snore_clips: [{epoch, duration_s}]` only when at least one clip falls inside that night; the device summary gets `supports_snore_clips` and `snore_clip_count`. The card shows play markers under the Snoring chart for admins, plus the switch and a delete-all action in the settings drawer.

## Non-Destructive Dual-Mat Cross-Correlation Fusion (`dual_mat_fusion.py`)

When two `WSM02` mats share a `bed_id` (`left` + `right`), `OpenThingsHub` pairs both `SleepEngine` instances read-only at query time, producing fused snapshots, hypnograms, and scores without mutating stored raw `MinuteSample` records:

1. **Rule 1 - Snoring Attribution**: Compares acoustic energy (`mic_rms`) and breathing/coupling tie-breakers during overlapping snoring minutes so snoring is attributed to the primary snorer rather than penalizing both sleepers. Without microphone data, snoring is only reassigned when both mats report a breathing probability.
2. **Rule 2 - Partner-Motion Crosstalk Dampening**: Suppresses isolated 1-minute awake blips and single-epoch HR/RR spikes on a calm sleeper (`mvt_score <= 12`, a missing movement reading is not calm) when the partner has a simultaneous large movement burst (`mvt_score >= 25`, `>= 2.5x` ratio). Spike checks only compare neighbours within 6 min.
3. **Rule 3 - Ghost Heartbeat Rejection**: Rejects runs (`>= 2` epochs) where a weak/marginal sensor lock mirrors the partner's stronger HR (`<= 1.5 bpm`) and RR (`<= 1.0 rpm`); both mats must report RR for the match.
4. **Rule 4 - Shared-Bed Partner-Side Drift ("Cuddle Gap") Bridging**: Bridges short continuous empty-mat runs (`2-25 min`, zero `> 5 min` upload holes) when the partner remains in bed and entry/exit pressure shifts mirror in opposite directions (`>= 2.5 mmHg` drop on self while partner rises without dropping below pre-gap baseline).
5. **Rule 5 - Partner-Cuddle HR-Lockout Recovery**: When a sleeping partner shifts partial weight onto the other mat, dual-body ballistocardiogram interference can blank out HR/RR extraction (`hr=None, rr=None`) and cause firmware to default to `Awake (0)`. Rule 5 recovers these epochs conservatively as `Light (1)` sleep only when **all seven independent physical gates pass**:
   - Contiguous `stage=0` run spanning `10-90 min` of elapsed time with lost HR and RR lock and no `> 5 min` upload holes.
   - Partner is actively asleep (`stage 1/2/3`) for `>= 80%` of the run (eliminates awake lounging, TV/projector, talking, and intimacy).
   - Mirrored opposite-direction pressure transfer (`>= 3.0 mmHg` UP on self while partner drops `>= 3.0 mmHg` on entry and/or the reverse on exit), proving physical partner weight on the mat.
   - Flat posture (interior pressure spread `p90 - p10 <= 3.0 mmHg`) and calm movement (movement readings on `>= 80%` of interior minutes, median `mvt_score <= 12`, `>= 85% <= 25`, max `< 50`).
   - Quiet room acoustics when microphone data is present (interior median `mic_rms <= 1200`).
   - Immediately followed by confirmed sustained sleep (`>= 10` asleep minutes within the 15 minutes after the run, by timestamp).
   - Preceded by sleep (`>= 3` asleep epochs) or calm stillness (`>= 70%` of occupied minutes in the 15 minutes before the run with `mvt_score <= 12` and median `<= 6`).
   - When Rule 5 fires, the firmware wake-up count is dropped and recounted from the corrected minutes, and the live `Time to sleep` / `Time to wake up` sensors use the corrected values.
   - Minutes recovered or bridged by Rule 4 / Rule 5 are reported as estimated: `series.estimated` (1 per minute) and `estimated_sleep_s` in the fused night detail and each fused overview row. The Sleep Card draws them dashed and faded and adds "includes Nm estimated" next to total sleep; nothing shows when there are none.

## Shared-Bed Placement Guidance

- **Depth (Z-Height)**: Placing mats under a 3-4 inch comfort/latex layer (rather than directly under a thin 1-inch cover or pinched under a heavy full mattress frame) provides both strong presence contrast (`+30 to +45 mmHg`) and natural mechanical damping that eliminates mattress cross-talk.
- **Horizontal Spacing**: Under a damped 3-4 inch topper, keeping `3-4 inches` of separation between the two mats (never touching) prevents mat-to-mat bleed while avoiding a wide center blind spot when a sleeper rolls inward.
- **Calibration**: Factory calibration defaults perform reliably when occupied contrast is strong (`+25 mmHg` or higher); custom NVRAM calibration (`UDP 8446` Placement Studio) is mainly useful for thick mattresses with weak pressure delta or false empty-bed triggers.

## Recorder Statistics Safety (Zero Orphans)

When importing historical sleep data (`importers/withings_sleep.py`), OpenThings:
1. Resolves target entity IDs from Home Assistant's entity registry strictly filtered to enabled sensor entities (`disabled_by is None`).
2. Matches existing Recorder metadata (`unit_of_measurement`, `unit_class`, `mean_type`) if already present, converting units (`s -> min`, ratio `0..1 -> %`, filtering negative AHI sentinels).
3. Uses `async_import_statistics` with `source="recorder"` and `StatisticMeanType.ARITHMETIC` so history seamlessly merges with ongoing live recordings and never leaves orphaned `statistic_id` entries.

## Rebranding Structure

To fork or rebrand OpenThings cleanly:
- Python domain, brand name, URLs, and storage keys live in [custom_components/openthings/const.py](../custom_components/openthings/const.py).
- Frontend custom element tags, WebSocket prefix, and API endpoints live in [custom_components/openthings/www/openthings-brand.js](../custom_components/openthings/www/openthings-brand.js).
- Integration icons/logos live in [custom_components/openthings/brand/](../custom_components/openthings/brand/).
