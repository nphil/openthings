"""Constants and protocol mappings for OpenThings."""

from __future__ import annotations

import re
from typing import Any

# Centralized branding constants for easy future rebranding.
BRAND_NAME = "OpenThings"
DOMAIN = "openthings"
VERSION = "0.14.0"
# The build the `Firmware` update entity offers to a mat that already runs OpenThings.
TARGET_YOW_FIRMWARE_VERSION = 119
# The build the setup wizard puts on a new mat over Bluetooth. Its Bluetooth Wi-Fi step is proven on
# real mats; that step was changed in 116 and has not run on one since. The mat is offered the
# target build as a normal update afterwards.
SETUP_FIRMWARE_VERSION = 105

DEFAULT_TLS_PORT = 8445
DEFAULT_HTTP_PORT = 8085
DEFAULT_UDP_PORT = 8446
DEFAULT_ENABLE_HTTP = True

CARD_ASSET_BASE = f"/{DOMAIN}"
CARD_FILENAME = f"{DOMAIN}-sleep-card.js"
CARD_URL = f"{CARD_ASSET_BASE}/{CARD_FILENAME}"
WIZARD_FILENAME = f"{DOMAIN}-onboarding-wizard.js"
BRAND_JS_FILENAME = f"{DOMAIN}-brand.js"

STORAGE_KEY = f"{DOMAIN}.storage"
LEGACY_STORAGE_KEYS: tuple[str, ...] = ("openwithings.storage",)
FIRMWARE_DIR_NAME = f"{DOMAIN}_firmware"

CONF_TLS_PORT = "tls_port"
CONF_HTTP_PORT = "http_port"
CONF_UDP_PORT = "udp_port"
CONF_ENABLE_HTTP = "enable_http"
CONF_LAN_HOST = "lan_host"
CONF_DEVICES = "devices"

CONF_MAC = "mac"
CONF_BLE_MAC = "ble_mac"
CONF_NAME = "name"
CONF_MODEL = "model"
CONF_SECRET = "secret"
CONF_KL_SECRET = "kl_secret"
CONF_USER_ID = "user_id"
CONF_USER_NAME = "user_name"
CONF_PERSON_ENTITY_ID = "person_entity_id"
CONF_HEART_ENTITY_ID = "heart_entity_id"  # the sleeper's own watch (watch.py)
CONF_AWAKE_ENTITY_ID = "awake_entity_id"  # on: the sleeper is awake for sure
CONF_BED_ID = "bed_id"
CONF_BED_NAME = "bed_name"
CONF_BED_SIDE = "bed_side"

BED_SIDE_SINGLE = "single"
BED_SIDE_LEFT = "left"
BED_SIDE_RIGHT = "right"
VALID_BED_SIDES: tuple[str, ...] = (BED_SIDE_SINGLE, BED_SIDE_LEFT, BED_SIDE_RIGHT)

MODEL_WSM02 = 63
MODEL_WBS05 = 5
MODEL_SCT01 = 70

MODEL_CODES: dict[int, str] = {
    MODEL_WSM02: "WSM02",
    MODEL_WBS05: "WBS05",
    MODEL_SCT01: "SCT01",
}

MODEL_LABELS: dict[int, str] = {
    MODEL_WSM02: "Sleep / Sleep Analyzer (WSM02)",
    MODEL_WBS05: "Body+ Scale (WBS05)",
    MODEL_SCT01: "Thermo (SCT01)",
}

SLEEP_STAGE_MAP: dict[int, str] = {
    0: "awake",
    1: "light",
    2: "deep",
    3: "rem",
    15: "not_in_bed",
}

EVENT_IN_BED = 74  # WSM02 firmware 0x4a ({"startdate": epoch})
EVENT_OUT_OF_BED = 75  # WSM02 firmware 0x4b ({"enddate": epoch})
# Firmware >= 105: the mat's real-time asleep flag, sent only on a change while
# in bed (epoch = minute timestamp). Mats on <= 104 never send these.
EVENT_ASLEEP = 76
EVENT_AWAKE = 77
SLEEP_PUSH_MIN_FIRMWARE = 105
# Firmware >= 130, only a mat with partner limits: little weight is left on it for 10 s. A question: is the other side
# of the bed occupied? (`hub._other_side_occupied`)
EVENT_LIGHT = 78
# An older question was kept back by a lost connection. Under the 61 s in which a mat can ask again (51 s with weight, 10 s
# without), so that an answer never meets another question than its own.
SIDE_QUESTION_S = 45
SIDE_WITNESS_S = 2700  # a mat uploads every 30 minutes while its sleeper sleeps; one silent for longer is no witness
ASKS_OTHER_SIDE_MIN_FIRMWARE = 130
# Firmware >= 131 sends every stored minute (full CSV and detailed night data) in the sync in which the hub says "detail".
# Older ones do it about every 6 hours, a limit of the vendor's code.
DETAIL_ON_REQUEST_MIN_FIRMWARE = 131
DETAIL_AFTER_EXIT_S = 150  # by then the minute of getting up is stored, and the empty mat syncs every 2 minutes
DETAIL_TRIES = 5  # syncs in which one request is repeated while the minutes have not come
# Firmware >= 112: the mat starts its Bluetooth window on one signed UDP packet (OTL1 op 6).
BLE_UDP_WAKE_MIN_FIRMWARE = 112
REKEY_MIN_FIRMWARE = 113  # 112 only writes the Bluetooth discovery key, not the account key
# Firmware >= 115: the mat derives an admin key itself from its hardware secret and checks the proofs of
# `X-Yow-Kl` and `X-Yow-Wifi` under it (`calibration.admin_key`), so a leaked live key proves nothing.
ADMIN_KEY_MIN_FIRMWARE = 115
WIFI_REMOTE_MIN_FIRMWARE = 115  # Wi-Fi change over the encrypted check-in (`wifi_remote.py`)
# Firmware >= 125 streams every presence signal live and tells the sleeper from the partner with two
# limits (`ratio`, `weight`) and an entry limit, which the bed calibration wizard works out.
PARTNER_RULE_MIN_FIRMWARE = 125
# The entry limit (`dp_enter_min`, 0.01 mmHg) the mat accepts. Above DP_ENTER_MAX it is only the
# partner rule's entry limit (firmware 125+).
DP_ENTER_MIN = 120
DP_ENTER_MAX = 800
DP_ENTER_MAX_PARTNER = 3000
# OpenThings builds are numbered 100 to 999; the vendor's own image is 6201. A gate that only
# says ">= N" would count the vendor image as new enough, so every one also stops below this.
CUSTOM_FIRMWARE_LIMIT = 1000


def firmware_at_least(version: int | None, minimum: int) -> bool:
    """True for an OpenThings build numbered ``minimum`` or newer (never the vendor image)."""
    return version is not None and minimum <= int(version) < CUSTOM_FIRMWARE_LIMIT


ASLEEP_CONFIRM_S = 600  # push must say asleep this long before "Asleep" turns on
AWAKE_CONFIRM_S = 300  # push must say awake this long before "Asleep" turns off
LONG_AWAKE_S = 1200  # minute rows awake without a break this long end "Asleep" when no awake push came
BED_ENTRY_SETTLE_S = 240  # asleep this soon after getting into bed counts only if it still stands afterwards
# An asleep push the mat itself does not believe means awake: real ones came at 24 to 69 % still awake.
STILL_AWAKE_MAX_PCT = 90
# Bed state sensor (see docs/ARCHITECTURE.md, "Bed state").
BED_ASLEEP_CONFIRM_S = 180  # push must say asleep this long before "asleep"
# Out of bed in the middle of the night (a snack, the bathroom): awake, not gone.
UP_MIN_IN_BED_S = 600  # someone who only sat down before belongs to nobody's night
UP_MAX_S = 7200  # away this long is gone, even without a night's sleep
UP_SLEPT_ENOUGH_S = 4 * 3600  # after that much sleep getting up may be for good: awake until the night closes
ROW_OPENS_LOAD_SHARE = 0.5  # of the lying load: what a minute row must carry to overrule the mat's own "nobody"
BED_ROWS = 5  # firmware without the push: this many newest minute rows in one state decide
# An empty minute row this soon after an in-bed event does not end the stay: the
# mat's own (Withings) presence agrees about 2 min after the fast in-bed event, and
# the minutes in between are uploaded as empty.
ROW_EXIT_GRACE_S = 300
# Firmware >= 111 ends a stay itself, by weight, and says so with an out_of_bed event. Its minute
# rows come from the stock classifier, which reads "empty" for a sleeper lying lightly on the mat,
# so there they end a stay only after this long without an occupied row: the event was lost.
STAY_END_EVENT_MIN_FIRMWARE = 111
ROW_EXIT_LOST_EVENT_S = 3600
# A mat with much air stays firmer after a night than before it and can miss the exit. Then this
# many minutes in a row show it: empty, no movement, a steady pressure well below the last lying one.
ROW_EXIT_STILL_ROWS = 3
ROW_EXIT_STILL_PRESS = 60  # largest spread of those minutes (0.01 mmHg)
ROW_EXIT_DROP_PRESS = 500  # smallest fall from the last lying minutes (0.01 mmHg)
# Firmware >= 124 tells someone lying on the edge from an empty mat by the heartbeat. Its rows can read still and
# empty there, so they end a stay only while more weight shows than the mat itself accepts as empty.
EDGE_HOLD_MIN_FIRMWARE = 124
EMPTY_LOAD_PRESS = 400  # the mat's limit: this (0.01 mmHg) or a quarter of the lying weight, the larger

MAX_STORED_NIGHTS = 365
HA_STORAGE_MIRROR_NIGHTS = 30
# The hub's login nonces and sessions (see `OpenThingsHub._issue_nonce`).
NONCE_PER_SOURCE = 8  # open nonces one address may hold; the oldest is dropped first
NONCE_SOURCES = 64  # addresses that may hold nonces at once; the least recently active is dropped
NONCE_TTL_S = 600  # a mat uses its nonce within seconds, on the same connection
SESSION_LIMIT = 128  # open sessions in all; the oldest is dropped first
SESSIONS_PER_MAT = 8
SESSION_MAX_AGE_S = 3 * 86400  # a session id the hub no longer remembers is honoured for this long at most
SESSION_REVOKED_LIMIT = 1024  # deleted or dropped session ids kept (they outlive their age anyway)
SESSION_CLOCK_SKEW_S = 300

# WSM02 debug streams: session `ind.stp` value that makes the mat upload its seven
# per-minute debug records (only bit 4; bits 21/22 must stay clear). Never send another value.
DEBUG_STREAMS_STP = 16

DEFAULT_UI_SETTINGS: dict[str, str] = {
    "week_start": "monday",
}

# The characteristic that carries WPP (the mat's Bluetooth setup protocol). WSM02 units
# come in two layouts; anything else is found by its properties inside a Withings service.
WPP_CHAR_UUIDS = (
    "00000004-0000-5749-5448-494e47530000",
    "00000024-5749-5448-003f-000000000000",
)
WITHINGS_UUID_MARK = "5749-5448"  # ASCII "WITH", in every Withings service and characteristic
ISSUES_URL = "https://github.com/nphil/openthings/issues"

SIGNAL_DEVICE_NEW = f"{DOMAIN}_device_new"
SIGNAL_DEVICE_UPDATE = f"{DOMAIN}_device_update"
EVENT_OTA_PROGRESS = f"{DOMAIN}_ota_progress"
EVENT_ONBOARDING_UPDATE = f"{DOMAIN}_onboarding_update"

MAINT_CSV_COLUMNS = (
    "userid",
    "start_time",
    "sleep_stage",
    "sleep_stage_bef_rewrite",
    "still_awake",
    "hr_median",
    "rr_median",
    "snoring",
    "hrrr_gain",
    "press_mean",
    "mcu_temp",
    "mic_rms",
    "breathing_event_probability",
    "apnea_hypopnea_index",
    "hrv_sdnn_1",
    "hrv_rmssd",
    "afib_proba",
    "mvt_score",
    "hrv_quality_score",
)

SCALE_MEASURE_TYPES: dict[int, tuple[str, float]] = {
    1: ("weight", 1.0),
    6: ("fat_ratio", 1.0),
    8: ("fat_mass", 1.0),
    11: ("heart_rate", 1.0),
    12: ("temperature", 1.0),
    35: ("co2", 1.0),
    76: ("muscle_mass", 1.0),
    77: ("hydration", 1.0),
    88: ("bone_mass", 1.0),
    91: ("pulse_wave_velocity", 1.0),
}

THERMO_MEASURE_TYPES: dict[int, tuple[str, float]] = {
    71: ("body_temperature", 1.0),
    12: ("ambient_temperature", 1.0),
}


def normalize_mac(mac: str) -> str:
    """Normalize any MAC representation to lowercase colon-separated aa:bb:cc:dd:ee:ff."""
    raw = "".join(ch for ch in str(mac or "").strip().lower() if ch in "0123456789abcdef")
    if len(raw) != 12:
        return str(mac or "").strip().lower()
    return ":".join(raw[i : i + 2] for i in range(0, 12, 2))


def find_registry_device(dev_reg: Any, mac: str) -> Any | None:
    """The Home Assistant device registry entry of an OpenThings device, by its MAC."""
    return next(iter(dev_reg.async_get_devices(identifiers={(DOMAIN, mac)})), None)


def slugify_bed_id(name: str) -> str:
    """Convert a human bed name into a clean underscore bed identifier (<= 40 chars)."""
    slug = re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")
    return slug[:40].strip("_")


def normalize_person_entity_id(raw: Any) -> str:
    """Validate and normalize a Home Assistant person entity ID (person.<object_id>)."""
    val = str(raw or "").strip().lower()
    if re.fullmatch(r"person\.[a-z0-9_]+", val):
        return val
    return ""
