"""Build the recommended WSM02 custom firmware inside Home Assistant.

No firmware binary ships with the integration. A recipe (JSON, our own bytes and
where they go) is applied to the stock v6201 image, which is downloaded once from
the vendor's firmware server. Every input and the result are pinned by SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import FIRMWARE_DIR_NAME, SETUP_FIRMWARE_VERSION, TARGET_YOW_FIRMWARE_VERSION

_LOGGER = logging.getLogger(__name__)

# The newest build proven on real mats; the only one offered as an update.
RECOMMENDED_FIRMWARE = TARGET_YOW_FIRMWARE_VERSION
# The build a new mat gets over Bluetooth.
SETUP_FIRMWARE = SETUP_FIRMWARE_VERSION
RECIPE_DIR = Path(__file__).resolve().parent / "firmware_recipes"
STOCK_URL = "https://cdnfw.withings.net/wsm02/wsm02_6201_ecJHuz.bin"
STOCK_CACHE_NAME = "wsm02_6201_stock.bin"
DOWNLOAD_TIMEOUT_S = 60
RETRY_AFTER_FAILURE_S = 300

_last_failure: dict[int, float] = {}


class FirmwareBuildError(Exception):
    """The firmware image could not be produced."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def image_filename(version: int) -> str:
    return f"wsm02_yow_{int(version)}.bin"


def recipe_versions() -> list[int]:
    """Firmware versions that ship a recipe, lowest first (blocking: lists a folder)."""
    found = []
    for path in RECIPE_DIR.glob("wsm02_yow_*.recipe.json"):
        tail = path.name[len("wsm02_yow_") : -len(".recipe.json")]
        if tail.isdigit():
            found.append(int(tail))
    return sorted(found)


def load_recipe(version: int = RECOMMENDED_FIRMWARE) -> dict[str, Any]:
    """Read the shipped recipe for one firmware version."""
    path = RECIPE_DIR / f"wsm02_yow_{int(version)}.recipe.json"
    try:
        recipe = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FirmwareBuildError(f"No firmware recipe for version {version}") from exc
    if recipe.get("format") != "YOW-recipe-v1" or int(recipe.get("version", 0)) != int(version):
        raise FirmwareBuildError(f"Firmware recipe for version {version} is not valid")
    return recipe


def apply_recipe(source: bytes, recipe: dict[str, Any]) -> bytes:
    """Turn the stock image into the custom image; raises unless every hash matches."""
    if len(source) != recipe["sourceSize"] or _sha256(source) != recipe["sourceSha256"]:
        raise FirmwareBuildError("Stock firmware image is not the expected v6201 file")
    at = int(recipe["expansionAt"])
    image = bytearray(source[:at] + bytes(int(recipe["expansionSize"])) + source[at:])
    for copy in recipe.get("sourceCopies", []):
        src, dst, length = int(copy["sourceOffset"]), int(copy["offset"]), int(copy["length"])
        image[dst : dst + length] = source[src : src + length]
    for write in recipe["writes"]:
        start, length = int(write["offset"]), int(write["length"])
        data = bytes.fromhex(write["hex"])
        if len(data) != length or start + length > len(image):
            raise FirmwareBuildError("Firmware recipe is damaged")
        if _sha256(bytes(image[start : start + length])) != write["beforeSha256"]:
            raise FirmwareBuildError("Firmware recipe does not fit this stock image")
        image[start : start + length] = data
    out = bytes(image)
    if len(out) != recipe["outputSize"] or _sha256(out) != recipe["outputSha256"]:
        raise FirmwareBuildError("Built firmware image failed its checksum")
    return out


def _read_if_matches(path: Path, sha256: str) -> bytes | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return data if _sha256(data) == sha256 else None


_WRITE_LOCK = threading.Lock()


def _write(path: Path, data: bytes) -> None:
    """Write a file so nobody ever reads half of it: a private temp file, then one atomic rename.

    Two builds of the same image at once (two wizards) each get their own temp file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with _WRITE_LOCK:
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp_name, path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise


async def _async_get_stock(hass: HomeAssistant, folder: Path, recipe: dict[str, Any]) -> bytes:
    cache = folder / STOCK_CACHE_NAME
    cached = await hass.async_add_executor_job(_read_if_matches, cache, recipe["sourceSha256"])
    if cached is not None:
        return cached
    try:
        session = async_get_clientsession(hass)
        async with session.get(STOCK_URL, timeout=DOWNLOAD_TIMEOUT_S) as resp:
            resp.raise_for_status()
            data = await resp.read()
    except Exception as exc:  # noqa: BLE001 - network, DNS, TLS, timeout
        raise FirmwareBuildError(
            f"Could not download the stock firmware from the vendor server ({exc})"
        ) from exc
    if _sha256(data) != recipe["sourceSha256"]:
        raise FirmwareBuildError("Downloaded stock firmware is not the expected v6201 file")
    await hass.async_add_executor_job(_write, cache, data)
    return data


async def async_ensure_firmware(
    hass: HomeAssistant, version: int = RECOMMENDED_FIRMWARE
) -> tuple[Path, bytes]:
    """Return the verified custom image for `version`, building it when missing."""
    recipe = await hass.async_add_executor_job(load_recipe, version)
    folder = Path(hass.config.path(FIRMWARE_DIR_NAME))
    target = folder / image_filename(version)
    existing = await hass.async_add_executor_job(_read_if_matches, target, recipe["outputSha256"])
    if existing is not None:
        return target, existing
    failed_at = _last_failure.get(version, 0.0)
    if time.monotonic() - failed_at < RETRY_AFTER_FAILURE_S and failed_at:
        raise FirmwareBuildError("Firmware download failed a moment ago; retry in a few minutes")
    try:
        stock = await _async_get_stock(hass, folder, recipe)
        image = await hass.async_add_executor_job(apply_recipe, stock, recipe)
    except FirmwareBuildError:
        _last_failure[version] = time.monotonic()
        raise
    _last_failure.pop(version, None)
    await hass.async_add_executor_job(_write, target, image)
    _LOGGER.info("Built %s from the stock image (sha256=%s)", target.name, recipe["outputSha256"][:12])
    return target, image
