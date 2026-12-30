#!/usr/bin/env python3
"""Build WSM02 firmware variants 106 through 131 from stock v6201."""

import argparse
import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

import constants as C
from capstone import CS_ARCH_ARM, CS_MODE_MCLASS, CS_MODE_THUMB, Cs
from codegen import TRAP_HALFWORD, assemble, compile_and_link, compile_c, link_into_holes, thumb_bl

HERE = Path(__file__).resolve().parent
DIS = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


def sha(data):
    """Return hex SHA-256 of bytes."""
    return hashlib.sha256(data).hexdigest()


def u32(data, offset):
    """Read little-endian uint32."""
    return struct.unpack_from("<I", data, offset)[0]


def put32(data, offset, value):
    """Write little-endian uint32."""
    struct.pack_into("<I", data, offset, value)


def require(condition, message):
    """Raise ValueError on invariant failure."""
    if not condition:
        raise ValueError(message)


def records(data):
    """Unpack the four container section descriptors."""
    return [struct.unpack_from("<5I", data, 0x30 + 20 * i) for i in range(4)]


def checked_bytes(data, va, expected):
    """Verify stock bytes at virtual address match expected."""
    expected = bytes.fromhex(expected) if isinstance(expected, str) else expected
    offset = C.app_offset(va)
    require(
        data[offset : offset + len(expected)] == expected,
        f"stock bytes differ at {va:#x}",
    )


def instruction(data, va, mnemonic, operand):
    """Disassemble one Thumb instruction and assert exact match."""
    decoded = list(DIS.disasm(data, va))
    require(
        len(decoded) == 1
        and decoded[0].size == len(data)
        and (decoded[0].mnemonic, decoded[0].op_str) == (mnemonic, operand),
        f"instruction differs at {va:#x}: got {[(d.mnemonic, d.op_str) for d in decoded]}",
    )


def validate_container(data):
    """Verify full WSM02 firmware container framing and CRCs."""
    require(len(data) >= 0x100 and u32(data, 0) == len(data), "container length")
    require(u32(data, 4) == 1 and u32(data, 0x2C) == 0x500001, "container identity")
    for offset, first, last in (
        (0x28, 0, 0x28),
        (0x80, 0x2C, 0x80),
        (len(data) - 4, 0, len(data) - 4),
    ):
        require(u32(data, offset) == zlib.crc32(data[first:last]), "container CRC")
    parts = records(data)
    for i, (kind, start, size, crc, _) in enumerate(parts):
        end = parts[i + 1][1] if i < 3 else len(data) - 4
        require(
            kind == 0x100001 + i and 0x84 <= start < start + size <= end,
            "section bounds",
        )
        require(
            end <= len(data) - 4 and zlib.crc32(data[start:end]) == crc, "section CRC"
        )
    app, boot = parts[0], parts[3]
    require(
        app[1] == C.APP_FILE
        and (u32(data, 0xC), u32(data, 0x10), u32(data, 0x14)) == app[1:4],
        "app header mismatch",
    )
    require(
        (u32(data, 0x18), u32(data, 0x1C)) == parts[1][1:3]
        and (u32(data, 0x20), u32(data, 0x24)) == parts[2][1:3],
        "radio header mismatch",
    )
    require(
        0
        < u32(data, 8)
        == app[4]
        == u32(data, app[1] + app[2] - 4)
        == u32(data, C.APP_END - 4)
        <= 0xFFFFFF,
        "application versions",
    )
    require(C.APP_VA + app[2] <= C.FLASH_LIMIT, "application overlaps reserved flash")
    reset = u32(data, C.APP_FILE + 4)
    require(reset & 1 and C.APP_VA <= (reset & ~1) < C.APP_VA + app[2], "reset vector")
    require(boot[4] == u32(data, boot[1] + boot[2] - 4) == C.BOOTLOADER, "boot version")
    return parts


def read_pinned(path):
    """Read and validate the pinned stock v6201 image."""
    data = Path(path).read_bytes()
    validate_source(data)
    return data


def validate_source(data):
    """Assert every patched address in stock v6201 matches expected bytes."""
    require(
        len(data) == C.SOURCE_SIZE and sha(data) == C.SOURCE_SHA256,
        "unexpected WSM02 v6201 source binary",
    )
    require(hashlib.sha1(data).hexdigest() == C.SOURCE_SHA1, "source SHA-1")
    validate_container(data)
    require(u32(data, 8) == C.STOCK_VERSION, "stock version")
    for va, (old, _) in C.PATCHES.items():
        checked_bytes(data, va, old)
    for va, old in (
        (C.URL_HOOK_VA, "f1f766ff" + C.URL_HOOK_POST_OLD),
        (C.WRITER_VA, "4ff4e16302220aa92046d4f80890adf8283022f028fd"),
        (C.HTTP_HOOK_VA, "25f03dfe"),
        (C.DISPATCH_END_POOL_VA, struct.pack("<II", C.TABLE_OLD_END, C.TABLE_OLD_VA)),
        (C.REPLY_INIT & ~1, "10b580220446002105f09ef90523a4f8803010bd"),
        (C.PRESENCE_STEP_HOOK_VA, "00f063fd"),
        (C.PRESENCE_GET_HOOK_VA, "4ff002f9"),
        (C.WIFIM_REQ_HOOK_VA, "11f0a8fc"),
        (C.WIFIM_CONN_HOOK_VA, "12f0bcf8"),
        (C.WIFIM_CLEANUP_HOOK_VA, "12f06af811f020fc"),
        (C.BLE_START_HOOK_VA, "18f035f9"),
        (C.MIC_BLOCK_HOOK_VA, "52f08cf9"),
        (C.BOOT_TEST_HOOK_VA, C.BOOT_TEST_STOCK),
    ):
        checked_bytes(data, va, old)
    table = C.app_offset(C.TABLE_OLD_VA)
    require(
        tuple(u32(data, table + i * 12) for i in range(8)) == C.TABLE_CMD_IDS,
        "stock WPP table",
    )


def recalculate_crcs(data):
    """Recompute all container and section CRCs after patching."""
    app_crc = zlib.crc32(data[C.APP_FILE : C.APP_END + C.EXTRA])
    for off in (0x14, 0x3C):
        put32(data, off, app_crc)
    for off, first, last in (
        (0x28, 0, 0x28),
        (0x80, 0x2C, 0x80),
        (len(data) - 4, 0, len(data) - 4),
    ):
        put32(data, off, zlib.crc32(data[first:last]))


def _tail_trampoline(target_thumb_va):
    """Assemble a zero-stack-impact tail jump to Thumb target."""
    return assemble(f"""
  movw r12,#{target_thumb_va & 0xFFFF}
  movt r12,#{target_thumb_va >> 16}
  bx r12
""")


def build(source, variant="109"):
    """Build an image from the pinned v6201 binary.

    variant "v106": byte-identical v106 image; "107t": v106 behaviour plus trap-filled dead-code holes
    and neutralised console commands; "108": the "107t" image plus the idle-heap measurement
    (YOW_IDLE_HEAP), reporting version 108; "109": the 108 image's trap holes and idle-heap sampling
    with the snoring clip recorder (clip.c, YOW_CLIP, CLIP_SHIFT 8) linked into those holes; "110": the 109 image
    with CLIP_SHIFT 5, reporting version 110; "111": the 110 image with the weight-based presence exit
    (YOW_PRESENCE_V111), reporting version 111; "112": the 111 image with the instant Bluetooth wake (OTL1 op 6)
    and the re-key header (YOW_V112, admin_v112.h), reporting version 112, with a state slot of 0xD8 bytes;
    "113": the 112 image with re-key writing and verifying the existing Bluetooth login account key;
    "114": the 113 image whose re-key heals the account table: it writes the account whose id is the mat's
    current user (item 0x48), inserting it when missing;
    "115": the 114 image that also changes the Wi-Fi network over the encrypted check-in (admin_v112.h, v115 part)
    and checks the admin headers under a key it derives itself, with a state slot of 0x14C bytes and two more
    console-only code regions as holes (constants.HOLES_V115);
    "116": use the verified owner for the Bluetooth join test, protect both moves with a trial,
    suppress stock password prints and allow a signed check-in nudge;
    "119": 116 with a header scanner that carries a split line over to the next TLS read, report slots that a new
    operation can take over, a Wi-Fi commit and rollback that work on the table already read and verified (never
    deleting a network, never zero-filling it), an explicit commit state, the radio request status and the last
    admin stamps kept in flash;
    "121": 119 plus radio power save (admin_v112.h, YOW_V121), switched on once per Wi-Fi association after a good
    empty-bed sync that keeps Wi-Fi: the mat stays associated and the radio naps between its own transmissions. The
    connect path is 119's (120 was built and reviewed but never released);
    "122": 121 plus one hook (boot_v122.c): the microphone self test that runs the pump after a restart is skipped
    once the mat is set up (first pump-up finished) and its stored test result is settled;
    "123": 122 with the snoring clip recorder started by the detector's live probability (clip.c, YOW_V123) instead
    of the stock flag, a new clip after the gap while the snoring goes on, and the right shift picked per clip;
    "124": 123 whose presence exit also needs the heartbeat score of an empty mat (presence_v111.h, YOW_V124), so
    someone lying on the edge with little weight on the mat stays in bed;
    "125": 124 whose live frame (version 2) carries the movement signal and the heartbeat peak of the stock presence
    step (YOW_V125) in place of the weight difference, which the hub works out itself, and the microphone level;
    "126": 125 that asks stock's pressure control whether it is moving air (pump_v126.h, YOW_V126): the daily refill of
    an empty mat is no longer taken for someone getting in, and its air does not weigh as someone;
    "127": 126 that needs a score above 240 instead of 200 to restart the hour after which a stay without a clear
    heartbeat ends, and ends it then (YOW_V127): an empty mat can score 218 all day;
    "128": 127 where a little weight without a heartbeat holds a stay for 3 minutes, not an hour (YOW_V128): after a
    night the empty mat can keep some mmHg of air;
    "129": 128 whose snoring clips are recorded at an eighth of the microphone rate instead of half (clip.c,
    YOW_V129): the same memory holds about 16 s, several breaths, and the hiss above the snoring is averaged away;
    "130": 128 (its clips, not 129's) that asks the hub whether the other side of the bed is occupied when little weight
    is left on the mat (presence_v111.h, YOW_V130), so that a partner's faint heartbeat no longer hides getting up;
    "131": 130 that sends all its stored minutes in the same sync when the hub asks for them (clip.c, YOW_V131), instead
    of at most every 6 hours.
    """
    require(variant in C.VERSIONS, f"unknown variant {variant}")
    version = C.VERSIONS[variant]
    holes_on = variant != "v106"
    clip = variant in C.CLIP_SHIFTS
    validate_source(source)
    holes = C.holes_for(variant)
    if holes_on:
        for name, start, end, digest in holes:
            require(sha(source[C.app_offset(start) : C.app_offset(end)]) == digest, f"stock bytes of hole {name}")
        for name, va, stock in C.hole_commands_for(variant):
            require(u32(source, C.app_offset(va)) == stock, f"stock console handler {name}")
    hole_blobs, clip_syms, hole_used = {}, {}, []
    clip_defs, clip_cflags = [], []
    if variant == "108":
        clip_cflags = ["-DYOW_IDLE_HEAP"]
    if clip:
        presence = ["-DYOW_PRESENCE_V111"] if variant in C.PRESENCE_V111 else []
        v112 = ["-DYOW_V112"] if variant in C.V112 else []
        if variant == "113":
            v112.append("-DYOW_V113")
        elif variant == "114":
            v112 += ["-DYOW_V113", "-DYOW_V114"]
        elif variant in C.V115:
            v112 += ["-DYOW_V113", "-DYOW_V114", "-DYOW_V115"]
            if variant in C.V116:
                v112.append("-DYOW_V116")
            if variant in C.V119:
                v112.append("-DYOW_V119")
            if variant in C.V121:
                v112.append("-DYOW_V121")
            if variant in C.V123:
                v112.append("-DYOW_V123")
            if variant in C.V124:
                v112.append("-DYOW_V124")
            if variant in C.V125:
                v112.append("-DYOW_V125")
            if variant in C.V126:
                v112.append("-DYOW_V126")
            if variant in C.V127:
                v112.append("-DYOW_V127")
            if variant in C.V128:
                v112.append("-DYOW_V128")
            if variant in C.V129:
                v112.append("-DYOW_V129")
            if variant in C.V130:
                v112.append("-DYOW_V130")
            if variant in C.V131:
                v112.append("-DYOW_V131")
        hole_blobs, clip_syms, hole_used = link_into_holes(
            HERE / "clip.c",
            [
                (start, end - (C.BOOT_TEST_RESERVE if variant in C.V124 and name == C.BOOT_TEST_HOLE else 0))
                for name, start, end, _ in holes
            ],
            cflags=["-DYOW_CLIP", f"-DCLIP_SHIFT={C.CLIP_SHIFTS[variant]}", f"-DCLIP_HEAP_MARGIN={C.CLIP_HEAP_MARGIN}u", *presence, *v112],
        )
        names = ("yow_clip_feed", "yow_clip_minute", "yow_clip_cmd", "yow_clip_flush", "yow_clip_sync_hook", "yow_clip_idle")
        if presence:
            names += tuple(n for n in C.PRESENCE_V111_SYMBOLS if variant != "124" or n not in C.V124_HOOK_FILE)
            if variant in C.V125:
                names += C.V125_SYMBOLS
            if variant in C.V130:
                names += C.V130_SYMBOLS
        if v112:
            names += C.V112_SYMBOLS
            if variant in C.V115:
                names += C.V115_SYMBOLS
            if variant in C.V121:
                names += C.V121_SYMBOLS
        require(set(names) <= clip_syms.keys(), "recorder symbols")
        clip_defs = [(n, clip_syms[n] | 1) for n in names]
        clip_cflags = ["-DYOW_CLIP", *presence, *v112]
    owner, symbols = compile_c(HERE / "owner_target.c", ".text.owner")
    require({"owner_url_target", "owner_wpp_170"} <= symbols.keys(), "owner symbols")

    out = bytearray(source[: C.APP_END] + bytes(C.EXTRA) + source[C.APP_END :])
    base = C.APP_VA + C.APP_SIZE
    cursor = base
    regions = []
    allowed = set()

    def replace(offset, value):
        require(0 <= offset <= len(out) - len(value), "replacement bounds")
        out[offset : offset + len(value)] = value
        allowed.update(range(offset, offset + len(value)))

    def patch(va, value):
        replace(C.app_offset(va), value)

    def inject(name, value, alignment=4):
        nonlocal cursor
        cursor = (cursor + alignment - 1) & -alignment
        start = cursor
        cursor += len(value)
        require(cursor <= base + C.EXTRA - 4, f"extension overflow {name} by {cursor - (base + C.EXTRA - 4)}")
        require(cursor < C.FLASH_LIMIT, "reserved flash overlap")
        patch(start, value)
        regions.append({"name": name, "address": start, "length": len(value)})
        return start

    table_va = inject("command_table", bytes(108))
    owner_va = inject("owner_code", owner)
    url_entry = owner_va + symbols["owner_url_target"]
    handler = owner_va + symbols["owner_wpp_170"]
    table = source[C.app_offset(C.TABLE_OLD_VA) : C.app_offset(C.TABLE_OLD_END)]
    patch(table_va, table + struct.pack("<III", 0x170, handler | 1, 0))
    for va, value in (
        (C.DISPATCH_START_POOL_VA, table_va),
        (C.DISPATCH_END_POOL_VA, table_va + 108),
    ):
        patch(va, struct.pack("<I", value))

    url_wrapper = assemble(f"""
  push {{r4,r5,r6,r7,lr}}
  sub sp,#4
  str.w sb,[sp,#24]
  movw r3,#{(url_entry | 1) & 0xFFFF}
  movt r3,#{url_entry >> 16}
  blx r3
  mov r3,r0
  add sp,#4
  pop {{r4,r5,r6,r7,pc}}
""")
    url_wrapper_va = inject("url_wrapper", url_wrapper, 2)
    patch(C.URL_HOOK_VA, thumb_bl(C.URL_HOOK_VA, url_wrapper_va))
    patch(C.URL_HOOK_POST_VA, bytes.fromhex(C.URL_HOOK_POST_NEW))

    if variant in C.V116:
        # WPP 0x0103: use the same validated owner as /once, not default-bank item 2.
        # On validation failure owner_url_target returns an empty name (lwIP rejects it).
        checked_bytes(source, 0x2EA94, "0220eff71fff02aa234924481cf01af9")
        patch(0x2EA94, assemble("add r0, sp, #8") + thumb_bl(0x2EA96, url_entry) + bytes.fromhex("00bf") * 5)
        # The original tail call saves without checking flash. Pass cfg and result, then
        # return via the existing epilogue at 0x2EBB4. Keep the literal pool at 0x2EBE0.
        checked_bytes(source, 0x2EBD4, "304612b0bde8f04127f07bbb")
        patch(0x2EBD4, assemble("mov r0, r6\nmov r1, r4") + thumb_bl(0x2EBD8, clip_syms["yow_v116_ble_save"])
              + bytes.fromhex("eae700bf"))
        # Remove stock serial prints of the passphrase or WPA key, including the table dump.
        for site, old in ((0xDABC, "3df00cf9"), (0x2C436, "1ef04ffc"), (0x2D096, "1df01ffe"),
                          (0x30F16, "f7f783fb"), (0x30F40, "f7f76efb"), (0x2D0AC, "1df014be")):
            checked_bytes(source, site, old)
            patch(site, bytes.fromhex("704700bf" if site == 0x2D0AC else "00bf00bf"))

    receive_target_va = (cursor + 3) & -4
    receive, receive_symbols = compile_and_link(
        HERE / "tls_http_read.c",
        ".text.v100",
        receive_target_va,
        entry_symbol="v100_http_read_parse",
        defsyms=clip_defs,
        cflags=clip_cflags,
    )
    require("v100_http_read_parse" in receive_symbols, "receive entry point")
    receive_va = inject("receive_helper", receive)
    require(receive_va == receive_target_va, "receive VA alignment mismatch")
    receive_entry = receive_va + receive_symbols["v100_http_read_parse"]
    err, ok = C.HTTP_RESUME_ERR_VA | 1, C.HTTP_RESUME_OK_VA | 1
    receive_wrapper = assemble(f"""
  mov r0,r5
  movw r3,#{(receive_entry | 1) & 0xFFFF}
  movt r3,#{receive_entry >> 16}
  blx r3
  mov r4,r0
  cmp r0,#0
  bpl 1f
  movw r3,#{err & 0xFFFF}
  movt r3,#{err >> 16}
  bx r3
1:
  movw r3,#{ok & 0xFFFF}
  movt r3,#{ok >> 16}
  bx r3
""")
    receive_wrapper_va = inject("receive_wrapper", receive_wrapper, 2)
    patch(C.HTTP_HOOK_VA, thumb_bl(C.HTTP_HOOK_VA, receive_wrapper_va))

    schemes_va = inject("signature_schemes", C.SIGNATURE_SCHEMES)
    writer_head = assemble(f"""
  movw r1,#{schemes_va & 0xFFFF}
  movt r1,#{schemes_va >> 16}
  movs r2,#{len(C.SIGNATURE_SCHEMES)}
  ldr.w sb,[r4,#8]
  mov r0,r4
""")
    require(len(writer_head) == 16, "signature writer size")
    patch(
        C.WRITER_VA,
        writer_head
        + thumb_bl(C.WRITER_VA + 16, C.WRITER_HELPER)
        + bytes.fromhex("00bf"),
    )

    # Inject v104 C subsystem linked at exact Flash VA
    v101_target_va = (cursor + 3) & -4
    v101_code, v101_syms = compile_and_link(
        HERE / "v101_features.c",
        ".text.v101",
        v101_target_va,
        entry_symbol="yow_presence_hook",
        defsyms=clip_defs,
        cflags=clip_cflags,
    )
    req_v101 = {
        "yow_presence_hook",
        "yow_presence_get",
        "yow_wifim_request",
        "yow_wifim_connect",
        "yow_get_saved_sync_flags",
        "yow_wifim_cleanup",
        "yow_ble_prestart",
        "yow_mic_block",
        "v104_udp_init_cb",
        "v104_udp_recv_cb",
        "v104_live_timer_cb",
        "v104_arm_timer_cb",
        "yow_sleep_flag_hook",
        "yow_event_body",
    }
    require(req_v101 <= v101_syms.keys(), f"missing v104 symbols: {req_v101 - v101_syms.keys()}")
    v101_va = inject("v101_code", v101_code)
    require(v101_va == v101_target_va, "v101 VA alignment mismatch")
    fn_va = {name: v101_va + off for name, off in v101_syms.items()}

    # 1. Presence step hook (tail jump preserves 5th stack argument)
    pres_step_wrap = inject(
        "presence_step_wrapper",
        _tail_trampoline(fn_va["yow_presence_hook"] | 1),
        2,
    )
    patch(C.PRESENCE_STEP_HOOK_VA, thumb_bl(C.PRESENCE_STEP_HOOK_VA, pres_step_wrap))

    # 1b. v106: minute-record debug printf -> sleep-flag change event hook
    sleep_site = C.app_offset(C.SLEEP_HOOK_VA)
    require(out[sleep_site : sleep_site + 4].hex() == C.SLEEP_HOOK_STOCK, "sleep hook stock bytes")
    patch(C.SLEEP_HOOK_VA, thumb_bl(C.SLEEP_HOOK_VA, fn_va["yow_sleep_flag_hook"]))

    # 1c. v106: event body formatter's unhandled-type exit -> yow_event_body (tail call)
    body_site = C.app_offset(C.EVENT_BODY_HOOK_VA)
    require(out[body_site : body_site + 8].hex() == C.EVENT_BODY_STOCK, "event body stock bytes")
    body_entry = fn_va["yow_event_body"] | 1
    body_wrap = inject(
        "event_body_wrapper",
        assemble(f"""
  mov r2,r1
  mov r1,r0
  mov r0,r4
  pop {{r4}}
  movw r12,#{body_entry & 0xFFFF}
  movt r12,#{body_entry >> 16}
  bx r12
"""),
        2,
    )
    b_w = bytearray(thumb_bl(C.EVENT_BODY_HOOK_VA, body_wrap))
    b_w[3] &= ~0x40  # BL -> B.W (clear bit 14 of the second halfword)
    patch(C.EVENT_BODY_HOOK_VA, bytes(b_w) + bytes.fromhex("00bf00bf"))

    # 2. Direct single-instruction BL hooks (identical ABIs)
    direct_hooks = (
        (C.PRESENCE_GET_HOOK_VA, fn_va["yow_presence_get"]),
        (C.MIC_BLOCK_HOOK_VA, fn_va["yow_mic_block"]),
        (C.WIFIM_CONN_HOOK_VA, fn_va["yow_wifim_connect"]),
        (C.BLE_START_HOOK_VA, fn_va["yow_ble_prestart"]),
    )
    for hook_va, target_va in direct_hooks:
        patch(hook_va, thumb_bl(hook_va, target_va))

    # 3. Wi-Fi request wrapper: pass r6 (sync_flags) in r0 and tail-jump
    wifim_req_entry = fn_va["yow_wifim_request"] | 1
    wifim_req_wrap = inject(
        "wifim_req_wrapper",
        assemble(f"""
  mov r0,r6
  movw r12,#{wifim_req_entry & 0xFFFF}
  movt r12,#{wifim_req_entry >> 16}
  bx r12
"""),
        2,
    )
    patch(C.WIFIM_REQ_HOOK_VA, thumb_bl(C.WIFIM_REQ_HOOK_VA, wifim_req_wrap))

    # 4. Wi-Fi cleanup wrapper:
    #    r0 == 0: normal sync return (r4/r5 preserved)
    #    r0 == 1: standby cold retry (branch 0x1A4E6 with r4=2, r6=flags, r8=0x1fff3754, r3=0)
    #    r0 == 2: remote reboot (set r5=1 and return -> 0x1A57A bl #0xE1A0)
    #    r0 == 3: remote silent BLE OTA mode (set r8=0x1fff3754 and branch 0x1A5A4)
    cleanup_entry = fn_va["yow_wifim_cleanup"] | 1
    flags_entry = fn_va["yow_get_saved_sync_flags"] | 1
    retry_entry = C.CM_COLD_RETRY_VA | 1
    ble_entry = C.CM_BLE_START_VA | 1
    wifim_cleanup_wrap = inject(
        "wifim_cleanup_wrapper",
        assemble(f"""
  push {{r3,lr}}
  mov r0,r4
  movw r3,#{cleanup_entry & 0xFFFF}
  movt r3,#{cleanup_entry >> 16}
  blx r3
  cbz r0,1f
  cmp r0,#1
  beq 2f
  cmp r0,#2
  beq 3f
  movw r8,#0x3754
  movt r8,#0x1fff
  add sp,#8
  movw r12,#{ble_entry & 0xFFFF}
  movt r12,#{ble_entry >> 16}
  bx r12
3:
  movs r5,#1
  pop {{r3,pc}}
2:
  movw r3,#{flags_entry & 0xFFFF}
  movt r3,#{flags_entry >> 16}
  blx r3
  mov r6,r0
  movs r4,#2
  movw r8,#0x3754
  movt r8,#0x1fff
  movs r3,#0
  add sp,#8
  movw r12,#{retry_entry & 0xFFFF}
  movt r12,#{retry_entry >> 16}
  bx r12
1:
  pop {{r3,pc}}
"""),
        2,
    )
    patch(
        C.WIFIM_CLEANUP_HOOK_VA,
        thumb_bl(C.WIFIM_CLEANUP_HOOK_VA, wifim_cleanup_wrap) + bytes.fromhex("00bf00bf"),
    )

    patches = C.patches_for(variant)
    for va, (_, replacement) in patches.items():
        patch(va, bytes.fromhex(replacement))

    stub_va = None
    if holes_on:
        # v107: neutralise the console commands whose code lives in a hole, then trap-fill every hole
        stub_va = inject("console_stub", C.STUB_BYTES, 2)
        for _, va, _ in C.hole_commands_for(variant):
            patch(va, struct.pack("<I", stub_va | 1))
        for _, start, end, _ in holes:
            patch(start, TRAP_HALFWORD * ((end - start) // 2))
        for address, blob in hole_blobs.items():
            patch(address, blob)
    boot_test_va = None
    if variant in C.V122:
        # linked behind the recorder code rather than packed with it, so that no 121 function moves
        index = next(i for i, hole in enumerate(holes) if hole[0] == C.BOOT_TEST_HOLE)
        _, start, end, _ = holes[index]
        boot_test_va = (start + hole_used[index] + 3) & -4
        blob, boot_syms = compile_and_link(HERE / "boot_v122.c", ".text.boot", boot_test_va, entry_symbol="yow_boot_selftest")
        require(boot_test_va + len(blob) <= end and boot_syms["yow_boot_selftest"] == 0, "boot self-test hook placement")
        patch(boot_test_va, blob)
        patch(C.BOOT_TEST_HOOK_VA, thumb_bl(C.BOOT_TEST_HOOK_VA, boot_test_va))
        hole_used[index] = boot_test_va + len(blob) - start
    if clip:
        sync_site = C.app_offset(C.CM_SYNC_HOOK_VA)
        require(out[sync_site : sync_site + 4].hex() == C.CM_SYNC_HOOK_STOCK, "sync hook stock bytes")
        patch(C.CM_SYNC_HOOK_VA, thumb_bl(C.CM_SYNC_HOOK_VA, clip_syms["yow_clip_sync_hook"]))
    if variant in C.V131:
        for va, stock, name in C.V131_LIMITS:
            checked_bytes(source, va, stock)
            patch(va, thumb_bl(va, clip_syms[name]))

    updates = {
        0: len(out),
        8: version,
        0x40: version,
        C.APP_END - 4: version,
        C.APP_END + C.EXTRA - 4: version,
        0x10: C.APP_SIZE + C.EXTRA,
        0x38: C.APP_SIZE + C.EXTRA,
    }
    updates.update({o: u32(source, o) + C.EXTRA for o in (0x18, 0x20, 0x48, 0x5C, 0x70)})
    for offset, value in updates.items():
        replace(offset, struct.pack("<I", value))
    recalculate_crcs(out)
    for off in (0x14, 0x3C, 0x28, 0x80, len(out) - 4):
        allowed.update(range(off, off + 4))

    baseline = source[: C.APP_END] + bytes(C.EXTRA) + source[C.APP_END :]
    changed = {i for i, (a, b) in enumerate(zip(baseline, out)) if a != b}
    require(changed <= allowed, "unexpected image changes")
    parts = validate_container(out)
    require(out[C.APP_END + C.EXTRA : -4] == source[C.APP_END : -4], "radio/boot changed")
    require(out[C.APP_FILE : C.APP_FILE + 8] == source[C.APP_FILE : C.APP_FILE + 8], "vectors changed")
    for i in (1, 2, 3):
        old = records(source)[i]
        require(parts[i] == (old[0], old[1] + C.EXTRA, *old[2:]), "resource descriptor changed")

    for va, target in (
        (C.URL_HOOK_VA, url_wrapper_va),
        (C.HTTP_HOOK_VA, receive_wrapper_va),
        (C.WRITER_VA + 16, C.WRITER_HELPER),
        (C.PRESENCE_STEP_HOOK_VA, pres_step_wrap),
        (C.PRESENCE_GET_HOOK_VA, fn_va["yow_presence_get"]),
        (C.MIC_BLOCK_HOOK_VA, fn_va["yow_mic_block"]),
        (C.WIFIM_REQ_HOOK_VA, wifim_req_wrap),
        (C.WIFIM_CONN_HOOK_VA, fn_va["yow_wifim_connect"]),
        (C.WIFIM_CLEANUP_HOOK_VA, wifim_cleanup_wrap),
        (C.BLE_START_HOOK_VA, fn_va["yow_ble_prestart"]),
        (C.SLEEP_HOOK_VA, fn_va["yow_sleep_flag_hook"]),
    ):
        offset = C.app_offset(va)
        instruction(out[offset : offset + 4], va, "bl", f"#{target:#x}")

    body_off = C.app_offset(C.EVENT_BODY_HOOK_VA)
    instruction(out[body_off : body_off + 4], C.EVENT_BODY_HOOK_VA, "b.w", f"#{body_wrap:#x}")

    for va, target, name in (
        (0x364A8, 0x364C0, "b"),
        (0x3608E, 0x35CC6, "bhi.w"),
    ):
        length = len(bytes.fromhex(patches[va][1]))
        offset = C.app_offset(va)
        instruction(out[offset : offset + length], va, name, f"#{target:#x}")

    if clip:
        offset = C.app_offset(C.CM_SYNC_HOOK_VA)
        instruction(out[offset : offset + 4], C.CM_SYNC_HOOK_VA, "bl", f"#{clip_syms['yow_clip_sync_hook']:#x}")
    if holes_on:
        for name, va, _ in C.hole_commands_for(variant):
            require(u32(out, C.app_offset(va)) == stub_va | 1, f"console stub {name}")

    off_hfs = C.app_offset(C.HIGHFREQSYNC_PERIOD_VA)
    hfs_seq = list(DIS.disasm(out[off_hfs - 2 : off_hfs + 4], C.HIGHFREQSYNC_PERIOD_VA - 2))
    require(
        [(i.mnemonic, i.op_str) for i in hfs_seq]
        == [("it", "ne"), ("movne.w", "r0, #0x78")],
        f"highfreqsync instruction sequence changed: {[(i.mnemonic, i.op_str) for i in hfs_seq]}",
    )

    return bytes(out), {
        "model": "WSM02",
        "version": version,
        "variant": variant,
        "status": "candidate",
        "sourceSha256": sha(source),
        "outputSha256": sha(out),
        "size": len(out),
        "applicationEnd": C.APP_VA + C.APP_SIZE + C.EXTRA,
        "reservedFlashStart": C.FLASH_LIMIT,
        "extensionUsedBeforeTail": cursor - base,
        "extensionFreeBeforeTail": base + C.EXTRA - 4 - cursor,
        "regions": regions,
        "table_va": table_va,
        "url_va": url_entry,
        "handler_va": handler,
        "wrapper_va": url_wrapper_va,
        "helper_va": receive_entry,
        "receive_wrapper_va": receive_wrapper_va,
        "v101_va": v101_va,
        "sleep_hook_va": fn_va["yow_sleep_flag_hook"],
        "event_body_va": fn_va["yow_event_body"],
        "event_body_wrapper_va": body_wrap,
        "v101_symbols": {k: v101_va + off for k, off in v101_syms.items()},
        "schemes_va": schemes_va,
        "transport": "http+https",
        "hostLimit": 48,
        "holes": [
            {
                "name": name,
                "start": start,
                "end": end,
                "size": end - start,
                "used": hole_used[i] if clip else 0,
                "trap": (end - start) - (hole_used[i] if clip else 0),
            }
            for i, (name, start, end, _) in enumerate(holes)
        ]
        if holes_on
        else [],
        "clipSymbols": clip_syms,
        "bootTestVa": boot_test_va,
        "consoleStubVa": stub_va,
    }


def make_recipe(source, output, version=None):
    """Generate deterministic YOW-recipe-v1 JSON diff against v6201."""
    validate_source(source)
    parts = validate_container(output)
    at, size = C.APP_END, C.EXTRA
    base = bytearray(source[:at] + bytes(size) + source[at:])
    table = C.app_offset(C.TABLE_OLD_VA)
    base[at : at + 96] = source[table : table + 96]
    writes = []
    i = 0
    while i < len(output):
        if base[i] == output[i]:
            i += 1
            continue
        start = i
        while i < len(output) and base[i] != output[i]:
            i += 1
        writes.append(
            {
                "offset": start,
                "length": i - start,
                "beforeSha256": sha(base[start:i]),
                "hex": output[start:i].hex(),
            }
        )
    return {
        "format": "YOW-recipe-v1",
        "model": "WSM02",
        "version": version or C.YOW_VERSION,
        "stockVersion": C.STOCK_VERSION,
        "bootloader": C.BOOTLOADER,
        "sourceSize": len(source),
        "outputSize": len(output),
        "sourceSha256": sha(source),
        "outputSha256": sha(output),
        "expansionAt": at,
        "expansionSize": size,
        "flashLimit": C.FLASH_LIMIT,
        "maxSize": C.MAX_SIZE,
        "ownerProtocol": 1,
        "hostLimit": 48,
        "sourceCopies": [{"sourceOffset": table, "offset": at, "length": 96}],
        "writes": writes,
        "resources": [
            {"index": i, "size": r[2], "version": r[4], "sha256": sha(output[r[1] : r[1] + r[2]])}
            for i, r in enumerate(parts)
            if i
        ],
        "stackPointer": u32(source, C.APP_FILE),
        "transport": "http+https",
    }


def main():
    """Build the selected variant and its companion metadata and recipe."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--variant", choices=sorted(C.VERSIONS), default="109")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output is None:
        args.output = HERE / f"wsm02_yow_{'106' if args.variant == 'v106' else args.variant}.bin"
    source = read_pinned(args.source)
    output, metadata = build(source, args.variant)
    print(json.dumps(metadata, indent=2))
    args.output.write_bytes(output)
    args.output.with_suffix(".candidate.json").write_text(json.dumps(metadata, indent=2) + "\n")
    args.output.with_suffix(".recipe.json").write_text(json.dumps(make_recipe(source, output, C.VERSIONS[args.variant]), indent=2) + "\n")
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
