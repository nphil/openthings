"""Firmware recipe builder and the firmware update entity's guards."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytest.importorskip("aiohttp")

from custom_components.openthings.const import MODEL_WSM02
from tests.fwimage import make_container
from custom_components.openthings.firmware_images import (
    RECOMMENDED_FIRMWARE,
    FirmwareBuildError,
    apply_recipe,
    load_recipe,
)

STOCK_SHA256 = "d33481f3a0f6987c8e3f28182ccd5ecb87c6cea471e8ae21e6baf22716a413a3"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _toy() -> tuple[bytes, dict, bytes]:
    source = bytes(range(64))
    # 8 bytes inserted at 32, bytes 4..7 copied to the gap, two patches.
    expected = bytearray(source[:32] + bytes(8) + source[32:])
    expected[32:36] = source[4:8]
    before_a, before_b = bytes(expected[2:4]), bytes(expected[36:39])
    expected[2:4] = b"\xaa\xbb"
    expected[36:39] = b"\x01\x02\x03"
    recipe = {
        "sourceSize": 64,
        "sourceSha256": _sha(source),
        "expansionAt": 32,
        "expansionSize": 8,
        "sourceCopies": [{"sourceOffset": 4, "offset": 32, "length": 4}],
        "writes": [
            {"offset": 2, "length": 2, "beforeSha256": _sha(before_a), "hex": "aabb"},
            {"offset": 36, "length": 3, "beforeSha256": _sha(before_b), "hex": "010203"},
        ],
        "outputSize": 72,
        "outputSha256": _sha(bytes(expected)),
    }
    return source, recipe, bytes(expected)


def test_apply_recipe_builds_the_exact_image() -> None:
    source, recipe, expected = _toy()
    assert apply_recipe(source, recipe) == expected


def test_apply_recipe_refuses_a_different_stock_file() -> None:
    source, recipe, _ = _toy()
    with pytest.raises(FirmwareBuildError):
        apply_recipe(source[:-1] + b"\x00", recipe)


def test_apply_recipe_refuses_a_tampered_recipe() -> None:
    source, recipe, _ = _toy()
    recipe["writes"][0]["hex"] = "aabc"
    with pytest.raises(FirmwareBuildError):
        apply_recipe(source, recipe)


def test_shipped_recipe_is_pinned_to_the_vendor_stock_image() -> None:
    recipe = load_recipe(RECOMMENDED_FIRMWARE)
    assert recipe["sourceSha256"] == STOCK_SHA256
    assert recipe["sourceSize"] == 914_360
    assert recipe["version"] == RECOMMENDED_FIRMWARE
    with pytest.raises(FirmwareBuildError):
        load_recipe(999)


def _pinned_digests() -> dict[int, str]:
    """The builder's pinned image hashes (firmware/wsm02_v107/test_v107.py), read without importing its emulator."""
    import ast

    tree = ast.parse((Path(__file__).resolve().parents[1] / "firmware" / "wsm02_v107" / "test_v107.py").read_text(encoding="utf-8"))
    pins: dict[str, dict[str, str]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id in ("PINNED", "PINNED_IMAGES"):
            pins[node.targets[0].id] = ast.literal_eval(node.value)
    return {
        int(key.lstrip("v")): digest
        for table in (pins["PINNED"], pins["PINNED_IMAGES"])
        for key, digest in table.items()
        if key.lstrip("v").isdigit()
    }


def test_every_shipped_recipe_matches_the_builders_pinned_image() -> None:
    """No stock image needed: a recipe edited or regenerated without the builder's pin changing is caught here."""
    from custom_components.openthings.firmware_images import recipe_versions

    pins = _pinned_digests()
    versions = recipe_versions()
    assert {119, 121, 122, 123} <= set(versions)
    for version in versions:
        recipe = load_recipe(version)
        assert recipe["version"] == version, version
        assert recipe["sourceSha256"] == STOCK_SHA256, version
        assert version in pins, f"firmware {version} ships a recipe but the builder pins no image for it"
        assert recipe["outputSha256"] == pins[version], version


def test_every_shipped_recipe_rebuilds_its_real_image() -> None:
    stock_path = os.environ.get("WSM02_STOCK_PATH")
    if not stock_path or not Path(stock_path).is_file():
        pytest.skip("needs the vendor stock image (WSM02_STOCK_PATH)")
    from custom_components.openthings.firmware_images import recipe_versions

    stock = Path(stock_path).read_bytes()
    for version in recipe_versions():
        recipe = load_recipe(version)
        image = apply_recipe(stock, recipe)
        assert _sha(image) == recipe["outputSha256"], version
        assert int.from_bytes(image[8:12], "little") == version
        assert int.from_bytes(image[:4], "little") == len(image)


def _hub(tmp_path: Path):
    from custom_components.openthings.hub import OpenThingsHub

    def cfg(mac: str, side: str) -> dict:
        return {"mac": mac, "name": f"Mat {side}", "model": MODEL_WSM02, "secret": "s" * 32,
                "bed_name": "Main Bed", "bed_side": side}

    return OpenThingsHub(
        None, lan_host="127.0.0.1", tls_port=0, http_port=0, certs_dir=tmp_path / "certs",
        device_configs=[cfg("aa:bb:cc:dd:ee:01", "left"), cfg("aa:bb:cc:dd:ee:02", "right")],
    )


def test_update_is_blocked_while_anyone_is_in_that_bed(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    left, right = "aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"
    assert hub.bed_occupied_blocker(left) is None
    hub.devices[right].engine.ingest_event(74, 1796605500)  # partner gets into bed
    assert hub.bed_occupied_blocker(left) == "Mat right"
    assert hub.bed_occupied_blocker(right) == "Mat right"


def test_update_offers_recommended_and_never_a_downgrade(tmp_path: Path) -> None:
    from custom_components.openthings.update import OpenThingsFirmwareUpdate

    hub = _hub(tmp_path)
    mac = "aa:bb:cc:dd:ee:01"
    ent = OpenThingsFirmwareUpdate(hub, mac, [RECOMMENDED_FIRMWARE])
    hub.devices[mac].firmware_version = 104
    assert (ent.installed_version, ent.latest_version) == ("104", str(RECOMMENDED_FIRMWARE))
    newer = str(RECOMMENDED_FIRMWARE + 2)
    hub.devices[mac].firmware_version = int(newer)
    assert (ent.installed_version, ent.latest_version) == (newer, newer)
    hub.devices[mac].firmware_version = None
    assert ent.latest_version is None


def test_bare_firmware_file_name_is_found_in_the_firmware_folder(tmp_path: Path) -> None:
    from custom_components.openthings import _safe_resolve_allowed_file

    folder = tmp_path / "openthings_firmware"
    folder.mkdir()
    (folder / "wsm02_yow_107.bin").write_bytes(b"x")
    found = _safe_resolve_allowed_file(None, "wsm02_yow_107.bin", roots=[folder])
    assert found == (folder / "wsm02_yow_107.bin").resolve()
    assert _safe_resolve_allowed_file(None, "../secrets.yaml", roots=[folder]) is None
    assert _safe_resolve_allowed_file(None, "missing.bin", roots=[folder]) is None


def test_named_version_must_ship_a_recipe_and_obeys_the_bed_rule(tmp_path: Path) -> None:
    import asyncio

    from homeassistant.exceptions import HomeAssistantError

    from custom_components.openthings.firmware_images import recipe_versions
    from custom_components.openthings.update import OpenThingsFirmwareUpdate

    assert RECOMMENDED_FIRMWARE in recipe_versions()
    hub = _hub(tmp_path)
    left, right = "aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"
    ent = OpenThingsFirmwareUpdate(hub, left, recipe_versions())

    with pytest.raises(HomeAssistantError, match="not available"):
        asyncio.run(ent.async_install("999", False))
    hub.devices[right].engine.ingest_event(74, 1796605500)
    with pytest.raises(HomeAssistantError, match="in the bed"):
        asyncio.run(ent.async_install(str(RECOMMENDED_FIRMWARE), False))
    assert hub.get_wifi_ota_status(left) is None


def test_update_shows_installing_until_the_staged_image_is_cleared(tmp_path: Path) -> None:
    from custom_components.openthings.update import OpenThingsFirmwareUpdate

    hub = _hub(tmp_path)
    mac = "aa:bb:cc:dd:ee:01"
    hub.devices[mac].firmware_version = 105
    ent = OpenThingsFirmwareUpdate(hub, mac, [RECOMMENDED_FIRMWARE])
    assert ent.state_attributes["in_progress"] is False

    image = make_container(108, 0x2000)
    hub.stage_wifi_ota(mac, image, expected_sha256=hashlib.sha256(image).hexdigest())
    assert ent.state_attributes["in_progress"] is True
    assert ent.state_attributes["update_percentage"] == 0
    hub.clear_wifi_ota(mac)
    assert ent.state_attributes["in_progress"] is False
