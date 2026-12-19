# Bed-state scorecard

How well does the live state of one sleeper (Away, In bed awake, Asleep) match what the mat's own data says happened? `tools/bed_state_score.py` answers that with numbers, so a change to the hub or the firmware can be judged against a baseline instead of a feeling. It never changes detection logic and never talks to Home Assistant or a mat: it reads one export file.

Files: `tools/bed_state_score.py` (ground truth, metrics, report), `tools/bed_state_replay.py` (`--replay`), `tests/test_bed_state_score.py` (rules on synthetic rows). Current baseline: [ROADMAP.md](ROADMAP.md#bed-state-scorecard-baseline).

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
- Minutes newer than the newest 6-hourly CSV came live only (B6: no gain column, so heart rate is trusted too much, and no finished stage rules). They are marked provisional and counted separately.
- Minutes with no mat rows are not scored (a shown in-bed stretch with no rows is listed as "no mat rows to judge") unless a note covers them.

Threshold evidence: the B17 episode is 15 to 20 mmHg over empty, and the empty bed itself moves by about 9 mmHg, hence the 8 mmHg floor. On the 2026-12-19 export, moving the share from 25 % to 60 % changes the right mat's false-Away total over all nights from 177 to 161 minutes and the left mat's from 96 to 39; from 15 % to 40 % the newest four nights give the same false-Away episodes. Long loaded stretches with no heartbeat (20 minutes or more) are flagged "truth uncertain" in their cause, because they could be a person sitting on the edge or an object.

## What the live state is

From the export's Home Assistant history. `in_bed` off is Away. `in_bed` on is Asleep when the `asleep` entity is on, otherwise In bed awake.  `unavailable` (the in-bed entity, or the asleep entity while in bed) is its own outcome, never counted as Away. The shown state of a minute is the state in force 30 s into it. `likely_asleep` is scored on its own as information. Minutes before the first record of the in-bed entity are not scored. 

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
- The push capability follows the first appearance of the `likely_asleep` entity (older firmware used rows).
- **Not replayed:** the 6-hourly CSV uploads, activity and summary uploads, hub restarts, and the mat going silent (Home Assistant's own unavailable stretches longer than a minute are copied in, since the mat's keepalive traffic is not in the export). The export series are the finished nights (the fusion rules already rewrote stages), so the live path sees corrected stages.
- The 60 s timer phase is the hub's start time from the log.

Validation on the 2026-12-19 export: the engine of the commit before the B20 fix (what Home Assistant ran) reproduces both B20 false-Away episodes and agrees with Home Assistant on 100 % of the minutes inside the log window on both mats (99.7 % and 99.0 % over the whole window since 2026-12-16, the rest being Home Assistant restarts and one stretch Home Assistant held In bed with no rows). The same replay with the engine of `main` shows both episodes gone, which is the effect of the B20 fix. To judge a change: replay a checkout of the version that took the export first (expect close to 100 % inside the log window), then the change, and compare the two scorecards.

## Limits

- The truth is the mat's own data. Where the mat is wrong (the classifier says asleep while the sleeper is sitting up, the partner's heartbeat on a mat) only the notes file fixes that; the report names the minutes the notes decided.
- A few nights make a baseline, not a statistic; counts of wake-ups and entries per mat are small (single digits since the newest build).
- Nights before the sleep push firmware (about 2026-12-14) are scored but show the older, row-based Asleep; read them separately with `--since`.
