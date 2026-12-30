"""Pinned WSM02 v6201 addresses for building the v107 trap image, the v108 idle-heap image and the v109 snoring clip recorder firmware."""

SOURCE_SHA256 = "d33481f3a0f6987c8e3f28182ccd5ecb87c6cea471e8ae21e6baf22716a413a3"
SOURCE_SHA1 = "53c555358613b96a4461553b0154dd678d660055"
SOURCE_SIZE = 914360
STOCK_VERSION = 6201
YOW_VERSION = 109
VERSIONS = {"v106": 106, "107t": 107, **{str(v): v for v in range(108, 117)}, "119": 119, "121": 121, "122": 122, "123": 123, "124": 124, "125": 125, "126": 126, "127": 127, "128": 128, "129": 129, "130": 130, "131": 131}
V129 = ("129",)  # 128 with snoring clips four times as long, at an eighth of the microphone rate (clip.c, YOW_V129)
V131 = ("131",)  # 130 that sends all stored minutes when the hub asks for them (clip.c, YOW_V131)
V130 = ("130", *V131)  # 128 (without 129's clips) that asks whether the other side is occupied (presence_v111.h, YOW_V130)
V128 = ("128", *V129, *V130)  # 127 that does not take the air left in an empty mat for a sleeper (presence_v111.h, YOW_V128)
V127 = ("127", *V128)  # 126 whose hour without a clear heartbeat really ends a stay (presence_v111.h, YOW_V127)
V126 = ("126", *V127)  # 125 whose own pump never counts as a person (pump_v126.h, YOW_V126)
V125 = ("125", *V126)  # 124 plus the two presence signals a calibration needs in the live frame (YOW_V125)
V124 = ("124", *V125)  # 123 plus an exit rule that keeps someone lying on the edge of the mat (presence_v111.h, YOW_V124)
V123 = ("123", *V124)  # 122 plus live snoring clips (clip.c, YOW_V123)
V122 = ("122", *V123)  # 121 plus the boot self-test hook (boot_v122.c)
V121 = ("121", *V122)
V119 = ("119", *V121)  # 121 is 119 plus radio power save: same holes, state layout and reserve
V115 = ("115", "116", *V119)
V116 = ("116", *V119)
BOOTLOADER = 6

APP_FILE = 0x84
APP_VA = 0x4000
APP_SIZE = 0x79A54
APP_END = APP_FILE + APP_SIZE
EXTRA = 0x2400
FLASH_LIMIT = 0x7FFF8
MAX_SIZE = 0xFA000

DB_GET = 0x5308F
DB_SET = 0x1E501
SETUP_ACTIVE = 0x0E4D5
WPP_STATE_ADDR = 0x1FFF47B0

REPLY_INIT = 0x56261
WPP_CONTEXT = 0x56255
WPP_REPLY = 0x2D52D
REPLY_LEN_OFFSET = 0x80
REPLY_BUF_SIZE = 0x84

TABLE_OLD_VA = 0x43A0
TABLE_OLD_END = 0x4400
TABLE_CMD_IDS = (0x134, 0x123, 0x98C, 0x98B, 0x157, 0x997, 0x156, 0x155)
DISPATCH = 0x2F5F8
DISPATCH_END_POOL_VA = 0x2F62C
DISPATCH_START_POOL_VA = 0x2F630

URL_HOOK_VA = 0x313A8
URL_HOOK_POST_VA = 0x313AC
URL_HOOK_POST_OLD = "689bcdf80090012b0cbf"
URL_HOOK_POST_NEW = "022b11d200bf012b0cbf"

OTA_HANDOFF_BL_VA = 0x321A4
OTA_DRIVER_VA = 0x325EC
RUNTIME_GETTER = 0x0E2CC

WRITER_VA = 0x34A16
WRITER_HELPER = 0x5747C
HTTP_HOOK_VA = 0x210E2
HTTP_RESUME_ERR_VA = 0x210E6
HTTP_RESUME_OK_VA = 0x21142
MALLOC = 0x49D11
FREE = 0x49D21
TLS_READ = 0x46D61
HTTP_PARSE = 0x382D9
HTTP_GLOBAL = 0x1FFF3864

# Reserved 192-byte state slot carved between _ebss and xHeapRegions[0]
YOW_STATE_ADDR = 0x1FFF5C68
YOW_STATE_RESERVE = 0xC0
YOW_EBSS_PTR_VA = 0x0E2BC
YOW_HEAP_DESC_VA = 0x5DBB4
YOW_DUMP_LOW1_VA = 0x28130
YOW_DUMP_LOW2_VA = 0x28278

# v101-v104 functional hook sites
PRESENCE_STEP_HOOK_VA = 0x44E02
PRESENCE_STEP_STOCK = 0x458CD
PRESENCE_GET_HOOK_VA = 0x0A456
PRESENCE_GET_STOCK = 0x5965F

WIFIM_REQ_HOOK_VA = 0x1A550
WIFIM_REQ_STOCK = 0x2BEA5
WIFIM_CONN_HOOK_VA = 0x1A65C
WIFIM_CONN_STOCK = 0x2C7D9
WIFIM_CLEANUP_HOOK_VA = 0x1A684
WIFIM_RELEASE_STOCK = 0x2C75D
WIFIM_DEINIT_STOCK = 0x2BECD
CM_COLD_RETRY_VA = 0x1A4E6
CM_BLE_START_VA = 0x1A5A4

BLE_START_HOOK_VA = 0x1A5A6
LED_SET_STOCK = 0x32815

MIC_BLOCK_HOOK_VA = 0x080AE
MIC_BLOCK_STOCK = 0x5A3CB

# v122: the acquisition task's call of the microphone self test (0x9380), which runs the pump at restart
BOOT_TEST_HOOK_VA = 0x7D32
BOOT_TEST_STOCK = "01f025fb"
BOOT_TEST_HOLE = "console_d"  # boot_v122.c is linked behind the other code in this hole
BOOT_TEST_RESERVE = 40  # 124: bytes of that hole kept free for it (before, they were left over)

HIGHFREQSYNC_PERIOD_VA = 0x4D2E0

# v105: push event when the minute record's "asleep" flag changes
SLEEP_HOOK_VA = 0x308EC  # bl printf(fmt, still_awake & 1, minute_ts) in minute record creation
SLEEP_HOOK_STOCK = "f7f798fe"
SLEEP_LOG_PRINTF = 0x28621
EVENT_POST = 0x318D9
USER_ID = 0x28781
SYNC_TICK = 0x374B1
SYNC_PUSH = 0x9041
EVENT_ASLEEP = 0x4C
EVENT_AWAKE = 0x4D

# v106: evidence carried by the sleep events (all addresses verified in stock v6201)
ASLEEP_PROBA_ADDR = 0x1FFF1858  # u32 (low 16 bits used): ctx 0x1FFF0E78 + 0x9E0, "asleep_forest_proba"
WOKEUP_PROBA_ADDR = 0x1FFF18D4  # u32 (low 16 bits used): ctx 0x1FFF0E78 + 0xA5C, "wokeup_forest_proba"
HEAP_FREE_ADDR = 0x1FFF3894  # heap_5 bytes free now (getter 0x226BC)
HEAP_MIN_ADDR = 0x1FFF3890  # heap_5 minimum ever free (getter 0x226C8)
SNPRINTF = 0x4AE49
# Event body formatter 0x30D4C: shared "unhandled type" exit, 8 stock bytes (movs r0,#0; pop {r4}; bx lr)
EVENT_BODY_HOOK_VA = 0x30D66
EVENT_BODY_STOCK = "00205df8044b7047"
MIC_PEAK_WINDOW_BLOCKS = 400  # unblanked 1200-sample blocks per peak window (about 59 s)

# v107: dead UART-shell code holes (analysis: firmware/tools/shell_closure.py). Each hole is the extent of
# functions referenced only from the console command table, so it can never run without a console cable.
# (name, start VA, end VA exclusive, SHA-256 of the stock bytes)
HOLES = (
    ("wifi", 0x2B1EC, 0x2BC30, "254b301a12fae3fa2c98e0ef3acbcdbb25f682c332f8eb29a8933297db67e893"),
    ("spiflash", 0x276F0, 0x27EA4, "7751d55718caa61e9e14a9fab69997942dc7e2aaec00b1fafe3b7c22f1248719"),
    ("pressure", 0x85A8, 0x8BFC, "32cae1fcbd356fae374c861f7cc56414c4c935cefe54636095756eb79d034e08"),
)
# Console command table entries (handler word VA, stock handler | 1) whose handler lives in a hole.
CONSOLE_TABLE_START, CONSOLE_TABLE_END = 0x41E0, 0x43A0
HOLE_COMMANDS = (
    ("wifi", 0x437C, 0x2B4F9),
    ("spiflash", 0x4344, 0x27891),
    ("pressure", 0x42FC, 0x8901),
)
# 115 needs about 1 KB more than the three holes and the free extension offer, and the application cannot grow
# (FLASH_LIMIT is 420 B away). Two more regions the same closure analysis finds (shell_closure.py --check lists only
# the command table entry as a reference into each), used by 115 only so 107t..114 stay byte-identical.
HOLES_V115 = HOLES + (
    ("console_a", 0x16EF8, 0x1729C, "9b7be80e3c0b76e9517f19a6f6fbe34763807933dbbae9a3910d94ee39771f4c"),
    ("console_b", 0x253F8, 0x25744, "aa5ef1f5c3db389ab27fbcd461a3c57c65dcfb318010ecf5407a2af3ae3a9ad7"),
)
HOLE_COMMANDS_V115 = HOLE_COMMANDS + (
    ("console_a", 0x41FC, 0x16FE1),
    ("console_b", 0x4314, 0x253F9),
)
# 119 needs about 1 KB more again (Wi-Fi commit on the table in memory, stamps, fingerprint). Two more single-command
# regions of the same analysis (shell_closure.py --check 2a814:2aac4 1f078:1f31c lists only the table entry).
HOLES_V119 = HOLES_V115 + (
    ("console_c", 0x2A814, 0x2AAC4, "20edd0991ecc41c1179811f386f155ebdea8065a9f8dc4c8d9e8c9541285bdf7"),
    ("console_d", 0x1F078, 0x1F31C, "7ff7c00c6bf87afccbbb3b783f37454029a50a2364694d461cc062513591131e"),
)
HOLE_COMMANDS_V119 = HOLE_COMMANDS_V115 + (
    ("console_c", 0x4374, 0x2A815),
    ("console_d", 0x422C, 0x1F079),
)


# 125 needs room for the calibrated partner rule. Two more single-command regions of the same analysis
# (shell_closure.py --check 296b4:298fc 25804:25a14 lists only the table entry): the console's `update` and `reset_ctx`.
HOLES_V125 = HOLES_V119 + (
    ("console_e", 0x296B4, 0x298FC, "4466ca8a1a1277312464abf85a833c70f4f81fbdd0d8019071d89c589f471e09"),
    ("console_f", 0x25804, 0x25A14, "c3685f504bcf35b20c0ab734611d9e61698e13766511c2d637b0129ab81c0bec"),
)
HOLE_COMMANDS_V125 = HOLE_COMMANDS_V119 + (
    ("console_e", 0x4364, 0x29865),
    ("console_f", 0x4324, 0x25805),
)

# 130 needs about 200 B more: the console's `push_button` test (shell_closure.py --check 23e4c:2403c lists only the entry).
HOLES_V130 = HOLES_V125 + (
    ("console_g", 0x23E4C, 0x2403C, "423a20980e08f8ed2d9e1f7c17a1b3aeb08e52903c3fa8534f1e052e8d8f0694"),
)
HOLE_COMMANDS_V130 = HOLE_COMMANDS_V125 + (
    ("console_g", 0x430C, 0x23EB9),
)


def holes_for(variant):
    return HOLES_V130 if variant in V130 else HOLES_V125 if variant in V125 else HOLES_V119 if variant in V119 else HOLES_V115 if variant in V115 else HOLES


def hole_commands_for(variant):
    return HOLE_COMMANDS_V130 if variant in V130 else HOLE_COMMANDS_V125 if variant in V125 else HOLE_COMMANDS_V119 if variant in V119 else HOLE_COMMANDS_V115 if variant in V115 else HOLE_COMMANDS


STUB_BYTES = bytes.fromhex("00207047")  # movs r0,#0 ; bx lr  (handler stub: does nothing, returns 0)

# v107 recorder hook sites
CM_SYNC_HOOK_VA = 0x1A8AC  # bl 0x1F3A0 (copy debug mask) right after the session started
CM_SYNC_HOOK_STOCK = "04f078fd"
CLIP_HEAP_MARGIN = 4096  # free heap kept on top of the sync reserve when a clip block is allocated (see clip.c)
PRESENCE_V111 = ("111", "112", "113", "114", *V115)  # weight-based presence exit
PRESENCE_V111_SYMBOLS = ("yow_v111_idle_track", "yow_v111_alive", "yow_v111_stay_begin", "yow_v111_stay_tick", "yow_v111_stay_end", "yow_v111_no_pulse")
V124_HOOK_FILE = ("yow_v111_stay_end", "yow_v111_no_pulse")  # 124 compiles these with the presence hook, not into a hole; 125 has room there again
# 125: the calibrated partner rule (presence_v111.h) and the calibration record (calib_nv.h), both linked into holes
V130_SYMBOLS = ("yow_v130_presence",)  # 130: yow_presence_get with the question to the hub
# 131: stock's "at most every 6 hours" (movw rN, #0x545F) in front of the full minute CSV and of the debug streams, and
# the function that now answers with the limit in that register
V131_LIMITS = (
    (0x478EC, "45f25f43", "yow_v131_limit_csv"),
    (0x4707A, "45f25f42", "yow_v131_limit_debug"),
)
V125_SYMBOLS = ("yow_v125_partner", "v104_nv_load_if_needed", "v104_apply_pending_key", "v104_nv_flush_if_dirty")
CLIP_SHIFTS = {"109": 8, "110": 5, **dict.fromkeys(PRESENCE_V111, 5)}  # right shift before ADPCM

# v112: instant Bluetooth wake over UDP (op 6) and the re-key header, in admin_v112.h (linked into the holes with clip.c).
V112 = ("112", "113", "114", *V115)
V112_SYMBOLS = ("yow_v112_header", "yow_v112_wake", "yow_v112_apply", "v104_siphash24")
STATE_RESERVE_V112 = 0xD8  # the 112 state slot holds the staged re-key (see yow_state.h)
V121_SYMBOLS = ("yow_radio_nap",)  # 121: radio power save (admin_v112.h), called from yow_wifim_cleanup
V115_SYMBOLS = ("yow_v115_cleanup",)  # 115: the staged Wi-Fi change (admin_v112.h), called from yow_wifim_cleanup
STATE_RESERVE_V115 = 0x14C  # the 115 slot also holds the staged Wi-Fi change
STATE_RESERVE_V130 = 0x160  # 130 adds side_light (4 bytes)
STATE_RESERVE_V119 = 0x15C  # 119 adds the carried-over header line, its connection and the pending trial outcome (16 bytes)

PATCHES = {
    0x3630E: ("40f08180", "00bf00bf"),
    0x3648C: ("7ff41bac", "00bf00bf"),
    0x364A8: ("0ad0", "0ae0"),
    0x364D2: ("7ff4ddac", "002500bf"),
    0x3608E: ("7ff41aae", "3ff61aae"),
    0x366A8: ("4ff44871", "4ff48051"),
    0x3674A: ("4ff44873", "4ff48053"),
    0x46D88: ("40f21629", "41f21609"),
    # Enable native Wi-Fi chunked OTA from /session syp (no-op unless blc+sha1 offered)
    0x3218C: ("22d0", "00bf"),
    0x1A976: ("87b1", "00bf"),
    # Reserve 192 bytes (0xC0) at 0x1FFF5C68..0x1FFF5D27 before heap start
    YOW_EBSS_PTR_VA: ("645cff1f", "245dff1f"),
    YOW_HEAP_DESC_VA: ("685cff1f98a30000", "285dff1fd8a20000"),
    YOW_DUMP_LOW1_VA: ("685cff1f", "285dff1f"),
    YOW_DUMP_LOW2_VA: ("685cff1f", "285dff1f"),
    # Tighten highfreqsync period from 540s (0x21c) to 120s (0x78)
    HIGHFREQSYNC_PERIOD_VA: ("4ff40770", "4ff07800"),
    # Extend BLE advertising window from 45s (0xafc8) to 65.5s (0xffff)
    0x1A5F4: ("4af6c873", "4ff6ff73"),
    # Allow BLE SMP pairing during remote cmd=ble too (WPP 0x0128 kl_secret auth stays enforced)
    0x167E0: ("10b5f7f7", "00207047"),
}


def patches_for(variant):
    """PATCHES with the four state-slot words sized for this variant (112 has a larger slot)."""
    patches = dict(PATCHES)
    if variant in V112:
        end = YOW_STATE_ADDR + (STATE_RESERVE_V130 if variant in V130 else STATE_RESERVE_V119 if variant in V119 else STATE_RESERVE_V115 if variant in V115 else STATE_RESERVE_V112)
        word = lambda value: value.to_bytes(4, "little").hex()
        patches[YOW_EBSS_PTR_VA] = (PATCHES[YOW_EBSS_PTR_VA][0], word(end - 4))
        patches[YOW_HEAP_DESC_VA] = (PATCHES[YOW_HEAP_DESC_VA][0], word(end) + word(0x20000000 - end))
        patches[YOW_DUMP_LOW1_VA] = (PATCHES[YOW_DUMP_LOW1_VA][0], word(end))
        patches[YOW_DUMP_LOW2_VA] = (PATCHES[YOW_DUMP_LOW2_VA][0], word(end))
    return patches

SIGNATURE_SCHEMES = bytes.fromhex(
    "0403 0503 0603 0804 0805 0806 0809 080a 080b 0401 0501 0601 0807"
)


def app_offset(va):
    """Translate flash virtual address in sec1 to file offset."""
    return APP_FILE + va - APP_VA
