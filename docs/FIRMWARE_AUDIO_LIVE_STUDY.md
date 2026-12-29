# WSM02 Firmware Study: Opt-in Snoring Clips (A) and Live HR/Breathing (B)

Read-only feasibility study of stock `v6201` plus the current YOW patch base (`firmware/wsm02_v105/`, which is newer than v104: it adds `yow_sleep_flag_hook`). No device or Home Assistant was contacted; everything below comes from the stock image (`wsm02_6201_stock.bin`), the YOW sources and the hub code.

Tags: **(verified)** = read in disassembly or source with the address given. **(inferred)** = derived from it, not proven. **(unknown)** = needs a measurement on a real mat.

Addresses are virtual addresses in the stock image unless a `YOW_*` name is given. Disassembly tooling is `firmware/tools/fwdis.py`, as in `FIRMWARE_RESEARCH.md`.

---

## 0. Verdicts

| Feature | Verdict | Main risk |
| :--- | :--- | :--- |
| **A. Opt-in snoring audio clips** | **GO, in two steps.** Step 0 is a tiny measurement build; step 1 is the clip recorder. | **Code space.** Free extension space is 190 B (v106; 440 B in v105); a clip recorder needs about 1.5-2 KB. Internal flash is full, so the space must come from stock code that is dead on a normal mat (UART-shell commands, about 20 KB). The patch builder only knows one contiguous extension today. Second risk: free heap is unmeasured. |
| **B. Live HR/breathing on the card** | **GO, hub-side compute from the existing UDP stream (0 firmware bytes).** Optional 40-byte firmware extra. | The stream carries one pressure sample per frame at 1-10 Hz, not the 25 Hz waveform. Heart rate from that is fine at 10 Hz but unproven on real data. |

Plain version: B can start now with no firmware change. A needs about 2 KB freed from stock code first, and one measurement of free memory.

---

## 1. Facts both features share

### 1.1 Chip, memory map, heap

- MCU is Kinetis K22-class Cortex-M4 (inferred: SIM at `0x40048000`, I2S0 at `0x4002F000`, SP `0x20010000`).
- Internal flash is full. App slot ends at `FLASH_LIMIT = 0x7FFF8`; the v105 patched image ends at `0x7FE54`. Extension region is `0x7DA54..0x7FE54` (`EXTRA = 0x2400`); `extensionFreeBeforeTail = 440` B, `extensionUsedBeforeTail = 8772` B for v105 (verified, `wsm02_yow_105.candidate.json`); v106 uses 9,022 B and leaves **190 B** (`wsm02_yow_106.candidate.json`). The earlier "500-600 B" figure is obsolete.
- RAM is `0x1FFF0000..0x20010000` (128 KB) (verified: heap descriptor `0x5DBB4`).
  - Static data/bss: `0x1FFF0000..0x1FFF5C68` = 23,656 B.
  - YOW state slot: `0x1FFF5C68`, 192 B (`yow_state_t`, `_Static_assert <= 0xC0`).
  - Heap region 0: `0x1FFF5D28..0x20000000` = 41,688 B (stock starts at `0x1FFF5C68`, size `0xA398`).
  - Heap region 1: `0x20000000..0x2000CF80` = 53,120 B.
  - Tail `0x2000CF80..0x20010000` = 12,416 B, not in the heap (inferred: main/ISR stack).
  - Total heap with the YOW slot: **94,808 B** (verified: stock descriptor words `{0x1FFF5C68, 0xA398, 0x20000000, 0xCF80}`).
- The allocator is FreeRTOS **heap_5** (verified: `pvPortMalloc` `0x225B0`, `vPortFree` `0x22664`, region setup `0x226D4`). Its counters are readable from a hook:
  - `0x1FFF3894` = bytes free now.
  - `0x1FFF3890` = **minimum ever free** (the high-water mark; updated in malloc at `0x22632`).
  - `0x1FFF388C` = number of allocations.
- Two separate heap regions means the largest single block is at most 53,120 B, and fragmentation is possible (inferred).

### 1.2 Heap use that is known, and what is not

Known allocations (verified at the call sites):

| Item | Bytes | Where |
| :--- | ---: | :--- |
| I2S receive ring (2400 words) | 9,600 | `malloc` in `0xF8A2` |
| `processing` task stack (`0x4C0` words) | 4,864 | `0x9F86` |
| `acquistion_task` stack (`0x2C0` words) | 2,816 | `0x7BF8` |
| `push_but` stack | 1,792 | `0x780E` |
| `lwbtThread` stack | 3,072 | `0x15C10` |
| `wpps_thread` stack | 10,240 | `0x1CC96` |
| `wlog`, `raw` tasks | 1,024 each | `0x22340`, `0x247C0` |
| `Eap`, `WUPINSTALL` (on demand) | 6,144 / 6,912 | `0x2C9FC`, `0x1FDEE` |
| `BT Update`, `WS update` (on demand, OTA) | 16,384 each | `0x7862`, `0x79D0` |
| `SHELL` task (only if a UART cable is detected, `0x77B4`) | 16,384 + 6,436 | `0x26114`, `0x26146` |
| TLS read/staging buffers (patched to 4096) | 4,096 | `0x366A8` etc. |

Not known: the `MAIN` and `conn_task` stacks, lwIP pools, TLS session memory, and the real peak. **(unknown)** The heap high-water mark cannot be derived offline; it needs one night of `0x1FFF3890` samples from a real mat (see step 0 in section 5).

### 1.3 External SPI flash (verified where stated)

- Two firmware slots at `0x18000` and `0x1A8000` (BL6 copier, `FIRMWARE_RESEARCH.md` section 2).
- DBLIB (the settings database) lives in two banks on the external flash through a SPI device at `0x5CAA8` (`[DBLIB_PORT] Can't open External Flash`, `0x1ED60`).
- **A stock "raw data" ring already exists on the external flash.** Its size constant is `0x15E000` = **1,433,600 B** (compared nine times in `0x24234..0x243EE`; usage helper at `0x24C3C`: `raw_data_flash_usage_get: used_byte=%u, filled_sector=%u`). It is empty unless the debug mask enables it (section 3.5).
- Chip size and the ring's start offset are **(unknown)**. If the chip is 4 MB (inferred from `0x1A8000 + slot size + 0x15E000` fitting under `0x400000`), the ring is about a third of the chip and most of it is idle.
- Flash write/erase timings are **(unknown)**; plan on typical NOR numbers (page program about 1 ms, 4 KB sector erase 30-100 ms).

### 1.4 Wi-Fi and microphone

- `yow_mic_block` (v105 hook at `0x080AE`) **blanks the microphone** while `fast_in_bed != 0 && WIFIM_STATE (0x1FFF4694) >= 2`, then for 20 more blocks (about 3 s). Blanked blocks never reach the stock RMS code; the hook reports a recent quiet level instead (verified, `v101_features.c:574-598`).
- Consequence (inferred): during any Wi-Fi activity in bed, **no real microphone data exists**, so no clip can be recorded and the snoring detector sees quiet input. This already applies to every sync (`highfreqsync` period 120 s, patched at `0x4D2E0`).
- For B this means a live view while in bed blinds the snoring detector for the whole view (capped at 900 s by the hub). That is the real cost of keeping Wi-Fi awake, not power or heat (the mat is mains powered; extra Wi-Fi power is a fraction of a watt, inferred).

---

## 2. Feature A: opt-in snoring audio clips

### 2.1 The microphone path (verified)

| Item | Value | Evidence |
| :--- | :--- | :--- |
| Hook site | `0x080AE`: `bl 0x5A3CA`, `r0 = samples pointer`, `r1 = 0x4B0 (1200)` | acquisition task `0x7D80..0x8260` |
| Interface | I2S0, one channel of a stereo frame, 24-bit samples sign-extended to int32 (`sbfx #0,#0x18`) | ISR `0xF6F5`, reads `I2S0->RDR[0]` (`+0xA0`) |
| Requested rate | `0x1F40` = 8000 | `request(...)` at `0x7DA4` |
| **Actual sample rate** | **8,152 Hz** (`24e6 / (23 x 128)`) | divider math in `0xF794`; stock logs "[I2S] Real frequency is : %d Hz" |
| Block size | **1,200 samples** = half of the 2,400-word ring = **147 ms** per call | half-buffer callback `0x7AE5` |
| Raw PCM lifetime | Only the half-buffer in the current callback: valid until the ISR laps back to it, about **147 ms**. After that it is overwritten. Nothing raw is stored anywhere. | ring is 9,600 B on the heap, `0xF8A2` |
| Sample scale | Stock RMS code uses `(x >> 2)^2`, so the full range is 24-bit; real amplitudes are **(unknown)** | `0x8076` loop |

The hook already gets a 1,200-sample pointer 6.8 times a second, so capturing audio costs no new interrupt or driver: copy or encode inside `yow_mic_block`. The stock code does a similar loop per block, so CPU headroom is proven; an IMA-ADPCM encode of 1,200 samples is roughly 50-70 k cycles (inferred, well under 1 ms).

### 2.2 How snoring is decided in real time (verified)

- Per block the stock code keeps only **one number**: mean absolute value (`0x5A3CB` returns it, clamped to 16 bits). It lands in a 32-entry u16 ring at `0x1FFF5032` and is posted to the `processing` task as event type 1 (`0xA5C8`).
- The processing task batches 50 pressure samples (2 s at 25 Hz) with about 13 amplitudes, and calls the snoring detector `0x45F00` once per amplitude (ctx `0x1FFF2590`, i.e. AURA ctx `0x1FFF0E78 + 0x1718`).
- The detector keeps 203 amplitudes (about 30 s), and every 13 new amplitudes (**about every 1.9 s**) builds an autocorrelation over lags `0x54..0xCA`, runs a random forest (`0x59112`, "snor_forest_output"), pushes the result into a 90-entry ring and applies a hysteresis vote against `0x200`.
- **Result: a single flag at `0x1FFF2730`** (inferred from the ctx arithmetic; consistent with the reader at `0xA5D2` via `0x5A428`). Latency from the start of snoring to flag = tens of seconds, because the vote needs a 30 s window.
- The minute record writes this flag as the byte at record `+0xA` (`0x307CC`), forced to 0 when `mic_mute` is set (DB item `0xF4`, read at `0x307F0`).

So a clip recorder can trigger on that flag without any new detector. Because the flag lags (about 3 minutes, not tens of seconds: measured on real clips, and `123` therefore starts from the forest's live value, see "v123" in [FIRMWARE_RESEARCH.md](FIRMWARE_RESEARCH.md)), a clip started on the rising edge records the **continuation** of snoring, not its start. A pre-roll would need a standing ring (6 s of ADPCM is about 24 KB, too much RAM); not recommended.

### 2.3 Privacy hooks that already exist (verified)

- `mm` (mic mute) is a session key the hub sends today as `not microphone_snoring` (`hub.py` session reply, `"mm"`), stored in DB `0xF4` (`0x31F20 "[WS] Change mic_mute to %d"`). When set the stock firmware deletes stored `0xBF` items and zeroes the snoring byte; **it does not stop the I2S stream** (no stop call found, inferred). A clip recorder must read `0xF4` itself (via `db_get 0x5308F`) and never record when it is set.
- DB item `0x18F` (session key `livezcr`) is only written (`0x32014`); no reader exists by immediate id in the app image (verified by exhaustive search for the constant). It is not a clip switch. The hub no longer sends the key.

### 2.4 Where code space can come from

1. **Free extension**: 190 B after v106 (440 B before). Not enough. (v107 implements option 3 below; the v109 recorder leaves 130 B.)
2. **Grow the container**: not possible, internal flash ends at `0x7FFF8`. (verified)
3. **Overwrite dead stock code (recommended).** The UART debug shell is only started when a console cable is detected (`0x77B4 "UART IS CONNECTED"` then `bl 0x26170`; `0x26114` allocates the 16 KB stack and 6.4 KB state). Its command table (`0x41E0..0x43A0`, about 50 entries: `i2s`, `spiflash`, `wifi`, `wftl`, `iflash`, `mcuflash`, `raw_data`, `reset_ctx`, ...) is referenced from nowhere else. A closure analysis (script run offline, not kept) of everything reachable **only** from those handlers found **160 functions, about 20.9 KB** (strict: any function with an outside caller, outside literal-pool pointer or data pointer was excluded). Largest single blocks: `wifi` `0x2B4F8` (1,868 B), `spiflash` `0x27890` (1,556 B), `pressure` `0x8900` (764 B), `bt` `0x16FE0` (700 B), `wftl` `0x2A814` (688 B), `raw_data` `0x253F8` (684 B). Sizes are to the next function start (estimate).
   - Cost: UART commands stop working (developer cable only). The table entries must be removed or pointed at a stub so a console user cannot jump into new code (see the findings below for the table layout).
   - Risk (inferred): calls through RAM function pointers built with `movw/movt` would be missed by the closure. Mitigation: first release fills the holes with a trap instruction and runs a night on the second mat before any real code goes in.
   - Needs builder work: v105 places code in one appended region; the holes are scattered, so the linker script needs one section per hole. Two holes (`0x2B4F8` plus `0x27890`) give about 3.4 KB.
   **Findings of the v106 offline re-analysis (stock `v6201`, verified unless tagged).**

   - **Gate.** The shell is started in exactly one place: `0x77C8 bl 0x26170`, behind a console-cable test (`0x77AE..0x77B4`: `0x4E820(0x5CAF0)` then `cbz`; `0x4E820` has no other caller). `0x26114` (task and 16 KB stack allocation) is called only from `0x26170`. Without a cable nothing in the shell runs. A user at the console can still run every command, so the commands go away with the cable-only feature.
   - **Table.** 55 entries of 8 bytes (`name pointer, handler pointer|1`) at `0x41E0..0x43A0`, searched by the pointer pair `0x41E0`/`0x43A0` stored at `0x25E30`/`0x25E34` (the `0x2F630` hit is the unrelated YOW command table). Command names: `wifi spiflash pressure raw_data micro bt dblib wftl update push_button dhcpd i2s perso ktd2026 calibration iflash pls mcuflash mcu_temp gpio` and 35 more, including the ones that must stay usable on a cable (`help`, `reset`, `factory_reset`, `exit`).
   - **Method.** Linear scan of the application image for direct `bl`/`b.w` targets, aligned literal-pool words that point into code, and `movw`/`movt` pairs that build a code address (all treated as references). Functions run from one referenced address to the next. Starting from the 55 handlers plus `0x26170`/`0x26114`, take everything reachable, then repeatedly drop every function that has a reference from outside the set (code that is not shell, or a data table above `0x5DB00`). The table and the gated call at `0x77C8` count as inside. The result is the set of functions whose **every** reference comes from shell code. All 55 handlers remain in the set, so no command is shared with normal code.
   - **Size.** 200 functions, **26.4 KB** by extent (an upper bound: an extent includes literal pools and padding up to the next referenced address). The earlier stricter count of 160 functions / 20.9 KB is the safe planning number.
   - **Largest contiguous regions** (extent, functions inside):

     | Region | Bytes | Functions | Command(s) |
     | :--- | ---: | ---: | :--- |
     | `0x2B1EC..0x2BC30` | 2,628 | 6 | `wifi` (handler `0x2B4F8`; the command alone owns 3,788 B in 25 functions) |
     | `0x276F0..0x27EA4` | 1,972 | 6 | `spiflash` (`0x27890`) |
     | `0x085A8..0x08BFC` | 1,620 | 6 | `pressure` (`0x8900`) |
     | `0x22D6C..0x23150` | 996 | 6 | `micro` and helpers |
     | `0x16EF8..0x1729C` | 932 | 3 | `bt` |
     | `0x253F8..0x25744` | 844 | 2 | `raw_data` |
     | `0x2A814..0x2AAC4` | 688 | 1 | `wftl` |
     | `0x1F078..0x1F31C` | 676 | 2 | `dblib` |

     21 regions are at least 400 B and 3 are at least 1,000 B. The three largest alone give 6.2 KB, three times the 2 KB the clip recorder needs.
   - **What is not proven.** Calls through RAM pointers that are built from data (a pointer table copied at run time) or from `adr`/computed addresses are invisible to this scan **(inferred)**. The trap-fill night (all chosen regions filled with a permanent-fault instruction, one night on the second mat) is still the real test, and its success is the evidence to go on.
   - **What the patch builder needs** (done in v107: hole list with pinned stock hashes, per-function sections bin-packed into holes, generated link script, trap-filled leftovers). (1) A hole list (start, length, name) pinned in `constants.py` with the stock bytes of each hole, checked before overwriting. (2) Compile with one section per function and bin-pack functions into holes, then link once with a generated script that places each function section at its assigned address, so calls between holes and to stock code resolve (all addresses are within the 16 MB branch range). (3) Fill every unused hole byte with the trap instruction so a stray jump faults instead of running garbage. (4) Point the handler word of each removed command at one tiny existing stub (or remove the 8-byte entry and shrink the end pointer at `0x25E34`, which also needs the container size checks and the new table end to stay aligned). (5) Extend the `allowed` byte set, the recipe `writes` and the "only these bytes changed" assertion to the holes, and add a test that runs each removed command's table entry in the emulator to prove it no longer lands in a hole. The recipe format already stores each change with its before-hash, so it needs no change.

4. Other candidates, not chosen: rodata debug strings (needs fixing every log call), the alternative presence forest selected by `debug_mask` (`0x9010`, data size not measured), BLE/WBS05 handlers (shared code, higher risk).

Recommended: option 3, starting with `0x2B4F8` and `0x27890`.

### 2.5 Where the clip lives, and the cheapest upload path

**Storage.** Two choices:

| Option | RAM | Flash | Verdict |
| :--- | ---: | ---: | :--- |
| RAM only: one buffer, allocated at trigger, freed after upload | up to 34 KB contiguous | 0 | **Built as v109, sized to the free heap** (status): 8 to 56 blocks, so 14 blocks (8.5 KB, 4.1 s) at the 24,152 B idle free heap measured on one mat; a 34 KB buffer never fits there. Held until the next sync, and dropped at sync start if memory is short. |
| **Flash staged (recommended)**: encode into a small RAM ring, a low-priority task writes 256 B pages into the stock raw-data ring on the external flash | about 2.4 KB ring + 1 KB task stack | about 34 KB per clip | Keeps RAM small. Do **not** write flash inside the acquisition task: a sector erase (30-100 ms, inferred) would eat most of the 147 ms budget before the I2S ring overruns. |

Open point: whether the stock raw-data module can store an arbitrary type, or whether clips need their own sector scheme inside its region (**unknown**; needs reading `0x24xxx..0x25xxx`).

**Upload. Reuse the stock binary uploader (verified).** `ws_post_bin` at `0x31A0C(type, resp_buf, body_callback, ctx)` POSTs
`maint?action=store&source=1&type=<type>&format=bin` with headers `Content-Type: application/x-binary`, `Binary-Param: data`, `Session-Id: <sid>` (strings `0x753A6`, `0x753D9`; session id at `0x1FFF5C28`) through `0x31354`. Existing callers: type 4 (the stock SNORING/HRV/MOV debug CSV POSTs, `0x48764`), types 3, 5 and 7 (wlog, `0x31B0A..0x31BF8`). The body is supplied by a callback (inferred from the argument pattern at `0x31B04` and `0x48758`; exact callback prototype **unknown**, read `0x31354`). So the device already knows how to send a streamed binary blob to the hub's `/maint`; new firmware only needs a callback that reads the staged clip and a call to `0x31A0C` from the sync state machine (the `[CM] Do Put Rawdata` state at `0x1A9D4..0x1A9F0` is the stock place for this). This costs no new TLS or HTTP code.

Hub work (small): `_handle_maint` (`hub.py:1765`) only handles types 1 and 4 and decodes the body as a URL-encoded form (`_merged_params`, `hub.py:1518`). A binary clip needs a new type id, a raw `await request.read()` branch, and resolving the device from the `Session-Id` **header** (the stock binary post sends the session in a header, not in `sessionid=`). `MAX_HTTP_BODY_BYTES` must be at least 40 KB.

**Wi-Fi/mic interference.** Record only while Wi-Fi is down; abort the clip if `WIFIM_STATE >= 2` appears (that is the same condition the blanker uses). Upload happens inside the next sync window, when the mic is blanked anyway. Nothing is lost that is not already lost.

### 2.6 Sized design (recommended)

| Item | Choice | Number |
| :--- | :--- | ---: |
| Trigger | snoring flag `0x1FFF2730` rises, `fast_in_bed`, Wi-Fi down, opt-in on, `mic_mute` (DB `0xF4`) clear, at least 10 min since last clip | |
| Codec | IMA ADPCM, 4 bit, block = one 1,200-sample callback (4-byte header + 600 B) | 4.08 KB/s |
| Clip length | 56 blocks = 8.2 s at 8,152 Hz (design); built: 8 to 56 blocks of 4,076 Hz audio, 0.294 s each, as many as the free heap allows (4.1 s at 24,152 B free); `129`: 1,019 Hz audio, 1.18 s each, 16.5 s | **33.8 KB** at most per clip (+16 B header) |
| Clips per night | cap 6 | **about 203 KB** per night |
| Optional privacy variant | decimate 2:1 to 4 kHz (2 kHz bandwidth), 2.0 KB/s | 17 KB per clip. **Built in v109**: pair averaging to 4,076 Hz, forced by the heap size, not chosen for privacy |
| Code size | ADPCM + tables about 380 B; trigger/gates about 220 B; flash staging about 350 B; upload callback and sync hook about 300 B; opt-in switch about 150 B | **about 1.4-1.8 KB** (budget 2.5 KB) |
| RAM | staging ring 4 x 604 B = 2.4 KB (extend the YOW slot, same four pointer patches as before, `0x0E2BC`, `0x5DBB4`, `0x28130`, `0x28278`) + task stack about 1 KB | about 3.5 KB (heap shrinks 94.8 to 91.3 KB) |
| Flash | 6 clips = 203 KB, about 14% of the 1.37 MiB stock raw-data ring | |
| Upload | 2 clips per sync at most; 34 KB each through the stock TLS path | 1-2 s each (inferred) |
| CPU | ADPCM per block under 1 ms of a 147 ms budget | under 1% |

**Status of this table:** v109 implements the RAM-only variant with a 4,076 Hz clip sized to the free heap, not the flash-staged design above (rows for flash, ring and task stack do not apply). See [FIRMWARE_RESEARCH.md](FIRMWARE_RESEARCH.md), v109.

**Privacy controls (all must hold):**
1. **Off by default.** No NVRAM item = off. A fresh or reset mat never records.
2. **Opt-in is set only by the hub**, through a signed message (siphash-authenticated like the existing UDP control, or a new `X-Yow-Cmd` such as `clips_on` / `clips_off`; the command table at `0x43A0` already carries `live`/`ble`/`reboot`). Stored in a new YOW NVRAM item next to `0x1F2`. HA exposes it as an explicit switch plus an auto-off timer (for example "record for the next 3 nights").
3. **The existing microphone switch is the master kill.** `mm` true (HA "microphone snoring" off) means no clip, ever, enforced in firmware.
4. Only inside snoring episodes while in bed, at most 6 per night.
5. Hub keeps clips for a short fixed time (suggest 7 days) and exposes a delete action. Do not log clip contents.
6. Honest limit: 8 kHz audio contains intelligible speech. The 4 kHz variant lowers intelligibility but does not make it safe. A visible cue is worth considering (the mat has an LED driver, shell module `ktd2026` `0x21C39`).

### 2.7 Open questions (A)

1. ~~Heap high-water mark and largest free block on a real night.~~ Measured with build `108` on one mat: total 94,808 B, idle free 24,152 B (lowest idle 24,056 B), 22,856 B free at the asleep/awake push, allocator low-water mark 13,184 B, so a sync costs up to about 10,968 B. Whether that dip recurs at every sync is open; v109 measures it (`sc`).
2. Real sample amplitude (scale to 16 bit: `>>8` may crush quiet breathing; need a peak reading).
3. ~~Flash chip size, erase/program times, raw-ring start offset, and whether the stock raw module accepts a custom type.~~ Resolved as "not provable offline": the raw-data module is a task fed by a typed request queue (builder `0x249EC` takes types 1 to 3, `0x24BBC` folds 3 into 2, oldest-item search `0x25000`), so a new type needs get-side support too. The recorder therefore stages in RAM only.
4. ~~Exact callback prototype of `0x31A0C`/`0x31354`.~~ Resolved: `ws_post_bin(type, resp_buf[256], body_cb, ctx)` returns 0 on HTTP success; `body_cb(uint8_t *buf, uint32_t max, void *ctx)` returns bytes written (at most 256), 0 ends the body; the reply is parsed by `0x31504(resp, &status)` (0 = parsed, status 0 = OK). The stock URL is `maint?action=store&source=1&type=%d&format=bin`.
5. ~~Shell-table length field and whether any dead-code hole is reached through a RAM function pointer.~~ Partly resolved: the table is addressed by start and end pointers (`0x41E0..0x43A0`, 8 bytes per entry, 56 slots); the closure is reproducible with `firmware/tools/shell_closure.py` and the only outside references into the three chosen holes are their table entries. The RAM-pointer question stays open until the `107t` trap night.
6. Does the hub's `/maint` reply keep the session alive after a clip upload of up to 34 KB (`_cmd_headers`, `hub.py:1105`). Still open (needs a real upload).

---

## 3. Feature B: live heart rate and breathing

### 3.1 What the stock firmware computes (verified)

Pressure runs at **25 Hz** (the 50-sample batch is 2 s; presence updates every 250 samples). Per pressure sample the AURA step `0x44CE8` runs many small DSP blocks. Two kinds of result matter:

| Result | Where | How often it changes |
| :--- | :--- | :--- |
| **Heart-rate period** | AURA ctx `0x1FFF0E78 + 0xC`; HR in 0.1 bpm is `150000 / period` (getter `0x44E9C`). Period is searched by autocorrelation over lags `0x87..0x192` (clamped to 37..111 bpm) in `0x45138`. Initial value `0x10C`. | **every 500 samples = 20 s** (gate `0x45188`) |
| **Breathing period** | AURA ctx `+0x294`; RR in 0.1 breaths/min is `150000 / period` (getter `0x44EAC`), tracker `0x54D0` (lags `0x1E0..0x708`) | **every 500 samples = 20 s** (`0x5530`) |

So **RAM does not hold a continuously updated instantaneous HR/RR**. It holds a 20-second-cadence estimate, built over a longer window. The processing task reads both getters every 10 batches (about 20 s), logs "[AURA_ALGO] ... HR %02ld,%ld / RR ..." and stores them at `0x1FFF2DD4` (HR x10) and `0x1FFF2DD0` (RR x10); three such values per minute feed the median in the minute record (HR at record `+8`, RR at `+0xC`). The debug names `hr_1..hr_8`, `rr_1`, `rr_2` (table `0x5DE74..0x5DF3C`) are columns of the debug CSVs, not live RAM variables.

### 3.2 What the telemetry fields really are (verified from `0x458CC`)

The presence step builds a 17-word feature vector at ctx2 `+0x2C0..0x303` (ctx2 = `*(0x1FFF0E78 + 0xB04)`), **once every 250 samples (10 s)**, then runs the presence forest and stores its output at `+0x306`. The names match the debug feature table order (`pft_*`):

| Telemetry name | Offset | Physical meaning | Updates |
| :--- | :--- | :--- | :--- |
| `hr2` | `+0x2C8` | feature index 2 = `pft_hr_score_sum` (score of the heart-rate period search; unitless) (inferred from table order and copy pattern) | 10 s |
| `bcg_amp` | `+0x2E8` | feature index 10 = `pft_resp_dsp` (breathing-band amplitude); not heartbeat amplitude (inferred) | 10 s |
| `dp_norm` | `+0x2F8` | feature index 14 = `pft_pos2` (normalised pressure position) (inferred) | 10 s |
| `p_forest` | `+0x306` (int16) | presence forest output, 0..1024 (the hub divides by 10.24 for percent) | 10 s |
| `press` | per sample (argument of the hook) | pressure in mmHg x 100, one sample | 25 Hz |
| `p_dc` | `press - drift` (`drift` = ctx2 `+0xC`, slow baseline) | per sample | 25 Hz |

Important for the card: these four features are **snapshots that change only every 10 s**, even though the frame is sent at 1-10 Hz. They are presence evidence, not heart rate.

`livezcr` (DB `0x18F`) has no reader in the app image (section 2.3), so it does not change what the mat computes (the hub no longer sends it). The ZCR debug features (`pft_mvt_zcr`, `pft_resp_zcr`) are computed always.

### 3.3 Option (a): compute HR/RR in the hub from the existing stream (recommended)

The v104 stream already carries `press_mmhg100` (latest sample) in every frame, 1-10 Hz, signed with siphash, TTL 12 s renewed by keepalives (`hub.py:1115-1150`, `calibration.py`). Firmware cost: **0 bytes**. The device already keeps Wi-Fi awake for the stream (`keep_live`, `WIFIM_STATE == 4`).

Hub compute (inferred design):
1. Keep a 60 s ring of `(uptime_ms, press)`; resample to a clean 10 Hz grid using `uptime_ms` (frames can be lost; `tx_seq` shows gaps).
2. Subtract a 3 s moving average, band-pass: heart 0.7-2.5 Hz, breathing 0.1-0.5 Hz.
3. Every 1-2 s, over the last 20 s: autocorrelation (or zero-padded FFT with parabolic peak interpolation); heart peak must beat its neighbours by a set ratio, else report "no signal". Median of the last 5 estimates smooths jumps.
4. Output: HR and RR with a confidence number, the filtered waveform (decimated), and `in_bed`/`p_forest` from the frame.

Limits:
- At 10 Hz the Nyquist limit is 5 Hz: the heartbeat fundamental (0.7-2.5 Hz) fits, higher BCG harmonics alias in. Frames are timer-driven samples of a 25 Hz signal with no anti-alias filter (inferred: jitter up to about 40 ms; harmless at these rates).
- Warm-up is one window: first estimate after about 15-20 s. The card must show "measuring".
- Whether BCG amplitude clears the 0.01 mmHg quantisation on a real bed is **(unknown)**; check with a recorded `_calib_history` (the hub keeps only 300 frames = 30 s at 10 Hz).

Update rate the card can expect: waveform 10 Hz; HR/RR numbers about 1 Hz (new value every 1-2 s, built from 20 s of data).

### 3.4 Option (b): add fields to the telemetry frame

- The 64-byte frame has no spare bytes (`calibration.py` `TELEM_FMT`: `...H H H I Q` ends with `echo_seq` then the tag at 56). Two u16 fields (`hr_x10`, `rr_x10` from `0x1FFF2DD4`/`0x1FFF2DD0`, or computed as `150000 / ctx[0xC]` and `ctx[0x294]`) would replace `dp_enter_min` and `p_forest_enter` (which only echo the hub's own config). Cost: about **40 B** of code, plus a hub parser and a version bump of the frame.
- Benefit is small: the value only changes every 20 s and equals what the minute record already carries (`hr` median of three). It is a cross-check and a seed, not a live view.

### 3.5 Option (c): 25 Hz waveform frame (only if 10 Hz proves too coarse)

New frame type that packs 24 samples as int16 deltas (about 1 s of data, 48 B) in one 64-byte datagram per second. Hook stores one sample per call (about 20 B), the packer is about 120 B, plus a state-slot extension of about 64 B (heap start moves, same four pointer patches as 2.6). Total about **250-350 B**, within the 440 B free. It also sends **fewer** packets than 10 Hz mode, so Wi-Fi is quieter. The hub gets a full-rate waveform and the same HR/RR code improves.

### 3.6 Wi-Fi awake, mic, power, heat

- The stream needs Wi-Fi in state 4 for the whole session; each session is capped at 900 s by the hub; frames are 64 B at most 10 per second, negligible airtime.
- The mic is blanked the whole time the mat is in bed (section 1.4). Snoring minutes during a live view carry no audio evidence.
- Power and heat: not measured, but the mat is mains powered and the added radio load is small (inferred).

### 3.7 Recommendation (B)

Ship (a) now with no firmware change. Add (c) only if a recorded night shows the 10 Hz path cannot hold a heartbeat. Skip (b) unless a stock-algorithm cross-check is wanted.

### 3.8 Open questions (B)

1. Is the heartbeat visible at 10 Hz frame sampling on a real bed (record 5 min with a person on the mat, compare against a known pulse)?
2. Frame timing: how steady is `uptime_ms` spacing at 10 Hz?
3. Do the stock `ctx+0xC` / `ctx+0x294` periods agree with the hub's estimate? (A step-0 probe frame would answer it.)

---

## 4. Step 0: a measurement build (about 60 B)

**Status (v106, built, not yet flashed):** free heap now (`hf`), minimum ever free heap (`hm`) and the per-minute-window microphone peak (`mp`) ride on the sleep push events; see `FIRMWARE_RESEARCH.md`, section "v106". `hr_x10` / `rr_x10` were left out.

Before any clip code, a small probe release answers the unknowns that block A and cross-checks B. It reuses telemetry fields that only echo hub config:

- `min_ever_free` (`0x1FFF3890`) and `free_now` (`0x1FFF3894`) as u32 each, sampled during a normal night.
- Peak `|x|` of the raw 24-bit samples per minute, to fix the 16-bit scale.
- `hr_x10`, `rr_x10` from option (b), for the comparison in 3.8.

Fits in the 440 B free space.

---

## 5. Suggested order of work

1. Step 0 probe build (section 4), one night on the spare mat.
2. Hub: HR/RR compute and card view (option a); no firmware needed. In parallel, hub `/maint` binary branch with `Session-Id` header.
3. Builder: multi-hole linking; trap-fill the two chosen shell holes; one night.
4. Clip recorder v1 (built as v109): RAM-only, 8 to 56 blocks sized to the free heap, opt-in, mic-mute gate, upload through `0x31A0C`.
5. Clip recorder v2: flash staging, only if the sized RAM clip proves too short (step 0 showed the heap is tight).

## 6. Evidence index

| Claim | Address |
| :--- | :--- |
| Mic hook, I2S request, rate, ring | `0x080AE`, `0x7DA4`, `0xF794`, `0xF8A2`, ISR `0xF6F5`, callback `0x7AE5` |
| Snoring detector, flag | `0x45F00`, `0x59112`, flag `0x1FFF2730`, record byte `+0xA` at `0x307CC` |
| Mic mute | DB `0xF4`: `0x31F20`, `0x307F0` |
| HR/RR tracker and getters | `0x45138` (gate `0x45188`), `0x54D0` (gate `0x5530`), `0x44E9C`, `0x44EAC`, storage `0x1FFF2DD4`/`0x1FFF2DD0` |
| Presence feature vector | `0x458CC` (every 250 samples, forest store `0x459D8`) |
| Heap | `0x225B0`, `0x22664`, `0x226D4`, counters `0x1FFF3890/3894/388C`, descriptor `0x5DBB4` |
| UART shell gate | `0x77B4`, `0x26170`, `0x26114`, table `0x41E0..0x43A0` |
| Raw-data ring size | `0x15E000` at `0x24234..0x243EE` |
| Stock binary upload | `0x31A0C`, strings `0x753A6`, `0x753D9`, callers `0x31B0A`, `0x31B78`, `0x31BF8`, `0x48764` |
| Debug mask / raw enable | getter `0x1F3B8`, DB `0x5B`, bit 4 at `0x31EF6` ("[WS] Raw data enabled") |
| Hub side | `hub.py` 553-740 (UDP control, frames), 1518 (`_merged_params`), 1765 (`_handle_maint`); `calibration.py` 13-184 |
