"""The transport each mat last used is visible, and no log line carries a firmware download secret."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.openthings.diagnostics import async_get_config_entry_diagnostics
from custom_components.openthings.support_report import build_support_report
from custom_components.openthings.websocket_api import _serialize_device_summary
from tests.fwimage import make_container
from tests.test_firmware_staging import DownloadReq
from tests.test_hub_auth import IP_A, MAT_A, SECRET_A, body_of, login, make_hub
from tests.test_support_report import ENTRIES, NOW

LOGGER = "custom_components.openthings"


def test_session_opened_line_says_whether_tls_was_used(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)

    async def go() -> None:
        hub = make_hub(tmp_path)
        await login(hub, secure=True)
        await login(hub, secure=False)

    asyncio.run(go())
    opened = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Session opened")]
    assert len(opened) == 2
    assert opened[0].endswith("tls=yes") and opened[1].endswith("tls=no")


def test_no_log_line_carries_the_firmware_token_or_download_url(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger=LOGGER)

    async def go() -> tuple[str, str]:
        hub = make_hub(tmp_path)
        image = make_container(116, 0x4000)
        staged = hub.stage_wifi_ota(MAT_A, image, expected_sha256=hashlib.sha256(image).hexdigest())
        _sid, resp = await login(hub, fw=115)
        offered = body_of(resp)["body"]["syp"]["blc"]
        assert staged["token"] in offered, "the mat still gets the real address"
        first = await hub._handle_firmware_download(DownloadReq(staged["token"], rng="bytes=0-8191"))
        rest = await hub._handle_firmware_download(DownloadReq(staged["token"], rng="bytes=8192-16383"))
        assert first.status == rest.status == 206 and hub.get_wifi_ota_status(MAT_A)["completed"]
        whole = hub.stage_wifi_ota(MAT_A, image, expected_sha256=hashlib.sha256(image).hexdigest())
        assert (await hub._handle_firmware_download(DownloadReq(whole["token"]))).status == 200
        return staged["token"], whole["token"]

    tokens = asyncio.run(go())
    text = "\n".join(r.getMessage() for r in caplog.records)
    for line in ("Staged Wi-Fi OTA", "Offered Wi-Fi OTA", "Wi-Fi OTA transfer finished"):
        assert line in text, line
    for token in tokens:
        assert token not in text and token[:8] not in text
    assert "/fw/" not in text and "https://" not in text and "token=" not in text and "url=" not in text
    assert f"id={tokens[0][:4]}" in text


def test_the_transport_each_mat_last_used_is_reported_everywhere(tmp_path: Path) -> None:
    async def go() -> Any:
        hub = make_hub(tmp_path)
        assert hub.devices[MAT_A].last_secure is None
        return hub

    hub = asyncio.run(go())
    dev = hub.devices[MAT_A]
    assert _serialize_device_summary(dev, None, hub)["last_secure"] is None
    assert "connection unknown" in build_support_report(hub, ha_version="x", entries=ENTRIES, now=NOW)

    for secure, label in ((True, "connection TLS"), (False, "connection plain HTTP")):
        asyncio.run(login(hub, secure=secure))
        assert _serialize_device_summary(dev, None, hub)["last_secure"] is secure
        report = build_support_report(hub, ha_version="x", entries=ENTRIES, now=NOW)
        assert label in report
        assert MAT_A not in report and IP_A not in report, "the report's redaction is unchanged"

    entry = SimpleNamespace(entry_id="e", title="OpenThings", data={}, options={}, runtime_data=hub)
    hass: Any = SimpleNamespace(data={}, config_entries=SimpleNamespace(async_entries=lambda _d: [entry]))
    diag = asyncio.run(async_get_config_entry_diagnostics(hass, entry))
    assert diag["devices"][0]["last_secure"] is False
    assert SECRET_A not in json.dumps(diag)
