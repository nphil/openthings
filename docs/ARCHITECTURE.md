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
- **Persistent State**: Device history and hardware settings persist via HA's async `Store` (`openthings.storage`) so state survives restarts without blocking startup.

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
