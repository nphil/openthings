# OpenThings: contributor map

Local Home Assistant integration for Withings devices (WSM02 sleep mat with custom "YOW" firmware, WBS05 scale, SCT01 thermometer). The hub inside Home Assistant impersonates the vendor cloud; nothing leaves the LAN.

## Layout
- `custom_components/openthings/`: the integration. `hub.py` (device HTTP/UDP endpoints, sessions, commands), `sleep_engine.py` (minutes to nights, scores, live sleep state), `dual_mat_fusion.py` (two mats on one bed), `debug_streams.py` (detailed night data), `live_vitals.py` (live heart/breathing), `snore_clips.py` (clip format, decode, store), `firmware_images.py` and `firmware_recipes/` (build the recommended firmware inside Home Assistant from the vendor's stock download), `update.py` (per-mat firmware update entity), `ble_ota.py` and `onboarding.py` (Bluetooth setup of a mat), `support_report.py` (the "Copy report for GitHub" text and its redaction), `websocket_api.py`, entity platforms, `www/openthings-sleep-card.js` (dependency-free Lovelace card), `www/openthings-onboarding-wizard.js` (setup wizard), `www/openthings-support-report.js` (report panel shared by both).
- `firmware/wsm02_v10x/`: patch source, builder and emulator tests per firmware version; `firmware/tools/` analysis helpers. Built `.bin` images are git-ignored and never committed; they need the stock image (`WSM02_STOCK_PATH`).
- `firmware_archive/` (git-ignored, exists only on the owner's machine): the archived vendor stock image with `SHA256SUMS` and a provenance note. Never commit or publish it; use it as `WSM02_STOCK_PATH` if the vendor download ever disappears.
- `docs/`: `ARCHITECTURE.md` (how it works now), `ROADMAP.md` (current field test, open items, order of work), `FIRMWARE_RESEARCH.md`, `FIRMWARE_DEBUG_STREAMS.md`, `FIRMWARE_AUDIO_LIVE_STUDY.md`, `ONBOARDING.md`, `DASHBOARD.md`, `TROUBLESHOOTING.md`.

## Run and test
- Integration tests: `uv run -q --no-project --python 3.14 --with pytest,pytest-asyncio,aiohttp,cryptography,voluptuous,homeassistant,pyyaml,bleak-retry-connector env PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -p asyncio -q tests`
- Firmware tests: `WSM02_STOCK_PATH=<stock dump> uv run -q --no-project --python 3.12 --with capstone,unicorn,pyelftools python firmware/wsm02_v107/test_v107.py` (same pattern for v105, v106).
- Card: `node --check custom_components/openthings/www/openthings-sleep-card.js`, then look at it in a browser. Without Home Assistant: `uv run --no-project --python 3.14 --with aiohttp,cryptography,voluptuous,homeassistant,pyyaml,bleak-retry-connector python tools/card_demo/serve.py` and open `http://127.0.0.1:8099/` (`?theme=dark` for dark). It shows two made-up sleepers on one bed; the data is generated from a fixed seed and runs through the real hub code. `?scenario=<name>` opens the setup wizard in a given state (probe_fail, auth_needed, ok, job_fail, wifi_fail, job_cancelled and more, listed in the `serve.py` docstring) and `?drawer=device` the settings drawer, so every wizard screen can be checked without a mat.
- README screenshots (`docs/images/*.png`) are taken only from that demo, with the browser in UTC, 1280 px wide at double scale, then reduced to 256 colours. Never publish a screenshot of a real home.

## Release
Bump the version in `const.py`, `manifest.json`, `pyproject.toml` and the `?v=` strings in `www/*.js`; rename `## Unreleased` in `CHANGELOG.md` to `## X.Y.Z` (the workflow uses that section as the release notes); commit and push; run the `release.yml` workflow with `version=X.Y.Z`; install from the Home Assistant Marketplace and restart Home Assistant.

## Rules
- Never restart Home Assistant, reboot or flash a mat while someone is in the bed. One firmware change per mat at a time; watch a night before the next. Flashing needs the owner's OK each time; always pin `sha256`.
- CI audits tracked text: no local filesystem paths, LAN addresses, personal names, device MACs, or en/em dashes.
- Unavailable or unknown states must never drive an automation. Keep entities few; detail goes in attributes or on the card. Sensors carry real units and device classes.
- The card's main view gets no new elements without the owner asking; new features go behind one small control or inside existing tabs and drawers. Custom cards on dashboards are optional extras, never required.
- Every firmware change reaches a mat through its `Firmware` update entity, the owner's test mats included: new version number, recipe into `firmware_recipes/`, integration release, then `update.install` with `version` (owner's OK each time, bed empty). Two different images never share a version number. `openthings.stage_wifi_ota` with a file and `sha256` is only for an image that is in no release.
- Only a firmware build proven for several nights on real mats becomes the recommended one (`TARGET_YOW_FIRMWARE_VERSION` plus its recipe in `firmware_recipes/`); that is what every user's update entity offers. Steps: `docs/ARCHITECTURE.md`, Firmware Preparation and Update.
- Bedroom audio (snoring clips) is opt-in, off by default, obeys the microphone switch, and is kept 7 days.
- Anything written for the support report or the log must stay free of secrets: never put a key, password or the mat's probe reply into an error or log text, and keep new kinds of private text covered by `Redactor` with a test.
- Docs change in the same commit as behaviour. `ROADMAP.md` holds the current state and next steps.
- Keep GitHub current while experimenting: push every commit the same day. A firmware build, flash or field-test result updates the Firmware Status table in `docs/ONBOARDING.md` and the state in `docs/ROADMAP.md` in that commit. Anything not yet in a release goes under `## Unreleased` at the top of `CHANGELOG.md` (firmware source changes too, under `### Firmware`). If a published release's notes turn out wrong or incomplete, fix `CHANGELOG.md` and the GitHub release body together. Firmware is never published as a binary.
