# Sleep Dashboard & Fallback Guide

OpenThings bundles and automatically registers `custom:openthings-sleep-card` inside Home Assistant (`<ha>/openthings/openthings-sleep-card.js`), so the main King/Single bed hero, sleep score breakdown, hypnogram, recent trends, onboarding wizard, Withings importer, and Live Placement & Calibration Studio (`UDP 8446` on `fw 104`, with `fw 103` snapshot fallback) work **with zero third-party custom cards installed**.

Even without creating any custom dashboard view, every mat creates standard Home Assistant `binary_sensor`, `sensor`, `switch`, and `button` entities (plus shared-bed `anyone_in_bed` / `both_in_bed` occupancy sensors), which render natively on the Device page, Area cards, and standard built-in cards.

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
        name: Mat pressure (mmHg x100)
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
        name: Mat pressure (mmHg x100)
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

Example `mmHg` readout inside the hardware summary template card:

```jinja
{% set raw_p = states('sensor.<person_a_slug>_mat_pressure') | float(0) %}
{{ (raw_p / 100) | round(1) }} mmHg
```
