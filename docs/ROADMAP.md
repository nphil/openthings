# OpenThings Roadmap

What is running, which faults are known, and what comes next. B numbers are the fault numbers used in the changelog, the code and the other documents.

Observations from real nights are not part of this project (see `AGENTS.md`, Privacy). This page holds only what follows from them.

## State

- **Integration:** 0.14.2 is released. On a shared bed the night report no longer takes a partner who lies there first for the sleeper, and the learned limit for getting into bed follows each sleeper's usual weight. 0.14.1 before it: it asks a mat on firmware `131` for the whole night a few minutes after getting up, and the live view works right after a mat restarts. 0.14.0 before it: the mats learn their limits from the stored nights, a watch or other sensors can check a night, limb movements go to the person who moved, no score before there is sleep to judge, no "asleep" right after lying down again, the mat alone decides who is in bed, `Everyone asleep` for automations that wait for the last one, and the answer to the question of firmware `130`.
- **Recommended firmware:** `119`, offered to every mat. New mats are set up with `105`: the Wi-Fi join over Bluetooth was changed in `116` (B30) and has not run on a real mat since.
- **Trial firmware:** `131` (`130` that sends its stored minutes when asked) on the two test mats, with limits learned from the nights. `129` (16 second snoring clips) is built and tested, on no mat yet. All builds: [Firmware Status](ONBOARDING.md#firmware-status).
- **Next presence change, tested only in replays of the stored nights:** (1) someone shown to lie on the edge with nobody on the other side gets 90 quiet seconds instead of 18 before the stay ends; (2) a mat asks the hub a second time when nearly all weight is gone. Both changed only minutes that were wrong. They come as one build, on one mat first.

Before `130` can be recommended (it holds everything of `128`), several nights on two mats have to show:

1. Nobody in bed is reported away, also at the edge of the mat or propped up.
2. Getting up is seen within about 5 minutes, also with air left in the mat, and within about a minute beside a partner in bed.
3. The mat's own refill at noon reports nobody.
4. Heart rate, breathing and the minute rows are as complete as on `119`, with no restart.

## Open Faults

| Bug | Fault | Where | State |
|---|---|---|---|
| B5 | The rule that spots a mat reading the partner lets go late, up to 20 minutes after the sleeper is back on their own mat | Hub | Open. The breathing-rate limit drops out on a lightly loaded mat, and rows arrive only every 30 minutes |
| B7 | The mat says "asleep" for the first minutes of every bed entry and takes it back | Firmware (vendor classifier) | Handled in the hub: shown only if it still stands 4 minutes after lying down; counts as awake when the mat itself is 90 % sure of that |
| B8 | No awake message before getting up | Firmware (vendor classifier) | Open. The hub ends `Asleep` after 20 awake minutes without a break |
| B9 | A snoring clip can miss the snoring that started it | Firmware | Better since `123` (starts during the snoring, tries again). `129` records 16 seconds instead of 4 |
| B10 | Clips dropped for lack of memory are not reported | Firmware | Open, low |
| B12 | An empty mat loses about 1 mmHg an hour, and before `122` every restart pumped in about 10 | Firmware | Fixed in `122`; the loss itself is normal |
| B17 | Sitting up awake was reported as out of bed | Firmware | Fixed in `111` and later; more nights to confirm |
| B22 | The card updates slowly while someone is in bed: rows come every 3 minutes awake and every 30 asleep | Firmware (vendor cadence) | Open. The live view is real time. A small in-bed update would cost radio time, during which the microphone is off |
| B26 | The live view once stayed empty with someone in bed | Network or firmware | Open, not seen again |
| B30 | The Wi-Fi join test over Bluetooth used the factory address instead of the hub's | Firmware | Fixed in `116`, not yet proven on a real mat. The encrypted move over the check-in is the normal path |
| B34 | Air left in the mat after a night kept a stay going after its sleeper had left | Firmware, hub | Fixed in `128`; the hub also reads such an exit from the rows |
| B35 | The first Bluetooth connection between a proxy and a mat often fails, the next one works | Bluetooth | Open, low: the built-in retries get through |
| B36 | Getting up is missed while the partner lies close: the mat still feels their heartbeat | Firmware | Open. The partner rule of `125` with limits (from the nights in 0.14.0, or the guided calibration) covers part of it. It does not cover a short trip while the partner's faint heartbeat comes and goes: since `124` such a heartbeat holds a stay at any weight, and the rule lets go only when it is strong compared with the movement. `130` answers it: the mat asks whether the other side is occupied. First night: the one exit beside a partner was seen after about a minute and a half, before it took 6 to 13 minutes. More nights needed |
| B37 | The mat sometimes reports half the real heart rate for a few minutes | Firmware (vendor estimator) | A linked watch corrects it. Without one: open, low |
| B38 | Lying on the outer edge was reported as out of bed | Firmware | Open again. Fixed in `124` for a sleeper whose heartbeat the mat still feels; seen on `130` with about 4 mmHg left and nobody on the other side, for under a minute. Cause: the heartbeat score fell under 50 for some seconds; the partner limits had no part in it. The fix passes the replay (State, next presence change) |
| B39 | The partner getting in first, or lying towards the middle, also set off the other mat | Firmware | Open. The learned entry limit covers most of it. It failed once, when the partner's weight just passed the limit, and then their clear heartbeat also kept the answer of `130` from counting. Fixed in the hub in 0.14.2: the report recognises such a beginning, and the learning finds a limit that keeps it out (replay of all stored nights: no other minute changes). On the test bed it is not in force yet: too much of what was wrong on other nights would stay, just over what the learning allows before it offers new limits |
| B40 | Lying still but awake (a film, a phone) is recorded as light sleep | Firmware (vendor classifier) | Open. Studied, no rule possible from the mat alone: movement, breathing, heartbeat variability and every score of the classifier were compared between proven wakefulness and real sleep. The best one would find about one awake minute in five and call 5 % of real sleep awake; variability, which looked promising at first, failed on new data. What does correct the night is a linked "awake" signal, such as a phone in use |
| B43 | `Bed state` can say asleep for someone who lay down again and is awake: the early "asleep" of the mat is held for 4 minutes and then believed, even when newer minute rows say awake | Hub | Open. Small: it needs rows that are newer than the message to count before it is believed, checked on the stored nights so that no real falling asleep is shown later |
| B41, B42 | The mat took its own refill for a person, and such a stay never ended | Firmware | Fixed in `126` and `127`, both part of `128` |

Fixed and closed: B4, B11, B13, B14, B20, B21, B24, B25, B28, B31, B32, B33, B43. See `CHANGELOG.md`.

## Next, in This Order

One firmware change on a mat at a time, never with someone in the bed.

**A change to who is in bed has to be better in both directions.** Earlier fixes for "called away while in bed" were partly paid for with "still in bed after getting up". So a presence rule or limit goes onto a mat only if, on all stored nights of both mats, it calls nobody away more often, keeps nobody longer, lets nobody in falsely more often, and the total is clearly lower. Then one mat first, and back if real nights are worse: the replay sees one value a minute and has been too kind before.

1. **Nights on `131`** (it decides like `130`) with the learned limits on both mats: short trips out of bed beside a partner, and nobody on the edge called away. The known limit is described in FIRMWARE_RESEARCH, v130.
2. **A watch is linked to one test mat:** compare its nights with and without it. First result, two nights: while asleep, mat and watch agree nearly always; most corrections fall into the time before sleep and after waking, and the mat had always read too low.
   - **Several watches for one sleeper** (open): the link takes one heart rate sensor. Someone who owns two watches needs a list, and per night the one that was really worn: the one with the most readings in common with the mat. The proof of being awake counts from all of them. Build it when a second watch reports to Home Assistant, so that it can be tested on real nights.
   - A partner's watch needs nothing new, every mat has its own link. A watch of another brand helps when Home Assistant gets its heart rate every few minutes, best through `librewatch`.
3. **The 16 second clips of `129`**, joined with `130` under a new number, after `130` has shown the four points above.
4. **Free more room in the firmware** when a change needs it: about 21 KB of vendor console code is known to be unreachable (FIRMWARE_RESEARCH, v130).
5. **Raise the setup firmware** from `105`: reset a spare mat and complete the setup wizard with the recommended build.
6. **Firmware, from the review of `119`:** when the mat cannot read its replay history it drops a Wi-Fi change without a report. Answer with a storage error instead.
7. **Signing firmware offers and commands with the admin key** does not fit in the flash that is left (about 250 to 400 bytes needed); space has to be freed first. Reasoning in [FIRMWARE_RESEARCH.md](FIRMWARE_RESEARCH.md).

8. **Fewer live rules.** Once 128 or newer is recommended, remove `_rows_show_exit`, the 60 minute limit and the edge exception from the hub: the mat does it itself (ARCHITECTURE, Every live rule has to earn its place).

Needs nights, nothing to build first: B8, B9, B17, B38, and how the partner rule lets go (B5). The scorecard ([BED_STATE.md](BED_STATE.md)) puts a number on any change to the live state.

## Judging Sleep Stages

A watch is no reference for stages. Published tests against sleep-lab recordings: Withings Sleep Tracking Mat kappa 0.25 (75 people, doi 10.2196/50983), Garmin Vivosmart 4 0.21 and the first Withings ScanWatch 0.22 (62 people, doi 10.1093/sleepadvances/zpaf021). So do not tune the Sleep Score to a watch's score. Heart rate is different: there a watch is the better witness.

An app that uses `openthings.get_nights` next to a watch should take a night's times and stages from one device, never join two timelines.

## Long-Term Direction: Fully Own Firmware

The goal is a firmware written from scratch for the mat's hardware, with no vendor code in it. Until then every image is the vendor's v6201 plus the OpenThings patch, which is why the integration ships recipes and builds the image inside Home Assistant.

- **When that exists, the updater gets simpler, not different.** An image that is entirely OpenThings code can be published as a release file on GitHub. `async_ensure_firmware` then downloads that file and checks its pinned SHA-256 instead of downloading the vendor image and applying a recipe. The `Firmware` update entity, the bed rule, the named-version install and the Wi-Fi delivery stay as they are.
- **The vendor stock image stays archived** (local `firmware_archive/`, never published) as the reference for that work and to rebuild every patched image if the vendor download disappears.
- Not started. First steps would be the hardware map (MCU, pressure sensor, pump, microphone, Wi-Fi/BLE module) and which stock behaviours must be reproduced; see [FIRMWARE_RESEARCH.md](FIRMWARE_RESEARCH.md).
