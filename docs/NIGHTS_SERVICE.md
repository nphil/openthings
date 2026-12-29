# Nights for Other Apps: `openthings.get_nights`

A read-only Home Assistant service (OpenThings 0.13.0 or later) that returns the stored nights of your sleep mats. Use it to show them in another app, in a script or in a template. The values are the ones the sleep card shows, already corrected for a partner on the same bed. The WebSocket commands of the card are internal and can change at any time; this answer is meant to be built on.

It only answers inside Home Assistant. Nothing is sent anywhere by OpenThings.

## Call

```yaml
action: openthings.get_nights
data:
  since: 1789900000
  limit: 7
response_variable: sleep
```

| Field | Meaning |
|---|---|
| `device_id` | One mat or a list of mats (Home Assistant's device id). Without it: every sleep mat. An id that is not an OpenThings sleep mat is an error. |
| `since` | Only nights that end at or after this time. Default 0: no limit. |
| `limit` | At most this many nights per mat, 1 to 50, default 14. |

All times are whole seconds since 1970 in UTC. A minute is named by its start, and every range is `[from, to]` with `to` not included.

## Answer

Made-up example: Alex has a finished night with everything known, Sam is still in bed and the mat has not sent its temperature yet. Lists are shortened.

```json
{
  "mats": [
    {
      "id": "0f3c5a7e9b1d42c68a0e2f4b6d8c1a35",
      "name": "Alex's sleep mat",
      "sleeper": "Alex",
      "side": "left",
      "nights": [
        {
          "id": "2025-01-31_2310",
          "revision": "5d0c1f7a92e4b836",
          "in_progress": false,
          "in_bed_from": 1790046600,
          "in_bed_to": 1790074800,
          "asleep_from": 1790047500,
          "asleep_to": 1790074200,
          "score": 82,
          "asleep_minutes": 437,
          "light_minutes": 239,
          "deep_minutes": 96,
          "rem_minutes": 102,
          "snoring_minutes": 12,
          "stages": [
            [1790046600, 1790047500, "awake"],
            [1790047500, 1790049600, "light"],
            [1790049600, 1790052000, "deep"]
          ],
          "out_of_bed": [[1790060400, 1790060700]],
          "estimated": [[1790065200, 1790066400]],
          "heart_rate": [[1790046600, 64.0], [1790046660, 63.0]],
          "breathing": [[1790046600, 15.0], [1790046660, 14.5]],
          "hrv_rmssd": [[1790047500, 41], [1790047560, 43]],
          "mat_temperature": [[1790046600, 24.5], [1790046660, 24.6]]
        }
      ]
    },
    {
      "id": "7b2d4f6a8c0e41539d7f1b3a5c7e9d02",
      "name": "Sam's sleep mat",
      "sleeper": "Sam",
      "side": "right",
      "nights": [
        {
          "id": "2025-01-31_2342",
          "revision": "c41b7e09d3a852f6",
          "in_progress": true,
          "in_bed_from": 1790048520,
          "in_bed_to": 1790075400,
          "asleep_from": 1790050200,
          "asleep_to": 1790075400,
          "asleep_minutes": 415,
          "light_minutes": 231,
          "deep_minutes": 88,
          "rem_minutes": 96,
          "snoring_minutes": 0,
          "stages": [[1790048520, 1790050200, "awake"], [1790050200, 1790051700, "light"]],
          "heart_rate": [[1790048520, 58.0], [1790048580, 57.0]],
          "breathing": [[1790048520, 13.0], [1790048580, 13.5]]
        }
      ]
    }
  ]
}
```

**A value that is not known is left out.** There is no `null`, and a 0 is a real 0. Only `id`, `name` and `nights` of a mat and `id`, `revision`, `in_progress`, `in_bed_from` and `in_bed_to` of a night are always there.

| Mat | Meaning |
|---|---|
| `id` | Home Assistant's device id. It stays the same as long as the mat is not removed from Home Assistant. |
| `name` | The mat's name in Home Assistant. |
| `sleeper` | The name of the person linked to the mat in the card's settings. |
| `side` | `left` or `right`, for a mat with a side. |
| `nights` | Newest first. Naps are nights of their own. |

| Night | Meaning |
|---|---|
| `id` | Stays the same for this night. It is unique per mat, not across mats. Do not read a time from it. |
| `revision` | Changes whenever anything in this night changes. Compare it for equality only. |
| `in_progress` | `true` while the night is running. It ends when the mat closes the night, at the latest 45 minutes after the sleeper got up, so a short trip to the bathroom does not end it. |
| `in_bed_from`, `in_bed_to` | First and last time in bed. In a running night `in_bed_to` is the newest minute received, and a mat sends its minutes only about every half hour while its sleeper lies still. For "in bed now" use the mat's `In bed` sensor. |
| `asleep_from`, `asleep_to` | Falling asleep and the last waking up (in a running night: so far). Missing when nobody slept yet. |
| `score` | Sleep score, 0 to 100. Missing while the night is running. |
| `asleep_minutes`, `light_minutes`, `deep_minutes`, `rem_minutes`, `snoring_minutes` | The totals the card shows. Use these instead of adding up the lists: on some nights they come from the mat's own summary and can differ from the minutes a little. `snoring_minutes` is missing when the microphone was off. |
| `stages` | `[from, to, "awake" \| "light" \| "deep" \| "rem"]`, in order. |
| `out_of_bed` | Times out of bed between `in_bed_from` and `in_bed_to`. A time that is in neither `stages` nor `out_of_bed` has no data. |
| `estimated` | Sleep that OpenThings worked out without a heartbeat, on a shared bed. It is part of `stages` too; show it as less certain. |
| `heart_rate`, `breathing`, `hrv_rmssd` | `[time, value]` for each minute with a valid reading: beats per minute, breaths per minute, milliseconds. |
| `mat_temperature` | `[time, °C]` measured inside the mat. Its own electronics warm it, so it is neither the temperature of the bed nor of the sleeper. |

Left out on purpose: sound clips, and the breathing disturbance and AFib values, which are experimental.

## Keeping a Copy Up to Date

Nights change after they end: the mat's more exact minutes arrive up to 6 hours later, the partner's mat can correct them, and a new version of OpenThings may rate old nights anew. Rarely, two nights are joined or one is split.

1. Ask with `since` a few days back, for example every hour, and every few weeks without `since`.
2. Replace a stored night whose `revision` changed.
3. Delete stored nights that end at or after `since` and are missing from the answer, unless the answer reached `limit`. Then this holds only for nights newer than the oldest one in the answer.
4. Keep a night with `in_progress: true` out of averages and history until it is `false`.
