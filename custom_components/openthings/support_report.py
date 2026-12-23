"""A report people can paste into a GitHub issue: versions, the mat's state, recent log lines.

Private details are taken out before the text leaves Home Assistant: device and network
addresses, names (mats, people, beds, rooms, Wi-Fi networks, hosts) and anything that
looks like a key. The setup wizard and the settings drawer show the text and offer to
copy it; nothing is sent anywhere by OpenThings itself.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
import logging
import re
import time
from typing import Any

from .ble_ota import derive_wifi_mac_from_ble
from .const import ISSUES_URL, MODEL_CODES, MODEL_WSM02, VERSION, WPP_CHAR_UUIDS, normalize_mac

_PACKAGE = __name__.rsplit(".", 1)[0]
NEW_ISSUE_URL = f"{ISSUES_URL}/new?template=bug_report.yml"

LOG_KEEP = 400  # log entries remembered
LOG_SHOWN = 150  # newest entries put into a report
ENTRY_MAX = 2000  # characters of one entry (a traceback is one entry)
REPORT_MAX = 30000  # characters; a GitHub issue takes 65,536

LogEntry = tuple[float, str, str, str]  # time, level, module, text


class ReportLog(logging.Handler):
    """Keeps the newest OpenThings log entries in memory for the support report."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.entries: deque[LogEntry] = deque(maxlen=LOG_KEEP)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            if record.exc_info:
                text += "\n" + logging.Formatter().formatException(record.exc_info)
        except Exception:  # noqa: BLE001
            self.handleError(record)
            return
        self.entries.append((record.created, record.levelname, record.name.removeprefix(f"{_PACKAGE}."), text))


REPORT_LOG = ReportLog()


def install_report_log() -> None:
    """Start remembering OpenThings log entries (whatever the configured log level lets through)."""
    logger = logging.getLogger(_PACKAGE)
    if REPORT_LOG not in logger.handlers:
        logger.addHandler(REPORT_LOG)


# UUIDs are matched first so they pass through: the Bluetooth service table is made of them.
_TOKEN = re.compile(
    r"(?P<uuid>\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b)"
    r"|(?P<mac>\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b)"
    r"|(?P<ip>\b(?:\d{1,3}\.){3}\d{1,3}\b)"
    r"|(?P<hex>\b[0-9a-f]{12,}\b)",
    re.IGNORECASE,
)
_KEYED = re.compile(
    r"\b(token|secret|kl_secret|password|passwd|key|url|ssid|host|user_name|name|user_id|userid|in_bed)"
    r"=('[^']*'|\"[^\"]*\"|[^\s,;)]+)",
    re.IGNORECASE,
)
# A Wi-Fi password written as `password: x`, `"password": "x"` (a dict or JSON in an error text) or `psk=x`.
_PASSWORD = re.compile(
    r"""(?P<key>["']?\b(?:password|passwd|pwd|psk|passphrase)\b["']?\s*[:=]\s*)(?P<value>'[^']*'|"[^"]*"|[^\s,;)}\]]+)""",
    re.IGNORECASE,
)
# Routine log lines that say when someone got into or out of bed, fell asleep or woke up.
# They are left out of the report; a warning or an error is always kept.
_LIFE_LINES = ("Event ingested", "Activity ingested", "Partner signal")
# Lines about snoring clips (stored, rejected, deleted) and about an update held back or refused while
# the bed is occupied show when someone slept or was in bed. They never appear with a time: routine ones
# are only counted, warnings and errors are grouped into untimed lines.
_CLIP_LINES = re.compile(r"snor(?:e|ing)[ _-]*clip|bed is occupied|bed occupied", re.IGNORECASE)
_HOME_DIR = re.compile(r"(/home/|/Users/)[^/\s]+")
# Too common to be private, and replacing them would garble ordinary log text.
_PLAIN_WORDS = frozenset(
    {"user", "sleep", "sleep mat", "mat", "bed", "left", "right", "single", "home", "awake", "asleep", "light", "deep"}
)


class Redactor:
    """Replaces private details with stable placeholders, so a log stays readable."""

    def __init__(self, names: Mapping[str, str] | None = None, addresses: Mapping[str, str] | None = None) -> None:
        self._addresses = {normalize_mac(mac): label for mac, label in (addresses or {}).items() if mac}
        self._others = 0
        self._names = {
            name.strip().lower(): label
            for name, label in (names or {}).items()
            if len(name.strip()) >= 3 and name.strip().lower() not in _PLAIN_WORDS
        }
        longest_first = sorted(self._names, key=len, reverse=True)
        self._name_re = (
            re.compile("|".join(rf"(?<!\w){re.escape(name)}(?!\w)" for name in longest_first), re.IGNORECASE)
            if longest_first
            else None
        )

    def _address(self, raw: str) -> str:
        key = normalize_mac(raw)
        if key not in self._addresses:
            self._others += 1
            self._addresses[key] = f"[address {self._others}]"
        return self._addresses[key]

    def _token(self, match: re.Match[str]) -> str:
        text = match.group(0)
        if match.group("uuid"):
            return text
        if match.group("mac"):
            return self._address(text)
        if match.group("ip"):
            return "[ip]"
        if text.isdigit():
            return text  # a plain number, such as a time in milliseconds
        return self._address(text) if len(text) == 12 else f"[{len(text)} hex characters]"

    def __call__(self, text: str) -> str:
        text = _PASSWORD.sub(lambda m: f"{m.group('key')}[removed]", text)
        text = _KEYED.sub(lambda m: f"{m.group(1)}=[removed]", text)
        if self._name_re is not None:
            text = self._name_re.sub(lambda m: self._names[m.group(0).lower()], text)
        text = _HOME_DIR.sub(r"\1[user]", text)
        return _TOKEN.sub(self._token, text)


def _age(now: float, then: float) -> str:
    if not then:
        return "never"
    minutes = max(0, int((now - then) // 60))
    if minutes < 120:
        return f"{minutes} min ago"
    return f"{minutes // 60} h ago" if minutes < 2880 else f"{minutes // 1440} days ago"


def _model(code: Any) -> str:
    return MODEL_CODES.get(code, f"model {code}") if code is not None else "unknown model"


def _setup_names(setup: Mapping[str, Any]) -> dict[str, str]:
    names = {
        str(setup.get("name") or ""): "[mat name]",
        str(setup.get("user_name") or ""): "[person]",
        str(setup.get("bed_name") or ""): "[bed]",
        str(setup.get("ssid") or ""): "[wifi]",
        str(setup.get("saved_ssid") or ""): "[wifi]",
        str(setup.get("lan_host") or ""): "[host]",
    }
    for network in setup.get("aps") or ():
        names[str(network.get("ssid") or "") if isinstance(network, Mapping) else str(network)] = "[wifi]"
    return names


def _setup_lines(setup: Mapping[str, Any] | None, gatt: Mapping[str, Any] | None, trail_running: bool = False, now: float = 0.0) -> list[str]:
    lines = ["", "#### Setup of the selected mat", ""]
    if setup:
        if setup.get("stage"):
            lines.append(f"- Step: {setup['stage']} ({setup.get('status_label') or 'no label'})")
        elif "ok" in setup:
            lines.append(f"- Step: first check of the mat, {'passed' if setup['ok'] else 'failed'}")
        if setup.get("error_code") or setup.get("error"):
            lines.append(f"- Error: `{setup.get('error_code') or 'none'}` {setup.get('error') or ''}".rstrip())
        if setup.get("action_hint"):
            lines.append(f"- Shown advice: {setup['action_hint']}")
        firmware = setup.get("current_fw", setup.get("firmware_version"))
        facts = [_model(setup.get("model"))] if setup.get("model") else []
        facts += [f"firmware {firmware}"] if firmware is not None else []
        facts += [f"bootloader {setup['bootloader_version']}"] if setup.get("bootloader_version") is not None else []
        facts += [f"mode {setup['auth_mode']}"] if setup.get("auth_mode") else []
        facts += [f"signal {setup['rssi']} dBm"] if setup.get("rssi") is not None else []
        if facts:
            lines.append(f"- Mat: {', '.join(facts)}")
        for key, check in (setup.get("checks") or {}).items():
            if check.get("status") != "pending":
                lines.append(f"- Check {key}: {check.get('status')}, {check.get('detail')}")
    if gatt:
        chosen = gatt.get("wpp_char")
        if chosen in WPP_CHAR_UUIDS:
            layout = f"layout {WPP_CHAR_UUIDS.index(chosen) + 1} of {len(WPP_CHAR_UUIDS)} known"
        else:
            layout = "found by its properties, not a known layout"
        lines.append(f"- Bluetooth setup channel: {f'{chosen} ({layout})' if chosen else 'none found'}")
        if gatt.get("seen_at"):
            lines.append(f"- This service table was read {_age(now, gatt['seen_at'])}, by the newest connection to this mat")
        if gatt.get("mtu"):
            lines.append(f"- Bluetooth packet size (MTU): {gatt['mtu']}")
        lines += ["", "Bluetooth services the mat offered:", "", "```text"]
        for service in gatt.get("services") or ():
            lines.append(service["service"])
            lines += [f"  {char['uuid']}  {', '.join(char['properties'])}" for char in service["characteristics"]]
        lines.append("```")
    elif not setup and not trail_running:
        lines.append("- Nothing recorded yet: no check of this mat has run since Home Assistant started.")
    return lines


def _environment_lines(environment: Mapping[str, Any] | None) -> list[str]:
    if not environment:
        return []
    lines = []
    versions = environment.get("versions") or {}
    parts = [f"{name} {version}" for name, version in versions.items()]
    if environment.get("bluez"):
        parts.append(f"BlueZ {environment['bluez']}")
    if parts:
        lines.append(f"- Bluetooth software: {', '.join(parts)}")
    scanners = environment.get("scanners") or {}
    if scanners:
        lines.append("- Bluetooth in Home Assistant: " + ", ".join(f"{n} {kind}" for kind, n in scanners.items()))
    else:
        lines.append("- Bluetooth in Home Assistant: no connectable adapter or proxy found")
    return lines


def _trail_lines(trail: Mapping[str, Any] | None) -> list[str]:
    """Step-by-step account of the newest Bluetooth task on this mat, kept whatever the log level is."""
    if not trail or not trail.get("steps"):
        return []
    steps = list(trail["steps"])
    if trail.get("running"):
        status = (
            f"still running after {trail.get('elapsed_s', 0):.0f} s; the last step was "
            f"{trail.get('idle_s', 0):.0f} s ago: {steps[-1]['text']}"
        )
    else:
        status = f"ended after {trail.get('elapsed_s', 0):.0f} s"
    lines = ["", f"#### Bluetooth steps of the newest task ({status})", "", "```text"]
    lines += [f"+{step['at']:.1f}s  {step['text']}" for step in steps]
    lines.append("```")
    return lines


def build_support_report(
    hub: Any | None,
    *,
    ha_version: str,
    entries: Iterable[LogEntry] = (),
    ble_address: str = "",
    setup: Mapping[str, Any] | None = None,
    gatt: Mapping[str, Any] | None = None,
    about_mac: str = "",
    names: Mapping[str, str] | None = None,
    trail: Mapping[str, Any] | None = None,
    environment: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> str:
    """The report as Markdown, with private details already replaced by placeholders.

    `ble_address` is the mat being set up (with `setup`, its wizard state or first check,
    and `gatt`, what it offered over Bluetooth); `about_mac` a mat that is already set up.
    `names` maps further private text (people, rooms) to placeholders. `trail` is the step
    record of the newest Bluetooth task (`ble_ota.setup_trail`), also while it is still
    running; `environment` the Bluetooth software and adapters in use.
    """
    now = time.time() if now is None else now
    devices = list(hub.devices.values()) if hub is not None else []
    private = dict(names or {})
    addresses: dict[str, str] = {}
    for number, dev in enumerate(devices, 1):
        addresses[dev.mac] = f"[mat {number}]"
        if dev.ble_mac:
            addresses[dev.ble_mac] = f"[mat {number} bluetooth]"
        private[dev.name] = f"[mat {number} name]"
        private[dev.user_name] = "[person]"
        private[dev.bed_name] = "[bed]"
    if hub is not None:
        private[str(hub.lan_host)] = "[host]"
    if setup:
        private.update(_setup_names(setup))
    if ble_address and normalize_mac(ble_address) not in {normalize_mac(a) for a in addresses}:
        addresses[ble_address] = "[new mat bluetooth]"
        addresses.setdefault(derive_wifi_mac_from_ble(ble_address), "[new mat]")
    redact = Redactor(private, addresses)

    head = [
        "### OpenThings support report",
        "",
        f"- OpenThings {VERSION}, Home Assistant {ha_version}",
        f"- Made {time.strftime('%Y-%m-%d %H:%M', time.gmtime(now))} UTC",
        f"- Mats set up: {len(devices)}" if hub is not None else "- OpenThings is not running (the hub is not loaded)",
    ]
    head += _environment_lines(environment)
    for number, dev in enumerate(devices, 1):
        facts = [
            _model(dev.model),
            f"firmware {dev.firmware_version if dev.firmware_version is not None else 'unknown'}",
            f"last seen {_age(now, dev.last_seen)}",
            "connection " + {True: "TLS", False: "plain HTTP"}.get(dev.last_secure, "unknown"),
        ]
        if dev.model == MODEL_WSM02:
            facts += [f"bed side {dev.bed_side}", f"{len(dev.engine.nights)} nights stored"]
            empty = dev.engine.empty_bed_reference()
            if empty is not None:
                high = " (unusually high)" if dev.engine.empty_pressure_high() else ""
                facts.append(f"empty pressure {empty / 100:.0f} mmHg{high}")
        rekey = hub.rekey.status(dev.mac)["state"] if hasattr(hub, "rekey") else "none"
        if rekey != "none":
            facts.append(f"Bluetooth key change {rekey}")
        reports = hub.mat_reports(dev.mac)
        if reports:
            newest = reports[-1]
            facts.append(
                f"{len(reports)} debug uploads kept, newest {_age(now, newest['epoch'])} "
                f"(type {newest['type']}, {newest['size']} B; type 5 usually follows a restart)"
            )
        marker = " (this report is about this mat)" if about_mac and normalize_mac(about_mac) == dev.mac else ""
        head.append(f"  - mat {number}: {', '.join(facts)}{marker}")

    body = _setup_lines(setup, gatt, bool(trail and trail.get("running")), now) if (ble_address or setup or gatt) else []
    body += _trail_lines(trail)
    foot = [
        "",
        "Removed before export: device and network addresses, account numbers, names of mats, people, beds, "
        "rooms and Wi-Fi networks, anything that looks like a key, and the log lines that say when someone "
        "was in bed or asleep.",
    ]

    entries = list(entries)
    private: list[LogEntry] = []  # recording and bed-occupancy lines: shown without a time
    shown = []
    for created, level, module, text in entries:
        if _CLIP_LINES.search(text) or (level in ("INFO", "DEBUG") and text.startswith(_LIFE_LINES)):
            private.append((created, level, module, text))
        else:
            shown.append(f"{time.strftime('%m-%d %H:%M:%S', time.gmtime(created))} {level} {module}: {redact(text)[:ENTRY_MAX]}")
    shown = shown[-LOG_SHOWN:]
    routine = sum(1 for _c, level, _m, _t in private if level in ("INFO", "DEBUG"))
    grouped: dict[tuple[str, str, str], list[Any]] = {}  # (level, module, line with numbers blanked) -> [count, line]
    for _c, level, module, text in private:
        if level not in ("INFO", "DEBUG"):
            line = redact(text.strip().splitlines()[0] if text.strip() else "")[:200]
            entry = grouped.setdefault((level, module, re.sub(r"\d+", "#", line)), [0, line])
            entry[0] += 1
    untimed = [f"  {count} x {level} {module}: {line}" for (level, module, _key), (count, line) in sorted(grouped.items())]
    fixed = redact("\n".join(head + body))
    room = REPORT_MAX - len(fixed) - len(foot[1]) - 200
    while shown and sum(len(line) + 1 for line in shown) > room:
        del shown[0]  # the oldest entries go first
    if shown:
        log = ["", f"<details><summary>Log: newest {len(shown)} entries (times in UTC)</summary>", "", "```text", *shown, "```", "", "</details>"]
    else:
        log = ["", "Log: no OpenThings entries since Home Assistant started."]
    if routine or untimed:
        log += [
            "",
            f"Recording and bed-occupancy log lines are left out of the timed log, because a time would show when "
            f"someone slept or was in bed: {routine} routine lines, {len(untimed)} warning or error kinds.",
            *untimed,
        ]
    return "\n".join([fixed, *log, *foot]) + "\n"
