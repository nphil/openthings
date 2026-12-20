"""A feature that needs a minimum OpenThings build is not switched on by the vendor image (6201)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("homeassistant")

from custom_components.openthings.binary_sensor import BINARY_DESCRIPTIONS, OpenThingsBinarySensor
from custom_components.openthings.calibration import admin_key, derive_live_key
from custom_components.openthings.const import MODEL_WSM02, firmware_at_least
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.rekey import _eligible, proof_key

MAC = "aa:bb:cc:dd:ee:01"
SECRET = "s" * 32


def make_hub(tmp_path: Path) -> OpenThingsHub:
    cfg: dict[str, Any] = {"mac": MAC, "name": "Mat", "model": MODEL_WSM02, "secret": SECRET, "user_id": 42}
    return OpenThingsHub(
        None, lan_host="127.0.0.1", tls_port=0, http_port=0, certs_dir=tmp_path / "certs", device_configs=[cfg]
    )


def test_the_vendor_image_is_not_newer_than_every_openthings_build() -> None:
    assert firmware_at_least(116, 115) and firmware_at_least(115, 115)
    assert not firmware_at_least(114, 115)
    assert not firmware_at_least(6201, 104)
    assert not firmware_at_least(None, 104)


def test_features_that_need_a_build_are_off_on_the_vendor_image(tmp_path: Path) -> None:
    hub = make_hub(tmp_path)
    dev = hub.devices[MAC]
    likely_asleep = next(d for d in BINARY_DESCRIPTIONS if d.requires_sleep_push)
    sensor = OpenThingsBinarySensor(hub, MAC, likely_asleep)

    dev.firmware_version = 116
    assert hub.supports_snore_clips(dev) and sensor.available and _eligible(dev)
    assert proof_key(dev) == admin_key(MAC, SECRET)

    dev.firmware_version = 6201
    assert not hub.supports_snore_clips(dev)
    assert not sensor.available
    assert not _eligible(dev)
    assert proof_key(dev) == derive_live_key(MAC, SECRET)


def test_a_mat_that_never_checked_in_shows_unknown_not_a_remembered_state(tmp_path: Path) -> None:
    hub = make_hub(tmp_path)
    sensor = OpenThingsBinarySensor(hub, MAC, BINARY_DESCRIPTIONS[0])
    sensor._restored_state = "on"  # what Home Assistant remembered from before the restart
    assert sensor.is_on is None

    # A real check-in records contact and delivers the reading; imported history alone would not.
    hub.devices[MAC].last_seen = 1_700_000_000.0
    hub.devices[MAC].engine.ingest_event(74, 1_700_000_000)
    assert sensor.is_on is not None


def test_the_instant_wake_needs_a_build_that_can_be_woken_and_not_the_vendor_image(tmp_path: Path) -> None:
    from custom_components.openthings.const import BLE_UDP_WAKE_MIN_FIRMWARE
    from custom_components.openthings.wifi_change import can_wake_instantly

    hub = make_hub(tmp_path)
    dev = hub.devices[MAC]
    dev.last_ip = "192.0.2.10"
    for firmware, expected in ((BLE_UDP_WAKE_MIN_FIRMWARE - 1, False), (BLE_UDP_WAKE_MIN_FIRMWARE, True), (116, True), (6201, False)):
        dev.firmware_version = firmware
        assert can_wake_instantly(hub, MAC) is expected, firmware
