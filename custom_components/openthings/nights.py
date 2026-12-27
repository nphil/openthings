"""The `openthings.get_nights` service: stored nights for other apps, read only.

The shape is a public contract, documented in docs/NIGHTS_SERVICE.md. A value the hub does not
know is left out, never sent as 0 or null.
"""

from __future__ import annotations

from collections.abc import Iterable
import hashlib
import json
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr

from .const import BED_SIDE_LEFT, BED_SIDE_RIGHT, DOMAIN, MODEL_WSM02
from .hub import OpenThingsHub

MAX_NIGHTS = 50
GET_NIGHTS_SCHEMA = vol.Schema(
    {
        vol.Optional("device_id"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("since", default=0): vol.All(vol.Coerce(int), vol.Range(min=0)),
        vol.Optional("limit", default=14): vol.All(vol.Coerce(int), vol.Range(min=1, max=MAX_NIGHTS)),
    }
)

_STAGE_NAMES = {0: "awake", 1: "light", 2: "deep", 3: "rem"}


def _runs(minutes: Iterable[tuple[int, str | None]]) -> list[list[Any]]:
    """Neighbouring minutes with the same label as ``[from, to, label]``; None is a hole."""
    out: list[list[Any]] = []
    for t, label in minutes:
        if label is None:
            continue
        if out and out[-1][2] == label and t <= out[-1][1]:
            out[-1][1] = t + 60
        else:
            out.append([t, t + 60, label])
    return out


def night_payload(detail: dict[str, Any]) -> dict[str, Any]:
    """One night of the answer, from the detail the card draws."""
    series = detail["series"]
    ts, stages = series["t"], series["stage"]
    metrics = detail["withings_score"]["metrics"]
    in_bed = [t for t, stage in zip(ts, stages) if stage != 15]
    first, last = (in_bed[0], in_bed[-1] + 60) if in_bed else (detail["start_ts"], detail["end_ts"])

    night: dict[str, Any] = {
        "id": detail["night_id"],
        "in_progress": bool(detail["in_progress"]),
        "in_bed_from": first,
        "in_bed_to": last,
    }
    if detail["sleep_start_ts"] is not None and detail["sleep_end_ts"] is not None:
        night["asleep_from"] = detail["sleep_start_ts"]
        night["asleep_to"] = detail["sleep_end_ts"] + 60
    # A running night has a score too, but it only says how much of the night is over.
    if not night["in_progress"] and detail["withings_score"]["score"] is not None:
        night["score"] = detail["withings_score"]["score"]
    if metrics["total_sleep_s"] > 0:
        night["asleep_minutes"] = round(metrics["total_sleep_s"] / 60)
        if not metrics["stages_unknown"]:
            for name in ("light", "deep", "rem"):
                night[f"{name}_minutes"] = round(metrics[f"{name}_s"] / 60)
    heard = metrics["snoring_s"] > 0 or any(v is not None for v in series["snoring"])
    if heard and not detail["mic_muted"]:
        night["snoring_minutes"] = round(metrics["snoring_s"] / 60)

    lists: dict[str, list[Any]] = {
        "stages": _runs((t, _STAGE_NAMES.get(stage)) for t, stage in zip(ts, stages)),
        "out_of_bed": [
            run[:2]
            for run in _runs((t, "out" if stage == 15 else None) for t, stage in zip(ts, stages) if first <= t < last)
        ],
        "estimated": [
            run[:2] for run in _runs((t, "est" if e else None) for t, e in zip(ts, series.get("estimated") or ()))
        ],
    }
    for name, key in (
        ("heart_rate", "hr"),
        ("breathing", "rr"),
        ("hrv_rmssd", "hrv_rmssd"),
        ("mat_temperature", "mcu_temp"),
    ):
        lists[name] = [[t, round(v, 1)] for t, v in zip(ts, series[key]) if v is not None]
    night.update({name: values for name, values in lists.items() if values})

    # The content itself decides: the same night always has the same revision, also after a restart.
    text = json.dumps(night, sort_keys=True, separators=(",", ":"))
    night["revision"] = hashlib.sha256(text.encode()).hexdigest()[:16]
    return night


async def async_get_nights(hass: HomeAssistant, hub: OpenThingsHub, data: dict[str, Any]) -> dict[str, Any]:
    """The service answer: every sleep mat (or the asked ones) with its nights, newest first."""
    registry = dr.async_get(hass)
    known: dict[str, tuple[Any, Any]] = {}
    for dev in hub.devices.values():
        if dev.model != MODEL_WSM02:
            continue
        entry = registry.async_get_device(identifiers={(DOMAIN, dev.mac)})
        if entry is not None:
            known[entry.id] = (entry, dev)
    asked = data.get("device_id") or list(known)
    for device_id in asked:
        if device_id not in known:
            raise ServiceValidationError(f"Not an OpenThings sleep mat: {device_id}")

    mats: list[dict[str, Any]] = []
    for device_id in dict.fromkeys(asked):
        entry, dev = known[device_id]
        mat: dict[str, Any] = {"id": device_id, "name": entry.name_by_user or entry.name or dev.name}
        person = hass.states.get(dev.person_entity_id) if dev.person_entity_id else None
        if person is not None:
            mat["sleeper"] = person.name
        if dev.bed_side in (BED_SIDE_LEFT, BED_SIDE_RIGHT):
            mat["side"] = dev.bed_side
        details = await hub.async_night_details(dev.mac, data["since"], data["limit"])
        mat["nights"] = [night_payload(d) for d in details]
        mats.append(mat)
    return {"mats": mats}
