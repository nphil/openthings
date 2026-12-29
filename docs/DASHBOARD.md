# Sleep Dashboard & Fallback Guide

OpenThings bundles and automatically registers `custom:openthings-sleep-card` inside Home Assistant (`<ha>/openthings/openthings-sleep-card.js`), so the main King/Single bed hero, sleep score breakdown, hypnogram, recent trends, onboarding wizard, Withings importer, and the guided bed calibration work **with zero third-party custom cards installed**.

Sleep minutes that dual-mat fusion guessed (partner hid your heartbeat; sleep inferred from stillness) appear dashed and faded in the hypnogram, with an "Estimated" legend entry and an "includes Nm estimated" note beside total sleep. Nights with none look unchanged.

**A mat that is not reporting.** A mat that stopped reporting shows "Offline, last seen ... ago" and one that has never reported shows "Not seen yet", in the header and under the sleeper's name. Neither shows a bed state, heart rate, breathing rate or pressure, and the Placement drawer shows "--" instead of numbers; "No empty-bed reference yet" appears until the mat has recorded an empty bed.

**Calibrate this bed.** Settings > Placement has one button, "Calibrate this bed" (administrators only, mat firmware 125 or newer). On a bed with two mats that both have "Detailed night data" on, the first screen says what your nights have taught: how many of the 7 nights it needs are there, or, once it is proven, "Your nights already did the work" with the minutes someone was shown in bed by mistake, now and with the new settings. "Use what they taught" shows the result for each mat and on how many nights it did clearly better, "Use these settings" sends them; the bed has to be empty for about three minutes. After that it is checked again after every night: clearly better settings follow by themselves, and settings that could miss someone in bed are switched off, which the same screen then says. Below it stays the calibration by hand. It opens a full-screen guide meant for the phone you hold while lying down: one instruction at a time ("Lie in your normal spot", "Move to the outer edge", "Sit up", "Get out of bed"), a top view of the bed, a countdown ring, a line saying whether it is going well, and a chime and buzz when it is time to move. The speaker button turns the chime off (vibration stays), and the screen is kept on while it runs. The first screen asks where the mat is (under the mattress, under a topper, somewhere else) and, on a two-mat bed, which part to do now: each sleeper alone, then both together (offered once both solo parts are done). At the end it shows how many positions and exits were right before and now; "Use these settings" applies them and a short last check times how fast the mat notices you getting up. When nothing would be better, the result says "Nothing changed" with the reason, and ends there. If a mat does not take the new settings, the screen says for each mat which settings it has now and offers "Try again". If a mat restarted during the session, that check first asks for an empty bed for 10 minutes, with a countdown and a "Skip the wait" button. The check ends by asking whether you are out of bed or staying in, so getting up to finish is not counted as going to bed. Positions the calibration cannot do without have no Skip button. Each button only acts on the step it was shown for, so a second phone cannot skip or apply something by being behind.

Closing the window does not stop the calibration: open it again, on the same or another phone, to carry on. "Stop calibration" (tap twice) ends it; the close button only hides the screen. If the phone loses its connection to Home Assistant, the screen says so and shows no countdown or buttons until it has a fresh state again. When it cannot start, the screen says the one thing to do: update the mat firmware, check a mat that is not reporting, or get out of bed. "Use factory settings" on the first screen removes an earlier calibration.

**Switching nights and beds.** Replies that arrive late for a night or mat you already left are ignored, so the chart never shows another night's data; while the right night loads the chart says "Loading this night...". The year of older nights loads in the background and only again when an older night changes.

**Timeline charts.** Everything on the timeline sits at its real time of night. A stretch where the mat sent nothing is left empty and the heart, breathing and HRV lines break there; hovering a gap reads "No data". The Snoring tab keeps three things apart: detected snoring (amber), the microphone sound level (a grey line, which can be high without any snoring) and minutes with no data (faint ticks). The readout says "Snoring detected", "No snoring detected" or "Snoring: no data".

**Live sleep status.** Each sleeper on the bed (both sides of a shared bed) shows one of four plain states under their name and in the header: "Away", "In bed", "Falling asleep" (the mat sees you settling, not yet confirmed) and "Asleep since 2:07 AM" (confirmed after about ten steady minutes; just "Asleep" if the start time is unknown). On mats with firmware older than v105 the card keeps its older stage labels, and Settings > Firmware shows one quiet line: "Instant sleep detection needs mat firmware v105".

**Tiles.** In bed, a tile shows pulse and breathing ("Waiting for pulse" until there is one) and the pressure in the mat; out of bed only the pressure.

**A night that is still going on** has no verdict. Without any sleep the card reads "Not asleep yet" with the time in bed and no score; then the sleep so far, marked "So far". The score comes once there are 3 hours of sleep to judge, the verdict ("Good", "Fair" and so on) once you are up. A finished night with under 20 minutes of sleep has no score.

**Heart rhythm.** Under the night's heart, breathing and HRV tiles, a calm line reads "No irregular rhythm signs" on a normal night. If the mat flagged an irregular rhythm, an amber line reads "Irregular rhythm flagged for N min (peak P%)" and those minutes are marked as small amber bars under the heart-rate chart. It always carries the note "Screening hint from the mat, not a diagnosis". Nights without rhythm data (older mats or older history) show no heart-rhythm line at all.

**Live heart rate and breathing (experimental).** A small heart button in the card header ("Live") opens a window showing the selected sleeper's heart rate and breathing as numbers, a confidence bar and a scrolling trace for each. It needs mat firmware 104 or newer; on older mats the button is greyed out and hovering it says why. On a shared bed a switcher in the window changes sleeper. The numbers settle after about 15 seconds (heart) and 25 seconds (breathing); the window says "Measuring...", "No clear signal", "Moving" or "Bed is empty" when it has no number to give. It stops by itself after 2 minutes, and also when you press Stop, close it, leave the page or lose the connection. While it runs the mat pauses snore detection. The numbers are not yet checked against a pulse reading.

**Detailed night data (optional).** Turn on Settings > Sleep Mat Hardware Controls > "Detailed night data" and the mat uploads its own confidence, heart-rhythm and snoring detail a few times a day (off by default). Once a night has it, the card adds, and only then:

- **Stage confidence.** A thin strip under the sleep-stage bars shows how sure the mat was of each minute's stage: stronger colour means more sure. Hovering or dragging along the timeline adds "confidence 82%" to the readout. Beside total sleep a muted line reads "Stage confidence 82%", plus "N min uncertain" when 20 or more minutes were unsure.
- **Snoring.** The Snoring chart tab draws the mat's snoring intensity as amber bars (the snoring minutes stay marked along the bottom), and the Snoring & Rest tile adds "peak intensity N".
- **Heart rhythm detail.** The HRV tile keeps RMSSD as the big number and adds "pNN50 26% · SDNN 90 ms" underneath.
- **Limb movements.** The Snoring & Rest tile adds "Limb movements 84 (11.2/h)", and minutes with a movement get small pink ticks under the stage bars. Only movements that stand out from lying still count, and on a bed with two mats not the partner's felt through the mattress (their side moved more than twice as much). Good for comparing your own nights, not a medical number.

**A watch or other sensors (optional).** Settings > Bed & Display > "Watch & Other Sensors" says what is linked and what it did for the night on screen: "581 min compared, 98 % agreed, 13 corrected, 5 min proven awake". "Link a watch" opens the integration's page in Home Assistant, where Configure > Link a watch or other sensors asks for the heart rate sensor of this sleeper's watch and, optionally, a sensor that is on only while they are certainly awake.

With the setting off, or for nights recorded before it was on, none of this appears and the card looks as it always did.

**Snoring clips (optional, firmware 109 or newer).** Turn on Settings > Sleep Mat Hardware Controls > "Snoring clips" (it also needs "Snoring Microphone" on) and the mat records up to 6 short sound clips a night (4 seconds, or 16 from firmware 129 on), only while it hears snoring. This is bedroom audio and can pick up speech, so it is off by default, clips are kept 7 days and then deleted automatically, and only Home Assistant administrators can hear or delete them. The switch only appears for mats on firmware 109 or newer. When a night has clips, the Snoring chart tab shows a button for each one under the chart, with the time it was taken: tap one to listen, tap it again to stop. An orange play sign means the mat also detected snoring around that minute. Small dots in the chart show where in the night the clips are. While it plays, the steady noise of the room (a noise machine, a fan) is turned down and the snoring is left alone, and what stood out gets overtones, because the speaker of a phone does not play sounds as low as snoring through a mattress. "Original" under the buttons plays the recording as it is, only louder; that recording is what stays stored. Settings also lists how many clips are stored with a "Delete all clips" button that asks for confirmation. Nothing else on the card changes, and with the setting off, or when no clips exist, the card looks exactly as before.

Even without creating any custom dashboard view, every mat creates standard Home Assistant `binary_sensor`, `sensor`, `switch`, and `button` entities (plus shared-bed `anyone_in_bed` / `both_in_bed` and `anyone_asleep` / `both_asleep` / `everyone_asleep` sensors), which render natively on the Device page, Area cards, and standard built-in cards. For automations that need one sleeper's presence and sleep together use `Bed state` (`away`, `awake_in_bed`, `asleep`; its `since` and `reason` attributes say when and why it changed). It turns `asleep` 3 minutes after the mat's own asleep message and stays `awake_in_bed` when the evidence is missing or the mat is reading the partner. `Asleep` (10 minute confirm) and `Both asleep` remain for slower, more cautious automations; `Everyone asleep` is the one for "when the last of us has fallen asleep", because it waits for whoever is up for a moment; and for the shared-bed pair; `Likely asleep` is the instant, unconfirmed signal for anything that should react sooner and can be undone.

---

## 1. Zero-Dependency Stock Home Assistant Dashboard

If you prefer **only built-in Home Assistant cards** alongside the bundled `custom:openthings-sleep-card`, create an `input_select` helper first (**Settings > Devices & Services > Helpers > Create Helper > Dropdown**):

- **Entity ID**: `input_select.sleep_dashboard_person`
- **Name**: `Sleep Dashboard Person`
- **Options**: `Alex`, `Sam` (matching each sleeper's short name or linked `person` first name)

Then create a new **Sections** view and paste this YAML into the raw configuration editor, replacing `<person_a_slug>` and `<person_b_slug>` with your actual OpenThings entity prefixes:

```yaml
title: Sleep
path: sleep-overview
type: sections
max_columns: 3
sections:
  - type: grid
    column_span: 2
    cards:
      - type: custom:openthings-sleep-card
        sync_select_entity: input_select.sleep_dashboard_person
        show_header: true
        grid_options:
          columns: full
          rows: auto

  - type: grid
    column_span: 1
    cards:
      - type: heading
        heading: Live status
        heading_style: title
        icon: mdi:pulse

      - type: tile
        entity: input_select.sleep_dashboard_person
        name: Viewing Sleeper
        features:
          - type: select-options
            style: icons
        grid_options:
          columns: 12

      # Person A conditional status cards
      - type: tile
        entity: binary_sensor.<person_a_slug>_in_bed
        name: Bed presence
        grid_options:
          columns: 12
        visibility:
          - condition: state
            entity: input_select.sleep_dashboard_person
            state: Alex

      - type: tile
        entity: sensor.<person_a_slug>_sleep_score
        name: Sleep score
        grid_options:
          columns: 12
        visibility:
          - condition: state
            entity: input_select.sleep_dashboard_person
            state: Alex

      - type: tile
        entity: sensor.<person_a_slug>_heart_rate
        name: Heart rate
        grid_options:
          columns: 12
        visibility:
          - condition: state
            entity: input_select.sleep_dashboard_person
            state: Alex

      - type: tile
        entity: sensor.<person_a_slug>_mat_pressure
        name: Mat pressure
        grid_options:
          columns: 12
        visibility:
          - condition: state
            entity: input_select.sleep_dashboard_person
            state: Alex

      # Person B conditional status cards
      - type: tile
        entity: binary_sensor.<person_b_slug>_in_bed
        name: Bed presence
        grid_options:
          columns: 12
        visibility:
          - condition: state
            entity: input_select.sleep_dashboard_person
            state: Sam

      - type: tile
        entity: sensor.<person_b_slug>_sleep_score
        name: Sleep score
        grid_options:
          columns: 12
        visibility:
          - condition: state
            entity: input_select.sleep_dashboard_person
            state: Sam

      - type: tile
        entity: sensor.<person_b_slug>_heart_rate
        name: Heart rate
        grid_options:
          columns: 12
        visibility:
          - condition: state
            entity: input_select.sleep_dashboard_person
            state: Sam

      - type: tile
        entity: sensor.<person_b_slug>_mat_pressure
        name: Mat pressure
        grid_options:
          columns: 12
        visibility:
          - condition: state
            entity: input_select.sleep_dashboard_person
            state: Sam

  - type: grid
    column_span: 2
    cards:
      - type: history-graph
        title: Cardiorespiratory and HRV (Alex)
        hours_to_show: 24
        grid_options:
          columns: full
          rows: auto
        visibility:
          - condition: state
            entity: input_select.sleep_dashboard_person
            state: Alex
        entities:
          - entity: sensor.<person_a_slug>_heart_rate
            name: Heart rate
          - entity: sensor.<person_a_slug>_respiratory_rate
            name: Respiratory rate
          - entity: sensor.<person_a_slug>_hrv_rmssd
            name: HRV RMSSD

      - type: history-graph
        title: Cardiorespiratory and HRV (Sam)
        hours_to_show: 24
        grid_options:
          columns: full
          rows: auto
        visibility:
          - condition: state
            entity: input_select.sleep_dashboard_person
            state: Sam
        entities:
          - entity: sensor.<person_b_slug>_heart_rate
            name: Heart rate
          - entity: sensor.<person_b_slug>_respiratory_rate
            name: Respiratory rate
          - entity: sensor.<person_b_slug>_hrv_rmssd
            name: HRV RMSSD

  - type: grid
    column_span: 1
    cards:
      - type: history-graph
        title: Mat pressure, temperature, and mic (Alex)
        hours_to_show: 24
        grid_options:
          columns: full
          rows: auto
        visibility:
          - condition: state
            entity: input_select.sleep_dashboard_person
            state: Alex
        entities:
          - entity: sensor.<person_a_slug>_mat_pressure
            name: Mat pressure
          - entity: sensor.<person_a_slug>_mat_temperature
            name: Mat temperature
          - entity: sensor.<person_a_slug>_microphone_rms_level
            name: Mic RMS

      - type: history-graph
        title: Mat pressure, temperature, and mic (Sam)
        hours_to_show: 24
        grid_options:
          columns: full
          rows: auto
        visibility:
          - condition: state
            entity: input_select.sleep_dashboard_person
            state: Sam
        entities:
          - entity: sensor.<person_b_slug>_mat_pressure
            name: Mat pressure
          - entity: sensor.<person_b_slug>_mat_temperature
            name: Mat temperature
          - entity: sensor.<person_b_slug>_microphone_rms_level
            name: Mic RMS
```

---

## 2. Two-Way Sync with the Bed Hero Card

Setting `sync_select_entity: input_select.sleep_dashboard_person` on `custom:openthings-sleep-card` links the bed hero and your conditional companion cards in both directions:

1. Tapping a sleeper's pillow or side pill on the bed visual automatically calls `input_select.select_option`, switching all conditional sidebar cards and `history-graph` cards to that person's mat.
2. Tapping a person tab or selector helper outside the card automatically switches `custom:openthings-sleep-card` to inspect that person's mat.

You can also configure **Linked Selector Helper (optional)** directly in the visual Card Editor UI.

---

## 3. Optional Mushroom Cards Companion Style

For rich templated status badges (compact secondary metrics, color-coded sleep state badges, and side-by-side person selector pills), install **[Mushroom Cards](https://github.com/piitaya/lovelace-mushroom)** from **HACS / Home Assistant Marketplace > Frontend**.

Example compact person switcher pill (`custom:mushroom-template-card`):

```yaml
type: custom:mushroom-template-card
entity: input_select.sleep_dashboard_person
primary: Alex
secondary: "{{ 'In bed' if is_state('binary_sensor.<person_a_slug>_in_bed', 'on') else 'Away' }}"
icon: "{{ 'mdi:bed' if is_state('binary_sensor.<person_a_slug>_in_bed', 'on') else 'mdi:account' }}"
icon_color: "{{ 'cyan' if is_state('input_select.sleep_dashboard_person', 'Alex') else 'grey' }}"
grid_options:
  columns: 6
tap_action:
  action: perform-action
  perform_action: input_select.select_option
  target:
    entity_id: input_select.sleep_dashboard_person
  data:
    option: Alex
```

Example pressure readout inside the hardware summary template card (the sensor is a real pressure sensor in mmHg since 0.9.0, so it follows whatever unit is chosen for the entity):

```jinja
{{ states('sensor.<person_a_slug>_mat_pressure') | float(0) | round(1) }} {{ state_attr('sensor.<person_a_slug>_mat_pressure', 'unit_of_measurement') }}
```
