"""What the hub will stage for a mat, when it offers it, and when it lets go of it."""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
from pathlib import Path
from typing import Any

import pytest

from custom_components.openthings.const import MODEL_SCT01, MODEL_WSM02
from custom_components.openthings.hub import (
    WIFI_OTA_ACTIVE_GRACE_S,
    WIFI_OTA_TTL_S,
    OpenThingsHub,
    validate_wsm02_container,
)
from tests.fwimage import make_container
from tests.test_hub_auth import Req, body_of, call, login, status

LEFT = "aa:bb:cc:dd:ee:01"
RIGHT = "aa:bb:cc:dd:ee:02"
SECRET = "s" * 32


def make_hub(tmp_path: Path) -> OpenThingsHub:
    def cfg(mac: str, side: str) -> dict[str, Any]:
        return {"mac": mac, "name": f"Mat {side}", "model": MODEL_WSM02, "secret": SECRET, "user_id": 42 if side == "left" else 43,
                "bed_name": "Main Bed", "bed_side": side}

    return OpenThingsHub(
        None, lan_host="127.0.0.1", tls_port=0, http_port=0, certs_dir=tmp_path / "certs",
        device_configs=[cfg(LEFT, "left"), cfg(RIGHT, "right")],
    )


def digest(image: bytes) -> str:
    return hashlib.sha256(image).hexdigest()


def get_in_bed(hub: OpenThingsHub, mac: str) -> None:
    hub.devices[mac].engine.ingest_event(74, int(time.time()))


def get_out_of_bed(hub: OpenThingsHub, mac: str) -> None:
    hub.devices[mac].engine.ingest_event(75, int(time.time()))


# -- what may be staged ----------------------------------------------------------------------


def test_only_a_whole_openthings_image_with_a_known_digest_is_staged(tmp_path: Path) -> None:
    hub = make_hub(tmp_path)
    image = make_container(116)

    for bad, why in (
        (image[:-100], "truncated"),
        (image[:100] + bytes([image[100] ^ 1]) + image[101:], "one changed byte"),
        (b"\x00" * 0x2000, "not a container"),
        (bytes(0x2000), "empty file of the right size"),
    ):
        with pytest.raises(ValueError):
            hub.stage_wifi_ota(LEFT, bad, expected_sha256=digest(bad))
        assert hub.get_wifi_ota_status(LEFT) is None, why

    # A build this integration does not ship needs its digest from the caller.
    with pytest.raises(ValueError, match="SHA-256 is required"):
        hub.stage_wifi_ota(LEFT, image)
    with pytest.raises(ValueError, match="mismatch"):
        hub.stage_wifi_ota(LEFT, image, expected_sha256="0" * 64)
    assert hub.stage_wifi_ota(LEFT, image, expected_sha256=digest(image).upper())["target_version"] == 116

    # A shipped build (recipe digest) needs none.
    other = make_container(115, 0x3000)
    hub._shipped_firmware_digests = {digest(other)}
    assert hub.stage_wifi_ota(RIGHT, other)["target_version"] == 115


def test_the_vendor_image_is_staged_only_by_an_explicit_revert(tmp_path: Path) -> None:
    hub = make_hub(tmp_path)
    stock = make_container(6201)
    with pytest.raises(ValueError, match="separate action"):
        hub.stage_wifi_ota(LEFT, stock, expected_sha256=digest(stock))
    assert hub.get_wifi_ota_status(LEFT) is None
    assert hub.stage_wifi_ota(LEFT, stock, expected_sha256=digest(stock), revert_to_stock=True)["target_version"] == 6201


def test_only_sleep_mats_are_staged(tmp_path: Path) -> None:
    hub = make_hub(tmp_path)
    hub.devices[LEFT].model = MODEL_SCT01
    image = make_container(116)
    with pytest.raises(ValueError, match="sleep mats"):
        hub.stage_wifi_ota(LEFT, image, expected_sha256=digest(image))


def test_nothing_is_staged_while_either_side_of_the_bed_is_occupied(tmp_path: Path) -> None:
    """The service and the entity share one check, so the service cannot bypass it."""
    hub = make_hub(tmp_path)
    image = make_container(116)
    get_in_bed(hub, RIGHT)  # the partner, on the other mat of the same bed
    with pytest.raises(ValueError, match="Someone is in the bed"):
        hub.stage_wifi_ota(LEFT, image, expected_sha256=digest(image))
    with pytest.raises(ValueError, match="Someone is in the bed"):
        hub.check_bed_empty(LEFT)
    assert hub.get_wifi_ota_status(LEFT) is None
    get_out_of_bed(hub, RIGHT)
    hub.stage_wifi_ota(LEFT, image, expected_sha256=digest(image))


@pytest.mark.skipif(not os.environ.get("WSM02_STOCK_PATH"), reason="needs the vendor stock image (WSM02_STOCK_PATH)")
def test_every_shipped_build_passes_the_container_check() -> None:
    from custom_components.openthings.firmware_images import apply_recipe, load_recipe, recipe_versions

    stock = Path(os.environ["WSM02_STOCK_PATH"]).read_bytes()
    assert validate_wsm02_container(stock) == 6201
    for version in recipe_versions():
        image = apply_recipe(stock, load_recipe(version))
        assert validate_wsm02_container(image) == version


# -- the offer, the nudge and the download wait for an empty bed ----------------------------


def test_an_offer_is_held_while_anyone_is_in_the_bed_and_then_made_in_full(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        image = make_container(116)
        hub.devices[LEFT].firmware_version = 115
        hub.stage_wifi_ota(LEFT, image, expected_sha256=digest(image))
        get_in_bed(hub, RIGHT)  # partner gets in after it was staged

        for _ in range(4):  # check-ins over several hours
            _sid, resp = await login(hub, LEFT, SECRET, remote="192.0.2.10", fw=115)
            assert "blc" not in body_of(resp)["body"]["syp"], "no offer while the bed is occupied"
        staged = hub.get_wifi_ota_status(LEFT)
        assert staged["offers"] == 0 and staged["reopen_nudges"] == 0 and staged["close_nudges"] == 0
        assert hub._session_nudge_status(hub.devices[LEFT]) == 0, "no nudge is spent either"
        assert hub.wifi_ota_install_status(LEFT) == "waiting_for_empty_bed"

        get_out_of_bed(hub, RIGHT)
        _sid, resp = await login(hub, LEFT, SECRET, remote="192.0.2.10", fw=115)
        assert body_of(resp)["body"]["syp"]["blc"].startswith("https://")
        assert hub.get_wifi_ota_status(LEFT)["offers"] == 1
        assert hub.wifi_ota_install_status(LEFT) == "staged"

    asyncio.run(go())


class DownloadReq:
    def __init__(self, token: str, *, method: str = "GET", rng: str = "") -> None:
        self.match_info = {"token": token}
        self.method = method
        self.headers = {"Range": rng} if rng else {}


def test_a_download_not_yet_begun_waits_but_one_in_progress_is_finished(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        image = make_container(116, 0x4000)
        meta = hub.stage_wifi_ota(LEFT, image, expected_sha256=digest(image))
        token = meta["token"]
        hub.get_wifi_ota_status(LEFT)
        hub._wifi_ota[LEFT]["offers"] = 1  # the mat was offered it while the bed was empty
        hub._wifi_ota[LEFT]["close_nudges"] = 1

        get_in_bed(hub, LEFT)  # then someone got into bed before it fetched
        for method in ("HEAD", "GET"):
            resp = await hub._handle_firmware_download(DownloadReq(token, method=method))
            assert resp.status == 503 and resp.headers["Retry-After"]
        assert hub.get_wifi_ota_status(LEFT)["bytes_served"] == 0
        assert hub.get_wifi_ota_status(LEFT)["offers"] == 0, "the offer is handed back"

        get_out_of_bed(hub, LEFT)
        first = await hub._handle_firmware_download(DownloadReq(token, rng="bytes=0-4095"))
        assert first.status == 206
        get_in_bed(hub, LEFT)  # a write under way is never cut off
        assert hub.wifi_ota_install_status(LEFT) == "downloading"
        rest = await hub._handle_firmware_download(DownloadReq(token, rng=f"bytes=4096-{len(image) - 1}"))
        assert rest.status == 206 and hub.get_wifi_ota_status(LEFT)["completed"] is True

    asyncio.run(go())


# -- an unfetched update runs out -----------------------------------------------------------


def test_a_staged_update_nobody_fetched_expires_on_the_tick(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        image = make_container(116)
        hub.stage_wifi_ota(LEFT, image, expected_sha256=digest(image))
        await hub._check_mat_staleness(None)  # type: ignore[arg-type]
        assert hub.wifi_ota_install_status(LEFT) == "staged", "still fresh"

        hub._wifi_ota[LEFT]["staged_at"] = time.time() - WIFI_OTA_TTL_S - 1
        await hub._check_mat_staleness(None)  # type: ignore[arg-type]
        assert hub.get_wifi_ota_status(LEFT) is None
        assert hub.wifi_ota_install_status(LEFT) == "expired"
        resp = await hub._handle_firmware_download(DownloadReq("0" * 16))
        assert resp.status == 404

        hub.stage_wifi_ota(LEFT, image, expected_sha256=digest(image))
        assert hub.wifi_ota_install_status(LEFT) == "staged", "a new stage replaces the expired state"

        # An old stage whose transfer is under way is left to finish.
        staged = hub._wifi_ota[LEFT]
        staged["staged_at"] = time.time() - WIFI_OTA_TTL_S - 1
        staged["bytes_served"] = 4096
        staged["last_served_mono"] = time.monotonic()
        await hub._check_mat_staleness(None)  # type: ignore[arg-type]
        assert hub.get_wifi_ota_status(LEFT) is not None

    asyncio.run(go())


def test_the_update_entity_says_where_the_update_stands(tmp_path: Path) -> None:
    pytest.importorskip("homeassistant")
    from custom_components.openthings.firmware_images import RECOMMENDED_FIRMWARE
    from custom_components.openthings.update import OpenThingsFirmwareUpdate

    hub = make_hub(tmp_path)
    hub.devices[LEFT].firmware_version = 115
    entity = OpenThingsFirmwareUpdate(hub, LEFT, [116])
    assert entity.extra_state_attributes["install_status"] == "idle"
    image = make_container(116)
    hub.stage_wifi_ota(LEFT, image, expected_sha256=digest(image))
    assert entity.extra_state_attributes["install_status"] == "staged"
    get_in_bed(hub, RIGHT)
    assert entity.extra_state_attributes["install_status"] == "waiting_for_empty_bed"
    get_out_of_bed(hub, RIGHT)
    hub._wifi_ota[LEFT]["staged_at"] = time.time() - WIFI_OTA_TTL_S - 1
    asyncio.run(hub._check_mat_staleness(None))  # type: ignore[arg-type]
    assert entity.extra_state_attributes["install_status"] == "expired"
    assert entity.in_progress is False

    hub.devices[LEFT].firmware_version = 6201  # the vendor image is offered the recommended build
    assert entity.latest_version == str(RECOMMENDED_FIRMWARE)


def test_the_tick_and_the_download_agree_on_when_a_staged_update_has_expired(tmp_path: Path) -> None:
    """A transfer under way is finished, whichever of the two meets the old stage first."""

    async def go() -> None:
        hub = make_hub(tmp_path)
        image = make_container(116, 0x4000)
        token = hub.stage_wifi_ota(LEFT, image, expected_sha256=digest(image))["token"]
        first = await hub._handle_firmware_download(DownloadReq(token, rng="bytes=0-4095"))
        assert first.status == 206

        staged = hub._wifi_ota[LEFT]
        staged["staged_at"] = time.time() - WIFI_OTA_TTL_S - 1  # started just before the deadline
        resp = await hub._handle_firmware_download(DownloadReq(token, rng="bytes=4096-8191"))
        assert resp.status == 206, "the mat is mid-transfer: no 404"
        await hub._check_mat_staleness(None)  # type: ignore[arg-type]
        assert hub.get_wifi_ota_status(LEFT) is not None

        staged["last_served_mono"] = time.monotonic() - WIFI_OTA_ACTIVE_GRACE_S - 1  # it stalled
        assert hub._wifi_ota_is_expired(staged)
        resp = await hub._handle_firmware_download(DownloadReq(token, rng="bytes=8192-12287"))
        assert resp.status == 404 and hub.wifi_ota_install_status(LEFT) == "expired"

    asyncio.run(go())


def test_a_held_offer_asks_the_mat_to_reopen_its_session_again_once_the_bed_is_empty(tmp_path: Path) -> None:
    """The one reopen nudge is used up before the bed fills; the mat keeps its session otherwise."""

    async def go() -> None:
        hub = make_hub(tmp_path)
        image = make_container(116)
        hub.devices[LEFT].firmware_version = 115
        hub.stage_wifi_ota(LEFT, image, expected_sha256=digest(image))
        assert hub._session_nudge_status(hub.devices[LEFT]) == 2555  # spent while the bed was empty
        assert hub._session_nudge_status(hub.devices[LEFT]) == 0

        get_in_bed(hub, RIGHT)
        _sid, resp = await login(hub, LEFT, SECRET, remote="192.0.2.10", fw=115)
        assert "blc" not in body_of(resp)["body"]["syp"]
        assert hub._session_nudge_status(hub.devices[LEFT]) == 0

        get_out_of_bed(hub, RIGHT)
        assert hub._session_nudge_status(hub.devices[LEFT]) == 2555, "armed again by the release"
        assert hub._session_nudge_status(hub.devices[LEFT]) == 0, "and only once"
        _sid, resp = await login(hub, LEFT, SECRET, remote="192.0.2.10", fw=115)
        assert body_of(resp)["body"]["syp"]["blc"].startswith("https://")

    asyncio.run(go())


def test_an_offer_handed_back_by_a_refused_download_is_nudged_again_when_the_bed_empties(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        image = make_container(116, 0x4000)
        token = hub.stage_wifi_ota(LEFT, image, expected_sha256=digest(image))["token"]
        staged = hub._wifi_ota[LEFT]
        staged.update(offers=1, close_nudges=1, reopen_nudges=1)
        get_in_bed(hub, LEFT)
        assert (await hub._handle_firmware_download(DownloadReq(token))).status == 503

        get_out_of_bed(hub, LEFT)
        assert hub._session_nudge_status(hub.devices[LEFT]) == 2555
        assert hub._session_nudge_status(hub.devices[LEFT]) == 0

    asyncio.run(go())
