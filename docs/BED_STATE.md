# Bed-state scorecard

How well does the live state of one sleeper (Away, In bed awake, Asleep) match what the mat's own data says happened? `tools/bed_state_score.py` answers that with numbers, so a change to the hub or the firmware can be judged against a baseline instead of a feeling. It never changes detection logic and never talks to Home Assistant or a mat: it reads one export file.

Files: `tools/bed_state_score.py` (ground truth, metrics, report), `tools/bed_state_replay.py` (`--replay`), `tests/test_bed_state_score.py` (rules on synthetic rows). Current baseline: [ROADMAP.md](ROADMAP.md#bed-state-scorecard-baseline). The `Bed state` sensor ([ARCHITECTURE.md](ARCHITECTURE.md#bed-state-one-sensor-per-mat)) is scored against that baseline in [Bed state sensor results](#bed-state-sensor-results) below.

## Run it

```
uv run -q --no-project --python 3.14 python tools/bed_state_score.py export.json \
  --notes truth.txt --utc-offset -5 --since 2026-12-16T00:00 --replay \
  --entity-prefix right=<prefix of the right mat's entities> \
  --entity-prefix left=<prefix of the left mat's entities>
```

`<prefix>` is the entity id between the domain and the suffix, for example `binary_sensor.<prefix>_in_bed`. `--since` makes the headline block cover the newest build only (every night is still printed in short). `--engine-root <checkout>` replays that checkout's engine instead of this one. `--load-fraction` and `--load-floor` move the weight threshold (sensitivity runs). `--json out.json` writes the numbers. Standard library only; the replay imports the integration's own modules.

The export is one JSON file with three parts, all read-only:

- `mats.<right|left>.nights[]`: per night `summary` (from the `openthings/get_sleep_history` WebSocket command) and `detail` (from `openthings/get_night_detail`, with `series.t/stage/hr/rr/press_mean/mvt_score`).
- `ha_history`: entity id to `[[iso time in UTC, state], ...]` from the Home Assistant history API (`/api/history/period/<start>?filter_entity_id=...&minimal_response`) for the mat's `in_bed`, `likely_asleep`, `asleep`, `mat_pressure` entities and the shared-bed sensors.
- `hub_log`: the integration's lines from the Home Assistant log (`/api/error_log`, needs `custom_components.openthings` at `info`). Only `Event ingested`, `Maint ingested` and `hub listening` lines are read. Without it the replay rebuilds events from history alone and the live-rows-only tail (below) is not marked.

Never restart Home Assistant or touch a mat to take an export. Keep the export and the notes file out of the repository: they hold a home's presence history.

The optional notes file holds what the owner knows. One line per stretch, `#` starts a comment:

```
<mat> <start-iso> <end-iso> <away|awake|asleep|ignore>   # free text
```

Times without an offset use `--utc-offset`. A note overrides the mat's rows for those minutes (and says so in the report); `ignore` removes the minutes from scoring when the truth is unknown.

## Ground truth, per minute and mat

The reference is the mat's own per-minute rows, not the live entities.

- **In bed** when the minute's stage is not 15 (the firmware's "nobody") or the mat is clearly loaded. Loaded means pressure over the empty bed of at least `max(8 mmHg, 25 % of the night's lying load)`. This is what keeps a sit-up in bed (B17): stage 15 because the heartbeat is lost, but 12 to 22 mmHg still on the mat. The empty bed is the pressure of the empty rows before getting in (rows before the first rise of 3 mmHg) and after getting out (the first exit row dropped), interpolated between them; an after-exit value more than 10 mmHg above the before-entry value is dropped (somebody was still on the mat). The lying load is the median of stage 1 to 3 minutes minus empty.
- The weight rule is used only when the lying load is at least 20 mmHg over empty. Otherwise (the early low-contrast nights) stage alone decides and the night is listed as "weight rule off".
- An empty stretch of under 3 minutes inside a stay is a weight dropout, not an exit. A hole in the rows of up to 3 minutes inherits the minute before; a longer hole is away only if both sides are away, otherwise unscored.
- **Asleep** when in bed, stage 1 to 3, and between the night report's `sleep_start_ts` and `sleep_end_ts`. An awake run of under 5 minutes between sleep is smoothed into sleep. Everything else in bed is In bed awake.
- Minutes newer than the newest 6-hourly CSV came live only (no finished stage rules). They are marked pending (`series.pending`, `live_only` on the sample) and counted separately in `vitals_coverage`, which judges heart and breathing rate on the CSV-confirmed minutes only.
- Minutes with no mat rows are not scored (a shown in-bed stretch with no rows is listed as "no mat rows to judge") unless a note covers them.

Threshold evidence: the B17 episode is 15 to 20 mmHg over empty, and the empty bed itself moves by about 9 mmHg, hence the 8 mmHg floor. On the 2026-12-19 export, moving the share from 25 % to 60 % changes the right mat's false-Away total over all nights from 177 to 161 minutes and the left mat's from 96 to 39; from 15 % to 40 % the newest four nights give the same false-Away episodes. Long loaded stretches with no heartbeat (20 minutes or more) are flagged "truth uncertain" in their cause, because they could be a person sitting on the edge or an object.

## What the live state is

From the export's Home Assistant history. `in_bed` off is Away. `in_bed` on is Asleep when the `asleep` entity is on, otherwise In bed awake.  `unavailable` (the in-bed entity, or the asleep entity while in bed) is its own outcome, never counted as Away. The shown state of a minute is the state in force 30 s into it. `likely_asleep` is scored on its own as information. Minutes before the first record of the in-bed entity are not scored. The `Bed state` sensor exists only in the replay (Home Assistant's history in the export predates it): every state but `away` counts as in bed, `asleep` as asleep, and the minutes Home Assistant showed Unavailable are copied in, so presence is scored identically to the entities.

## Metrics and targets

Per mat, per night and in total. Entry is timed from the first in-bed minute of a stay that follows a real away minute, exit from the first away minute after it (neither when a note decided that edge). The targets get +30 s for the resolution of the rows (entry, exit) and +60 s for the hub tick (asleep, awake). Asleep onset is timed only for sleep episodes of 15 minutes or more, and only when the entity existed and was available at that moment; no change within 15 minutes of the truth counts as missed.

| Metric | Target |
|---|---|
| Entry shown | within 1 min (counted on time up to 90 s) |
| Exit shown | within 2 min (150 s) |
| False Away while in bed | 0 minutes (the first 2 minutes of a stay and 3 after an exit belong to entry and exit) |
| Asleep turns on | within 10 min of the real onset (660 s) |
| Asleep turns off | within 5 min of waking (360 s), for wake-ups of 10 min or more |
| Unavailable while in bed | 0 minutes |
| Minutes in the wrong state | listed by kind: false Away, false in bed, shown asleep while awake, shown awake while asleep, unavailable |

Wake-ups under 10 minutes still count as minutes shown asleep while awake, but are not timed: the mat's own stage reads awake for 5 to 12 minutes while its sleep flag still says asleep, and the hub waits 5 minutes for an awake push by design.

Every false-Away episode, shown-asleep-while-awake and shown-awake-while-asleep stretch, and every late or missed asleep/wake, is listed with its times, the rows behind it (load, stage, heart rate) and a cause: B17 (sit-up reported as out of bed), B20 (re-entry ended by lagging empty rows), B5 (the mat reads the partner), B4 and B8 (no asleep or awake push), the 10 minute confirm (by design), a restart gap, firmware without the sleep push, or "unclassified, read the rows". A stay that Home Assistant held In bed with no rows at all is listed under its own heading.

## Replay

`--replay` feeds the exported rows and events to the real `SleepEngine` and `dual_mat_fusion.live_partner_signal` in the order `hub.py` does (`_handle_event` ticks before and after the event, `_handle_maint` ticks after, `_handle_measure` does not tick, the 60 s timer runs `_tick_sleep` for both mats with the partner signal refresh). The hub itself is not imported (it needs Home Assistant), so `HubModel` mirrors those paths: change one and the other together. The replayed in_bed, likely_asleep and asleep timelines are scored like Home Assistant's, and the report gives the share of minutes with the same shown state and the disagreements of 3 minutes or more with a reason.

How the inputs are rebuilt, and where it is approximate:

- **Rows** come from the export's series. When to deliver each row is read from the history of the mat pressure entity (it shows the newest row of each upload, so each update is matched to a row by value and time and every older row not yet seen arrives then); rows with no matching update get a modelled time. The series stop at the end of each night, but the mat keeps uploading idle rows and an empty row decides presence, so idle rows between nights and after the last night are rebuilt from the pressure updates that matched no row, the newest one being the upload's own minute.
- **Events** are exact where the hub log has them (a window of the newest hours). Elsewhere they are rebuilt from history: every in-bed change is an in-bed or out-of-bed event, `likely_asleep` on or off an asleep or awake push (epoch the minute before arrival, as the log shows). A row-derived change outside the log window therefore replays as an event, and agreement there mostly says the rebuild is consistent. The log window is the fair test.
- The exit rule of firmware 111 and newer (an empty row does not end a stay the mat announced, see [ARCHITECTURE.md](ARCHITECTURE.md)) is not replayed: the export does not say which firmware a mat ran, so the replay uses the row rule and can show a false Away that the hub no longer has.
- The push capability follows the first appearance of the `likely_asleep` entity (older firmware used rows).
- **Not replayed:** the 6-hourly CSV uploads, activity and summary uploads, hub restarts, and the mat going silent (Home Assistant's own unavailable stretches longer than a minute are copied in, since the mat's keepalive traffic is not in the export). The export series are the finished nights (the fusion rules already rewrote stages), so the live path sees corrected stages.
- The 60 s timer phase is the hub's start time from the log.
- **Bed state**: `run_replay` returns `(entities, info, bed_state)`; the third item is the `Bed state` timeline scored in the same terms (`None` for an engine without the sensor, such as `--engine-root` on an older checkout). `HubModel.bed_state` reads `SleepEngine._bed_state_fields()` after each tick; the report prints a second scorecard block without the cause ranking (those causes are written for the `Asleep` entity) and `--json` carries it as `replay.bed_scores`.
- Nights before the sleep push firmware (the push start is read from the first `likely_asleep` record, 2026-12-13 for both mats) cannot be replayed for sleep: their `Asleep` came from the 6-hourly CSV, which is not replayed, so the replay of `main` and of `Bed state` both miss thousands of minutes there. Compare sleep numbers from the push start on (`--since 2026-12-13T23:00`).

Validation on the 2026-12-19 export: the engine of the commit before the B20 fix (what Home Assistant ran) reproduces both B20 false-Away episodes and agrees with Home Assistant on 100 % of the minutes inside the log window on both mats (99.7 % and 99.0 % over the whole window since 2026-12-16, the rest being Home Assistant restarts and one stretch Home Assistant held In bed with no rows). The same replay with the engine of `main` shows both episodes gone, which is the effect of the B20 fix. To judge a change: replay a checkout of the version that took the export first (expect close to 100 % inside the log window), then the change, and compare the two scorecards.

## Bed state sensor results

Same export (2026-12-19), owner notes applied, times UTC-5, `--replay`; "Home Assistant" is what the live entities (`In bed` plus `Asleep`) showed, "replay of main" is the entities' code replayed, "Bed state" the new sensor replayed. They agree with each other on presence by construction (entry, exit and false Away are the same in all three; the replay of main differs from Home Assistant only by the B20 fix). Wrong minutes are false asleep + missed asleep + false Away + unavailable + false in bed.

Newest four nights (`--since 2026-12-16T00:00`):

| | Right mat: Home Assistant | replay of main | Bed state | Left mat: Home Assistant | replay of main | Bed state |
|---|---|---|---|---|---|---|
| Minutes scored | 1,805 | 1,805 | 1,805 | 1,582 | 1,582 | 1,582 |
| Entry on time / exit on time | 3 of 4 / 3 of 3 | same | same | 4 of 4 / 3 of 3 | same | same |
| Asleep on within 10 min | 5 of 6, median 5.3 min | 5 of 6, 5.3 | 5 of 6, median 1.8 min | 4 of 5, median 10.4 | 4 of 5, 10.6 | 4 of 5, median 3.6 min |
| Asleep off within 5 min | 0 of 3 | 0 of 3 | 0 of 3 | 0 of 1 | 0 of 1 | 0 of 1 |
| Shown asleep while awake (min) | 106 | 105 | 113 | 25 | 25 | 28 |
| Shown awake while asleep (min) | 38 | 38 | 24 | 104 | 105 | 84 |
| False Away + unavailable + false in bed (min) | 30 | 18 | 18 | 11 | 2 | 2 |
| Wrong minutes | 174 | 161 | 155 | 140 | 132 | 114 |

Both mats: 314 wrong minutes (Home Assistant), 293 (replay of main), 269 (Bed state), 8 % fewer than the same code replayed. Since the push start (`--since 2026-12-13T23:00`, the 6 nights up to the export): 424, 405 and 353, 13 % fewer. Asleep on within 10 min in that window: right 10 of 11 in all three, left 7 of 8 in all three; the median delay falls from 10.6 to 3.6 min on the left mat and stays at 0 on the right (most right-mat onsets were already on time). Asleep off: 0 of 4 and 0 of 2 in all three.

What changed, episode by episode (push start window, both mats): each of 9 onsets that `Asleep` showed 11 min late (4 on the right mat, 5 on the left) is now 4 min late, 63 minutes saved. Three things got worse: the 2026-12-16 right mat sit-up stretch by 7 minutes (68 against 61 min shown asleep while awake), and two onsets whose push was withdrawn after more than 3 minutes by 1 and 3 minutes (right 12-17 03:40, left 12-19 04:20). Total false asleep rises from 130 to 141 minutes (newest nights) and from 184 to 195 (push window): the price of the 3 minute confirm. Net 52 fewer wrong minutes (405 to 353).

The whole gain is the shorter confirm: the same sensor with the entities' 600 s confirm replays to exactly the entities' 293 and 405 wrong minutes. The other rules (a withdrawn false start turns it off at once, the partner signal, the row heal, away from `In bed`) tie with the entities on this data; they are there so the shorter confirm does not cost more than it earns. Confirm sweep, wrong minutes (newest nights / push window, false asleep in the push window): 60 s 263 / 335 (204), 120 s 267 / 347 (198), 180 s 269 / 353 (195), 300 s 274 / 366 (190), 600 s 293 / 405 (184).

Sensitivity, newest four nights (wrong minutes, both mats): leaving out the right mat 2026-12-16 02:16 to 03:36 (the sit-up on a laptop; the export holds rewritten rows there, so a row rule looks better than it would live) gives 252 (Home Assistant), 232 (replay of main), 201 (Bed state); also leaving out the left mat 2026-12-17 03:45 to 04:58 (the partner-reading signal was on while the mat's own rows said asleep, so the truth is ambiguous) gives 180, 160, 129.

What it does not fix, newest four nights (wrong minutes of the 269): wake-ups that the mat only reveals when you leave (right 12-17 08:25, 12-18 05:43 and 10:04, 12-19 09:01, left 12-18 02:46 and 07:15: 66 min, no awake push ever came), the 72 min left mat 12-17 03:45 (partner-reading case, the mat's own push was dropped), one onset with no push and rows 10 to 40 min late (right 12-18 00:49, 16 min), the 2026-12-16 sit-up (68 min), the 14 min unavailable stretch after a Home Assistant restart and the false Away of the B17/B20 cases.

Tried and left out, with the numbers: asleep off from 10 awake rows on push firmware (on 2026-12-15 the right mat read 18 awake rows ending 02:39, the sleeper was asleep again from 02:43, the next rows arrived 30 min later: 30 min worse; on 2026-12-16 it cut 31 min of false asleep and added 32 min of missed asleep right after); a 60 s confirm (6 fewer wrong minutes than 180 s on the newest nights and 18 fewer in the push window, but 9 more minutes of false asleep on the newest nights: 150 against 141); a still-awake percentage from the push evidence (only 7 non-entry pushes exist: real onsets read 24 to 59 %, the single false start 64 %, too few to calibrate); a lying-load veto (see ARCHITECTURE). Run the sweep again with more nights before moving the 180 s.

## Limits

- The truth is the mat's own data. Where the mat is wrong (the classifier says asleep while the sleeper is sitting up, the partner's heartbeat on a mat) only the notes file fixes that; the report names the minutes the notes decided.
- A few nights make a baseline, not a statistic; counts of wake-ups and entries per mat are small (single digits since the newest build).
- The `Bed state` numbers are from a replay of the finished-night rows, not from a live run of the sensor: live rows differ from the finished ones (the 2026-12-16 stretch above), and the rows-only path for firmware without the push could not be checked on real nights at all.
- Nights before the sleep push firmware (about 2026-12-14) are scored but show the older, row-based Asleep; read them separately with `--since`.
