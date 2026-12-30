# WSM02 Firmware & Protocol Research Findings

This document captures the static analysis, dynamic BLE probing, ARM Cortex-M4 emulation, and live hardware telemetry studies behind OpenThings and the open-source **YOW v103** firmware patch set ([firmware/wsm02_v103/](../firmware/wsm02_v103/) and [wsm02_6201_map.json](../firmware/wsm02_v103/wsm02_6201_map.json)).

> **Hardware & Testing Notice:** Live hardware verification in OpenThings covers **Withings Sleep / Sleep Analyzer (`WSM02`, model `63`, baseline `v6201`, Bootloader 6)** only. While `WSM02` shares architectural and BL6 heritage with `WBS05` (`v1651`) and `SCT01` (`v1551`), those sibling device handlers in OpenThings are protocol-parity implementations and have not yet been hardware-tested end-to-end. Newer hardware revisions that use Bootloader 8 (such as the 2022 `WBS05S`) are incompatible with BL6 patch recipes.

---

## 1. Hardware & Device Family Architecture

Static inspection and cross-referencing against [TomAnthony/YourOwnWeigh](https://github.com/TomAnthony/YourOwnWeigh) confirmed that Withings Sleep (`WSM02`, FCC ID `XNAWSM02`, model `63`) is a close hardware, radio, and bootloader twin of the `WBS05` (`Body+`, `v1651`) scale:

| Component | `WSM02` (`v6201`) | `WBS05` (`v1651`) Notes |
| :--- | :--- | :--- |
| **Bootloader (Section 4)** | `16,384` bytes, **Bootloader v6**, CRC `0x9F1656E3`, SP `0x20010000`, base `0x00000000` | Identical BL6 CRC-32 validation model (no asymmetric signature verification) |
| **Wi-Fi Radio (Section 2)** | `363,805` bytes (`BCM43430A1` v7.45.45.17), CRC `0x8DC2465E` | Byte-identical Wi-Fi firmware blob to `WBS05` `v1651` |
| **Bluetooth Radio (Section 3)** | `35,769` bytes (`BCM4343A1` BT 4.2), CRC `0x37E5FFFE` | Byte-identical BT firmware blob to `WBS05` `v1651` |
| **Main MCU Application (Section 1)** | ARM Cortex-M4 Thumb at `0x00004000`, `0x79A54` bytes (runtime ends `0x7DA54`) | Leaves **9,636 bytes** spare internal flash before `0x7FFF8` |
| **Wi-Fi / BLE MAC Mapping** | Deterministic LSB offset between Wi-Fi and BLE MAC | Normalized in `ble_ota.derive_wifi_mac_from_ble()` |

Because `WSM02` embeds Withings' Ed25519 TLS 1.3 stack (`CN=WSM02` Origin CA at `0x078EF5`/`0x0007CE71`, alternate `CN=WUP01` CA at `0x06A9C0`), DNS interception alone fails TLS verification. Patching the application slot redirects Wi-Fi traffic cleanly while keeping dual-slot external recovery intact.

---

## 2. Container Layout, Bootloader 6 Emulation & Static Hook Map

The full verified address map for `WSM02` `v6201` lives in [wsm02_6201_map.json](../firmware/wsm02_v103/wsm02_6201_map.json) and [constants.py](../firmware/wsm02_v103/constants.py).

- **Container Framing (`0x00..0x83`)**: Total length (`0xDF3B8` stock -> expanded cleanly for `v103`), 4-entry 20-byte section descriptor table at `0x30`, three outer/header/trailer CRC-32 checksums (`0x28`, `0x80`, EOF-4), and little-endian version at offset `0x08` (`6201` -> `103`).
- **Unicorn 2.1.4 BL6 Verification**: Emulating Bootloader 6 validator (`0x153C`) and copier (`0x0458`) across both external SPI flash slots (`0x18000`, `0x1A8000`) verified:
  - `stock`: `validator_rc=0`, `copy_rc=0` (`974` writes)
  - `stale_crc`: `validator_rc=2` (correctly rejects bad CRCs)
  - `recomputed_crcs`: `validator_rc=0`, `copy_rc=0` (`974` writes)
  - `expanded_4k`: `validator_rc=0`, `copy_rc=0` (`982` writes, reserved word `0x7FFF8` preserved)
- **Key Patch & Hook Sites**:
  - **NVRAM / DBLIB**: `db_get` `0x5308F`, `db_set` `0x1E501`, `db_del` `0x1E59D`.
  - **WPP Dispatcher & Command Table**: Dispatch at `0x2F5F8`, expanded 9-entry command table copied from `0x43A0..0x4400` (`96 -> 108` bytes), reply init `0x56261` / context `0x56255` / reply `0x2D52D`.
  - **Owner Redirect (`WPP 0x0170`)**: Implemented in [owner_target.c](../firmware/wsm02_v103/owner_target.c), persisting NVRAM item `0x1F0` (`YOW1` magic, transport `0=http`/`1=https`, lowercase ASCII `host[:port]` up to 48 bytes). Writes are gated on `SETUP_ACTIVE()` (`0x0E4D5`) or authenticated `WPP` state `2` (`0x1FFF47B0`), and `*.withings.net` hostnames are rejected by design.
  - **URL Resolver & TLS/HTTP Staging**: `url_target_resolver` `0x23278` hooked at `0x313A8`; HTTP staging hook at `0x210E2`; TLS read hook at `0x34A16`; owner-certificate acceptance (the mat trusts the owner's self-signed server instead of the vendor's) at `0x3630E`, `0x3648C`, `0x364A8`, `0x364D2`, and `0x3608E`; TLS read/staging limit raised from `800` to `4096` bytes (`0x366A8`, `0x3674A`, `0x46D88`).
  - **64-Byte Reserved RAM State Slot**: Carved cleanly between `_ebss` and `xHeapRegions[0]` at `0x1FFF5C68..0x1FFF5CA7` (updating pointers at `0x0E2BC`, `0x5DBB4`, `0x28130`, `0x28278`).

---

## 3. BLE GATT, WPP Protocol, SMP Pairing & Provisioning Study

Live hardware captures verified the complete Withings Unified WPP GATT profile and provisioning state machine:

- **BLE Discovery**: The mat's own broadcast is service data under UUID `0xFD77`, built at `0x19B78`: always `10 3F`, then small fields of `type << 4 | length`: `11` and a flags byte, then `26` and the 6-byte Wi-Fi MAC while the mat is in setup mode, or `34` and 4 bytes that change every 15 minutes (a counter and a hash made with the discovery key `0x79`) once it is linked to an account. Byte 1 (`0x3F`, 63, the model `WSM02`) is a constant in the code, so it identifies the mat in every state. The name (`Sleep` and the last byte of the Wi-Fi MAC) and the WPP service UUID reach Home Assistant only through an active scan (GitHub issue 4). Heard from two mats through passive proxies: `10 3F 11 03 34` and 4 changing bytes, no name, no service UUID. Paired mats advertise only during boot/setup windows unless awakened; factory-reset mats (5-second pinhole hold) advertise in `NOAUTH` mode.
- **Unified WPP GATT Service**, seen in two layouts on WSM02 hardware (the integration finds the plaintext WPP characteristic by discovery, see `WPP_CHAR_UUIDS`):
  - Layout 1, service `00000000-0000-5749-5448-494e47530000` (the reference mats): characteristics `00000004` to `00000008` below.
  - Layout 2, service `00000020-5749-5448-003f-000000000000` with the single characteristic `00000024-5749-5448-003f-000000000000` (write, write without response, notify). Reported by a user on firmware 6201 in reset and in paired mode; onboarding through that characteristic, including the BLE flash, completed on that mat. Not available on the reference mats, so untested by the project itself.
  - `00000004-...`: Plaintext WPP (CCCD requires standard BLE SMP `client.pair()`, patch `0x167E0` `00 20 70 47` enables SMP pairing cleanly during remote `cmd=ble` windows too).
  - `00000005-...`: TLS 1.3 WPP channel (`wsm02-wpp.withings.net`, Ed25519 + X25519 + ChaCha20-Poly1305).
  - `00000006` / `00000007` / `00000008`: Device info / lock / rotating presence characteristics.
- **WPP `0x0101` Probe & Auth Regimes**:
  1. **Factory / 5-Second Reset (`NVRAM 0xA2 == 1`)**: Opens directly in `NOAUTH`. `WPP 0x0101` (`01 01 01 00 0a 01 2a 00 06 01 01 00 00 00 01`) returns the Wi-Fi MAC, bootloader/firmware versions, and NVRAM hardware key `#3` (`secret`). Crucially, `WPP 0x0151` reboot after `0x0403` OTA stays in `NOAUTH` (`0xA2 == 1`), enabling **zero-replug** end-to-end onboarding.
  2. **Paired State (`NVRAM 0xA2 == 0`)**: Mat replies with `0x0128` (challenge nonce), requiring `SHA1(nonce + mac_ascii + kl_secret_ascii)`.
  3. **Transitioning `NOAUTH -> Paired` Safely**: Must occur **only after** Wi-Fi credentials succeed:
     - `WPP 0x0134` (`0x10944`): Sends TLV `0x0135` (`user_id: uint32_be`, `len: uint8`, `kl_secret`) + TLV `0x0136` (`len: uint8`, `kl_secret`), writing key `0x79` and account table (`0x4E96E`).
     - `WPP 0x0113` (`0x2DDD8`): Clears `NVRAM 0xA2 = 0` so future boots connect automatically over Wi-Fi.
- **OTA Flash Reliability Rules**:
  - **BLE Advertising Window**: Extended from `45s` (`0xAFC8`) to `65.5s` (`0xFFFF`) at `0x1A5F4`.
  - **Post-`0x0403` Self-Disconnect**: Stock firmware sleeps `501 ms` (`0x16CBC`) after `0x0403` before posting reboot event `0x18`; disconnecting early triggers `event 4` (`0x1F826`) and clears `UPDATE_BOOT_2` back to `NORMAL_BOOT`. Always keep the BLE link open until the mat disconnects itself.

---

## 4. Live Hardware HTTP/1.1 & TLS 1.3 Sync Protocol

Hardware packet and runtime testing uncovered three strict firmware expectations:

1. **TLS 1.3 Cipher & Curve Profile**: `WSM02` negotiates `TLS_CHACHA20_POLY1305_SHA256` with `X25519` key shares and ECDSA/Ed25519 signatures cleanly against self-signed P-256 certs once TLS verification hooks are active.
2. **HTTP/1.1 Keep-Alive Constraint (`0x2146C..0x21470`)**: Stock parser checks `(http_parser.flags << 2) == 0x10`, which fails if both `Content-Length` and `Connection: close` appear together (`0x110 != 0x10`), and immediately reuses the TCP socket from `/once` into `/session`. Servers **must** answer with `Connection: keep-alive` and explicit `Content-Length`.
3. **Session ID Cap (`char[32]`)**: `WSM02` truncates `sessionid` at 31 bytes; servers must issue `<= 30`-character session IDs.
4. **Remote Commands & Wi-Fi Chunked OTA**: [v101_features.c](../firmware/wsm02_v103/v101_features.c) and [tls_http_read.c](../firmware/wsm02_v103/tls_http_read.c) inspect `X-Yow-Cmd` HTTP headers (`reboot`, `ble`) cleanly on `/session` and `/maint` responses, and `0x3218C`/`0x1A976` enable native `/session` `syp` `blc` + SHA-1 Wi-Fi chunked OTA downloads from `/fw/<token>`.

---

## 5. v101-v103 Firmware Enhancements ([v101_features.c](../firmware/wsm02_v103/v101_features.c))

1. **Low-Latency Bed Entry (`yow_presence_hook` at `0x44E02`)**: Avoids the slow ~2-minute stock entry delay using calibrated pressure thresholds (`delta_p`), forest score counters, warmup guard (`sample_count >= 11250`), and BCG free-decay mattress-bounce rejection (`prev_bcg` decay check) so sitting/leaving quickly or rolling does not false-trigger.
2. **Conservative Anti-Roll Exit & Standing Guard**: Multi-stage exit EMA + pressure confirmation prevents accidental `out_of_bed` triggers while turning over.
3. **Wi-Fi Standby Fast-Reconnect (`yow_wifim_request` / `yow_wifim_cleanup`)**: Preserves `saved_sync_flags`, skips full re-association when `WIFIM_STATE == 4`, and automatically falls back to cold retry if standby send fails. The radio stays fully awake while kept, up to 119; 121 naps (see "v121").
4. **Acoustic Microphone Blanking (`yow_mic_block` at `0x080AE`)**: Substitutes `last_quiet_amp` during active Wi-Fi TX bursts (`WIFIM_STATE >= 2`) plus a `20`-block cooldown tail (`mic_tail_blocks`) so Wi-Fi RF noise does not pollute snoring/ambient decibel readings.
5. **Tightened Sync Cadence**: High-frequency telemetry period tightened from `540s` (`0x21C`) to `120s` (`0x78`) at `0x4D2E0`.

---

## 6. On-Device Telemetry, `storewamhf`, Idle `stage=15` Handling & Scoring

- **On-Device Classifiers**: Almost all sleep classification runs on the Cortex-M4 MCU itself (`v2/event` for `in_bed`/`out_of_bed`, 19-column CSV on `/maint?action=store&type=4`, `storewamhf` binary vasistas arrays on `/v2/measure`, and night summaries on `/v2/activity`).
- **`storewamhf` Type IDs**: read from the stock builder (type list at `0x47252`, row at `0x473C6`, format `[{"model":%d,"format":"byvasistas","types":[...]`) and matched minute by minute against the `/maint` CSV of the same 32-byte record (102 minutes): `44=stage`, `11=hr` (whole bpm), `57=rr` (whole), `66=press_mean`, `121=snoring` (sent as `0` or `100`, `0` while awake or out of bed), `129=breathing_prob`, `132=ahi`, `153=hrv_sdnn`, `154=hrv_rmssd`, `206=mvt_score`, `233=hrv_quality`. The live row has **no `still_awake` and no `afib_proba`**; those exist only in the CSV. Hub versions before `0.9.1` used a wrong table (`121=breathing_prob` ... `233=afib_proba`), so between CSV uploads the AFib sensor showed HRV quality (75-99) and movement showed RMSSD.
- **Upload cadence**: the `storewamhf` rows come with every sync (asleep: every 30-33 min, newest minute about 10 min old). The `/maint` type 4 CSV comes about every 6 h, plus at boot, and since `131` when the hub asks. The CSV row replaces the live values of the same minute, so the last hours of a night are live-only until the next CSV upload.
- **Empty-Bed Idle Telemetry (`stage=15`)**: When unoccupied, periodic daytime maintenance syncs send `stage=15` rows containing bladder pressure, mat temperature, mic RMS, and movement score without heart/respiratory rate. `SleepEngine` updates live sensor values from these check-ins without creating a `0`-minute phantom sleep session over the previous night's real sleep history.
- **`hrrr_gain` is the amplifier step, not a quality score**. The gain control `0xAA3C` keeps the peak distance from mid-scale (`0x8000`) over 15 windows: under `0x400` it raises the step by one (at most 2), over `0x4000` it lowers it (at least 0), and `0x96B8` sets the two amplifier pins from the table at `0x6C07C`. `0xA010` hands the step to the minute record, or `0xFF` when it changed within the minute (flag `0x1FFF0D5C`). So 0 = strong signal, 2 = weak, 255 = changed. The heart and breathing rates are written next to it with no gain check (`0x3083C`, `0x3082E`). Up to 0.11.2 the hub read 0 as "no signal" and dropped the rates of those minutes: 12 to 22 % of the asleep minutes on two mats, of which 98 % carried beat-to-beat HRV, and in all 15 cases that could be checked the live upload had shown a normal heart rate.
- **Filtering & Scoring**: [sleep_engine.py](../custom_components/openthings/sleep_engine.py) applies range checks on HR/RR, `hrv_quality` gating on HRV, 3-point median spike filtering on HR/RR, and calculates both a Withings-style 6-pillar Sleep Score (`duration`, `depth`, `regularity`, `interruptions`, `time_to_sleep`, `time_to_wakeup`) and a 5-pillar physiological Recovery Score (`architecture`, `hrv_recovery`, `cardiac_dip`, `breathing_acoustics`, `restfulness`).

---

## 7. Minute Pipeline, Sleep Hold & Sync Triggers (why live sleep data is ~40 min late)

Static analysis of stock `v6201` (addresses are application VAs; debug log strings quoted from the image). Measured on hardware: empty bed syncs every 2 min, in bed awake about every 3 min, asleep every 30-33 min with the newest minute about 10 min old.

- **Minute record creation (`0x307CC`, called once per minute from the processing task at `0xA044`)**: logs `[LIVE] Creating new vasistas with timestamp = %d`. The new record goes into a **10-slot ring queue** (32-byte records, index at `ctx+0x140`).
  - The real-time flag from `0x59678` is stored in bit 6 of record byte `0x13` for the **current** minute (`[LIVE] Store current asleep flag %d at t=%d`). This is the `still_awake` CSV column; the live `storewamhf` row does not carry it.
  - The stage classifier output `0x59668` is written into the record that is **10 slots old** (`[LIVE] sleep_stage=%d`, stage bits 7-10 of the half-word at `+6`, `0x780` = `NOT_IN_BED`). So a minute's Light/Deep/REM stage exists 10 min after that minute.
  - That 10-min-old record is then handed to the store function below. When the current minute is `NOT_IN_BED` the queue is drained at once.
- **TMP -> MAIN hold (`0x3064C`)**: records are kept in a temporary bank and only moved to the main (uploadable) bank when one of these holds: the record is `NOT_IN_BED`; its `still_awake` bit is set; or more than `0x708` (1800 s) passed since the newest main-bank record (`cmp.w r3, #0x708` at `0x306D4`). On a move, every held minute at or before the last `still_awake` minute is rewritten to `AWAKE` (`[LIVE] Rewriting vasistas (t = %d / asleep_ts = %d) from %s to AWAKE`); the pre-rewrite stage is kept in bits 2-5 of byte `0x13` (`sleep_stage_bef_rewrite`). This is Withings' own sleep-onset confirmation: sleep minutes are provisional for up to 30 min.
- **Activity state machine (`0x2FBB8`, states in-bed / asleep / away at `ctx+0x310`, ctx `0x1FFF29D8`)**: has `asleep event` / `awake event` / `in bed event` / `out of bed event` transitions, but is fed from the MAIN bank (`0x30090`), i.e. after the hold. It fills the night summary (`night_events`); it is not a real-time signal.
- **Maximum sync period (`0x4D2C2`)**: reads DB key `0x18E` (`DBLIB_IE_HIGH_FREQUENCY_SYNC`, session `ind.highfreqsync`) and returns `0xA8C0` (12 h) when off, else `0x21C` (540 s; patched to `0x78` = 120 s at `0x4D2E0`). It is only an upper bound used by the sync decision in the processing task (`[PROCESSING] Last synchro was %ds ago compared to maximum sync period %ld`); new main-bank data and events trigger syncs sooner.
- **`v2/event` body formatter (`0x30D4C`)**: switches on the event type byte at `+8` with a 32-bit value at `+9`: `0x4A` -> `{"startdate":%ld}`, `0x4B` -> `{"enddate":%ld}`, `0x73`/`0x7C` -> `{"cause":%ld}`, `0x77` -> `{"number":%ld}`, `0x5A..0x68` via a jump table; other types get the default body, so new type ids are safe on the wire. The request is `action=fire&sessionid=..&type=%u&epoch=%ld[&userid][&ttl_app]&data=..` (builder at `0x31724`).
- **How stock posts a presence event (`0x564C2`, called from the processing task at `0xA468`)**: an 18-byte struct (`+0` timestamp, `+4` user id from `0x28780`, `+8` type, `+9` value, `+13` expiry = timestamp + 180 s) goes to `0x318D8`, which notes "new measures" in the connection bookkeeping (`0x32814`) and copies the struct into a 5-slot queue (`0x30C7C`, `0x1FFF04DC`). The caller then requests a sync with `0x9040(5, tick from 0x374B0, -1)`.
- **Processing task**: created at `0x9F74` with a stack of `0x4C0` words (4864 bytes), priority 4, entry `0xA665`.

Consequence: the fastest trustworthy sleep signal is the real-time `still_awake` flag at minute creation, not the stage data. Shortening the sync period alone cannot make live sleep faster. Back-test on 13 stored nights (both mats): the flag turned to asleep at exactly the minute later reported as sleep onset on every night; 5 earlier asleep runs were later withdrawn (3, 7, 22, 24 and 33 min long); 1-5 flag changes per night.

### v105: sleep-state push events ([firmware/wsm02_v105/](../firmware/wsm02_v105/))

`v105` = `v104` plus one hook. The debug `printf` call at `0x308EC` inside minute record creation (arguments already `still_awake & 1` and the minute timestamp) is redirected to `yow_sleep_flag_hook`, which still calls the stock `printf`, then, while the mat's fast presence says in bed, posts an event exactly the way stock posts presence events whenever the flag changes: type **`0x4C` (76) = asleep**, **`0x4D` (77) = awake again**, followed by a sync request. Leaving the bed resets the state silently (the out-of-bed event covers it). The minute data path, the 30 min hold and the stage rewrite are untouched, and the extra radio use is one small request per change. State byte: `sleep_sent` in the reserved RAM block (`yow_state.h`). Extension space left after v105: 440 bytes. The hub confirms the push before turning `Asleep` on (see [ARCHITECTURE.md](ARCHITECTURE.md)).

### v106: evidence on the sleep push ([firmware/wsm02_v106/](../firmware/wsm02_v106/))

`v106` = `v105` plus evidence in the body of the type 76/77 `v2/event` request. Nothing else changes (same hook, same events, debug-stream period and OTA untouched).

- **How.** The hook stores the two forest probabilities in the event's value field (`+9`, two `u16`) when it posts. The stock body formatter `0x30D4C` answers `0` for these types; its shared unhandled exit at `0x30D66` (8 stock bytes `00205df8044b7047`) is replaced by `b.w` to a small wrapper that tail-calls `yow_event_body(ev, buf, len)`. For types `0x4C`/`0x4D` it writes the JSON below with the stock `snprintf` (`0x4AE49`); every other type still returns `0`, so stock events are unchanged (tested for `0x4A` and an unhandled type).
- **Body** (goes into `data=`, URL-encoded by the stock builder like any other event body, 97 B encoded in the worst case; the 255 B request limit is not at risk):

  ```json
  {"a":744,"w":301,"hf":61234,"hm":40120,"mp":123456}
  ```

  | Key | Meaning | Scale | Source | When sampled |
  | :--- | :--- | :--- | :--- | :--- |
  | `a` | `asleep_forest_proba` ("still awake" probability; high while awake, 0 after onset) | 0..1024 | u32 at `0x1FFF1858` (ctx `0x1FFF0E78 + 0x9E0`), low 16 bits | event moment |
  | `w` | `wokeup_forest_proba` | 0..1024 | u32 at `0x1FFF18D4` (ctx `+0xA5C`), low 16 bits | event moment |
  | `hf` | heap bytes free now | bytes (max 94,808) | `0x1FFF3894` | when the request is built |
  | `hm` | heap minimum ever free (high-water mark of use) | bytes | `0x1FFF3890` | when the request is built |
  | `mp` | microphone peak absolute sample, larger of the current and the last completed window of 400 unblanked 147 ms blocks (about 59 s of microphone time) | raw 24-bit magnitude, 0..8,388,608 (the stock RMS code works on `x >> 2`) | `yow_mic_block`, state `mic_peak_cur/last` | when the request is built |

  `a` and `w` are the same two numbers the ASLEEP debug record stores (`0x3033C` reads the same two addresses) and sit next to the flag the hook already uses (`ctx + 0x9DC`).
- **Extension space.** Used 9,022 B, **190 B free** (v105: 8,772 B used, 440 B free). v106 adds 250 B. No console code was reclaimed.
- **Stack.** Sleep hook frame 56 B (measured in the emulator, excluding the stock functions it calls, which stock already called from the same task). Event body 24 B including the formatter prologue, plus 8 B of `snprintf` arguments (excludes `snprintf` itself, which the same task already runs at deeper frames in the request builder).
- **State.** `yow_state_t` grows from 168 to 180 B (slot is 192 B): `mic_peak_cur`, `mic_peak_last`, `mic_peak_blocks`.
- **Only a real mat can confirm:** that `0x1FFF1858` holds the current minute's value at the moment of the hook and not the previous one's; that the heap counters are in use as expected (`hm` is only meaningful as a night-long minimum); the real scale of `mp`; and that the hub accepts the longer `data` body.
- **Left out:** `hr_x10`/`rr_x10`, the debug-stream upload period (to be measured separately), and any console-code reclaim (analysis only: audio study, section 2.4).

### v107: snoring clip recorder and its trap build ([firmware/wsm02_v107/](../firmware/wsm02_v107/))

**Answer first.** v107 is the trap build `wsm02_yow_107t.bin`, built and emulator-tested, **not flashed**: v106 with the dead UART-console code overwritten by a permanent-fault instruction; one quiet night on the spare mat proves nothing ever runs that code. The opt-in snoring clip recorder was first built here as a `107` image into that same dead space. It was never flashed and has been redesigned as v109 (below); there is no `107` image. Clips are off by default. The numbers and statements below that name the recorder describe its design; sizes, sample rate and the heap rule are superseded by v109.

**Required hardware order (do not skip or reorder):** (1) v105 for a night, (2) v106 for a night, (3) the trap build `107t` for a night on the spare mat, (4) only then the recorder `109`. A mat that faults or reboots on the trap night means a hole is not dead: stop.

- **Variant: RAM only, no flash staging.** A clip is held in one heap block and uploaded at the next sync. Reason: whether the stock raw-data flash module would accept a custom record type cannot be proven offline (it is a task fed by a typed request queue, folding types and owning its own erase scheduling). RAM-only is fully provable in the emulator. Cost: the heap block is held from the start of a clip until it is uploaded or discarded. How big it may be is the v109 rule below.
- **Holes (stock bytes pinned by SHA-256 in `constants.py`, checked before writing).** Found with `firmware/tools/shell_closure.py` (functions reachable only from console commands; `--check START:END` lists any reference entering a region from outside it).

| Hole | Range | Size | Used by recorder (109) | Trap bytes | Only outside reference |
| :--- | :--- | ---: | ---: | ---: | :--- |
| wifi | `0x2B1EC..0x2BC30` | 2,628 | 2,070 | 558 | table `0x437C` -> `0x2B4F8` |
| spiflash | `0x276F0..0x27EA4` | 1,972 | 0 | 1,972 | table `0x4344` -> `0x27890` |
| pressure | `0x085A8..0x08BFC` | 1,620 | 0 | 1,620 | table `0x42FC` -> `0x8900` |

  Total 6,220 B, 2,070 B used by the 109 recorder, 4,150 B stay trap. The three console commands `wifi`, `spiflash` and `pressure` now do nothing (their table handler points at a 4-byte stub in the extension). `help`, `reset`, `factory_reset` and `exit` are untouched. A console cable is the only thing that loses anything.
- **Extension.** `107t`: 9,026 B used, 186 B free (the 4-byte stub). `109`: 9,082 B used, **130 B free** (call sites and the stub; the recorder's own code is in the holes).
- **Builder.** `build.py --variant v106|107t|108|109`. Hole code is compiled with one section per function, packed first-fit-decreasing into the holes, linked with a generated script, and every unused hole byte is `FF DE` (`udf #0xFF`). `--variant v106` reproduces the v106 image byte for byte.
- **Where it hooks.** Microphone block hook `0x80AE` (the v106 extension code calls `yow_clip_feed` first); minute record hook (reads the stock mic-mute item `0xF4` itself, loads the opt-in); `bl 0x1F3A0` at `0x1A8AC` (once per sync, right after the session starts) is redirected to `yow_clip_sync_hook`, which calls the stock function then uploads a ready clip; the end-of-sync cleanup persists a pending opt-in change; the response header scanner passes `X-Yow-Cmd: clips_on|clips_off` on.
- **Gates (all must hold to start a clip).** Opt-in on; mic-mute item `0xF4` read back as clear (an unreadable item counts as muted; refreshed every minute, and read again live just before any upload); snoring flag rising edge; in bed (123 replaces the flag edge, see "v123"); Wi-Fi manager state below 2 and no microphone blanking tail; at least 10 min since the last clip start; at most 6 clips per night (after the 6th, wait 8 h from the last start); free heap enough. Mid-clip: opt-out or mute discards the clip, Wi-Fi coming up or leaving bed ends it early with the abort flag.
- **Opt-in.** `X-Yow-Cmd: clips_on` / `clips_off` (case-insensitive, exact). The RAM flag changes at once; the value is written to new NVRAM item `0x1F3` (`'YLC1'`, on, 3 pad) at the end of the sync. No item or a wrong magic means off. Residual risk: a reboot between an `off` command and the end of that sync can revert to the stored value.
- **Wire format (contract with the hub).** `maint?action=store&source=1&type=9&format=bin` via the stock binary uploader (`0x31A0C`), `Session-Id` header as usual. Body: 16-byte header (little endian) then blocks.

| Bytes | Field |
| :--- | :--- |
| 0-3 | `YSNC` |
| 4 | version = 1 |
| 5 | codec = 1 (IMA ADPCM, 4 bit, mono) |
| 6 | right shift applied to the 24-bit samples (per build, `CLIP_SHIFTS` in `constants.py`: 8 in `109`, 5 in `110`; `123` picks 2 to 5 per clip; out-of-range samples saturate) |
| 7 | flags, bit 0 = aborted early |
| 8-9 | sample rate 4076 (the 8,152 Hz microphone rate halved) |
| 10-11 | samples per block 1200 |
| 12-15 | clip start, epoch seconds |

  Each block: int16 predictor before the block, u8 step index before the block, u8 zero, then 600 bytes (two samples per byte, low nibble first, standard IMA tables). 8 to 56 blocks (at most 33,824 B plus header); an aborted clip has fewer, never a partial block. One clip per POST. A clip is dropped when the hub answers status 0; otherwise kept for one retry, then dropped.
- **Measured in the emulator (109).** Encoding half a block (one microphone callback, 600 samples pair-averaged to 300 codes): 30,626 instructions, 30,690 at clip start (a Cortex-M4 cycle count is roughly 1 to 2 times that, a few percent of the 147 ms period at any plausible clock; an estimate, not a cycle-accurate measurement). Idle block: 22 instructions. Stack: 56 B per callback, 72 B at clip start (excludes stock callees `malloc`, epoch getter). Static RAM: none (the YOW slot is full at 192 B). Heap: see v109. Decoded with an independent Python IMA decoder: 23.9 dB SNR against the encoder input (23.8 dB against the clean pair-averaged 440 Hz tone) at the test amplitude.
- **Build and test.** See section 8. The suite (`test_v107.py`, 121 tests) re-runs the whole v106 suite on the images `v106`, `107t`, `108` and `109`, checks byte identity of the v105 and v106 builds, that every hole byte is trap or recorder code, that the console table points nowhere into a hole, and drives the recorder in the emulator through the real hooks (gates one by one, heap sizing, abort on Wi-Fi, 7th clip, retry and sync-drop rules, opt-in persistence, exact upload bytes).
- **Only a real mat can confirm.** Snoring flag at `0x1FFF2730`; that the sync hook runs with a live session so `0x31A0C` works there; free heap during a TLS upload; the real microphone scale (and so the shift); the hub's status reply and session keep-alive after a body of up to 34 KB; behaviour of `db_get`/`db_set` for item `0x1F3`; that no hole is ever reached through a RAM pointer (that is the trap night); actual cycle cost.

### v108: idle-heap measurement on the trap build ([firmware/wsm02_v107/](../firmware/wsm02_v107/))

`wsm02_yow_108.bin` is exactly the `107t` trap image (no recorder, holes trap-filled) reporting version 108, plus one measurement: the free heap while Wi-Fi is down, which is when a clip recorder would allocate. It exists because the `hf` and `hm` on the push body are read while the request is built, that is during a Wi-Fi/TLS sync, so they say nothing about idle heap. On a real mat three pushes in a row showed `hf` 22,592 and `hm` 12,928.

- **Two new keys** on the type 76/77 body, after `mp`: `"fi"` = free heap bytes at the most recent idle sample, `"mi"` = smallest idle sample since boot. `0` means no sample yet. Full body: `{"a":..,"w":..,"hf":..,"hm":..,"mp":..,"fi":..,"mi":..}`.
- **Sampling.** `yow_mic_block` (once per microphone block, about every 147 ms) reads the heap free counter (`0x1FFF3894`) only when `WIFIM_STATE < 2` (Wi-Fi down) and `mic_tail_blocks == 0` (not in the 20-block blanking tail after a sync). The first sample initialises both values; afterwards `fi` follows every sample and `mi` only moves down.
- **Where it lives.** The same two 32-bit words that hold `clip_buf` and `clip_last_ms` in the recorder design: state bytes 180 to 183 (`fi`) and 184 to 187 (`mi`) of the 192-byte slot at `0x1FFF5C68`. Offsets and size are unchanged and the state is zeroed at boot. Compiled only with `-DYOW_IDLE_HEAP`, which only `--variant 108` passes, so `v106`, `107t` and `109` do not contain it (109 measures differently, below).
- **Body size.** The stock caller (`0x31808`) gives the formatter a 256-byte buffer; the longest body (a and w 1024, every heap value 94,808, `mp` 8,388,608) is 76 characters. The binding limit is the whole request string (fixed part 113 characters with a 30-character session id, plus the body url-encoded in place by `0x312BC`, 134 characters at worst), which must be at most 254: worst case 247. The test runs the stock encoder in the emulator to prove it.
- **Extension.** 9,094 B used, 118 B free.
- **Only a real mat can confirm.** That `0x1FFF3894` really is a live counter (it never changing across syncs is the open question: `fi` moving between pushes, or differing from `hf`, settles it); the real idle value and its minimum over a night; that the heap at idle is the same state a recorder would meet; that the sampling costs nothing measurable per block.

### v109: snoring clip recorder, sized to the real heap ([firmware/wsm02_v107/](../firmware/wsm02_v107/))

**Answer first.** `wsm02_yow_109.bin` (923,576 B, built and emulator-tested, **not flashed**) is the trap build with the opt-in clip recorder in the dead console code. It replaces the first recorder design (a fixed 34,108 B clip block that needed 58,684 B free, which a mat never has: idle free heap is 24,152 B). Clips are off by default. The hub offers the `Snoring clips` switch from firmware 109.

- **Why it changed.** Measured on one mat (build 108): total heap 94,808 B, idle free 24,152 B (lowest idle sample 24,056 B), free at the asleep/awake push 22,856 B, allocator low-water mark 13,184 B. A sync therefore costs up to about 10,968 B of the idle heap. The old gate (block + 24,576 B) could never pass.
- **Clip length follows the heap.** At the start of a clip: blocks = min(56, (free - reserve - 4,096 margin - 294 fixed bytes) / 604). 294 = 270 reply buffer + 16 header + 8 allocator block header. Fewer than 8 blocks (4,848 B, 2.4 s) and no clip starts. The block is allocated once, exactly that size. At the measured idle heap: **24,152 B free gives 14 blocks (8,456 B, 4.1 s); 24,056 B gives 13 blocks (3.8 s)**; at 100,000 B free the 56-block maximum (33,824 B, 16.5 s). `reserve` is `max(11,264, largest measured sync cost)`.
- **Half the sample rate.** The microphone delivers 8,152 Hz. The recorder averages each pair of samples (a crude 2-tap low-pass) and encodes 4,076 Hz (header rate 4076, 1,200 samples per block, wire format version still 1). That halves the bytes per second of audio, so a block spans twice the time (0.294 s). Snoring energy sits mostly below 2 kHz and survives; the 2 to 4 kHz band does not, and some of it folds back as aliasing. A block is encoded over two microphone callbacks; only whole blocks are sent, a partial last block is discarded, and a clip with no whole block is dropped.
- **Sync cost is measured, not guessed.** While Wi-Fi is down (not in the blanking tail), each microphone block takes the free heap, computes `last idle sample - allocator low-water mark` (rounded up to 8 B), keeps the largest in `sc`, then rewrites the allocator low-water word (`0x1FFF3890`) to the current free heap. The next dip is therefore measured from a fresh mark. The first sample after boot counts nothing (boot's own dip is not a sync). Starting a clip also rewrites the mark after its allocation, so the clip's own block is not read as sync cost.
- **Held clips are dropped, never risked.** At sync start (the hook that already uploads clips), if free heap is below the 4,096 B margin (`CLIP_HEAP_MARGIN`) the held clip is freed, counted in `clip_dropped` and not retried: the sync has eaten into memory that was promised to stay free. This check runs with the session already up, so the handshake is already paid for; the handshake peak is covered by the sizing at clip start (reserve plus margin kept free), not by this check.
- **State and push.** No spare state bytes existed (192 B slot, full). Dead bytes are reused: bytes 24 to 27 hold `idle_last8` and `sync_cost8` (heap in units of 8 B, lossless because the heap free counter is a multiple of 8), byte 190 holds `clip_dropped`. `clip_buf` (180) and `clip_last_ms` (184) are unchanged. The asleep/awake body is `{"a","w","hf","hm","mp","fi","sc"}`: **`fi` = last idle sample, `sc` = largest sync cost so far**, 0 meaning none yet. `mi` is dropped: the stock request string is limited to 254 characters (stock check at `0x31808`) and a seventh key would reach 266, losing the push. Worst case with `sc` in place of `mi` is still 247. The hub keeps `mi` for 108 mats. `hm` now means the lowest free heap since the last idle sample (the allocator mark is restarted), no longer since boot.
- **Code space.** Extension 9,082 B used, 130 B free (108 had 118 free); recorder and measurement code sit in the wifi hole (2,070 of 2,628 B).
- **Emulator tests (121 in `test_v107.py`).** Bit-exact encoder against an independent reference on pair-averaged input; a known alternating input decodes to the pair average; heap sizing (14 at 24,152 B, 13 at 24,056 B, 56 cap, 8 minimum, no wrap-around, exact allocation size); sync-start drop at the exact boundary (4,095 / 4,096 B, independent of the measured reserve); low-water rewrite on clip start; sync-cost measurement (follows a simulated dip, keeps the largest, rounds up, silent while Wi-Fi is up or blanked, touches only bytes 24 to 27 and 176); body layout and the 254-character request limit. The hub parser decodes an emulator-made clip (`tests/test_snore_clips.py`).
- **Open, not provable offline.** The real allocator (mark semantics, block header size); whether the worst sync dip recurs on every sync or only at boot (the new `sc` answers this on a mat); how deep a real handshake dips the heap against the reserve kept free (the sync-start check runs after it and cannot see it); a concurrent allocation in another task can race the mark rewrite and hide one dip; heart-rate and snoring-quality effects of the microphone share; the audio quality of 4,076 Hz clips on a real mat.

### v111: presence exit by weight ([firmware/wsm02_v107/](../firmware/wsm02_v107/), `presence_v111.h`)

**Answer first.** `wsm02_yow_111.bin` (923,576 B, SHA-256 `e7c48c2546608f5b8b79b73350b139dd16e133dca1e0ca460b2086027416bce2`, built and emulator-tested, **not flashed**) is `110` with a different bed-exit rule. A mat now ends a stay only when the weight is gone, not when the heartbeat score is low. Fixes B17 (a mat sent `out_of_bed` while its sleeper lay propped on an elbow, awake). Everything else (recorder, shift 5, pushes, bed entry) is `110`.

**How presence works (the fast hook `yow_presence_hook`).** It runs after every stock presence step (250 a second); one presence tick is a step that returns non-zero, every 250 samples = **1 s**. This was taken for 125 Hz and 2 s until `128`, so **every time given in seconds or minutes for a tick count in the sections v111 to v127 is twice as long as on a mat**: the 60 minute hold is 30, the exit count of 24 to 32 s is 12 to 16, the 8.5 minutes of the partner rule are 4.25. Measured on both mats: the movement signal (`+0x2E0`), which only the tick writes (`0x459A4`), changes at two moments of every 2.0 s (0.0 and 0.8, because samples come in batches), while the heartbeat peak it copies changes once in 2 s; and two silent holds of 1,792 ticks ended 30.4 and 30.7 minutes after the bed was empty. `p_dc` is the pressure minus the slow drift. `base_p` is `dc_min`, the lowest plateau of the last day (sticky low: it only follows plateaus down), so `delta_p = p_dc - base_p` is positive for any load and large on most days. `p_forest` is the stock presence score (heartbeat likeness, 0 to 1000; lying about 500 to 1,000).

**What fired (build 110).** In bed, the exit chain of 110 is:
1. Strong presence (`delta_p >= 180` and `p_forest > 200`, or `p_forest >= 500` with `delta_p >= 120` or `dp_norm > 250` or a flat range): both counters to zero, the exit score `exit_ema` rises.
2. Otherwise "empty" (pressure back at the baseline) increments `empty_ticks`, and "dead" (`delta_p >= 200` and `p_forest <= 150`: weight on the mat, no heartbeat) increments `dead_ticks`.
3. A stay ends when `exit_ema <= 180` and `empty_ticks >= req_empty` (12 ticks = 24 s, 18 when Sensitive is off), or `dead_ticks >= req_dead` (16 ticks = 32 s, 12 = 24 s when the stock presence never rose during the stay), or the two summed reach the same limits.

Propped on an elbow, the sleeper's heartbeat score stayed under 150 for long stretches, the load (+12 to +20 mmHg over the empty bed, 32 to 55 % of the lying load of 33 to 37 mmHg) kept `delta_p` far above 200, and `dead_ticks` ran to the limit. Lying flat `p_forest` is above 200 almost every tick and clears the counters, which is why nine earlier nights never exited at night. The stock firmware also reads "asleep" in its minute record when it sees no person, so the same state produced a false `asleep` push (type 76) at 09:14 and the stage 15 rows. Both timings are inferred: a mat's `p_forest` was not recorded.

**The rule in 111.**
- Out of bed, on every tick that does not start a stay and shows no heartbeat (`p_forest <= 150`), the hook learns the empty level of the mat `idle_ref` (in the `p_dc` domain). It follows a fall quickly (a quarter of the gap per tick), a rise of up to 4 mmHg slowly (a sixteenth), and a bigger jump (a pump re-inflating after a reboot moves the empty level by several mmHg) only after 30 ticks (60 s) of the same new level, then at an eighth per tick. A person walking on the mat (`p_forest > 150`) teaches nothing.
- Entering bed freezes it as `stay_ref`. The load of the stay is `p_dc - stay_ref`. If no level was learned yet (the mat booted with someone in bed) the stock baseline stands in, and the stay then behaves almost like `110`.
- `stay_lie` follows the load on every tick that shows someone alive (`p_forest > 200`): a quarter of the gap down, a sixteenth up. It is the weight this sleeper has on this mat in this stay, so it covers a sleeper lying mostly on the partner's side and the partner's weight leaning on the mat.
- **The weight counts as gone when `load < max(4 mmHg, stay_lie / 4)`.** If the load is above that and no strong presence shows, the person is in bed and awake: `empty_ticks` and `dead_ticks` stay at zero and the "stock presence fell" exit clause is blocked for the tick. Below it, the build 110 counters run unchanged (24 to 32 s).
- Safety valve: after 1,800 ticks (60 min) with no tick above `p_forest` 200 the hold ends. It exists for an empty level that moved during the stay (the load then never falls under the limit); it never ends a stay by itself while a heartbeat shows.
- The asleep push is not sent while the hold has run 8 ticks (16 s) or more (`yow_sleep_flag_hook`): weight with no heartbeat is awake, whatever the stock flag says. The stock minute record (and its stage 15) is not touched.

**Cases (all in the emulator, `PresenceExit111` and `PresenceImage111`).** Propped up at 40 % of the lying load with `p_forest` 100 for 120 ticks: 110 exits within 16 ticks, 111 stays (60 min, then releases). Real exit with a residual of 6 mmHg on a 40 mmHg lying load (a mat's measured post-exit residuals are 7 to 21 % of the lying load, one night 40 %): exits within 12 ticks (16 with the stock presence seen). Sleeper leaves and the partner stays (+2.5 mmHg coupling): exits. Partner leaves, sleeper stays: no exit, heartbeat or not. Sleeper mostly on the partner's side (9 mmHg): stays while a heartbeat shows. Re-inflated mat: a +3 mmHg drift is followed, a +9 mmHg jump is adopted after 30 ticks, entry and exit then use the new level, and the level falls back quickly. The same sequence through the real `111` image (the hook calls the code in the holes) agrees; the same test on `110` fails at tick 11.

**Limits.** (1) The exit is slower: the weight takes about 1 min to fall (measured once: 68.7, 64.6, 40.6, 31.05, 30.3, 30.0 mmHg over about 2 min), and the count of 24 to 32 s starts when it crosses the limit, so a real exit is expected to take 1.5 to 2 min (110: about 70 s). Not measured on a mat. (2) A residual above a quarter of the lying load (one measured night, 40 %) keeps the stay until the mat relaxes (0.1 to 0.4 mmHg/min, about 8 to 12 min) or the 60 min valve. Seen live (B34); the hub now ends such a stay from the rows. The mat let go by itself after 31 min, not 60. It was the limit: a tick is 1 s, not 2 s. (3) A sleeper lying almost entirely on the partner's side (load under 4 mmHg) and awake with no heartbeat still exits as in `110`. (4) A pump that re-inflates in the middle of a stay moves the empty level under it; the hold then lasts until the valve. (5) The state bytes are shared with the entry and exit counters of `110` by anonymous unions in `yow_state.h` (layout, size and offsets unchanged); `111` is the only build that uses the new names.

**Code space.** The extension has 30 B free. The new code is in `presence_v111.h`, compiled with `clip.c` into the wifi hole (2,440 of 2,628 B used; 188 B trap, spiflash and pressure holes still all trap); the hook in the extension only calls it (`yow_v111_idle_track`, `_alive`, `_stay_begin`, `_stay_tick`, `_stay_end`, `_no_pulse`). Builds `109` and `110` are byte-identical to before (pinned hashes).

**Tests.** 251 in `test_v107.py` across all builds, of which 13 are `PresenceExit111` (host simulation, plus the build 110 control) and 1 is `PresenceImage111` (the real image under Unicorn). A night on a mat must show: no `out_of_bed` while someone sits or lies awake; real exits still reported (time from standing up to the event); no `asleep` push while awake on the phone; heart rate coverage unchanged; no reboot.

### v112: instant Bluetooth wake (op 6) and Bluetooth key change ([firmware/wsm02_v107/](../firmware/wsm02_v107/), `admin_v112.h`)

`wsm02_yow_112.bin` (923,576 B, SHA-256 `2dbe5aab0b2469105931d7acc2fc670c6934ac26733baffd3d75744e0cc7123f`) is `111` plus two admin features. On a real mat, B25 worked (Bluetooth connected 8 s after op 6), but B24 still failed (the mat reported it applied the key, then rejected the Bluetooth login). See v113 below for the diagnosis and fix. `109`, `110` and `111` build byte-identical.

**Op 6 (`V104_OP_BLE_WAKE`, UDP 8446, `v104_live.h`).** The packet is the usual 36-byte OTL1 control packet (28-byte header, then a u64 SipHash-2-4 tag under the live key); op 6 carries no secret and no payload. It is checked like every op (tag, then `seq` must be newer than the last one) and answered with one telemetry frame whose flag `0x80` means "Bluetooth window queued". Mechanism (`yow_v112_wake`, in the lwIP callback):
1. Refused (reply with flag `0x80` clear) while `fast_in_bed != 0`, or while a reboot or live command is pending (`pending_cmd` 1 or 3).
2. Otherwise `pending_cmd = 2` (the same state the `ble` remote command sets) and the stock sync request `SYNC_PUSH(5, SYNC_TICK(), 0xFFFFFFFF)` is posted (`0x9041`, a non-blocking queue send; queue handle `0x1FFF2D9C`, consumer: the processing task loop at `0x8D20`).
3. A type 5 message runs `0x50D84(flags 0x20)`, which tail-calls the connection manager sync `0x1A4AC(2, flags)`. At the end of that sync `yow_wifim_cleanup` (hook `0x1A684`) sees command 2, releases Wi-Fi and returns 3, the stock path into the Bluetooth start at `0x1A5A4` (`CM_BLE_START_VA`). That start blocks, so it can only run in the task, never in the lwIP callback; this is why the op queues a sync instead of calling it.

Measured latency on one mat: 8 s from hub send to Bluetooth connected. **Not proven in the simulator:** the whole stock processing task path (the unconditional run of a type 5 sync was read from the disassembly; a stock back-off at `0x8D90` / `0x8F40`, flag at state+0x1C and deadline at +0x20, might skip one), so the hub keeps the `ble` check-in command queued as the fallback. Op 6 works only while the mat's UDP listener is up (same as live).

**`X-Yow-Kl` (TLS response header, `tls_http_read.c` `yow_v112_header`).** 56 hex characters: `ts` (u32 LE, 4 B), new key (16 B, the 32 hex characters as bytes), tag (u64 LE SipHash-2-4 under the live key `derive_live_key(mac, secret)` over `"RKY1" + ts + key`). The mat checks the tag, `|ts - epoch| <= 900 s`, epoch at least 1.6e9, and ignores `ts <= rk_ts` (replay). It stages the key; `yow_wifim_cleanup` applies it after the sync, so the sync itself is never disturbed. The hub sends the header only after it delivered the live key to that mat earlier in the run (`X-Yow-Live-Key`, applied at the end of a sync), because the proof is made under it. **What the proof does and does not protect:** it rejects a corrupted, truncated or replayed header, but the live key itself arrives over the same check-in, so the trust boundary is the hub the mat checks in with (the same party that can already send it firmware). It does not stop an impostor that has taken over the hub's address; protecting against that needs a proof keyed with the mat's hardware secret on the mat, not done in 112.

**Stock setter.** Item `0x79` is written with `DB_SET` (`0x1E501`) as 32 lowercase ASCII characters plus two NULs (34 bytes), exactly what the WPP `0x0134` handler (`0x10944`, TLV `0x0136`, copy with `pstrcpy` `0x53B62`) does; the write is skipped when the item already matches (idempotent retries). The item is read by the advertising helpers at `0x19C56` and `0x19F68`, by the WPP probe at `0x2E046` to decide whether to challenge, and by the stock setter at `0x1096E` to compare with the old value. It is not the key hashed by the verifier. Other symbols: `DB_GET` `0x5308F`, `EPOCH` `0x553E1`, `WIFIM_STATE` `0x1FFF4694`, `CM_SYNC_HOOK_VA` `0x1A8AC`.

**Outcome report.** At its next sync start the mat uploads 20 bytes (`YRKS`, `maint` type 9): `'YRKS'`, version 1, status (1 applied, 2 proof rejected, 3 write failed, 4 clock off, 5 bad format), two zero bytes, `rk_ts` (u32 LE), SipHash tag (u64) under the live key over the first 12 bytes; at most 3 tries per outcome. The key is never in any log, report or reply.

**State and space.** The 112 state slot is 0xD8 bytes (magic `0x32313159`; the first start after the update zeroes it). The extension has 682 B free (it reuses the SipHash copy in the hole through defsyms).

**Tests.** `AdminV112Host` (host simulation of op 6 gating and the header proof) and `AdminV112Image` (the real image under Unicorn: op 6 reply and queue, header accepted, forged / replayed / clock-off headers rejected, setter writes `0x79`, report contents) plus 4 `Recorder112` report tests, in `test_v107.py` (338 tests across all builds).

### v113: update the key Bluetooth login actually uses (B24)

`wsm02_yow_113.bin` (923,576 B, SHA-256 `afc890e1309b511da4d4c05ffacf6b24de6733fe2e29e15b3ed951b3bcac1469`) keeps the 112 wire format, proof, clock and replay checks. Built and emulator-tested, **not flashed**. Builds `109` through `112` remain byte-identical; `105` remains recommended.

**Root cause.** The stock WPP `0x0134` handler (`0x10944`) takes two fields. TLV `0x0136` writes the discovery key into item `0x79`. TLV `0x0135` supplies a nonzero user ID and a length-prefixed ASCII key to the stock account insert (`0x4E96E`), which uses `DB_GET`/`DB_SET` for item `0xCF`. The length prefix is consumed by `pstrcpy` (`0x53B62`); it is not stored in the record or hashed. The account table is eight rows of 38 bytes (4-byte user ID, 32 ASCII key bytes, 2 trailing bytes). The stock verifier (`0x2D358`) fetches rows with `0x4E87C` on every login (`DB_GET` at `0x4E88C`), stops at an empty row and hashes the 32 account-key bytes at `0x2D3C2`, not item `0x79`. There is no boot-only key cache to refresh. Build 112 correctly wrote `0x79` but left `0xCF` untouched, so rebooting alone is not expected to help.

**Write and readback.** In the sync cleanup task, 113 requires exactly one existing account, in the first row. The request does not identify an account, so it never guesses when there are multiple accounts or inserts a new one. It reads the account table using `DB_GET` (`0x5308F`). It then writes and verifies `0x79` before changing the 32 ASCII key bytes of the sole row through `DB_SET` (`0x1E501`); all other table bytes are copied unchanged. Already matching records are not rewritten. It checks the user ID and key using the actual stock getter (`0x4E87C`) before reporting success. `YRKS` additionally has terminal statuses 6 (no usable row), 7 (ambiguous accounts) and 8 (readback mismatch). The hub shows a plain explanation and stops until an admin requests another attempt.

**Evidence and limits.** `AdminV113Image` runs the real stock getter and verifier in Unicorn with simulated flash I/O and decoded BLE input. Old key accepted before, new key accepted after without reboot, old key rejected after. Tests also cover absent and ambiguous tables, stale readback, and byte-for-byte preservation outside the existing key. The mat's actual account table and flash behavior still need a real-device test. The two flash writes are not atomic: power loss can leave one updated. If Wi-Fi check-ins still work, Wi-Fi OTA can reinstall `110` or `112` without a Bluetooth login, but a downgrade does not restore the old key. If still locked out of Bluetooth, a 5 s pinhole reset and Re-run Setup Wizard is the recovery.

### v114: heal the account table (B24, root cause of the 113 field result)

`wsm02_yow_114.bin` (923,576 B, SHA-256 `d03a054dce89963e6d0988ad671bb99bc869a66082ce165589aaa4a30052d754`) is `113` with a different account rule in the re-key writer. Wire format, proof, clock and replay checks are unchanged. Built and emulator-tested, **not flashed**. Builds `109` through `113` remain byte-identical; `105` remains recommended.

**What 113 found on a real mat.** Status 6 (`account_not_found`): `DB_GET(0xCF)` failed or row 0 had user id 0. Offline analysis of the stock image explains the state and shows that nothing else holds a fallback key:
- **Verifier `0x2D358`.** Loops rows 0..7 through the getter `0x4E87C` (a `DB_GET(0xCF, 0x130)` per call). A getter error or a row with user id 0 returns -1 at `0x2D466` at once, so rows must be contiguous from row 0. Otherwise it hashes SHA1(`once` at `0x1FFF47B1`, the MAC text from `0xE354`, the 32 row key bytes) and compares with the request's hash. Item `0x79` and the hardware secret are never consulted. The caller (`0x2E0A2`) turns any failure into error `0x0128` with -6, so "no row" and "wrong key" look the same.
- **Why the challenge is still requested: gate `0x2E046`.** State 1 (`AUTH_REQUIRED`) is chosen when the probe's TLV `0x976` byte is nonzero, `DB_GET(0x79)` succeeds (it need not be non-empty) and `0x535A4()` is true. That function returns true when `0x206F4()` is 0, which is item `0xA2` (computed on first use as "item `0x48`'s first u32 == 0", the current user id). So a mat with a user and any item `0x79` demands the challenge whether or not `0xCF` has a row. Only the 5 s pinhole reset (`0xA2 = 1`) leaves that state over Bluetooth.
- **Prune `0x32022`..`0x320DA`.** The session reply's `accountids` array (parsed by `0x31D64` into the sync struct at `+0x94..`, count at `+0xB4`; the hub sends `[dev.user_id]`) makes the sync delete, with the stock delete `0x4E8F6`, every `0xCF` row whose id is not listed. A row written by WPP `0x0134` under another id than the hub lists is removed at the next session, while `0x79` stays. This is the probable way the right mat lost its row (the exact id mismatch is not provable offline).
- **Stock writers of the login key.** WPP `0x0134` (`0x10944`: TLV `0x0135` into the insert `0x4E96E`, TLV `0x0136` into `0x79`) and the cloud association `Assoc_v2` (`0x3161C`, `v2/association`: JSON `accountid` and `kl` into `0x4E96E` at `0x316EC`, `advertise_key` into `0x79` at `0x316F8`; the insert is skipped when `accountid` is 0). The hub answers `/v2/association` with an empty list, so that path never fills the table. The console `secret` command (`0x28944`) writes `0x79` only.
- **Insert `0x4E96E`.** Zero-initialises the table when `DB_GET` fails, does nothing when the id is already present and otherwise shifts rows 0..6 down one slot and copies the 38-byte row to slot 0 (`DB_SET(0xCF)`, result ignored).

**Rule in 114.** After the proof checks, the writer reads item `0x48` (`DB_GET`, 0x52 bytes) and takes its first u32 as the user. User 0 or no item: status 9 (`no_user`), nothing written. Otherwise it writes and verifies `0x79` (as 113), then the row whose id equals the user. Present: only its 32 key bytes change (`DB_SET` only when they differ). Absent or no table: the stock insert `0x4E96E` adds `{id, key, 0, 0}` in front. Other rows are never edited. The hub lists exactly that id in `accountids`, so the prune keeps the row. It reads back with the real stock getter over rows 0..7 and reports applied only when the user's row holds the new key (otherwise status 8). 114 no longer produces statuses 6 and 7.

**Evidence and limits.** `AdminV114Image` (same harness as `AdminV113Image`, real stock getter and verifier): a missing row is inserted for the user (no table, empty table, stale other row; older rows move down unchanged) and logs in; a present row is updated in place with other rows untouched and still logging in; no user writes nothing; the real stock prune code (`0x3201C`..`0x32060`) keeps the healed row when its id is listed and deletes it when not (control); a stale readback is status 8. Not tested: the real mat's flash and account table. The insert and the `0x79` write are separate flash writes (not atomic); a power loss between them leaves the old login key working and 114 retries. If all 8 rows belong to other ids the insert drops the last one (the sync would delete it anyway). Wi-Fi OTA does not use the Bluetooth key, so 110 or 112 can still be reinstalled; recovery from a lockout is a 5 s pinhole reset and Re-run Setup Wizard, which writes the row through `0x0134`.

**Not in 114 (B27).** The re-key proof is still checked under the live key the hub sends over the check-in. 115 fixes this (next section). A key the mat derives itself from its hardware secret (stock `0x4DD94`, item 3 via `0x1E8D8`; stock SHA-256 at `0x1B6B8`, `0x1B710`, `0x1B734`) changes the wire contract.

### v115: Wi-Fi change over the encrypted check-in, and a proof key the mat derives itself (B27)

`wsm02_yow_115.bin` (923,576 B, SHA-256 `50cc948ea8064b53ef21ae567f3d381ead036a12c5417617a04111ac74172f8e`) is `114` plus two things; `109` to `114` build byte-identical. Offline only so far: built and tested in the emulator, not flashed. All 115 code is behind `YOW_V115`.

**1. Moving to another network with no Bluetooth.** The hub sends `X-Yow-Wifi` on a TLS reply (`yow_v112_header`, label `wifi:`). The mat checks it, keeps the plain ssid and password in its RAM slot (`wf_*`, 100 B) and does nothing during the sync. At the end of the sync `yow_wifim_cleanup` calls `yow_v115_cleanup(sync_rc)` (`v101_features.c`), which acts only when no trial is open, a change is staged, the sync succeeded, no stock command is pending and nobody is in bed (a change waits while the bed is occupied).

- **Header.** Hex of `u32 ts LE | u8 version = 1 | u8 n | cipher[n] | u64 tag LE`. Plain text `[len ssid][ssid][len password][password]` (ssid 1 to 32 bytes, password empty or 8 to 64). The cipher is plain XOR a SipHash-2-4 keystream, block `b` = `SipHash(K, "YWK1" + u32 ts + u32 b)`. Tag = `SipHash(K, "YWF1" + ts + version + n + cipher)`. `K` is the admin key below. Check order: format, silent ignore when `ts <= wf_ts` (every reply of a sync repeats it), proof, clock (`|ts - epoch| <= 900 s`, epoch at least 1.6e9). TLS already encrypts the header; the keystream means the password is also never in the clear in a log or a capture of the decrypted session.
- **Stock Wi-Fi code reused, nothing re-implemented** (all found by disassembly): the test join `0x55F84(cfg, cfg+0x6C, bssid, cfg+0xAD, out)` (`out[0]` = Wi-Fi result: 2 no network, 3 wrong key, 4 refused, 5 association failed, 6 handshake timeout, 1 other; `out[1]` = DHCP result; success is rc 0 with both 0), the saver `0x562D6(cfg)` (writes the single config items 9, `0x1B`, `0xA` and adds the slot to the multi-network table item `0x126`, new slot priority 1, others one down, the oldest dropped when all 5 are used), the deleter `0x5601C(idx)`. The stock join walks the table by priority and moves the network it joined to priority 1, so **the old network is never overwritten**: it only moves down.
- **Sequence.** (a) Table must be readable. Same ssid and same password at priority 1 is an immediate OK. (b) Release the radio, run the test join with the new credentials. Failure: nothing written, status 6 (with the Wi-Fi code) or 7 (no address), the stock sync retries on the old network. (c) Join OK: write the trial record (item `0x1F4`, 44 B: magic `YWF1`, time, attempts, ssid) **before** the saver, then the saver, then read the table back. A same-ssid password change skips the trial (the test join already proved it). (d) Cold retry: the stock join now picks the new network (priority 1), the hub is reached over TLS from there, and the end-of-sync hook settles: sync ok means the record is erased and OK is reported. The new network is still priority 1 but the sync failed: attempt counter +1 in the record; at 3 attempts the new slot is deleted, item 9 is pointed back at the slot now first, status 8 (hub unreachable) and a retry. The stock join fell back to the old network by itself (new slot not first): new slot deleted, status 9 (lost). A router outage during the trial counts as failed attempts and ends in a rollback; the hub keeps the old credentials, so this is safe, only annoying.
- **Power cut.** The order above is the whole safety argument: before the trial record nothing has changed; the saver never removes a slot, so every state after it contains the old network; at boot a record found in flash is settled by the next sync's hook (new slot missing: record erased, item 9 re-pointed; new slot present: tested as above). `AdminV115Image.test_a_power_cut_at_any_flash_write_of_the_change_never_strands_the_mat` cuts power before every flash write of the change, reboots and settles on three networks (new works, only the old reachable, hub unreachable on the new network) and requires the old slot, an erased record and item 9 equal to the slot in use at the end, every time.
- **Report `YWFS`** (20 B, the stock type 9 binary upload like `YRKS`): `"YWFS" | 1 | status | wifi_code | dhcp_code | u32 ts of the proof | u64 tag` under the admin key. Status 1 moved, 2 proof, 3 write, 4 clock, 5 format, 6 join failed (+ code), 7 no DHCP, 8 hub unreachable, 9 lost. Sent once per outcome at the next sync, at most 3 tries; `YRKS` and `YWFS` can both be pending (`v115_send`).
- **State slot** grew from 0xD8 to 0x14C B (`wf_ts`, `wf_rts`, `wf_n`, `wf_dirty`, `wf_rep`, `wf_tries`, `wf_d0`, `wf_d1`, `wf_buf[100]`), magic `Y115`. That is 116 B less heap for every build-115 sync; the recorder harness still passes (`Recorder115`), but the sync-cost and idle-heap measurements were not repeated on a real 115.

**2. B27 done: the mat derives the proof key itself.** `K = SHA256("ot-adm1:" + mac + ":" + secret)[:16]` with `mac` the Wi-Fi MAC text in lowercase colon form (stock getter `0xE354`, item 1, normalised by the mat) and `secret` the device secret text (stock getter `0x4DD94`, item 3, at most 16 characters; the same text the stock WPP info reply gives the hub and the hub stores as `dev.secret`). SHA-256 is the stock routine (`0x1B6B8`, `0x1B710`, `0x1B734`). Hub side: `calibration.admin_key(mac, secret)`, the same formula over `normalize_mac(mac)` and `secret.strip()`. The label differs from the live key's `ot-live:`, so a leaked live key (which the hub sends over every session and which is in every capture of the UDP channel) proves nothing. Both `X-Yow-Kl` and `X-Yow-Wifi` proofs and both reports (`YRKS`, `YWFS`) use `K`. The hub still sends the live key for UDP telemetry; only the admin features moved. A shared known answer (key `a2e321e2...8a87`, header for ts 1700000000) is asserted by `AdminV115Image.test_the_wire_format_matches_the_hub_known_answer` and `tests/test_wifi_remote.py`. **What this does and does not protect:** a device that only learned the live key, or took over the hub's address, can no longer change the Bluetooth key or the Wi-Fi. Whoever holds the mat's secret (the hub, and anyone who could read it over Bluetooth in the factory state) still can, as designed.

**Where the code lives (space).** The extension and the three earlier holes were full. The two console command handlers `console_a` (`0x16EF8..0x1729C`, 932 B) and `console_b` (`0x253F8..0x25744`, 844 B) are only referenced by their entries in the console command table (`shell_closure.py --check` lists no other reference); in 115 their table entries point at the same trap stub as the other three, and the space holds the 115 code (`yow_v115_cleanup` and its helpers; 722 B of `console_b` stay free trap). `EXTRA` is unchanged (the app is 420 B below the flash limit). `HOLES_V115`, `HOLE_COMMANDS_V115`, `holes_for`, `hole_commands_for` in `constants.py`; no other variant sees them.

**Evidence and limits.** `AdminV115Image` (20 tests: success; wrong password; unknown network; association and handshake failures; no DHCP; hub unreachable after 3 syncs; fell back to the old network; in bed, pending command and failed sync; same-ssid password change; same password no-op; full table keeps the working network; no stock table; lost saver write; power cut at every write of the change and of the rollback; proof, tampered ciphertext, wrong key, missing secret, format, clock, replay; MAC spellings; `kl:` accepted under the admin key and refused under the live key), `Recorder115` (the recorder suite plus both reports signed under the admin key). The real stock saver, deleter, SHA-256, MAC and secret getters run over a simulated flash database; only the radio calls and the flash get, set and erase are simulated. **Not tested on a mat:** real join and DHCP timing, task stack depth of the stock saver and join inside the sync task, that the stored MAC and secret text equal the hub's, that `console_a` and `console_b` are truly dead on a real mat (same static argument as the first three holes), and the heap headroom with the larger slot. A change onto a network the hub cannot reach (another subnet or VLAN) is rolled back: the owner address on the mat is not changed. Recovery of a lost mat is unchanged: Bluetooth Wi-Fi setup, or the 5 s pinhole reset.

### v116: the Bluetooth join test checks the owner (B30, B31)

**What failed.** The two reported moves reached the access point and got an address, but returned `0,0,1,255,255,-1`. The third byte means *the test address lookup failed*, not *the hub was unreachable*. The two 255s mean the hub probe and association step never ran. The mat never reached the saver. A later login without a recorded result is inconclusive. Nothing here demonstrates that UDP traffic on another network will work.

**Stock 6201 trace (application VAs).** `0x2ECD0` dispatches WPP `0x0103` at `0x2ED64`; `0x2E7F0` clears a `0x188` byte config and takes the network from TLV `0x0104` at `0x2E888`. Callback `0x2EC54` runs `0x2EBE8`, then `0x53D26` emits `0x0106` and `0x53DBC` emits `0x010A` (BSSID). `0x2EC04` initializes the skipped fields. The 0106 value is `10 + n` bytes:

| Offset | Meaning |
| --- | --- |
| 0 | Radio join. `0x55F84` presets both first bytes to 1, calls `0x2C1CC`, then `0x55FB8` maps driver 11 to 2 (key error, e.g. `0xDA2C`), 12 or 17 to 3 (includes scan miss `0x2BFB2`), 13/14/15 to 4/5/6, other errors to 1. Zero at `0x55FEC` on success. Not enough evidence to diagnose a password solely from 3. |
| 1 | Network interface up (`0x55FFA` -> `0x2C5B4`): 0 success, 1 failure or skipped after a failed join. With just 0104 this uses DHCP. |
| 2 | `0x2EB48` -> `0x2EA88`: 0 lookup success, 1 lookup failed, 255 skipped. Failure at `0x2EB18` leaves the address empty and returns without trying the hub. |
| 3, 4.. | `n`, then `n` bytes. Zero or four binary network-order IPv4 bytes copied at `0x2EAEA`: the **test target**, not the lease and not ASCII. |
| 4+n | `0x31C28`: POST `action=probe` to `/once`, expecting JSON status 0. Result at `0x2EAFE`: 0 success, 2 for return 4, 1 for any other error, 255 skipped. |
| 5+n | `0x2EB4E`: optional service association. Mode 0 (0104 alone) or 2 skips with success 0. Mode 1 calls `0x3161C`, accepts status 0 or `0x205`. Failure 1, not reached 255. Build 116 also uses 3 for save not verified. |
| 6+n..9+n | Big-endian word from result + `0x48`. Stock leaves `0xFFFFFFFF` here, not an HTTP status. 116 uses a high-bit stamp for a Bluetooth move, echoed in the signed outcome. |

**Two different targets.** `0x2EA94` reads item 2 through `0x1E8D8` into a 64-byte stack buffer, ignores the read result, logs `[WPP] WS TARGET`, then splits at colon, slash or NUL. `0x1E8E8` uses the fixed default bank `0x1FFF0984` (init `0x1DF9A`), calling the record reader `0x52ECA` at `0x1E918`. WPP `0x0170` writes active items 2 and `0x1F0`; its readback `0x5308E` goes through `0x1E238`, which dereferences the active bank pointer at `0x1FFF382C`. A successful owner write does not replace the factory lookup. The separate URL builder `0x23278` and its `%s.withings.net` string are not the source of this field. The owner redirect at `0x313A8` affects the subsequent POST, not the earlier lookup. An already configured mat syncing normally does not run this Bluetooth test.

**DNS and limits.** `0x2EAD6` calls `0x3A3F4`; the network thread enters `0x3CB64` from `0x3B15E`. Numeric parsing (`0x3CB94` -> `0x3EB08`) precedes cache and DNS. Empty or overlong names fail locally. A cache miss uses UDP 53 (`0x3C580`, `0x3C6AC`); a zero primary fails at `0x3CD96`. DHCP ACK `0x3D3C2..0x3D3E8` installs up to two option 6 addresses through `0x3CB0C` into `0x1FFF4AB0` and `+4`. It writes only supplied slots. Normal teardown `0x2C75C` -> `0x2C734` -> `0x2BC44` -> `0x55DFE` zeros both through `0x3CB2C` if the resolver PCB exists, then clears cache (`0x3CDDC`). No hardwired old-network server. A missing option without teardown is different from an ACK supplying a new address.

- Scan can wait indefinitely (`0xB044`). `0x2C076..0x2C098` makes up to three join attempts per mode, stopping on 0 or 11, with a 7000 tick wait (`0xBA4E`); an alternate mode is possible. DHCP waits 15000 ticks at `0x2C6C8`.
- The one-second DNS timer (`0x5F808`, `0x5866E`, `0x3C6D8`) sends on ticks 0/1/2/4, expires at 7 without answers. With two servers it alternates on 0/1/2/3/5/7/10/13 and expires at 17. The caller waits on the completion semaphore (`0x3B174`), not another lookup timer. These are not a total join deadline. The hub allows 90 seconds for 0103.

**What the field data cannot tell us.** The default item is per-device flash, not a hostname embedded in this image. A successful earlier onboarding means its lookup succeeded then. Answers to guessed names from a LAN client do not show the mat's actual question, DNS server or answer. No trace of either original attempt is available. To distinguish an omitted server, a different destination, no answer, a negative answer and no lookup packet, use this **read-only** test on an existing capture of the mat's AP bridge, covering DHCP through the reply. Set `TRACE` to the capture file and `MAT` to the Wi-Fi address; compare both networks on pre-116 firmware. Include broadcast DHCP replies. Do not publish raw captures. No network change is needed to read them.

```sh
tshark -n -r "$TRACE" -Y "dhcp.hw.mac_addr == $MAT || (eth.addr == $MAT && (dns || arp || tcp.flags.syn == 1))" \
  -T fields -E header=y -e frame.time_relative -e dhcp.option.dhcp -e dhcp.ip.your \
  -e dhcp.option.domain_name_server -e ip.src -e ip.dst -e dns.qry.name \
  -e dns.flags.response -e dns.flags.rcode -e dns.a -e tcp.dstport
```

If there is no DNS question on a complete trace, read only the existing `[WPP] WS TARGET` line on a receive-only serial tap during a separately authorized test. That distinguishes an empty or invalid default from a valid name. Older serial logs can contain credentials; never collect or share the whole log.

**Fix.** The 116 patch at `0x2EA94` calls `owner_url_target` into the same buffer. Invalid or inconsistent owner items fail closed. An IPv4 owner now needs no DNS, but the real `/once` probe on the owner's transport and port must still pass. `0x2EBD4` now verifies the save; a fresh installation needs no old network. A move arms the same trial as the encrypted path. That path already skips the default lookup (`0x55F84` only), then tests the hub by performing an actual sync. This avoids a second nested TLS session during cleanup. The card prefers it and never automatically races an uncertain move with Bluetooth.

- The trial record `0x1F4` is 168 bytes, including room for the overwritten 108-byte slot and 16-byte IP settings when replacing the current password. It is checked before the stock save, and cleared after settlement. If the new network disappears the stock priority walk can fall back. Three failed hub syncs cause rollback, using `0x5601C` to remove the trial or `0x56144` to restore the same-name backup. A mismatched or missing signed outcome is not proof of success. No rollback can fix loss of the old AP or permanent flash failure.
- Rejected proofs and clock errors echo the offered stamp. An occupied bed, failed sync or competing command cancels a staged change (result 10). The 116 patch also suppresses key and passphrase prints at `0xDABC`, `0x2C436`, `0x2D096`, `0x2D0AC`, `0x30F16`, `0x30F40`.
- **Empty bed:** `yow_wifim_cleanup` already keeps Wi-Fi after a good empty-bed sync. State 4 at `0x1FFF4694` allows the next request/connect to reuse it. A failed standby gets a cold retry. Bluetooth and reboot release it. This is radio association, not an always-open TLS connection. See section 7 for `0x4D2E0` (540 to 120 seconds with high frequency on, otherwise 12 hours), the 1800-second sleep hold at `0x306D4`, and field intervals of about 2 minutes empty, 3 awake in bed and 30 to 33 asleep. 116 reuses the signed UDP listener (op 7, 36 bytes, empty and no pending command) to ask `0x9040` for a sync now. If UDP is blocked or the live key is absent, the normal check-in still works.
- **Do not extend standby into occupied time.** `yow_mic_block` blanks microphone energy while occupied and radio state is at least 2, plus 20 blocks (about 2.94 seconds) afterwards. Continuous in-bed Wi-Fi would therefore cost snoring coverage. The measured 108 idle free heap was 24,152 bytes, low-water 13,184, with about 10,968 consumed at sync. The 116 nudge adds no persistent socket, timer or RAM reservation over 115 (332 bytes of extension state); trial buffers total 1,500 bytes before allocator overhead. No power or RF-noise measurements are available for 116. Check stack margin, radio behavior, heap and a full night on hardware before promotion.

**Evidence.** `AdminV116Image` runs the stock join result mapper, lookup, POST URL construction and 0106 writer with simulated radio, flash, RTOS dispatch and HTTP transport. With no DNS server, a nonnumeric default and a numeric owner produce `00000100 ffff ffffffff` on 115, but 116 reaches the owner `/once` and returns the four address bytes and a trial stamp. The ACK tail, server reset and both DNS retry schedules run as stock instructions. A simulated unreachable hub restores the old network, including a same-name password after reboot. This does not identify the factory value on any particular mat.

`wsm02_yow_116.bin` SHA-256 `7063c4e1465db55578628da5a0facbc3479c04644837cd0d285c4086808f7c98`. Shipped compact recipe `wsm02_yow_116.recipe.json` SHA-256 `8054b981e591843dfc7811b5fbdc58ea2c676aa0a9c7d0829b3541e69f839b72`. Flashed on one test mat; the first encrypted Wi-Fi change on it ended with no result and is not explained (B32), so 116 is running but not validated. Use `--variant 116` with the v107 builder below; `jq -c .` compacts its generated recipe.

**B32 review of 116 (offline).** The admin key the mat derives matches the stock session hash: the stock builder at `0x3223C` formats `"%s:%s:%s"` from the MAC string (`0xE354`) and the secret (`0x4DD94`) and reads item 3, which is the same input `v115_adm_key` hashes. The emulator accepts the response bytes a real aiohttp server writes for a session reply carrying an offer, for password lengths 12, 20, 40 and 63, and the offer line sits in the first 1024 bytes. Stack cost: the 116 header scan uses 936 bytes and the cleanup with `v115_change` uses 1480 bytes; the real headroom of the sync task was not measured. Faults found by reading the code, all present in 116 and not the proven cause of the field result (build 117 fixes them, see "v117"; the move on 116 did later succeed):
- `v100_http_read_parse` scans only the first TLS read of a response. A header block cut between two reads loses its later headers, and the cut line is processed as if it were whole (a cut `X-Yow-Wifi` line becomes a FORMAT outcome). The stock TLS read returns one record per call and aiohttp normally sends a small header block in one record, so this needs an unusual split to bite.
- `v115_note` and `v112_note` replace the waiting outcome only when none is waiting or the new one is OK, while the uploader stops after 3 tries. An outcome that failed to upload 3 times therefore blocks every later outcome until the mat reboots.
- `v115_settle` in 116 deletes a slot with the stock deleter, and the stock saver and deleter write a zero-filled table when their read of item `0x126` fails.
- `wf_ts` and `rk_ts` are RAM only.
The hub side was fixed and made observable in the same change (see ARCHITECTURE.md, "Where a change stopped").

### v119: the review of 118 fixed, a decided trial keeps its outcome and stamp (B32 review, third pass)

Builds 117 and 118 were built and reviewed but never released or flashed; 119 replaces them, so they have no shipped image or recipe (pinned hashes at the time: 117 `20df370c30466702298ff828d6cde6700e239e3817395e5b9abe7ce776a2459b`, 118 `2d7244c10614493479a04b59cbe488f51530674ba8b0a651d0a9c26047dbdbde`). `wsm02_yow_119.bin` SHA-256 `161c4c772efbd9ef0ae85f8cdf8d9a039596198e9adb249d0abf136a58ea37f0`; shipped compact recipe `wsm02_yow_119.recipe.json` SHA-256 `764f94a03d951e22d19d4c65ae82c5a67bf7596f71030af8da9e1db746893658`. Built and emulator-tested, **not flashed**. All 119 code is behind `YOW_V119` (`--variant 119`); 109 to 116 stay byte-identical (pinned hashes in `test_v107.py`). It keeps every feature of 110 to 116. What 117 added and 119 keeps:

- **Header scanner.** `yow_v119_scan` in `tls_http_read.c` keeps the unfinished last line of a read (at most 255 B, one malloc block) and prepends it to the next read; the blank line ends the header block, so a body is never scanned. A line over 255 B is skipped to its end. Tests split the real hub response at every byte offset, in three reads and one byte per read.
- **Report slots.** `v112_note` and `v115_note` replace an exhausted report (3 failed uploads) with a new operation's outcome.
- **Commit and rollback on the table in memory.** No stock helper that zero-fills item `0x126` on a failed read is called. `v119_commit` reads the table once, arms the trial, changes that copy, writes it and reads it back. A failed move demotes (swaps priorities 1 and 2) instead of deleting; a replaced same-ssid secondary slot is restored byte for byte. A failed stock radio request is outcome 11 (`radio_busy`).
- **Replay stamps** in item `0x1F5` (12 B: `YAS1`, Wi-Fi stamp, re-key stamp).

What 118 changed after the 117 review (kept):

- **Bluetooth move to an already saved secondary network.** A Bluetooth move keeps the newly tested password, but when the hub cannot be reached on it, settle now restores the previous primary's priority (the other slots are renumbered as in any rollback) and the mat retries the old primary at once. A same-primary password replacement is unchanged: the tested password stays, because nothing proves the old one. Test: `test_a_bluetooth_move_to_a_saved_secondary_keeps_its_new_password_and_the_old_primary_comes_back`, plus a new path in the power-cut matrix (every flash write of every path, four network worlds).
- **Trial completion is durable (118), with its outcome and stamp kept (119).** The trial record is cleared with a verified write (`v119_clear`: write zeros, read back, one retry). When a sync decides the trial (connectivity proven, or a rollback done) the outcome code goes to `hc_fin` and the request's correlation stamp (trial record word 1, the Bluetooth top-bit stamp included) to `hc_stamp` in RAM, before the erase. The outcome is announced, with that exact stamp, only when the erase is verified or the record later reads as gone (an erase that landed but could not be read back). Until then every sync only retries the erase and never decides again: a proven change cannot become a rollback, and a rollback is not done twice. A newer request that changed `wf_ts` meanwhile does not change the stamp reported. A record that cannot be read at all keeps the trial open (result 2). Residual risk, accepted: if the erase keeps failing and the mat reboots before one succeeds, the RAM outcome is gone and the next sync decides again from the table (an unreachable hub can then still roll a proven change back, and a rollback that was already done can read as lost rather than unreachable); at that point the flash cannot be written, which no firmware logic can fix. Tests: the erase write fails or cannot be read back, for a success and for a rollback, with the newer request, and a Bluetooth trial settled after a reboot; each asserts outcome and report stamp.
- **Replay stamps: absent is not unreadable.** The stock read returns 3 for an item that does not exist and 4 or 2 for others (disassembly of `0x1E8D8` and `0x52ECA`). `v119_stamps` treats 3 (first installation) and a foreign magic as no history; any other result leaves the history unknown and `v119_stamp_save` then refuses to write, so one operation's stored time can never be replaced by a smaller one while the other field is unreadable. Test: both directions (Wi-Fi history with a re-key, re-key history with a Wi-Fi change), the item and the flash unchanged, then the operation goes through when the read works again and keeps the other field.
- **Ambiguous write.** After the trial is armed, a table write whose verification read fails is open, not failed: the commit returns success, and settle (which reads the table) reports what it finds. Only a write the stock refuses outright (and an erase of the trial that then works) is reported as a write failure at once. Settle always mirrors item 9 and the single config from the table it holds. Test: write lands, read back fails, the sync settles to the move; and the existing lossy-write test now ends in the write-failed outcome from settle.
- **Scanner lifecycle.** The carried line is released on end of stream, read error, missing connection, too-long read, allocation failure, a new connection and a new status line. 119 tracks the connection in its own state field (`hc_conn`), set when a response opens, so a connection change is seen after a complete header line and after a skipped long line, not only while a line is carried; a read starting `HTTP/` on the same connection drops the carry. After the blank line the scanner stays in body mode until a response starts with `HTTP/`. Tests: an interrupted response followed by a body line or by a good response, a connection change after a complete line and after a skipped line, a new status line on the same connection; no block is left allocated.
- **A trial left armed by 116.** A `YWF1` record (168 B) is converted in memory at settle: the fingerprint is the table slot of that name (what 116 committed), the backup moves to its place in the new layout, and the Bluetooth flag is rebuilt from 116's own convention (116 stamps a Bluetooth move with the top bit set, a hub proof time never has it), so the tested password of a Bluetooth move is kept when the hub is not reachable, exactly as for a 119 trial. The normal rules apply (hub reachable: committed and erased; hub not reachable three times: demoted or restored exactly, never deleted). It is never ignored. Tests build a real 116 image, arm a trial with it (116's Wi-Fi change, and 116's real Bluetooth saver for the same network and for a saved secondary) and let 119 settle it; a first-boot test runs 119 over flash written by 109 (Wi-Fi table, account key, calibration, presence mode, clip setting) and shows nothing is written or changed and a signed change still works.
- **Reference closure.** `test_nothing_outside_the_holes_references_them_but_the_table` now runs `shell_closure.py` against the real region set of every built variant (`holes_for` and `hole_commands_for`), `console_c` and `console_d` included, and the two empty `pass` power-cut tests are real tests.
- **Authentication of OTA offers and privileged commands (item 4 of the review): not done, and why.** The OTA offer is decoded by the stock session parser, not by the scanner this firmware owns, so a signature check needs a new hook in stock code as well as hub signing. The privileged `X-Yow-Cmd` values (reboot, ble, live and the clip commands) set `pending_cmd` inside the scanner, which lives in the extension (102 B free in 119); a check that is valid for the whole header block must run at its end, in that same code. The code is a SipHash verify, a parse of a new header and a replay window shared with the stamps, about 250 to 400 B, against 102 B free in the extension and 319 B in `console_d`. The 118 fixes use the headroom that existed (extension 514 B free in 116 to 102 B, `console_d` about 550 to 319). The review's smaller step also does not apply: the scanner only ever runs on TLS reads, so delivery is already TLS only, and reboot, ble, live and the clip commands are what the hub uses day to day, so none can be disabled by default. It stays open in `ROADMAP.md` with this measurement.
- **Header handlers and the stamp history (119).** Both admin header handlers (`X-Yow-Wifi`, `X-Yow-Kl`) return without staging anything while the replay history cannot be read; the offer comes again with the next sync, and one failed read is followed by a normal operation (tests for Wi-Fi and re-key, a permanent and a one-read failure).
- **State slot** is 0x15C B (`hc_buf`, `hc_conn`, `hc_len`, `hc_st`, `hc_fin`, `hc_stamp`); magic `Y119`. `wf_pad[0]` marks the stamps as loaded. 8 B more than 118, 16 B more than 117.
- **Space.** Extension: 9110 B used, 102 B free (118: 9186 and 26; 117: 9086 and 126; 116: 8698 and 514); the connection tag left the carried block. Holes used of size: wifi 2626/2628, spiflash 1966/1972, pressure 1620/1620, console_a 932/932, console_b 844/844, console_c 688/688, console_d 357/676. `HOLES_V119`, `HOLE_COMMANDS_V119` in `constants.py`.
- **Not measured:** stack use of the scanner and `v119_commit` on a real sync task, and real flash timing of the extra stamp and erase writes. Check on hardware before promotion.

### v121: the radio naps while Wi-Fi is kept on an empty bed

119 keeps Wi-Fi associated after a good empty-bed sync, with the radio fully awake. Measured on 119 on two mats: on an empty bed a TCP probe answered in 8 to 10 ms even after 10 s of silence, and the mat was at 95 to 101 F empty with Wi-Fi up against 78 to 84 F occupied with Wi-Fi mostly down. That power save was off is what the probe times show; that the radio causes the temperature difference is an inference. `--variant 121` is 119 plus one change: 802.11 power save (mode 2, "PM2") on the kept Wi-Fi. The mat stays associated, so bed entry still needs no join.

120 was built, reviewed and never released or flashed: it switched power save off again in `yow_wifim_connect`, which put a radio command in front of the sync of a bed entry. 121 replaces it.

**Read in the stock image** (application VAs):

- `0xC28C` sends one SDPCM ioctl to the chip: `(type, command, buffer, response pointer or 0, interface on the stack)`; type 2 sets, interface 0 is the station. It takes the ioctl mutex (handle at `0x1FFF30CC`) without a time limit, queues the packet (`0xBEF8`), waits 400 ticks (`0x190`) for the answer and gives the mutex back on every path after that wait. Only this function takes that mutex.
- `0x4D814(&buffer, direction, length, retries)` allocates an ioctl buffer. With retries 0 it tries the packet pool once and, when the pool is empty, waits one tick and returns `0x3F1`. `0x4D790`, the usual stock wrapper, passes retries -1 and never gives up. `0x4D86C` returns the buffer's data.
- No caller of `0xC28C` passes command `0x55` (get PM) or `0x56` (set PM), and the image has no power save iovar names, so stock never sets or reads the mode. The command numbers it does pass match the public `wlioctl.h` numbering (26 SSID, 20 infrastructure mode, 268 WSEC PMK, 127 RSSI).
- The connection manager task sends an ioctl right after every successful connect (RSSI, `0x1A69E` through `0x2C00C`), on a reused link too, through the same `0xC28C` with the never-giving-up allocation. On 119 the bed-entry path therefore already contains one command of this kind, before its sync.
- Every Wi-Fi release and deinit powers the chip off (`0x2BECC`, through the function table at `0x5C960`, `0xDB80`, `0xBE88`, `0x4DB06`, `0x2CEB4` "wifi_chip_disable", which drives WL_REG_ON at `0x2CE88`), so the mode returns to the power-up default after every release.
- The reset handler (`0xDE9C`) zeroes `.bss` (`0xE2A0`), which covers the state slot, at every boot.
- Inferred: the power-up default is power save off (it fits the probe times), in mode 2 the radio goes back to sleep about 200 ms after traffic (the chip's usual default, not set here), and a tick is 1 ms.

**Design** (`yow_radio_nap`, `admin_v112.h`, linked into the console holes at `0x8B7E`; its only caller is `yow_wifim_cleanup`, at `0x7FA4A`):

- **Where.** Only at the end of a sync that keeps Wi-Fi: a good sync, empty bed, no pending command, no Wi-Fi change, and no live stream running. Nothing new runs between a bed event and its sync: the request and connect functions are byte for byte those of 119, and the hooks call them the same way.
- **Once per association.** The state byte `radio_naps` is set only when the chip accepted the command. It is cleared by every sync that joined anew (a release always powers the chip off, so the next sync joins) and by every Bluetooth start. Mode 2 then stays on until the next release.
- **Kept short, not strictly bounded.** It does nothing unless `WIFIM_STATE` (`0x1FFF4694`) is 4. It first tries the ioctl mutex without waiting and skips this sync if another command holds it. It allocates with retries 0 and skips when the pool is empty. A missing reply or an error from the chip leaves Wi-Fi and the sync result as they are; the next good empty-bed sync tries again, once per sync.
- **Worst case for a bed event.** The sync it starts cannot begin until this call returns. Usually that is one command round trip. A reply that never comes costs 400 ms. There is no guaranteed limit: the sender then takes the mutex again, and the transmit queue lock after it, both without a time limit, so a command from another task that slips in between is waited for (up to 400 ms each). The signal-strength read that 119 sends before every sync takes the same two locks. An empty pool costs one tick. A chip that keeps failing repeats the cost at each empty-bed sync (about every 2 minutes).

**What power save now also covers.** Because nothing switches it off, a sync over the kept Wi-Fi (the bed-entry one included), an update download and a live stream started by such a sync run with power save on; after a new join it is off until that sync ends. The driver wakes the radio for its own traffic (inferred); what this does to the speed of those transfers is not measured.

**Space and state.** Extension 9170 B used, 42 free (119: 9110 and 102). `console_d` 496 of 676 B (119: 357). The state slot keeps 119's layout (0x15C) and magic `Y119`, so that the connect code stays the same; the reset handler clears the slot at boot, so the first start after an update is a clean one.

`wsm02_yow_121.bin` SHA-256 `3853a998dbff6f24d4f294ebf14fb99cae1059538fc787d92a4a0037b1006fc7`; shipped compact recipe `wsm02_yow_121.recipe.json` SHA-256 `387185a303d739676f37ab8b7cbe95925fa60f6f1c7d26dc28f68384ac9fb5d2`. 119 and older stay byte-identical.

**Evidence.** `AdminV121Image` runs every 119 test on the 121 image and drives the patched connection manager and Bluetooth hooks with the stock allocator, buffer accessors, ioctl sender, send queueing and semaphore wrappers running as built. Modelled: the FreeRTOS semaphore take and give and task delay, the lwIP packet pool, the driver thread and the chip behind it, the bus, the Wi-Fi manager state byte, and release, deinit and join. Covered: mode 2 once over several syncs, again after a bed entry and rejoin and after a Bluetooth start; an empty pool, no reply, an error reply and a held mutex; no command after a failed sync, in bed, on a reboot or Bluetooth command, after a Wi-Fi change or with a live stream; request and connect code equal to 119's; the boot-time clear of a 119 state slot.

**Not measured, needs hardware** (the emulator has no radio): that the chip accepts mode 2, how much the temperature drops, how long inbound packets now wait (they are held at the access point until the next beacon the mat listens to), whether that slows the bed-entry sync, whether the access point buffers them reliably (the wake op 6 and check-in op 7 are single packets; the queued command and the next regular check-in are their fallbacks), address renewal, ARP and group key rotation with power save, and the speed of an update download and a live view.

### v122: no pump at restart once the mat is set up

**Answer.** The pump that runs at every restart is not the mat's pressure control. It is the **microphone self test**: stock runs the air pump for 3 seconds as a noise source and listens to it, whatever the pressure is. Nothing limits where it ends, so every restart adds about 10 mmHg (measured: 9 to 11). `--variant 122` is 121 with one call changed: the test is skipped when stock's own records say the mat is set up and the last test is settled. **The mat therefore no longer tests its microphone at every restart**, soft or firm. It has been built and emulator tested, not flashed.

**The self test (application VAs, stock 6201).**

- The acquisition task (`0x7CC8`) asks for it at `0x7D1E` when the restart reason (`0xA8FC`) is 10 (power was lost), 19 (factory mode left), 21 (reboot command or firmware update) or 29 (test confirmation), or when the Bluetooth reconnect flag (`0x1FFF594E`) is set. Its only caller is `bl 0x9380` at `0x7D32`.
- `0x9380` takes power lock `0x4410`, starts the motor driver (`0x95E8`), records the microphone at a rate of `0x2000` (inferred 8192 Hz) through `0x22CF0` and judges 72 windows of 1024 samples in the callback `0x92D8`. The callback drives the motor at 192 of 255 during windows 24 to 47 (3 s of 9 s). Then motor off (`0x9600`), lock released, and it compares the noise step at pump start and stop with the pump noise itself. Result 0 passes.
- **It stops by time only.** It never reads the pressure sensor, and there is no ceiling.
- The result goes to database item `0x144` (`0x9248`): time, result and a retry counter, copied to `0x1FFF0D68`. A failed result arms retries: on a weekday, 12 h or more after the last test, `0x952C`/`0x9540` make the processing task restart the mat with reason 29 (`0xA17A`). A missing item counts as 3 tries. The only readers of `0x144` are these: the test calibrates nothing that later code uses.
- Inferred: it exists to check the microphone. Restarts for other reasons already skip it in stock and go straight to acquisition, so presence, heart and breathing do not depend on it.

**The other pumping: the pressure state machine** (`0x96F4`, state byte `0x1FFF0D66`, starts at 5; it gets the pressure in mmHg x 100 for every block of samples). All of it is target based and unchanged by 122.

- At boot, once: item `0xE7` ("the first pump-up after setup finished", added at `0x8028`, 90 s after the target was reached) present and no power loss: **no pumping**. After a power loss or a confirmation restart: below 40.00 mmHg pump to 40.00; above 45.00 release to 40.00 through the valve. Item absent (first start): pump to 40.00.
- Below 10.00 mmHg at any time: pump to 15.00. Above 200.00 mmHg, or a raw reading above 58000: valve pulses.
- **Daily top-up, 12:00 to 16:59 on the mat's clock** (seen at local noon), empty bed: when the stored average and the current reading are both below 30.00 mmHg (`0x9A3C`), pump to 40.00. Above 100.00, release to 40.00. On weekdays a second top-up within 12 h can pump higher and release again while recording the curve. This is the "no action when higher, up to about 40 when low" pattern in the pressure history.
- **Too long:** a pump-up to 40.00 that takes more than 300 s restarts once at full power, then stops the motor and shows the stuck state (state 8).
- The valve (`0x9688`) is opened by the releases above, by factory mode, by factory test commands over Bluetooth, and by a stock boot mode logged as "TRIPLE CLICK: EMPTYING" (`0x7A00`: valve open 180 s, then reboot). So stock can deflate a mat; a pump-up is never undone on its own below 45.00 mmHg.

**Letting air out today** (read in the code, then seen on a mat with `122`: 81.3 mmHg with the bed empty, unplugged briefly, 42.0 five minutes later). Take an empty mat at 75 mmHg that is unplugged and plugged in again (restart reason 10). Pressure control starts once the mat has a valid time (`0x7D10`), from its own clock or the hub. Then stock and 121 run the self test first (about 10 mmHg more), and the first pressure reading after it is above 45.00, so the boot check releases. It needs item `0xE7` (without it the pump only blips for one reading and nothing is released) and the stored calibration that every reading is computed from; it does not look at the time of day or at whether someone is on the mat. The valve opens for 25 ticks (inferred 25 ms) once per 2 s block of samples, until a block reads 40.00 or lower. There is no time limit, so the total time is unknown, and someone lying down meanwhile raises the reading and makes it let out more. A reboot without a power cut interrupts the release, and before 122 it also pumps again. During the release the valve is only pulsed, never held open. 122 changes one thing: the self test is skipped, so the release starts at 75 instead of about 85 and ends at the same 40.

The noon window needs the mat's clock, and on real mats it opens at **local** noon: all five top-ups seen began between 11:59 and 12:02 local time, also when the mat had been empty and below 30 mmHg for hours. The clock is the mat's own RTC corrected by the `utc` field in the hub's session reply. How the local offset gets in (the hub sends `goff`, `dst` and `ngoff`) was not found: the hour comes from the C library's `localtime` (`0x4B120`), and no stock code that sets its zone was seen.

**The hook** (`boot_v122.c`, `bl` at `0x7D32`, 40 bytes linked into `console_d` behind the recorder code, at `0x1F268`, so that no 121 function moves). It returns without the test only when both of these hold, else it calls `0x9380` exactly as stock:

1. the stored test result is settled: `0x952C` returns 0. It only reads the retry counter at `0x1FFF0D68`;
2. item `0xE7` exists (the first pump-up after setup finished), asked as stock asks at `0x975E`: `0x5308E(0xE7, 0, 0)`.

**Settled is not the same as passed.** The counter is 0 after a pass and also after a failure whose retries are used up (`0x9248`: a new failure sets 2, the same failure again counts down). It is 3 while there is no result at all. So a first start (by inference also a factory reset, which erases the records), a failure awaiting confirmation and an unreadable record run the test.

**Both inputs are ready, and the hook adds no new way to block.** `main` calls `0x94F4`, which loads the counter from item `0x144`, at `0x77AA` on every path, before it creates the acquisition task (`0x7BE0`, called at `0x7A3E`). The database is in use before that (`0x7712`, `0x777E`, `0x7792`), and the acquisition task itself reads it at `0x7D10`, just before the gate. The counter is a plain RAM read. The lookup takes the database mutex, which stock takes without a time limit (`0x1EF00`); the acquisition task has just done the same lookup at `0x7D10`, and the hook holds no other lock.

**Nothing later depends on the test.** It gives back what it takes: its buffer (`0x49D10`, freed at `0x49D20`), power lock `0x4410`, the motor driver (`0x9600`) and the microphone (`0xF9EC`, `0xF8F8`). The microphone callback's task notification carries no bits. The only other thing it leaves is item `0x144`, which nothing else reads. The acquisition task then sets up what it uses itself: `0x9628` at `0x7D42` (valve, motor driver, pressure ADC), `0x4DFD2` at `0x7D90` (pressure stream), its power lock at `0x7D96`, and the microphone at `0x7DA4` (`0xF794`) and `0x7DB0` (`0xF99C`). Stock already starts them without a test after restarts for other reasons.

**What stays as before.** The pressure state machine above is untouched: below 10 mmHg it pumps to 15, after a power cut it brings the mat to 40 from either side, and in the noon window it tops a mat below 30 up to 40.

**What changes besides the pump.**

- A mat that is soft after a restart no longer gets the 3 s of air on top: it waits for the rules above (for a mat between 10 and 30 mmHg after an ordinary restart, the noon window).
- A broken pump or microphone is no longer noticed at restart. After a settled result the test does not run again until that record is gone.
- **Going back to 121 or 119** brings the test back at every restart, the restart that installs them included: about 10 mmHg each time. Nothing stored by 122 differs.
- A mat that is already too hard is not softened by 122. Stock releases air by itself only after a power cut (above 45.00, down to 40.00), in the daily window on an empty bed (above 100.00) and above 200.00.

**Space.** Extension unchanged (42 B free). `console_d` 536 of 676 B (140 free); the other regions as in 121.

`wsm02_yow_122.bin` SHA-256 `5aeb0378e42e26f4bdbab8f075df31865191221212de9b9ee8ffce962b0a2f90`; shipped compact recipe `wsm02_yow_122.recipe.json` SHA-256 `df54248364c00c1db32227d0fac3bf07845da9ba78858a9ab00f7c6a2f3931bc`. 121 and older stay byte-identical.

**Evidence.** `BootSelftest122` in `test_v107.py` runs the stock code from the gate at `0x7D1E` to the start of the pressure and microphone streams (`0x7DB4`) on the 121 and 122 images side by side, with the stock motor, valve, ADC and microphone drivers on peripherals modelled as plain memory, and then the pressure state machine. After a skip and after a passed test the following steps make the same driver calls and the same register reads and writes, and leave the same static RAM. Replaced: RTOS calls, heap, database, clock and logging; the mat's air (10 mmHg per test, 0.5 per block pumped or released) and the microphone samples are models. `AdminV122Image`, `Recorder122` and `RecorderImage122` repeat every 121 test on the 122 image, and one test checks that 122 differs from 121 only in the hook, the new code and the version and checksum words.

**Only hardware can show:** that the pressure sensor and the microphone start cleanly without the 9 s of the test before them, that `0x144` and `0xE7` are present on the mats in the field (if one is missing, the mat pumps as before), and that the pressure history stays flat across a restart.

### v123: a snoring clip starts while the snoring is happening

`--variant 123` is 122 with a new start rule and recording level for snoring clips (bug B9). Emulator tested; ran on one mat.

**Why a clip started late.** The stock detector `0x45F00` (context `0x1FFF2590`; arguments: one microphone block level, heart rate x10) runs in the processing task, once per block level (about 147 ms). Every 13th level (about 1.9 s) its forest (`0x59112`) rates the last 203 levels (about 30 s) from 0 to 1024. `0x46080` stores that value, `0x46084` adds it to a ring of 90 at `0x1FFF2734`, `0x46094` advances the slot number at `0x1FFF27E8`. The snoring flag `0x1FFF2730` (`0x460D8`) is a vote over all 90, about 3 minutes: it switches on only when the running sum of `value - 512` over them, oldest first, never drops below zero, switches off by the mirror rule, and then holds for 89 evaluations. So it rises about 3 minutes after snoring starts. The report hides this: the minute record code at `0x30912` to `0x30934` writes the flag into the record **3 minutes before** the newest one. Each of the three real clips started 3 minutes and some seconds after its first flagged minute began, which is the flag's own rising edge.

**The start rule** (`clip.c`, `clip_snoring_now`): a clip starts when the newest **24 evaluations in a row** (about 45 s) are 512 (50 %) or more, checked once per new evaluation in the microphone block hook. The flag is not read.

- The hook only reads the ring and the slot number. The value is written before the slot moves and both are single halfwords, so the task reading them needs no lock. No new hook, no blocking, the detector and its task are unchanged. It writes one value every 13 block levels on every path, and its 30 s window slides without restarting.
- **Why 24.** Stored detail data of two mats (13 nights, 5,317 in-bed minutes, one live value per minute): in the minutes the report flags as snoring (21 with samples) 81 % of values are 512 or more; in all other minutes 1.76 %, 4 to 18 a night on every night, half of them with a snoring intensity of 0, and after such a value the next minute's is high again only about 9 % of the time. From these two figures, assuming exponential lengths, lone highs last about 24 s on average and come about 18 times in a 400 minute night. A run of 5.7 s (4 in a row) would then start about 14 clips of noise a night, using all 6 before any snoring; 45 s about 2.7; 60 s about 1.5. These are estimates from one sample a minute. The snoring episodes recorded so far lasted 3 minutes or more, so a clip still starts inside them.
- One value below 512 starts the count again. How often that happens inside real snoring is not known (one value a minute cannot show it).
- It is a level, not an edge: a start that a gate refuses (Wi-Fi up, microphone blanked, gap, too little free memory in total) is tried again at each new evaluation while the values stay high and is dropped when one falls.
- When there is enough memory in total but the allocator still returns nothing, the attempt counts as the last one: the next comes after the 10 minute gap, not 1.9 s later. It does not use up one of the 6 clips, and a night count that had expired stays reset.
- The ring is the detector's own, so the 24 estimates may include ones from just before getting into bed or switching clips on. The recording holds the sound from the start of the clip only.
- A continuing episode gets its next clip after the 10 minute gap, as soon as the newest 24 values are high: an 18 minute one gets at most 2, and only about an hour of nearly unbroken snoring uses all 6.
- Snoring rated high for less than about 45 s gets no clip. Between that and about a minute and a half it can get a clip without a flagged minute in the report.
- All other gates are as before.

**The recording level** is chosen at the start of each clip from the loudest of the 203 block levels (mean of the absolute 24-bit samples, at most 65,535): right shift 2 below 16,383, 3 below 32,767, 4 below 65,535, and 5 (as in 110 to 122) when a level is at the 65,535 limit. That leaves room for peaks of 8 times the loudest block; anything louder saturates and does not wrap. The shift travels in header byte 6, which the hub already stores, so the hub needs no change. Raw levels of two clips compare as `peak << shift`.

**Steady background noise, such as a noise machine (stock detector in the emulator, and 28 nights of two mats in one room).**

- It cannot be rated as snoring. Fed steady block levels from 700 to 20,000 with 15 % jitter, the detector never went above 223 of 1,024. In the room, one mat flagged 11 episodes with a noise machine running; the other mat hears the same machine and flagged none of them. With the machine running and a side empty, 0 of 102 and 8 of 722 ratings were 512 or more, against 1.1 % and 1.8 % with it off.
- It can hide quiet snoring. The detector weighs a swell against the background: a made-up swell every 4.3 s was rated 512 or more from about 16 to 20 times the background, at every background tried (400: 9,000; 800: 15,000; 1,500: 30,000). Take the scaling from this, not the number: it depends on the shape of the swell, and swells in clips from flagged minutes measured 2 to 11 times. Switching the machine off in the middle of a night lowered the quietest minutes' `mic_rms` from about 290 to 205 on one mat and from 620 to 290 on the other. Loud snoring is far above that (one night: median 13,592 in flagged minutes against 302).
- What the clips hold: above 200 Hz only steady hiss (loudest moment 1.1 to 1.5 times the median, one clip of 6 with a knock aside). All 6 clips taken in or right after flagged minutes hold one swell of 0.3 to 1 s between 40 and 130 Hz; the two quiet clips outside flagged minutes hold none. One swell in 4 s fits a breathing rhythm but does not prove it: a single one can also be a bump. With the noise removed (0.13.5) snoring can be heard in clips from flagged minutes. Constant lines at 54.9 and 119.4 Hz are motor or mains hum.
- What came of it: 16 s clips at an eighth of the microphone rate (see "v129"), and playback with the steady noise turned down ([ARCHITECTURE.md](ARCHITECTURE.md), "Listening to a clip").

**Cost and space.** A microphone block without a clip takes 16 instructions with clips off and 37 when a new quiet evaluation arrives (122: 22); while the values are high each new evaluation reads up to 24 of them. Starting adds one pass over 203 halfwords. Static RAM none: state byte 188 now holds the last slot number seen. Extension 42 B free; holes free: wifi 2, spiflash 2, pressure 2, console_a 4, console_b 14, console_c 0, console_d 0. **The holes are full**: the next recorder change has to free space first.

`wsm02_yow_123.bin` SHA-256 `83b2849593f1fc9d83081b0053e6030c105da6017983349a2b8b69bc0521d494`; shipped compact recipe `wsm02_yow_123.recipe.json` SHA-256 `3ddee86f34c76b7328cf89f13da1744f09f2b0d2315ddc0f472475d66ada7798`. 122 and older stay byte-identical.

**Evidence.** `Recorder123` in `test_v107.py` repeats the 122 recorder tests and adds the trigger's own. One runs the stock detector on a synthetic sound until it rates it above 50 %, carries its buffers into the recorder's machine and sees the clip start 23 evaluations (about 44 s) later, about a minute after the sound began. `AdminV123Image`, `BootSelftest123` and `RecorderImage123` repeat the other 122 tests on the 123 image.

**Only a real night can show:** that real snoring gives 24 high evaluations in a row (the flag's vote tolerates a flickering value, this rule does not), how often other sounds do, whether the clip holds snoring, and whether the chosen level is loud enough.

### v124: someone on the edge of the mat stays in bed

`--variant 124` is 123 with one more condition in the presence exit (bug B38). Emulator tested; ran on one mat.

**Why the stay ended.** Since `111` a stay ends when less than a quarter of the lying weight (at least 4 mmHg) is left for 24 to 32 s. Seen once: a sleeper lay awake on the outer edge: 34.8 mmHg against 66.3 before and about 30 empty.

**What tells the edge from an empty mat** is the stock heartbeat score `p_forest` (`presence_forest_proba` in the detail record, 0 to 1024, one stored value a minute):

| Mat | Minutes | Score |
|---|---|---|
| Empty, partner not in bed (both mats) | 14,468 | 95 % at most 2, 99 % at most 43 |
| Empty, partner in bed | 744 | 75 % at most 34, 95 % at most 181, highest 181 |
| Sleeper on the edge (about 1.5 mmHg over empty) | 14 | 61 to 313 |
| Sleeper on the edge, awake (3 to 5 mmHg over empty) | 31 | 70 to 341, 147 to 151 for 18 minutes without a break; 0 a minute after getting up |

After the stored real exits the score fell under 50 within one to three minutes: 6 with the bed then empty, 11 with the partner still in it.

**A partner cannot be told from someone on the edge.** In 173 of 940 partner-only minutes the empty mat read 50 or more, and no stored signal (movement, breathing, frequency, pressure change) separates those from the edge minutes. A first version ended the hold after 5 minutes without a score above 200; the record of such a stretch showed that this would have called the sleeper away too, so it was dropped.

**The rule** (`presence_v111.h`, `yow_v111_stay_tick`). Under the weight limit the stay is held while the score is 50 or more, for at most an hour since the last score above 200, the same limit as for someone propped up with weight on the mat. A score under 50 lets the older 24 to 32 s count run. Above the weight limit everything is as in 123, except that the one hour hold is 1,792 ticks instead of 1,800 (less code).

**Limits.** (1) With the partner still in bed an exit can come late: it needs 24 to 32 s in a row under 50, which every stored exit reached within three minutes, but a partner close to the empty mat can hold it until they move or leave (`Anyone in bed` is right all along). (2) The edge evidence is two episodes on one mat. (3) Getting in and lying down on the edge at once is still reported late, because the entry needs a score of 580. (4) The stock "presence fell" exit does not act during a hold.

**Space.** `yow_v111_stay_end` and `yow_v111_no_pulse` moved from the holes into the hook's own file (`V124_HOOK_FILE`). Extension 54 B free (tests keep at least 16). Holes free: wifi 2, spiflash 2, pressure 2, console_a 4, console_b 0, console_c 0, console_d 40 (its last 40 B are reserved for the restart hook of 122, `BOOT_TEST_RESERVE`).

`wsm02_yow_124.bin` SHA-256 `0a29157831303f77a4f0fb5817b1a3a9163592652ef381219f0216e8dc02e937`; shipped compact recipe `wsm02_yow_124.recipe.json` SHA-256 `a03605b8c2ff316844740f644dfc0025e1854e90860d9f699e6aef3698769d1b`. 123 and older stay byte-identical.

**Evidence.** `PresenceExit124` and `PresenceImage124` play the stored scores through the rule and the real image, next to the 111 rule as a control. The other `124` classes repeat every 123 test on the new image.

### v125: live presence signals and a partner rule set by calibration

`--variant 125` is 124 plus what the bed calibration needs (bugs B36 and B39). With no calibration its presence decisions are 124's.

**Live frame version 2.** The two stock signals that best tell a sleeper from a partner felt through the mattress used to arrive only with the 6-hourly detail upload, one value a minute. They sit in the presence context next to the ones the frame already had, change every 2 s, and are now streamed: movement (`pft_mvt_dsp`, context `+0x2E0`) in place of the weight difference, which the hub computes itself, and the heartbeat peak (`pft_hr_buffer_max`, `+0x2C0`) in place of the microphone level, which is blank in bed anyway. The empty level uses the low half of its field; the high half echoes the limits below. Size and signature are unchanged. Highest stored values in 27,000 minutes: movement 12,536, peak 25,580.

**Partner rule** (`presence_v111.h`, `yow_v125_partner`), limits set by the hub (`OP_SET_CALIB`, packet bytes 20 and 21 plus `dp_enter_min` up to 30 mmHg), off when they are 0:

| | Means "only the partner" | Then |
|---|---|---|
| Out of bed | less weight over the empty level than the entry limit | nobody gets in on this side |
| In bed | less weight than the weight limit, and heartbeat peak / movement at or above the ratio | the score counts as 0 and the weight hold is off, so the normal 24 to 32 s exit count runs |

Getting in goes by weight alone, because a partner who turns over looks like a sleeper for minutes. All weights are fixed by the calibration: a learned one followed the partner's weight down and hid the exit. The rule waits until the mat has been empty for 8.5 minutes in a row since it started (score under 50, no jump in the weight; `V125_REF_SEEN`): a mat that restarts with someone on it learns their weight as empty, and would otherwise never report them. While the rule works, a jump as big as the entry limit is taken for a new empty level after 8.5 minutes without a heartbeat instead of 1.

**Replay of stored minutes** (both mats, 8,497 minutes with detail records, weight limit 10 to 14 mmHg, ratio 0.75 to 1.25, entry limit 12 to 15 mmHg all give the same picture):

| Stretch | 124 | 125 with limits |
|---|---|---|
| Sleeper out, partner close (38 min) | in bed throughout | out in 37 to 38 |
| Only the partner in bed (65 min) | in bed throughout | out in 65 |
| On the edge, propped up | in bed | in bed |
| A 4 minute trip, partner moving a lot | missed | missed |
| A night with less lying weight on it than the entry limit | in bed | not reported for 256 min |

The last line is why the limits belong to one bed and one placement of the mat: the hub switches the rule off when the lying weight changes or when a mat reports nobody while it feels a heartbeat that is not the partner's ([ARCHITECTURE.md](ARCHITECTURE.md)).

**Settings record.** Same 36 bytes; the word older builds write as 0 holds the two limits. It now counts as saved (frame flag `0x10` off) only after the flash took it, and settings that arrive during a write are written next. An older build would clamp an entry limit above 8 mmHg to 8 and use it as its plain entry limit, so the hub clears the limits before it offers one.

**Space.** Two more console-only regions, `console_e` (`update`, 584 B) and `console_f` (`reset_ctx`, 528 B), found with the same closure analysis. The settings code (`calib_nv.h`) and the two functions 124 had moved out are linked into the regions. Extension 290 B free, regions about 300 B free.

`wsm02_yow_125.bin` SHA-256 `56cb8ac6a8baa3edc13f7827d2a41145b82d738797780e4de2e746b369bb40a3`; shipped compact recipe `wsm02_yow_125.recipe.json` SHA-256 `8790d8402dbd6744831288efab95cf2a4c9d1e26bca9a1e69da611c836ce93a3`. 124 and older stay byte-identical.

**Evidence.** `PresenceExit125` and `PresenceImage125` run every 124 test on the new code and play the stored minutes above through the rule and the real image; the other `125` classes repeat every 124 test on the new image. Independent review found faults in the first versions of the rule (a sleeper never reported after a restart, a rolled-over sleeper called away, an exit without the count); each has a test. The hub's Python copy of the presence step, which judges a calibration, is compared with this source tick by tick when either changes.

### v126: the mat's own refill is nobody

`--variant 126` is 125 plus one rule (`pump_v126.h`, bug B41). A mat on 125 reported someone in an empty bed 11 s after its daily refill began. The new air (28.6 to 39.3 mmHg) passes the entry limit, and the presence score went over the entry level for a moment, most likely from the noise of the pump. The air then held the stay as weight without a heartbeat for an hour.

**What stock offers.** Its pressure control (`0x96F4`) keeps its state in `0x1FFF0D66` (written by the acquisition task at `0x7FD2`) and the start of the last daily run, in seconds, in `0x1FFF2DB4` (written at `0x9A52`, only on the way from idle to pumping, with the clock of `0x553E0`). In the daily run the state is 3 pumping, 9 waiting, 4 letting air out. Stock starts a run on an empty bed only, ends the refill at 40.00 mmHg, and stops when its own, slower presence sees someone. The other states also run with someone on the mat and are left alone.

**The rule.**
- Out of bed, for 5 minutes from the start of a run, nobody gets in while the state is 3, 9 or 4, or while the raw pressure is under 44 mmHg (the refill cannot leave more than 40). A sleeper takes the mat over that and is reported as fast as before. The 5 minutes are counted once (`pump_ticks`), so a leaking mat whose run starts again and again cannot extend them. A stock presence that appears meanwhile is kept and counts when the time is over.
- While the pump runs, the empty level (`idle_ref`, in bed `stay_ref` once the weight counts as gone) follows the air, by 1.04 mmHg a second at most. Five refills added 1.07 to 1.30 mmHg a second, so the weight of someone who gets in, out or back during the refill is never taken for air. This also ends a stay whose sleeper got up just before the refill; in 125 the new air held it for an hour.

**Cost.** A sleeper so light that the mat stays under 44 mmHg is reported up to 5 minutes late, only after a refill, which happens at most once around noon and only below 30 mmHg.

**Not covered.** A run to 150 mmHg (stock can do one on weekdays; none in the pressure history of two mats) that stock breaks off half way because it takes the pump for someone itself. That enters as in 125.

`wsm02_yow_126.bin` SHA-256 `8db6eab79ac3d1b2c011de445665db45f70926e954c1e409d2829f61f54df91c`; shipped compact recipe `wsm02_yow_126.recipe.json` SHA-256 `4d6645a93eb3f8a499f38e7c2f7be6c7e9d0c8a16d85420a3c471cec0ac081b4`. Extension 122 B free, regions as in 125. 125 and older stay byte-identical.

**Evidence.** 1,551 tests. `PresenceExit126` runs every 125 test on the new code, then refills at the mat's own 125 calls a second: starts at 22.0 and 28.6 mmHg, pump rates 1.07 and 1.30, sleepers arriving, returning and leaving before, during and after it, a leaking mat, a shaking pump, and a random walk that must equal 125 call by call whenever no run is recent. `Refill126` lets stock's own pressure control of the real image do the refill: 125 reports a person, 126 does not. Independent review in four rounds; its first two found ways to hide a sleeper on a leaking or calibrated mat, which is why the time limit is stock's own and the level follows so slowly. Only a mat can show how long the real noise echoes in the score.

### v127: a stay that never ends (B42)

**Answer first.** After the false entry of B41 a mat on `125` believed in a person for almost 11 hours, until it was restarted. The limit that should end such a stay after 60 minutes (`V124_PARTIAL_MAX`) counts from the last score above 200, and the empty mat scored 218 nearly every minute. `126` has the same limit and only prevents the false entry. `--variant 127` is 126 with a limit that holds.

**Why 218.** The stock step keeps two learned pressure levels, "empty" and "someone" (`cluster1` and `cluster2` in the PRESENCE record), and clears them every day at 11:59, just before the refill. One mat, 0.01 mmHg:

| Day | Levels before noon | First minutes after | Score afterwards |
|---|---|---|---|
| Two normal afternoons | 2313 and 5672, 2568 and 5575 | both on the full mat, 114 apart at most and 1 apart within minutes | above 43 in 12 single minutes on one and 1 on the other, at most 228 |
| After the false entry | 2894 and 6688 | 3355 and 3934, the lower one frozen from the refill on, `mem_index` 1 instead of 0 | above 200 in 253 of 289 minutes (248 times exactly 218); eight single minutes of 666 to 786 in the first three hours |

So a level from the middle of the refill was stored as "empty", and the full mat then looked like someone. `mem_index` moves on when presence changes, so the false entry itself probably caused it (inferred). Whether the pump alone can do it is open: the first refill on `126` shows it, because there no entry happens.

**What a real sleeper scores.** 5,468 stored minutes in bed on two mats (without the first 2 and last 3 minutes of each stay): 5,432 above 320, 33 from 241 to 320, none from 201 to 240, 3 at 200 or less, never two such minutes in a row. Lying on the outer edge, in minutes the hub showed as away at the time, sleepers did score 205 (four of 14 minutes once); the longest run there without a score above 240 was 22 minutes. On its other empty afternoons that week the left mat never scored above 228. These are one value a minute; the rule works on one every 2 s.

**The rule of `127`** (`yow_presence_hook`, `YOW_V127`). In bed the hook counts every tick since the last score above 240 (`V127_CLEAR`), whatever the weight, the empty level or the partner rule say. When 1,792 ticks (59.7 min) are full, nothing holds the stay any more and a score up to 240 counts as 0, so the normal exit counters end it within a minute. Until then `127` takes every decision of `126`: all other limits are untouched. That false stay would have ended an hour after its last high minute, instead of never. The price: someone who lies in bed for a full hour without one score above 240 is reported away and has to be found anew; no stored minute comes near that.

State: `partial_hi` and `partial_cnt` hold both counts, the hour in the low 12 bits, the ticks that speak against "asleep" in the top 4. Lowering what counts as alive in the older limits instead was tried first and is wrong: the scores of 201 to 240 also teach the mat the smaller weight of someone who moved to the edge, and without that a quiet moment there ended the stay after 40 s (found by the review).

`wsm02_yow_127.bin` SHA-256 `220728abea936904c0b2a5e29fb7a308a80e9c5e1ba181a4241dcfd9d44a7a5d`; shipped compact recipe `wsm02_yow_127.recipe.json` SHA-256 `d5d70ddb6a32434f1fa60a2b4a1d39ac43d2d71ec7de8a69a2b3f03c65b178b2`. Extension 38 B free. 126 and older stay byte-identical.

**Evidence.** 1,760 tests. `PresenceExit127` runs every 126 test on the new code and plays that afternoon; compares 126 and 127 tick by tick over more than 200,000 random ticks (any weight, every limit value of the score, stock presence, partner rule on and off, "asleep" reports) up to the end of the hour; and closes the ways round the hour (no empty level known, the partner felt 11 of 12 ticks). `PresenceImage127` does the same exit on the real image. 9,021 stored minutes of both mats give the same decisions on both builds. Independent review in three rounds.

**How to see it from outside.** Asleep and awake pushes (types 76 and 77) while the hub has nobody in bed, and a live frame that says `in_bed` at the empty pressure. A restart of the mat with the bed empty clears it.

### v128: air left in an empty mat is nobody, and an hour is an hour (B34, B43)

**Answer first.** A mat on `126` said "in bed" for 30 minutes after its sleeper had got up. Its live frame read `in_bed` with a heartbeat score of 0 and 5.6 mmHg over the empty level of the evening. `--variant 128` is 127 with three changes: little weight stops holding a stay after 3 minutes without any heartbeat, the hour of 127 lasts an hour, and the refill rule of 126 runs at the pace of the pump.

**Why it was held.** Weight above max(4 mmHg, a quarter of the lying weight) holds a stay without any score. The lying weight follows someone who gets up slowly (it falls fast while a score above 200 shows), so the limit ends near 4 mmHg (inferred, the value is not in the frame). An empty mat can keep more than that after a night: 4.4 to 12.5 mmHg over the evening level on 6 of 23 mornings.

**What a sleeper with little weight scores.** All stored minutes with 4 to 16 mmHg and a stay: none under 50, except the minute of the exit itself. A stretch that looked like one (score 0) was an empty bed: the other mat stood at its empty level too. On the outer edge the scores were 61 to 341. This is about 250 minutes, one value each, so the rule asks for much more than one quiet moment.

**The rule** (`yow_v111_stay_tick`, `YOW_V128`). Weight under 16 mmHg (`V128_AIR`) stops holding a stay after 161 to 200 ticks **in a row** with a score under 50; then the normal exit count of 12 to 22 ticks runs. One tick at 50 or more starts it over, whoever the mat puts that beat down to (a beat classified as the partner's counts too), and so does a tick with 16 mmHg or more. Heavier weight keeps the full hour, for someone sitting up or propped up. State: the top 4 bits of `partial_hi` go on past the 8 that block "asleep", one step every 32 ticks of the hour count.

**The hour.** `V127_HOUR` is 3,584 ticks (59.7 min); on `127` it is 1,792 (29.9 min), while the longest stretch without a clear score on the edge was 22 minutes. The price: with a partner felt on the empty side and no calibration, that side can now read "in bed" for up to an hour instead of half (`Anyone in bed` is right all along). The calibration's partner rule is the cure.

**The refill.** At 250 calls a second the level of `126` rose 2.08 mmHg a second, faster than the pump (1.07 to 1.30), and could take part of a sleeper for air: someone settling in with 16.5 mmHg over 8 s, on a calibrated bed, was never reported. `128` follows in five of twelve calls (1.04). The time limit of that rule stays 151 ticks, now known to be 2.5 minutes and not 5: a refill takes about 12 s, and longer would hide a light sleeper longer. A run to 150 mmHg takes about 4 minutes and is covered only that long.

`wsm02_yow_128.bin` SHA-256 `31593224258c5cfe519dde706f4c2c02bb2d0fca1f6ce2463a76f7096f81583d`; shipped compact recipe `wsm02_yow_128.recipe.json` SHA-256 `3b36b55aa65a60007d4d68fb93de6e012d5dec873d4916be830b4d947d471f5d`. Extension 18 B free. 127 and older stay byte-identical.

**Evidence.** 1,981 tests. `PresenceExit128` runs every 127 test on the new code and adds: air of 4 to 16 mmHg after a slow exit, a morning on the edge with up to 59 silent seconds in every minute, a beat of 50 every 160 ticks for hours, beats put down to the partner, and 127 next to 128 over random input, where they may part only after more than 161 silent ticks counted by the test itself. With any one of the three protections taken out, tests fail. 9,620 stored minutes of both mats: one differs, a real exit with 7 mmHg left. The hub's copy agrees tick by tick over 790,000 ticks. Independent review in five rounds; it found the partner gap and the refill.

### v129: snoring clips of 16 seconds

**Answer first.** `--variant 129` is 128 with one change in the recorder: eight microphone samples are averaged into one instead of two. The same memory holds 16.5 s instead of 4.1 s, about four breaths instead of one. Built, emulator tested and reviewed; on no mat yet. It needs OpenThings 0.13.5: an older hub does not know the sample rate and drops the clip (the mat still gets status 0).

**Why.** A 4 s clip holds one low swell, and one swell can be a snore or a bump. A rhythm tells them apart. (With the noise removed snoring can be heard in 4 s clips, but they are too short to judge.) Above 200 Hz the clips held nothing but hiss (see "Steady background noise" under v123), so the upper part of the recording was memory spent on noise.

**How** (`clip.c`, `YOW_V129`). `yow_clip_encode_part` takes one microphone block of 1,200 samples, adds up eight at a time at their full 24 bits, shifts once by `shift + 3` with saturation and writes 150 samples in 75 bytes, an eighth of a wire block. The header says 1019 Hz. Block size, blocks per clip, memory, reserve, gates, start rule, choice of the shift and upload are those of 128. A clip that is cut short loses at most its last 1.2 s. The mean of eight has its zeros at multiples of 1,019 Hz, exactly where sound would fold onto the snoring; 130 Hz beside them it is still 17 dB down. A snore at 130 Hz loses 0.2 dB, at 400 Hz 2.3 dB. Higher sound is not gone but weakened and folded down (600 Hz arrives as 419 Hz at about half its strength), so speech keeps its melody and loses most of what makes it understandable. It is still bedroom audio and is treated as such.

**Cost and space.** A microphone block takes 13,632 instructions while recording (128: 30,922) and as many as before without a clip. The new code is 178 B smaller; free now: extension 18 B, holes 340 B, of which 326 in one piece (console_f). Stack 76 B, no static RAM.

**Evidence.** 2,132 tests. `Recorder129` repeats every 128 recorder test at the new rate, bit-exact against an independent encoder, stops a clip after each of the eight parts of a block, and plays a low swell every 4.3 s over hum and hiss at real levels into the detector's gate at the free memory of a mat at night: the clip holds exactly four swells at their right times in the memory of a 4.1 s clip. `RecorderImage129`, `AdminV129Image`, `PresenceImage129` and `BootSelftest129` repeat the other 128 tests on the new image; against 128 only the recorder's holes, the calls into them, version words and checksums differ. A clip made by the emulated mat is a fixture of the hub's tests. Independent review: nothing found in the firmware.

**Only a real night can show:** how often a sync cuts a clip short now that it runs four times as long, and whether several breaths in a row can be heard.

`wsm02_yow_129.bin` SHA-256 `610f675c303960472bb55ebfb856723ba08389a0d88cc12446f74831c5a6a45a`; shipped compact recipe `wsm02_yow_129.recipe.json` SHA-256 `4c7893531fb756cb3b366f0a75f7e0729e669ca28851b207e661b360aa06bb99`. 128 and older stay byte-identical.

### v130: getting up beside a partner (B36)

**Answer first.** `--variant 130` is 128 with one change: a mat that has little weight left asks whether the other side of the bed is occupied, and after a yes the partner's faint heartbeat no longer holds the stay. It is built on 128, not on 129, so that a night on it judges one thing. On two mats of one bed (Firmware Status).

**Why the mat cannot decide alone.** Since 124 a score of 50 or more holds a stay however little weight is left, for the sleeper on the edge. An empty mat next to a partner shows 100 to 300 again and again. The rule of 125 lets go only when the heartbeat peak is at least `cal_ratio` / 16 of the movement; for a faint heartbeat it seldom is. None of the 20 inputs and outputs of the vendor's presence classifier separates the two states: they overlap in every one, and the stored minutes on the edge are too few and too alike to fit a new classifier to. What does separate them on every stored night is little weight while the partner's own mat is firmly occupied.

**Why the mat asks and is not told.** Wi-Fi is down while someone is in bed (it would cost the microphone), so nothing can be pushed to the mat.

**The question** (`yow_v130_presence`, `v130_side`, `presence_v111.h`). In bed, limits set and proven (`v125_ready`), less than `cal_weight` on the mat for 10 s: event type 78 through the stock event path and a sync, from the task and the place where stock posts its own in-bed and out-of-bed events. One question per light episode; the next needs 51 s of weight first, so a sleeper who turns over again and again with no hub in reach does not fill the queue of events.

**The answer** (`X-Yow-Cmd: beside`, `yow_v130_answer`; hub: `_other_side_occupied`). Only in the reply to that very event, only over TLS, only for a question up to 45 s old: the mat needs at least 61 s until the next one, so an answer never meets another question than its own. The other mat must run 130, have limits in force, have been heard within 45 minutes, and have said "in bed" since the hub started without asking the same itself in this stay: two sleepers at their edges never call each other away. In every doubt there is no answer, and the mat decides like 128. For 41 s a score up to 400 is then the partner's, and the usual 12 to 22 quiet ticks end the stay. The weight coming back ends the answer at once.

**Known limits.** A sync that takes longer than 45 s leaves the question unanswered, and that trip is seen as late as on 128. Someone on the edge under `cal_weight` with a score up to 400 while the partner lies in bed reads like nobody and is reported out. In 6,094 stored minutes beside a firmly occupied mat this appeared once, in the minute of a real exit.

**Space.** New hole `console_g` (`0x23E4C..0x2403C`, the console's `push_button` test, 496 B, only the table entry `0x430C` leads into it), 266 B of it free; extension 50 B free, because the body of `yow_presence_get` moved out. The state slot is 0x160 bytes. A search over the whole image found about 21 KB of vendor code and text nothing can reach without a console cable, in pieces of up to 1,358 B; the largest clean ones are `0x29C98..0x2A1E6` (`vasistas`), `0x0FBB8..0x0FE30` (`iflash`), `0x21F18..0x220F8` (`wlog`) and `0x1A0D0..0x1A29C` (`boot_trace`, `calibration`). Each needs its own closure check and pinned stock bytes before use.

`wsm02_yow_130.bin` SHA-256 `c88e7a723c3be6464f1413562218bf32696317e564cdfe0a3fc5324c1da673cf`; shipped compact recipe `wsm02_yow_130.recipe.json` SHA-256 `8ada553ad07938f79fb5a8929cc9d107c655f387e652b5a407a666f3b6c78874`. 129 and older stay byte-identical.

**Evidence.** 2,363 tests. `PresenceExit130` runs every 128 test on the new code, compares 128 and 130 tick by tick over random input (without limits and with answers forced on it, and with limits but no answer: always equal), and plays trips, answers that come late, twice or never, and the known limit. `PresenceImage130` does the question and its answer on the real image. Replayed on stored nights the wrong "in bed" minutes after getting up fall from 10 to 0 with learned limits, and nobody in bed is called away who was not before. The replay has one value a minute; a real mat has to confirm it.

### v131: all stored minutes when the hub asks

**Answer first.** `--variant 131` is 130 with one change: `X-Yow-Cmd: detail` makes the mat send the full minute CSV and the debug streams in the same sync. No presence code is touched. On no mat yet (Firmware Status).

**The limit.** Stock compares the age of the last upload with 21,599 s in two places: `movw r3,#0x545F` at `0x478EC` (CSV) and `movw r2,#0x545F` at `0x4707A` (debug streams). Nothing in the mat needs the wait: every minute is in flash within a minute. The same number at `0x8DD8..0x8E1C` belongs to the vendor's settings backup and log and stays.

**The change.** Each `movw` is now a `bl` to a function (`yow_v131_limit_csv`, `yow_v131_limit_debug`, `clip.c`) that returns 0 or stock's number in the same register and keeps the others. The request (`want_detail`, a spare byte of the 130 state slot) is set by the header scanner and cleared in `yow_wifim_cleanup`, the end of every sync. Not in `yow_clip_flush`: that also runs at the start. Without a request 131 uploads like 130.

**The hub decides when** (ARCHITECTURE, Asking for the stored minutes). An empty mat syncs every 2 minutes, someone awake in bed every 3, a sleeper every 30; Wi-Fi is off in between because it disturbs the microphone.

**Space.** 184 B free in `console_g`, 50 B in the extension.

`wsm02_yow_131.bin` SHA-256 `d4e0f28e88f5465dd2166beec3c36a04a3bae3f3809e37bc83c11cee82d5a707`; shipped compact recipe `wsm02_yow_131.recipe.json` SHA-256 `11b9601dbf7c4e25d9eaa4723f8ea52ec02b2ca11eda8db0d43dcf37ff1cd790`. 130 and older stay byte-identical.

**Evidence.** `AdminV131Image` runs stock's own upload decision in the real image with and without the request, before and after the end of a sync; the tests of 130 that run a real image (presence, recorder, Wi-Fi, boot) also run on 131. The presence source is the same file without a line for 131, so its host simulation is not run twice. 2,509 tests in all.

### Signals the firmware has that the hub does not use yet

- **`afib_proba`** (per-minute CSV column only; not in the live `storewamhf` row): collected and stored since the start; shown from integration `0.5.0`. In every CSV minute of 15 stored nights (two mats, all stages) it is `0`. The 75-99 values seen before `0.9.1` were HRV quality from the live row under the wrong type table. Only asleep minutes are counted.
- **Debug streams** gated by `IE_DEBUG_MASK` (DB item `0x5B`, RAM copy `0x1FFF383C`, getter `0x1F3A0`, setter `0x1F3B8`). The session response key **`ind.stp`** sets it (key table at `0x5E07C`, struct offset `0x84`, handler `0x31EEE`); the hub sends `0` today. Streams named in the image: PRESENCE, PSG, SNORING, ASLEEP (`asleep_forest_proba`, `wokeup_forest_proba`, `score_awake/light/deep/rem`), LM, HRV (`sdann`, `sdnn`, `rmssd`/`pnn50` 1 and 5 min, `quality_score`), MOV. Bit meanings and upload formats: [FIRMWARE_DEBUG_STREAMS.md](FIRMWARE_DEBUG_STREAMS.md).
- **Live telemetry** (UDP 8446, v104) is used by the live heart view and the bed calibration. Snoring audio and a live heart/breathing view: [FIRMWARE_AUDIO_LIVE_STUDY.md](FIRMWARE_AUDIO_LIVE_STUDY.md).

Analysis helper: [firmware/tools/fwdis.py](../firmware/tools/fwdis.py) (`dis`, `xref`, `str`).

---

## 8. Reproducing & Verifying the Firmware Locally

No proprietary Withings firmware binary is distributed in this repository. To build and emulate `wsm02_yow_105.bin` from the stock `WSM02` `v6201` image (`914,360` bytes, SHA-1 `53c555358613b96a4461553b0154dd678d660055`, SHA-256 `d33481f3a0f6987c8e3f28182ccd5ecb87c6cea471e8ae21e6baf22716a413a3`), download it from Withings' firmware server, `https://cdnfw.withings.net/wsm02/wsm02_6201_ecJHuz.bin` (the URL the Withings cloud offers a mat in its session `syp` reply; public), then:

```bash
# Requires Python 3.12+, zig, capstone, pyelftools, and unicorn
export WSM02_STOCK_PATH=/path/to/wsm02_6201_stock.bin

# Build latest v105 (v104 + sleep-state push events):
python3 firmware/wsm02_v105/build.py --source "$WSM02_STOCK_PATH" --output wsm02_yow_105.bin
# Expected output SHA-256: c88f36ee021da4c59876e898d371cc28097b8aa7577ec5788ecb0a907129b603

# Run full ARM Unicorn Bootloader/ABI emulation + host simulation suite for v105 (12 tests)
python3 firmware/wsm02_v105/test_v105.py

# v106 (v105 + evidence on the sleep push events); 16 tests:
python3 firmware/wsm02_v106/build.py --source "$WSM02_STOCK_PATH" --output wsm02_yow_106.bin
# Expected output SHA-256: 62492728ca12573387983623a7fd9cedb35277e93e0adc4e140662cef875a288
python3 firmware/wsm02_v106/test_v106.py

# v107/v108/v109/v110 (v106 + trap build + idle-heap measurement + snoring clip recorder at two recording levels); 180 tests, includes the v106 suite on every image:
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 107t --output wsm02_yow_107t.bin
# Expected output SHA-256: c502a3572a1540537e381fc13ef30fb52761dea841d03f3495d4c8db660547e6
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 108 --output wsm02_yow_108.bin
# Expected output SHA-256: b8ba97796959659fc9111d5540bdfbd4e4080accb7111f76c99183c6c99a71d3
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 109 --output wsm02_yow_109.bin
# Expected output SHA-256: e9a5ebfd92807290b7e02d5ce6019c9cdcea93078691fac5822907abe46602e4
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 110 --output wsm02_yow_110.bin
# Expected output SHA-256: 124b74f6b508f4ee506554932846eaf97890f47825d9880a345ba174234b31f8
# (110 is 109 with CLIP_SHIFT 5 instead of 8: clips 8 times louder. A real 109 clip of faint snoring peaked at
# 29 of 32,768; the 5 to 7 million peaks that suggested 8 were the thump of getting into bed.)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 111 --output wsm02_yow_111.bin
# Expected output SHA-256: e7c48c2546608f5b8b79b73350b139dd16e133dca1e0ca460b2086027416bce2
# (111 is 110 with the presence exit by weight, see "v111" above; 30 B of the extension left)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 112 --output wsm02_yow_112.bin
# Expected output SHA-256: 2dbe5aab0b2469105931d7acc2fc670c6934ac26733baffd3d75744e0cc7123f
# (112 is 111 plus the Bluetooth wake op 6 and the Bluetooth key change, see "v112" above)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 113 --output wsm02_yow_113.bin
# Expected output SHA-256: afc890e1309b511da4d4c05ffacf6b24de6733fe2e29e15b3ed951b3bcac1469
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 114 --output wsm02_yow_114.bin
# Expected output SHA-256: d03a054dce89963e6d0988ad671bb99bc869a66082ce165589aaa4a30052d754
# (114 is 113 with the account-table heal, see "v114" above)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 115 --output wsm02_yow_115.bin
# Expected output SHA-256: 50cc948ea8064b53ef21ae567f3d381ead036a12c5417617a04111ac74172f8e
# (115 is 114 with the Wi-Fi change over the check-in and the device-derived proof key, see "v115" above)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 116 --output wsm02_yow_116.bin
# Expected output SHA-256: 7063c4e1465db55578628da5a0facbc3479c04644837cd0d285c4086808f7c98
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 119 --output wsm02_yow_119.bin
# Expected output SHA-256: 161c4c772efbd9ef0ae85f8cdf8d9a039596198e9adb249d0abf136a58ea37f0
# (119 is 116 with the review fixes, see "v119" above; 117 and 118 were built and reviewed but superseded before release)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 121 --output wsm02_yow_121.bin
# Expected output SHA-256: 3853a998dbff6f24d4f294ebf14fb99cae1059538fc787d92a4a0037b1006fc7
# (121 is 119 with radio power save while Wi-Fi is kept on an empty bed, see "v121" above; 120 was never released)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 122 --output wsm02_yow_122.bin
# Expected output SHA-256: 5aeb0378e42e26f4bdbab8f075df31865191221212de9b9ee8ffce962b0a2f90
# (122 is 121 without the pump at restart once the mat is set up, see "v122" above)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 123 --output wsm02_yow_123.bin
# Expected output SHA-256: 83b2849593f1fc9d83081b0053e6030c105da6017983349a2b8b69bc0521d494
# (123 is 122 with snoring clips that start while the snoring is happening, see "v123" above)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 124 --output wsm02_yow_124.bin
# (124 is 123 with someone on the edge of the mat staying in bed, see "v124" above)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 125 --output wsm02_yow_125.bin
# (125 is 124 with the presence signals in the live frame and the calibrated partner rule, see "v125" above)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 126 --output wsm02_yow_126.bin
# (126 is 125 whose own refill never counts as a person, see "v126" above)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 127 --output wsm02_yow_127.bin
# (127 is 126 whose hour without a clear heartbeat really ends a stay, see "v127" above)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 128 --output wsm02_yow_128.bin
# (128 is 127 that does not take leftover air for a sleeper, with a real hour, see "v128" above)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 130 --output wsm02_yow_130.bin
# (130 is 128 that asks whether the other side of the bed is occupied, see "v130" above)
python3 firmware/wsm02_v107/build.py --source "$WSM02_STOCK_PATH" --variant 131 --output wsm02_yow_131.bin
# (131 is 130 that sends all stored minutes when the hub asks, see "v131" above)
# (--variant v106 rebuilds the exact v106 image)
python3 firmware/wsm02_v107/test_v107.py

# v104 (authenticated UDP 8446 live calibration & NVRAM 0x1F2) and v103 remain reproducible:
python3 firmware/wsm02_v104/build.py --source "$WSM02_STOCK_PATH" --output wsm02_yow_104.bin
# Expected output SHA-256: c19a5491be32b097e7937ed3981d8e4d01bc1474cd3f16e83a8a4c1a7f4ac9b9

python3 firmware/wsm02_v103/build.py --source "$WSM02_STOCK_PATH" --output wsm02_yow_103.bin
# Expected output SHA-256: 0f44f2d89b77b9e94de4a402f324d81461382091d5367965ec907beb83fbc5a1
```

Upload the resulting `wsm02_yow_105.bin` directly inside Step 1 of the OpenThings Sleep Card Setup Wizard (or place it in `<ha_config>/openthings_firmware/wsm02_yow_105.bin`). A mat that is already set up takes it over Wi-Fi with the `openthings.stage_wifi_ota` service on its next check-in.
