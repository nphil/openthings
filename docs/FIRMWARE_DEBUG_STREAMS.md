# WSM02 Debug Streams: `IE_DEBUG_MASK`, Per-Minute Debug Records & the `/maint` Debug Upload

Static analysis of stock `v6201` (raw Cortex-M4 Thumb image, application VA base `0x4000`). Addresses are application VAs; strings are quoted from the image. Every claim is marked **verified in code** (read in the disassembly, `firmware/tools/fwdis.py`) or **inferred** (reasoned from the code but not proven). Nothing here was run on a mat or tested against a hub: no device was contacted. Companion to [FIRMWARE_RESEARCH.md](FIRMWARE_RESEARCH.md) section 7 ("Signals the firmware has that the hub does not use yet").

The v103-v105 patches ([FIRMWARE_RESEARCH.md](FIRMWARE_RESEARCH.md)) hook other addresses (`0x4D2E0`, `0x308EC`) and none of the code below. **Inferred**: a patched mat behaves the same.

## 0. Summary

- The mat already **records 7 debug records every minute, always**, whatever the mask is (verified, section 3). They sit in a 70-sector ring (about 20 h) in external flash. The mask only controls whether they are **uploaded**.
- **Recommended mask: `0x10` (decimal 16).** The session response key `ind.stp` carries it. Bit 4 is the only bit that turns the debug upload on. Bit 22 must stay clear.
- The upload is a **chunked HTTPS POST to `/maint?action=store&source=1&type=4&format=bin`** with `Content-Type: application/x-binary`, `Binary-Param: data` and the session id **only in a `Session-Id:` header** (no `sessionid=` in the URL or body). The body is plain ASCII CSV: 7 sections, each with its own header line.
- On stock timing (firmware `131` and newer also send when the hub asks, see FIRMWARE_RESEARCH, v131): at most one upload per 6 h per mat, each carrying up to 5 h 59 min of minutes (about 150 KB). The first one after enabling carries the whole ring (up to about 20 h, up to about 4 POSTs).
- **The current hub would reject this upload** with status `2555` when two mats are registered (section 6). Fix the hub before turning the mask on, otherwise the mat retries the same ~150 KB at every sync.

## 1. The mask: storage, setter, getter

| Item | Value | Status |
| :--- | :--- | :--- |
| DB item | `0x5B` = `IE_DEBUG_MASK` (u32, persistent in DbLib flash) | verified |
| RAM copy | `0x1FFF383C`; loaded lazily from DB item `0x5B` on the first getter call (`0x1F380`, init flag `0x1FFF5B6C`) | verified |
| Getter | `0x1F3A0(&out)` | verified |
| Setter | `0x1F3B8(value)`: returns without any write when the value equals the current one; otherwise writes DB item `0x5B` (`0x1E500`), updates the RAM copy and logs `[DBG_MASK] Change IE_DEBUG_MASK to %x` | verified |
| Callers of the setter | `0x31EEE` (session response, `ind.stp`), `0x2D95A` (a WPP/BLE command), `0x1F4FA` (console `debug_mask get|set`, handler `0x1F4BA`) | verified |
| Direct reads of the RAM copy | only the getter, setter, raw-data gate `0x1F404` and the console handler | verified |
| Getter callers | `0x8EE4`, `0xA7A6`, `0x1A8AC`, `0x2D5E4`, `0x2DD32`, `0x4700A`, `0x478D8`, `0x1F4CE`, plus the session handler tests the new value at `0x31EF2` | verified |

Consequences:

- **No reboot is needed**: the RAM copy changes immediately and all consumers read it on use (verified).
- **The mask persists across reboots** until changed (DB write, verified).
- **Session handler (`0x31EEE`)**: calls `0x1F3B8(ind_struct[+0x84])` on **every** session response, unconditionally (verified). The struct is parsed from `ind`; a missing `stp` key leaves the field at its initial value, which is **inferred** to be 0. So the hub must send `stp` in every session response while a mask is wanted, and sending `0` (or nothing) is the revert path.
- On the same response the handler also logs `[WS] Raw data enabled` (bit 4 set, calls `0x54E00` = raw-data module on) or `[WS] Raw data disabled` (bit 4 clear, `0x54E06`). The module flag only toggles a byte in the raw-data context (`0x1FFF38F4+0xCAC`) and mirrors the state into the backup RAM at `0x1FFF0000` (`0x240D0`); it erases nothing (verified).
- Other `ind` fields applied by the same handler (struct offsets): `+0x0C` time constant (DB `4`), `+0x80` temp unit (DB `0x44`), `+0x84` debug mask, `+0x8C` mic mute (DB `0xF4`, log `[WS] Change mic_mute to %d`), `+0x8D` sensitive presence (DB `0x117`), `+0x8E` apnea (DB `0x134`), `+0x8F` high-frequency sync (DB `0x18E`), `+0x90` live zero-crossing rate (DB `0x18F`, no reader; the hub does not send `livezcr`) (verified).

## 2. Mask bits (every bit the firmware tests)

All other bits (2, 3, 5-15, 24-31) have **no consumer** in the image: the getter callers and the direct RAM reads listed above are exhaustive (verified), except that `0x2DD32` forwards the whole mask to `0x2D334` (BLE/WPP area, not analysed, so bits there are unknown).

| Bit | Value | Tested at | Effect | Status |
| :--- | :--- | :--- | :--- | :--- |
| 0 | `0x1` | `0x1A8AC` (CM session), `0x2D5E4` (BLE) | With the CM flag word bit 2: `[CM] Send DbLib` = upload the **whole DbLib** (`0x1A46C(1)`, `/maint` type 3). Over BLE: `Sending dblib` debug dump. | verified |
| 1 | `0x2` | `0x1A8E8` | With CM flag bit 5: `[CM] Send wlog` (`0x31AB0`, `/maint` type 7). | verified |
| 4 | `0x10` | `0x1A910`, `0x4700A`, `0xA7A6`, `0x31EF2` | (a) **Enables the debug-vasistas CSV upload** (section 4). (b) Enables the raw-data module: with CM flag bit 3, `[CM] Do Put Rawdata` (`0x31BA4(3)`, type 5) uploads the raw-data ring if it holds anything; with bit 4 clear the CM logs `[CM] Did not put rawdata (check your debug mask value)`. (c) Arms the raw-data flush trigger `0xA798` (see below). (d) Logs `[WS] Raw data enabled`. | verified |
| 16 | `0x10000` | `0x1F404` | Always record raw type 6 (50 x 2 u16 per second, 200 B/s, about 720 KB/h). | verified |
| 17-19 | `0x20000`, `0x40000`, `0x80000` | `0x1F404`, `0xA7A6` | Record raw type 6 only inside windows of at most `0x167` s (359 s) after three event timestamps kept at `0x1FFF2F3C`. | verified |
| 20 | `0x100000` | `0x1F404` | Record raw type `0x35` (one u16 per cycle, writer `0x4D2F8`). | verified |
| 21 | `0x200000` | `0x8EE4` | Selects the **alternative presence forest** (`0x1FFF0B34` instead of `0x1FFF0B44`), the same switch as DB byte `0x117` (`ind.ps`). **Changes presence detection.** | verified |
| 22 | `0x400000` | `0x4700A`, `0x478D8` | **Kills the debug upload and also the normal sleep `maint` CSV upload** (type 4 form upload). Never set. | verified |
| 23 | `0x800000` | `0x1F404` | Record raw type `0x81` (writer `0x4D354`, every 500 cycles). | verified |

Details:

- **Raw gate `0x1F404(type)`**: type 6 -> bits 16-19 as above; type `0x35` -> bit 20; type `0x81` -> bit 23; types `0xBE`/`0xBF` (stack dump, writer `0x28230`) -> always 1; every other type -> 0. The raw put `0x24CB4` returns -1 when the gate is 0 (verified). The raw module also has to be enabled (bit 4) for puts to be accepted (**inferred** from `0x24C80`/`0x24D14` checking the `0xCAC` flag).
- **Flush trigger `0xA798`** (called from the processing loop at `0xA4AA`): runs only with bit 4 set and (bit 16 clear, or none of bits 17-19 set, or inside an active window). If raw-data flash usage exceeds `0xAF000` (716,800 B of the `0x15E000` = 1,433,600 B ring) and more than `0x5A` (90 s) passed since the last request, it asks for a sync with `0x9040(3, now, -1)` (verified). With no raw type enabled the ring never fills, so this never fires (inferred; stack dumps after a crash are the only always-on writer).
- **`0x4700A`**: `(mask & 0x400010) == 0x10` is the exact condition for the debug upload (verified).

Which mask gives ASLEEP + HRV + SNORING + MOV (and PRESENCE, PSG, LM) without raw data and without disabling the normal `maint` CSV: **`0x10`**. Bits 0, 1, 16-23 stay clear, so no `[CM] Send rawdata` payload gets produced, no stack/raw recording and no DbLib dump; bit 22 stays clear, so the normal `maint` CSV keeps flowing (verified from the gate tables above). There is **no way to pick individual streams**: all 7 are uploaded together (section 4).

## 3. When the debug records are generated and where they live

- **Generation (verified)**: the processing task (`0x9FE0`, log `[PROCESSING] Computing new vasistas`) runs once per minute. After the normal record creation `0x307CC` it calls `0x3033C(ts, ctx=0x1FFF0E78, ...)` at `0xA04E`. **There is no mask test on this path.** `0x3033C` builds 7 records and stores each with `0x557CA(rec, 2)` (bank 2). The log printer `0x30588` prints `WSM_SLEEP_DBG of type ...` (the `[VAS] t:%d` writer is `0x29BF0`).
- **Only gate (verified)**: the global vasistas storage switch DB byte `0xA2` (cached at `0x1FFF0D73`, checked in `0x535A4`/`0x206F4`). Non-zero disables all vasistas banking; it is 0 on stock.
- **Record layout**: `[0]` = timestamp u32 (the same `ts` as the minute record), `[4]` = header word, payload from `[8]`. Header: bits 0-5 type `0x11`, bits 14-21 payload size, bits 23-30 subtype (verified from `0x2A314`, `0x2A370` size = field + 8).

| Sub-type | Name | Header word | Stored bytes | Payload source (verified) |
| :--- | :--- | :--- | :--- | :--- |
| 1 | PRESENCE | `0x8B8011` | 54 | 17 words `ctx+0x2C0..0x300`, then `ctx+0x306`, `ctx+0x160`, `ctx+0x164`, ring value `[ctx+0x168]*8+0x1C`, `ctx+0x168` (ctx = `[0x1FFF0E78+0xB04]`) |
| 2 | PSG | `0x1078011` | 38 | 15 int16 from `0x1FFF158C+4...` |
| 3 | (unused) | | | |
| 4 | SNORING | `0x2020011` | 16 | int16 `[0x1FFF1E78+0x9F4]`, int32 `[+0x9F0]` |
| 5 | ASLEEP | `0x2910011` | 76 | u16 `[0x1FFF0E78+0x9E0]`, u16 `[+0xA5C]`, bytes from `[+0x77C]`, `[+0x780]`, `[+0x784]`, `[+0x788]`, state byte `ctx+0x310` |
| 6 | LM | `0x3010011` | 12 | int32 from `0x59864(0x1FFF1E78+0x9F8)` |
| 7 | HRV | `0x3860011` | 32 | `[0x1FFF0E78+0x5BC]`, `[+0x580]`, `[+0x5C0..0x5D4]`, int32 `[+0x5F4]`, `[+0x5F8]`, `[+0x5FC]` |
| 8 | MOV | `0x4004011` | 9 | byte from `0x59892(0x1FFF1E78+0xAB8)` |

- **Per minute**: 237 stored bytes (54+38+16+76+12+32+9), 1,440 minutes/day = 341,280 B/day (computed).
- **Bank**: the bank table at `0x1FFF4614` (defaults `0x298FC`) gives bank id 2 = **70 sectors**; ids 0/1/3 = 50/3/27 sectors (verified). Sector size 4096 (address maths `sector << 12` at `0x55B4C`; `0x2ABEC` refuses payloads above `0xFF8`). So bank 2 = 286,720 B = **about 1,209 minutes = about 20 h** of history (computed; a few percent less if records cannot straddle sectors, **inferred**).
- **Ring behaviour (inferred)**: bank 2 is circular, so data older than about 20 h is overwritten unsent.
- **Flash wear**: the 341 KB/day written into 287 KB means each sector is erased about 1.2 times a day (about 430 per year). That happens **with the mask at 0 too**, so enabling the upload adds no writes (verified: no mask test on the writer path). Uploading only reads the ring and keeps a timestamp, it does not erase anything.

## 4. How and when it is uploaded

### 4.1 Trigger

- CM session order (`0x1A8A0..0x1A960`, verified): flush events -> DbLib (bit 0) -> wlog (bit 1) -> rawdata (bit 4) -> **`[CM] Do connection store extras` (`0x46F78`)** -> stop session. "Store extras" runs when CM flag word bit 6 is set; it sends the vasistas (`0x47894`, `/v2/measure` and sleep `maint` CSV), **then the debug CSV**, then pending activities. A failed vasistas send does not stop the debug send (`0x46FF4`..`0x4700A`, verified). The CM flag semantic (set when there is new data to send) is **inferred** from `0x32814` ("new measures").
- Debug block (`0x4700A`..`0x4709A`, verified):
  - Runs when `(mask & 0x400010) == 0x10`.
  - `last` = backup RAM `0x1FFF0480+4` (`LAST_VASISTAS_DBG_SENT_TS`), or DB key `0xEE` when that is 0.
  - If `last` is missing or older than 10 days (`0xD2F00` = 864,000 s) it is reset to `max(now, 0x477AD400) - 10 d`.
  - Logs `[WSLIB_WSM02] Last debug vasistas was sent at ...`.
  - Sends when `now - last > 0x545F` (21,599 s, about 6 h) with `0x487AC(&last)`. On success the new `last` goes to backup RAM (`LAST_VASISTAS_DBG_SENT_TS in rambkp updated to: %lu`).
- So after the mask is set the **first debug upload comes in the first session that reaches "store extras"**, which can be the very session that delivered `stp` (the session response is handled before the store phase; **inferred** from the order). After that one upload per at least 6 h.
- Who writes DB key `0xEE` (survives a power loss) was **not found**; only the backup RAM copy is written here. After a power loss `last` may be reset to now - 10 d, which re-uploads the whole ring once (inferred).

### 4.2 Sender `0x487AC`

Verified flow:

1. Logs `[WSLIB_WSM02] 1st dbg vasistas at %d`, opens an iterator on bank 2 from `last + 0x3C` (`0x55838`), reads the first record (`0x5586A`, `0x74` bytes) and sets the window `[first_ts, first_ts + 0x5424)` = **21,540 s (5 h 59 min)**. Logs `To store dbg vasistas from %d to %d`.
2. Calls `0x48758(ctx, cb=0x48661)` -> `0x31A0C(4, buf[0x100], cb, ctx)`; the callback produces the body in chunks.
3. Repeats window after window until the iterator is empty (`Stored dbg vasistas from %d to %d`). `*last` moves to the newest sent timestamp after each successful POST. `Expected %d > %d` is logged on out-of-order timestamps.
4. After each POST the response is parsed by `0x31504`: JSON key `status`; `Parse error %d` on bad JSON, and **any non-zero `status` is `Status error %d`**, the sender returns 8 and `last` is **not** advanced, so the next sync repeats the same window (verified at `0x48758`; the "repeat" consequence is **inferred**).

### 4.3 The HTTP request (`0x31A0C`, `0x31354`)

| Part | Value | Status |
| :--- | :--- | :--- |
| Method / path | POST (chunked, via `0x21300`) `maint?action=store&source=1&type=4&format=bin&appliver=%d&appname=WSM02&apppfm=device` | verified (format string `maint?action=store&source=%d&type=%d&format=%s` at `0x753A6`; the `&appliver...` tail from `0x31418`) |
| Headers | `Content-Type: application/x-binary`, `Binary-Param: data`, `Session-Id: %s` (session id copy at `0x1FFF5C28`) | verified (`0x753D9`) |
| Session id location | **header only**; the URL has no `sessionid=` and there is no form body | verified |
| Body | raw ASCII CSV streamed through the callback; the HTTPS client uses `Transfer-Encoding: chunked` (`0x6FF9D`, `Write chunked data failed` at `0x214B4`) | verified (chunking inferred as the mode used here) |
| Response buffer | **256 bytes** (`0x31354` arg `0x100`); a longer response logs `[WS] buff ovflow` and fails the request | verified |
| Other `0x31A0C` callers | type 3 = DbLib (`0x31B3C`), 5 = rawdata (`0x31BA4`), 7 = wlog (`0x31AB0`); same URL shape, same headers | verified |

Note the **`type=4` collision**: the normal sleep CSV is also `type=4` on `/maint`, but sent as a form POST (`action=store&source=1&type=4&sessionid=%s&mac=%s&data=<csv>`, builder `0x476C4`, callback `0x475D1`). The only differences are `format=bin`, `Content-Type: application/x-binary` and the missing `sessionid`/`data` form fields.

### 4.4 Body format (dispatcher `0x48660`, state machine `0x48398`)

- Sections are emitted **in this order**: PRESENCE, PSG, SNORING, ASLEEP, LM, HRV, MOV (logs `[WSLIB_WSM02] POST <NAME> debug`). Each section re-reads the whole window from bank 2 and keeps only records with `(byte[+4] & 0x3F) == 0x11` and the right sub-type.
- Section layout: `--- Begin of CSV for debug : <NAME> ---\n`, header line, one row per minute record, `--- End of CSV for debug : <NAME> ---\n\n`.
- Row prefix: `%d,%ld,` = **user id** (`0x28780()`), **record timestamp** (epoch seconds, start of the minute). All values are written as plain integers: signed 16-bit unless noted, no scaling, no units in the file.
- The header strings sit in tables of C strings (verified, exact text below):

| Section | Header line (exact) | Row payload (source offsets in the record payload) |
| :--- | :--- | :--- |
| PRESENCE (`0x5DEF4`, formatter `0x301A0`) | `userid,start_time,pft_hr_buffer_max,pft_hr_n_candidates,pft_hr_score_sum,pft_hr_y_sum,pft_rr_buffer_max,pft_rr_score_sum,pft_rr_n_candidates,pft_rr_y_sum,pft_mvt_dsp,pft_mvt_zcr,pft_resp_dsp,pft_resp_zcr,pft_pos1,pft_dist1,pft_pos2,pft_dist2,pft_pressure_var,presence_forest_proba,presence_previous_proba,cluster1,cluster2,step_weight,mem_index` | 23 int16: columns 1-17 = p+0..p+0x20; `presence_forest_proba` = p+0x22 (`ctx+0x306`); `presence_previous_proba` = p+0x24, **never written, always 0**; `cluster1`/`cluster2` = p+0x26/p+0x28 (`ctx+0x160`/`+0x164`); `step_weight` = p+0x2A; `mem_index` = p+0x2C (`ctx+0x168`) |
| PSG (`0x5DEAC`, `0x3020C`) | `userid,start_time,hr_1,hr_2,hr_3,hr_4,hr_5,hr_6,hr_7,hr_8,rr_1,rr_2,actig_1,actig_2,actig_3,actig_4,actig_5` | 15 int16 |
| SNORING (`0x5DE98`, `0x30268`) | `userid,start_time,snor_forest_output,snor_intensity` | `%d,%ld`: int16 p+0, **int32** p+4 |
| ASLEEP (`0x5DE70`, `0x30288`) | `userid,start_time,asleep_forest_proba,wokeup_forest_proba,score_awake,score_light,score_deep,score_rem,presence` | u16 p+0, u16 p+2, then bytes p+4 (`score_awake`), p+5 (`score_light`), p+6 (`score_deep`), p+7 (`score_rem`), p+8 (`presence` = state byte at `ctx+0x310`) |
| LM (`0x5DE60`, `0x302BC`) | `userid,start_time,count_1min` | int32 `%ld` |
| HRV (`0x5DE28`, `0x302D0`) | `userid,start_time,sdann,sdnn,sdnn_1_instant,sdnn_5_instant,rmssd_1_instant,rmssd_5_instant,pnn50_1_instant,pnn50_5_instant,hr_score_avg,quality_score,is_censored,` (**trailing comma in the header only**) | int16 x 8 (p+0, 2, 4, 6, 8, 0xA, 0xC, 0xE), int32 `hr_score_avg` (p+0x10), int16 `quality_score` (p+0x14), int16 `is_censored` (p+0x16) |
| MOV (`0x5DE18`, `0x30328`) | `userid,start_time,movement_score` | `%hu`: byte p+0 |

  The ASLEEP `presence` byte is the activity state at `ctx+0x310`; the state-name table at `0x5DE04`/`0x74792` is `AWAY`, `INBED`, `ASLEEP`, `CONFIRM_AWAY`. The index-to-name base is **inferred**; the number is what is sent.
- Subtype 3 never appears. Extra size (computed from the row formats, **estimate**): about 400-450 bytes of CSV per minute for all 7 sections, i.e. about 150 KB per 6 h window and about 600 KB per day of upload, about 4 POSTs per day in steady state. The first POST after enabling can be the ring's oldest window; up to about 4 POSTs in a row if the ring is full.
- Not in this body: the night summary on `/v2/activity` already carries `&debug_data={"snoringepisodecount":%d}` (builder `0x47D46`, string at `0x7C8E0`) and `snoring_episodes`/`mic_muted` JSON fields (`0x7C9D8`, `0x7C9B6`) regardless of the mask (verified strings and references; the exact request layout was not decoded).

## 5. Side effects and risks of a non-zero mask

| Topic | Finding | Status |
| :--- | :--- | :--- |
| Wi-Fi on-time | Only when an upload happens: steady state about 4 uploads per day of about 150 KB each, over the same TLS session setup as other requests. Each POST is a separate `Https_client browsing` call (`0x31354`); a TLS handshake each is plausible. Estimated added radio time 5-15 s per upload, about 1 min per day. First upload after enabling is up to about 4x larger. | inferred |
| Snoring microphone muted during Wi-Fi | Not located in the code analysed here. The only mic-mute control found is `ind.mm` (struct `+0x8C`, DB `0xF4`, set by the session handler) and a `mic_muted` field in the activity JSON. An earlier research outcome says snoring data gets slightly worse while an upload runs. The debug upload lengthens Wi-Fi sessions only 4 times a day, so any mute effect scales with that. | unverified |
| Flash wear | None added (section 3): the 7 records/min are written even at mask 0. The raw rings (bits 16-23) are what wear flash; they stay off with `0x10`. | verified |
| Staging, presence | Bit 4 alone does not touch staging or presence. Only bit 21 (alternative presence forest) changes presence. | verified |
| Normal uploads | The normal vasistas and `maint` CSV are untouched while bit 22 is clear. A failed debug upload does not stop the activity upload after it (`0x47086`..`0x470AA`), but it makes every later sync repeat the debug window. | verified / inferred |
| Raw-data module | Bit 4 turns it on. Anything it holds (in practice only crash stack dumps, types `0xBE`/`0xBF`, whose gate is always open) would be uploaded as `/maint` type 5 and must be acknowledged with status 0. With an empty ring `0x31BA4` sends nothing (`0x24BBC` returns 0 -> skip). | verified (empty case) / inferred (stack dumps) |
| Persistence after reverting | The mask returns to 0 on the next session response with `stp` 0 or absent (DB write). **Kept after revert**: the backup-RAM timestamp (`LAST_VASISTAS_DBG_SENT_TS`) and the 20 h bank-2 ring (always filled anyway). The raw-data module flag is switched back off (`[WS] Raw data disabled`). | verified / inferred |
| Reboot | Not required to enable or revert. | verified |
| Hub unreachable at revert time | The mask is in the DB and survives reboots: it stays at `0x10` until a session response sets it again. | verified |

## 6. What the hub must answer (and must not)

Current state (read from `custom_components/openthings/hub.py`, not run):

- The session response builds `"ind": {"lg", "stp": 0, "tmp", "mm", "ps", "apnea", "highfreqsync"}` with a fixed `stp` of 0, so there is **no per-device mask yet**.
- `_merged_params` (line 1518) merges the URL query with `parse_qs(body)`. `_resolve_device_by_session` (line 1550) looks for `sessionid`, then `auth`/`mac`, then `userid` in those params. The debug upload has none of them in the URL or body (`Session-Id` is a header), so with two registered mats it returns `None`, `_handle_maint` (line 1765) answers `{"status": 2555}`, the mat logs `Status error` and, as `last` is not advanced, **retries the same ~150 KB window at every sync**. A single registered mat resolves through the `len(devices) == 1 and not sid` fallback.
- `_handle_maint` ingests `data` as the sleep CSV for `type == 4`. A future change that honours `Binary-Param: data` by copying the raw body into `data` would feed the debug CSV into `ingest_maint_csv` (same `type=4`). The body currently carries no `data=` key, so nothing is ingested wrongly today.

Required hub behaviour for `format=bin`:

1. **Detect** `format=bin` (and `Content-Type: application/x-binary`) before any `type=4` handling. Resolve the device from the **`Session-Id` header** (fall back to the existing logic). Do not touch the sleep-CSV path.
2. Read the raw body (chunked is handled by aiohttp; a window is about 150 KB, the limit is `MAX_HTTP_BODY_BYTES` = 2 MiB, line 96), decode as ASCII, split by `--- Begin of CSV for debug : <NAME> ---` / `--- End ... ---`, parse each section by its own header line (do not rely on column counts: the HRV header has a trailing comma and ends one empty column wider than its rows).
3. Reply **HTTP 200 with `{"status": 0, "body": {}}`** (well under 256 bytes; the same reply as `/maint` today). Never reply with a non-zero `status` (including the `2555` OTA-nudge status from `_wifi_ota_session_nudge_status`) to a debug POST: every non-zero status makes the mat repeat the window. Pending-command headers (`X-Yow-Cmd`) may still ride on the response.
4. Accept and acknowledge `format=bin` with `type=3` (DbLib), `5` (rawdata) and `7` (wlog) the same way (status 0, store or drop the body) in case a stack dump or a console-triggered upload appears.
5. **Per-device `ind.stp`**: send `16` only to the mat under test and keep sending it in **every** session response while it should stay on (the setter runs on every response). `0` or omission reverts it. Never send a value with bit 22 (`0x400000`) set (it also stops the normal `maint` CSV) and avoid bit 21 (changes presence detection).
6. Keep `"mm"`, `"ps"`, `"apnea"` and the other `ind` keys as they are; they share the same handler but are independent.

## 7. Recommended mask and a safe daytime test on one mat

**Mask: `0x10` (16), `"stp": 16`.** Rationale: bit 4 is the only bit the debug uploader needs (`(mask & 0x400010) == 0x10`); every raw-recording gate bit (16-20, 23) stays clear so no raw rings or stack-dump uploads are produced; bits 0 and 1 stay clear so DbLib and wlog are not uploaded; bit 22 stays clear so the normal `maint` CSV stays on; bit 21 stays clear so presence detection is unchanged.

Procedure (nothing of it has been run):

1. **Hub first** (section 6): the `format=bin` handler with `Session-Id` lookup and status 0, plus a per-device `stp`. Test it offline with a synthetic body built from the formats in 4.4 before touching a mat. Log the first 200 bytes of each debug body and the raw body to a file.
2. Pick **one mat, in the daytime**, with the bed empty or someone lying on it for 10 min (a real signal makes the ASLEEP/HRV values meaningful; an empty bed is enough to prove the format). Leave the other mat at `stp: 0`.
3. Send `"stp": 16` in that mat's next session response. Mat log (console only): `[DBG_MASK] Change IE_DEBUG_MASK to 10`, `[WS] Raw data enabled`.
4. **Expect, within one or two syncs (empty bed syncs about every 2 min, so about 5 min; allow 10 min; inferred)**:
   - a `POST /maint?action=store&source=1&type=4&format=bin&appliver=...` with `Session-Id:` and `Content-Type: application/x-binary`, about 1 to 4 times in a row (first upload carries the ring, up to about 20 h);
   - body sections in the order PRESENCE, PSG, SNORING, ASLEEP, LM, HRV, MOV;
   - about 1 row per minute per section, timestamps increasing, userid equal to the mat's user id;
   - normal `/v2/measure`, `/maint` form CSV, `/v2/event` and `/v2/activity` traffic unchanged;
   - **no** `type=5`/`3`/`7` uploads. If one appears the hub acknowledges it with status 0 and keeps the body as a file (see [ARCHITECTURE.md](ARCHITECTURE.md), Debug Uploads a Mat Sends on Its Own); a type 5 follows a reboot.
   After that, **no further debug POST for at least 6 h** on that mat (`last` is now the newest sent timestamp).
5. Check the data: sections complete (every Begin has an End), values plausible (`score_*` bytes, `presence` 0-3, `asleep_forest_proba` range, snoring/movement fields), no hub errors, no repeated POSTs (a repeat means the mat saw a non-zero status or a parse error).
6. **Revert**: send `"stp": 0` (or omit it) in the next session response. Expect `[DBG_MASK] Change IE_DEBUG_MASK to 0` and `[WS] Raw data disabled` on the console, and no more `format=bin` requests. No reboot needed. A second test run can only produce data again after 6 h, unless the mat loses its backup RAM (power cycle) which resets `last` and re-sends the ring.
7. Stop and set `stp: 0` if a mat starts to repeat the same POST every sync, if the normal `maint` CSV stops arriving, or if sleep data on that mat degrades.

## 8. Measured on a real mat (firmware v104, hub 0.6.0)

One mat, bed empty, compared with the previous night's normal report.

- **Delivery**: `ind.stp` is only read when the mat opens a NEW session, and a mat keeps reusing its session for a long time. Changing the setting did nothing for 7 minutes; after a remote reboot the first debug upload arrived within one minute. The hub therefore answers one sub-request with `2555` after any hardware-setting change so the mat reopens its session.
- **First upload**: the whole ring at once, 1160-1161 rows per section covering 19 h 20 min. The `Session-Id` header resolved the mat, status 0 was accepted, and nothing was re-sent in the following minutes. No reboot was needed for the upload itself.
- **Scales** (asleep window vs awake in bed vs empty bed):
  - `ASLEEP.score_awake/light/deep/rem`: class scores summing to about 255 per in-bed minute (empty bed 255/0/0/0). `wokeup_forest_proba`: 0..1024, about 3 asleep, 240-380 from about 4 minutes after waking, 379 on an empty bed. `asleep_forest_proba`: 0..1024 and inverted in meaning: about 744 while still awake before onset, falling 546 -> 67 -> 0 across the reported onset minute and staying 0. `presence`: 0/1.
  - `HRV`: `sdnn` 61-95, `sdann` 12-57, `rmssd_5_instant` 23-75, `sdnn_5_instant` 30-135 (ms); `pnn50_1/5_instant` 1-66 (percent); `quality_score` 34-99; `is_censored` 0/1; `hr_score_avg` large unscaled integers (not used).
  - `SNORING`: `snor_intensity` 0-154 (0 = none); `snor_forest_output` 94 at rest, up to 947 (0..1024).
  - `LM.count_1min`: 0-3. `MOV.movement_score`: 0-175 (same scale as the normal `mvt_score`).
  - `PRESENCE.presence_forest_proba`: about 1021 in bed, 0-228 empty (0..1024). Other PRESENCE and PSG columns are raw classifier features and are not surfaced.

## 9. Open questions

- `hr_score_avg` and the PRESENCE / PSG feature columns remain undecoded (not needed for the hub).
- `presence_previous_proba` is always 0 as far as `0x3033C` shows (no writer found); a writer elsewhere cannot be excluded.
- The mic-mute-during-Wi-Fi behaviour (not located) and the true Wi-Fi time of an upload (needs measuring on a mat).
- When the CM "store extras" flag (bit 6) is set: every session, or only with new data. This sets how soon after enabling the first POST arrives.
- Who persists `LAST_VASISTAS_DBG_SENT_TS` to DB key `0xEE`, and whether a power loss re-sends the ring.
- Bank-2 record packing across sector ends (affects the 20 h figure by a few percent) and whether a wrap overwrites records not yet sent (inferred yes).
- What `0x2D334` (called with the whole mask from the BLE area at `0x2DD32`) does with it.
- Whether each POST opens a new TLS connection.
- Whether the key `stp` is optional in the `ind` JSON for the real server (not needed for the hub: the setter simply sees 0).
