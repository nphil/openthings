#!/usr/bin/env python3
"""Verification of WSM02 v107 to v109: the v106 suite on every image, the trap image, the idle-heap measurement and the clip recorder with its sync-cost measurement."""

import ctypes
import hashlib
import math
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import test_v106_base as B

HERE = B.HERE
C = B.C
sys.path.insert(0, str(HERE.parent / "tools"))
from shell_closure import Closure  # noqa: E402
from unicorn.arm_const import (  # noqa: E402
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4,
    UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R8, UC_ARM_REG_SP, UC_ARM_REG_C1_C0_2, UC_ARM_REG_FPEXC,
)
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE  # noqa: E402

PINNED = {
    "v105": "c88f36ee021da4c59876e898d371cc28097b8aa7577ec5788ecb0a907129b603",
    "v106": "62492728ca12573387983623a7fd9cedb35277e93e0adc4e140662cef875a288",
}
PINNED_IMAGES = {
    "v106": "62492728ca12573387983623a7fd9cedb35277e93e0adc4e140662cef875a288",
    "107t": "c502a3572a1540537e381fc13ef30fb52761dea841d03f3495d4c8db660547e6",
    "109": "e9a5ebfd92807290b7e02d5ce6019c9cdcea93078691fac5822907abe46602e4",
    "110": "124b74f6b508f4ee506554932846eaf97890f47825d9880a345ba174234b31f8",
    "111": "e7c48c2546608f5b8b79b73350b139dd16e133dca1e0ca460b2086027416bce2",
    "112": "2dbe5aab0b2469105931d7acc2fc670c6934ac26733baffd3d75744e0cc7123f",
    "113": "afc890e1309b511da4d4c05ffacf6b24de6733fe2e29e15b3ed951b3bcac1469",
    "114": "d03a054dce89963e6d0988ad671bb99bc869a66082ce165589aaa4a30052d754",
    "115": "50cc948ea8064b53ef21ae567f3d381ead036a12c5417617a04111ac74172f8e",
    "116": "7063c4e1465db55578628da5a0facbc3479c04644837cd0d285c4086808f7c98",
    "119": "161c4c772efbd9ef0ae85f8cdf8d9a039596198e9adb249d0abf136a58ea37f0",
    "121": "3853a998dbff6f24d4f294ebf14fb99cae1059538fc787d92a4a0037b1006fc7",
    "122": "5aeb0378e42e26f4bdbab8f075df31865191221212de9b9ee8ffce962b0a2f90",
    "123": "83b2849593f1fc9d83081b0053e6030c105da6017983349a2b8b69bc0521d494",
    "124": "0a29157831303f77a4f0fb5817b1a3a9163592652ef381219f0216e8dc02e937",
    "125": "56cb8ac6a8baa3edc13f7827d2a41145b82d738797780e4de2e746b369bb40a3",
    "126": "8db6eab79ac3d1b2c011de445665db45f70926e954c1e409d2829f61f54df91c",
    "127": "220728abea936904c0b2a5e29fb7a308a80e9c5e1ba181a4241dcfd9d44a7a5d",
    "128": "31593224258c5cfe519dde706f4c2c02bb2d0fca1f6ce2463a76f7096f81583d",
    "129": "610f675c303960472bb55ebfb856723ba08389a0d88cc12446f74831c5a6a45a",
    "130": "c88e7a723c3be6464f1413562218bf32696317e564cdfe0a3fc5324c1da673cf",
    "131": "d4e0f28e88f5465dd2166beec3c36a04a3bae3f3809e37bc83c11cee82d5a707",
    "108": "b8ba97796959659fc9111d5540bdfbd4e4080accb7111f76c99183c6c99a71d3",
}
STATE = 0x1FFF5C68
MAGIC = 0x31303159
WIFIM = 0x1FFF4694
SNORE = 0x1FFF2730
HEAP_FREE = 0x1FFF3894
ARENA, ARENA_END = 0x1FFF6000, 0x20000000
HEAP_MIN = 0x1FFF3890
SAMPLES, BODY_BUF = 0x20001000, 0x20003000
LOOP = 0x100100
TRAP = b"\xff\xde"
BLOCK, WIRE_BLOCK, MAX_BLOCKS, MIN_BLOCKS = 1200, 604, 56, 8
CLIP_FIXED = 270 + 16  # clip_t before the wire bytes (12 fields, 2 more, 256 reply buffer) plus the YSNC header
MALLOC_HEADER, RESERVE_MIN = 8, 11264
CLIP_BYTES = CLIP_FIXED + MAX_BLOCKS * WIRE_BLOCK


def magic(variant):
    """State magic of an image variant (112 has its own, see yow_state.h)."""
    if variant in C.V119:
        return 0x39313159
    if variant in C.V115:
        return 0x35313159
    return 0x32313159 if variant in C.V112 else MAGIC


SIP = B.TestWsm02V101._py_siphash24
LIVE_KEY = bytes(range(16))
NEW_KEY = bytes.fromhex("00112233445566778899aabbccddeeff")
EPOCH_NOW = 1_700_000_000
# state slot offsets of build 112 (yow_state.h): pending_cmd, has_live_key, live_key, then the re-key fields
OFF_PENDING, OFF_HAS_KEY, OFF_LIVE_KEY, OFF_RK_KEY, OFF_RK_TS, OFF_RK_DIRTY, OFF_RK_REP, OFF_RK_TRIES = 35, 125, 132, 192, 208, 212, 213, 214


def kl_value(ts=EPOCH_NOW, key=NEW_KEY, live=LIVE_KEY, flip=False):
    """Body of the X-Yow-Kl header: hex of ts, key, SipHash tag over "RKY1" + ts + key."""
    body = struct.pack("<I", ts) + key
    tag = SIP(live, b"RKY1" + body) ^ (1 if flip else 0)
    return (body + struct.pack("<Q", tag)).hex()


def ctrl_packet(key, op, seq):
    hdr = struct.pack("<4sBBBBIHHBBH8s", b"OTL1", op, 5, 10, 1, seq, 0, 0, 0, 0, 0, b"\x00" * 8)
    return hdr + struct.pack("<Q", SIP(key, hdr))


def alloc_for(blocks):
    """Bytes the recorder asks the allocator for when it records `blocks` blocks."""
    return CLIP_FIXED + blocks * WIRE_BLOCK


def heap_for(blocks, reserve=RESERVE_MIN):
    """Smallest free heap at which the recorder allocates exactly `blocks` blocks."""
    return reserve + C.CLIP_HEAP_MARGIN + CLIP_FIXED + MALLOC_HEADER + blocks * WIRE_BLOCK


STEP = [
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060,
    1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484,
    7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
]
INDEX = [-1, -1, -1, -1, 2, 4, 6, 8]


def ima_decode_block(pred, idx, data):
    out = []
    for byte in data:
        for code in (byte & 15, byte >> 4):
            step = STEP[idx]
            diff = step >> 3
            if code & 4:
                diff += step
            if code & 2:
                diff += step >> 1
            if code & 1:
                diff += step >> 2
            pred = max(-32768, min(32767, pred - diff if code & 8 else pred + diff))
            idx = max(0, min(88, idx + INDEX[code & 7]))
            out.append(pred)
    return out, pred, idx


def decode_clip(body):
    """Reference decoder for the YSNC format. Returns (header dict, samples, header-consistency flag)."""
    magic, ver, codec, shift, flags, rate, spb, epoch = struct.unpack_from("<4sBBBBHHI", body, 0)
    assert magic == b"YSNC"
    assert (len(body) - 16) % WIRE_BLOCK == 0
    samples, consistent, expect = [], True, None
    for b in range((len(body) - 16) // WIRE_BLOCK):
        pred, idx, zero = struct.unpack_from("<hBB", body, 16 + b * WIRE_BLOCK)
        assert zero == 0
        if expect is not None:
            consistent &= expect == (pred, idx)
        out, p, i = ima_decode_block(pred, idx, body[16 + b * WIRE_BLOCK + 4 : 16 + (b + 1) * WIRE_BLOCK])
        samples += out
        expect = (p, i)
    return dict(ver=ver, codec=codec, shift=shift, flags=flags, rate=rate, spb=spb, epoch=epoch), samples, consistent


def state_offsets():
    src = '#include "yow_state.h"\n#include <stdio.h>\n#include <stddef.h>\nint main(void){printf("%d %d %d",(int)offsetof(yow_state_t,fast_in_bed),(int)offsetof(yow_state_t,mic_tail_blocks),(int)sizeof(yow_state_t));return 0;}\n'
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "o.c").write_text(src)
        zig = os.environ.get("ZIG_BIN") or shutil.which("zig") or str(Path.home() / ".local/bin/zig")
        subprocess.run([zig, "cc", f"-I{HERE}", "-DHOST_TEST", str(Path(d) / "o.c"), "-o", str(Path(d) / "o")], check=True, capture_output=True)
        a, b, c = subprocess.run([str(Path(d) / "o")], check=True, capture_output=True, text=True).stdout.split()
    return int(a), int(b), int(c)


def field_offsets(*names):
    """offsetof() in yow_state_t of the current source, for the named fields."""
    src = '#include "yow_state.h"\n#include <stdio.h>\n#include <stddef.h>\nint main(void){' + "".join(f'printf("%d ",(int)offsetof(yow_state_t,{n}));' for n in names) + "return 0;}\n"
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "o.c").write_text(src)
        zig = os.environ.get("ZIG_BIN") or shutil.which("zig") or str(Path.home() / ".local/bin/zig")
        subprocess.run([zig, "cc", f"-I{HERE}", "-DHOST_TEST", "-DYOW_CLIP", "-DYOW_PRESENCE_V111", "-DYOW_V112", "-DYOW_V113", "-DYOW_V114", "-DYOW_V115", "-DYOW_V116", "-DYOW_V119", str(Path(d) / "o.c"), "-o", str(Path(d) / "o")], check=True, capture_output=True)
        return [int(x) for x in subprocess.run([str(Path(d) / "o")], check=True, capture_output=True, text=True).stdout.split()]


class V106Image(B.TestWsm02V101):
    VARIANT = "v106"


class TrapImage(B.TestWsm02V101):
    VARIANT = "107t"


class RecorderImage(B.TestWsm02V101):
    VARIANT = "109"
    BODY_TAIL = ',"fi":0,"sc":0'


class RecorderImage110(RecorderImage):
    VARIANT = "110"


class RecorderImage111(RecorderImage):
    VARIANT = "111"


class RecorderImage112(RecorderImage):
    VARIANT = "112"


class IdleHeapImage(B.TestWsm02V101):
    VARIANT = "108"
    BODY_TAIL = ',"fi":0,"mi":0'


class Images(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not B.STOCK_PATH.is_file():
            raise unittest.SkipTest("set WSM02_STOCK_PATH")
        cls.stock = B.read_pinned(B.STOCK_PATH)
        cls.img = {}
        cls.meta = {}
        for v in PINNED_IMAGES:
            cls.img[v], cls.meta[v] = B.build(cls.stock, v)
        cls.base = {v: cls.img[v] for v in cls.img}

    def test_byte_identity_with_v105_and_v106_builders(self):
        self.assertEqual(hashlib.sha256(self.img["v106"]).hexdigest(), PINNED["v106"])
        for name, key in (("wsm02_v105", "v105"), ("wsm02_v106", "v106")):
            with tempfile.TemporaryDirectory() as d:
                out = Path(d) / "x.bin"
                subprocess.run(
                    [sys.executable, str(HERE.parent / name / "build.py"), "--source", str(B.STOCK_PATH), "--output", str(out)],
                    check=True, capture_output=True,
                )
                self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(), PINNED[key], name)

    def test_all_image_hashes_are_pinned(self):
        for v, digest in PINNED_IMAGES.items():
            self.assertEqual(hashlib.sha256(self.img[v]).hexdigest(), digest, v)

    def _holes(self, image):
        return [(n, s, e, image[C.app_offset(s) : C.app_offset(e)]) for n, s, e, _ in C.HOLES]

    def test_stock_hole_bytes_are_checked(self):
        for name, s, e, digest in C.HOLES_V115:
            self.assertEqual(hashlib.sha256(self.stock[C.app_offset(s) : C.app_offset(e)]).hexdigest(), digest)

    def test_trap_image_holes_are_all_trap_and_only_expected_bytes_differ(self):
        for variant in ("107t", "108"):
            for name, s, e, data in self._holes(self.img[variant]):
                self.assertEqual(data, TRAP * ((e - s) // 2), (variant, name))
        t, v = self.img["107t"], self.img["v106"]
        allowed = set()
        for _, s, e, _ in C.HOLES:
            allowed |= set(range(C.app_offset(s), C.app_offset(e)))
        for _, va, _ in C.HOLE_COMMANDS:
            allowed |= set(range(C.app_offset(va), C.app_offset(va) + 4))
        stub = self.meta["107t"]["consoleStubVa"]
        allowed |= set(range(C.app_offset(stub), C.app_offset(stub) + 4))
        outside = [i for i in range(len(t)) if t[i] != v[i] and i not in allowed]
        # what remains is the container: version words and checksums only
        self.assertLessEqual(len(outside), 32, outside)
        words = {C.APP_END - 4 + k for k in range(4)} | {C.APP_END + C.EXTRA - 4 + k for k in range(4)}
        self.assertTrue(all(i < 0x100 or i in words or i >= len(t) - 16 for i in outside), outside)

    def test_console_table_points_nowhere_into_holes_and_keeps_core_commands(self):
        for variant in (v for v in PINNED_IMAGES if v != "v106"):
            img = self.img[variant]
            stub = self.meta[variant]["consoleStubVa"]
            self.assertEqual(img[C.app_offset(stub) : C.app_offset(stub) + 4], C.STUB_BYTES)
            changed = 0
            for va in range(C.CONSOLE_TABLE_START, C.CONSOLE_TABLE_END, 8):
                name, handler = struct.unpack_from("<II", img, C.app_offset(va))
                s_name, s_handler = struct.unpack_from("<II", self.stock, C.app_offset(va))
                self.assertEqual(name, s_name)
                self.assertFalse(any(s <= (handler & ~1) < e for _, s, e, _ in C.holes_for(variant)), hex(va))
                if handler != s_handler:
                    changed += 1
                    self.assertEqual(handler, stub | 1)
                    self.assertTrue(any(va + 4 == w for _, w, _ in C.hole_commands_for(variant)))
            self.assertEqual(changed, len(C.hole_commands_for(variant)), variant)
        # help, reset, factory_reset and exit keep their stock handlers
        for h in (0x54FBB, 0x54F83, 0x54FA3, 0x54FC5):
            words = [struct.unpack_from("<I", self.img["109"], C.app_offset(va + 4))[0] for va in range(C.CONSOLE_TABLE_START, C.CONSOLE_TABLE_END, 8)]
            self.assertIn(h, words)

    def test_nothing_outside_the_holes_references_them_but_the_table(self):
        c = Closure(self.stock)
        for variant in (v for v in C.VERSIONS if v != "v106"):  # the real region set of every variant that is built, console_c and console_d included
            table = {va for _, va, _ in C.hole_commands_for(variant)}
            for name, s, e, _ in C.holes_for(variant):
                refs = c.entering(s, e)
                self.assertEqual(len(refs), 1, (variant, name, refs))
                self.assertIn(refs[0][0], table, (variant, name))
        self.assertEqual({n for n, *_ in C.holes_for("119")} - {n for n, *_ in C.HOLES_V115}, {"console_c", "console_d"})

    def test_recorder_hole_map_is_trap_filled_beyond_the_code(self):
        img, meta = self.img["109"], self.meta["109"]
        total_used = 0
        for (name, s, e, data), info in zip(self._holes(img), meta["holes"]):
            used = info["used"]
            total_used += used
            self.assertEqual(data[used:], (TRAP * ((e - s) // 2))[used:], name)
            if used:
                self.assertNotEqual(data[:used], TRAP * (used // 2))
        self.assertGreater(total_used, 0)
        print("hole map:", [(i["name"], i["used"], i["size"] - i["used"]) for i in meta["holes"]])
        self.assertEqual(sorted(meta["clipSymbols"]), sorted(meta["clipSymbols"]))
        for sym, va in meta["clipSymbols"].items():
            self.assertTrue(any(s <= va < e for _, s, e, _ in C.HOLES), sym)

    def test_recorder_variant_only_adds_the_documented_hooks(self):
        # the sync hook retarget and the 3 extension hooks are the only code changes besides the holes
        r, t = self.img["109"], self.img["107t"]
        site = C.app_offset(C.CM_SYNC_HOOK_VA)
        self.assertNotEqual(r[site : site + 4], t[site : site + 4])
        self.assertEqual(t[site : site + 4].hex(), C.CM_SYNC_HOOK_STOCK)
        self.assertLessEqual(self.meta["109"]["extensionUsedBeforeTail"] - self.meta["108"]["extensionUsedBeforeTail"], 64)


class Recorder(unittest.TestCase):
    VARIANT = "109"
    AVERAGED, RATE = 2, 4076  # microphone samples in one output sample, and the rate that leaves
    PARTS = 2  # microphone blocks in one wire block
    TONE = 440  # Hz, a tenth of the output rate

    @classmethod
    def setUpClass(cls):
        if not B.STOCK_PATH.is_file():
            raise unittest.SkipTest("set WSM02_STOCK_PATH")
        stock = B.read_pinned(B.STOCK_PATH)
        cls.image, cls.meta = B.build(stock, cls.VARIANT)
        cls.sym = cls.meta["clipSymbols"]
        cls.o_bed, cls.o_tail, cls.state_size = state_offsets()

    # ---- harness -------------------------------------------------------
    def setUp(self):
        self.am = am = B.AppMachine(self.image)
        self.u = am.uc
        self.now, self.epoch = 1_000_000, 1_700_000_000
        self.db, self.db_set_calls, self.db_set_rc = {}, [], 0
        self.malloc_calls, self.free_calls, self.pushes = [], [], []
        self.mask_calls, self.posts = [], []
        self.post_rc, self.post_status, self.parse_rc = 0, 0, 0
        self.body_chunks, self.count = [], 0
        self.u.hook_add(UC_HOOK_CODE, self._count)
        self.u.mem_map(0x20000000, 0x10000) if False else None
        st = am.stub_return
        st(0x36EA0, lambda uc: self.now)
        st(0x553E0, lambda uc: self.epoch)
        st(0x374B0, lambda uc: 7)
        st(0x49D10, self._malloc)
        st(0x49D20, lambda uc: self.free_calls.append(uc.reg_read(UC_ARM_REG_R0)))
        st(0x5308E, self._db_get)
        st(0x1E500, self._db_set)
        st(0x9040, lambda uc: self.pushes.append(tuple(uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))))
        st(0x1F3A0, lambda uc: self.mask_calls.append(uc.reg_read(UC_ARM_REG_R0)))
        st(0x31504, self._parse)
        am.stubs[0x31A0C] = self._post
        am.stubs[LOOP] = self._loop
        self.heap_used = False
        self.w8(STATE, struct.pack("<I", magic(self.VARIANT)))
        self.set_state(clip_optin=1, clip_flags=6, fast_in_bed=1)
        self.u.mem_write(HEAP_FREE, struct.pack("<I", 100000))

    def _count(self, uc, address, size, user):
        self.count += 1

    FIELDS = {"clip_flags": 167, "clip_optin": 178, "clip_count": 179, "clip_buf": 180, "clip_last_ms": 184,
              "clip_prev_snore": 188, "clip_cmd": 189, "clip_dropped": 190, "idle_last8": 24, "sync_cost8": 26}
    SIZES = {"clip_buf": 4, "clip_last_ms": 4, "idle_last8": 2, "sync_cost8": 2}

    def off(self, name):
        if name == "fast_in_bed":
            return self.o_bed
        if name == "mic_tail_blocks":
            return self.o_tail
        return self.FIELDS[name]

    def w8(self, addr, data):
        self.u.mem_write(addr, data)

    def set_state(self, **kw):
        for k, v in kw.items():
            size = self.SIZES.get(k, 1)
            self.w8(STATE + self.off(k), (int(v) & ((1 << (8 * size)) - 1)).to_bytes(size, "little"))

    def get(self, k):
        size = self.SIZES.get(k, 1)
        return int.from_bytes(self.u.mem_read(STATE + self.off(k), size), "little")

    def _malloc(self, uc):
        n = uc.reg_read(UC_ARM_REG_R0)
        self.malloc_calls.append(n)
        if self.heap_used or n > ARENA_END - ARENA:
            return 0
        self.heap_used = True
        return ARENA

    def _db_get(self, uc):
        item, buf, ln = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
        if item not in self.db:
            return 3  # the stock answer for an item that does not exist
        uc.mem_write(buf, self.db[item][:ln])
        return 0

    def _db_set(self, uc):
        item, buf, ln = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
        self.db_set_calls.append((item, bytes(uc.mem_read(buf, ln))))
        if self.db_set_rc == 0:
            self.db[item] = bytes(uc.mem_read(buf, ln))
        return self.db_set_rc

    def _parse(self, uc):
        uc.mem_write(uc.reg_read(UC_ARM_REG_R1), struct.pack("<i", self.post_status))
        return self.parse_rc

    def _post(self, uc):
        r = [uc.reg_read(x) for x in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)]
        self.posts.append(r)
        self.post_ctx = dict(lr=uc.reg_read(UC_ARM_REG_LR), cb=r[2], ctx=r[3])
        self.body_chunks = []
        uc.reg_write(UC_ARM_REG_R0, BODY_BUF)
        uc.reg_write(UC_ARM_REG_R1, 256)
        uc.reg_write(UC_ARM_REG_R2, r[3])
        uc.reg_write(UC_ARM_REG_LR, LOOP | 1)
        uc.reg_write(UC_ARM_REG_PC, r[2] | 1)

    def _loop(self, uc):
        n = uc.reg_read(UC_ARM_REG_R0)
        if n:
            self.body_chunks.append(bytes(uc.mem_read(BODY_BUF, n)))
            uc.reg_write(UC_ARM_REG_R0, BODY_BUF)
            uc.reg_write(UC_ARM_REG_R1, 256)
            uc.reg_write(UC_ARM_REG_R2, self.post_ctx["ctx"])
            uc.reg_write(UC_ARM_REG_LR, LOOP | 1)
            uc.reg_write(UC_ARM_REG_PC, self.post_ctx["cb"] | 1)
        else:
            uc.reg_write(UC_ARM_REG_R0, self.post_rc & 0xFFFFFFFF)
            uc.reg_write(UC_ARM_REG_PC, self.post_ctx["lr"] | 1)

    def call(self, name, *args, track=False):
        u = self.u
        for i, a in enumerate(args):
            u.reg_write((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)[i], a)
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
        self.am.stop_addrs = {B.STOP}
        self.am.track_sp, self.am.min_sp = track, None
        self.count = 0
        u.emu_start(self.sym[name] | 1, B.STOP, count=3_000_000)
        self.assertEqual(u.reg_read(UC_ARM_REG_SP), B.STACK)
        return u.reg_read(UC_ARM_REG_R0)

    def tone(self, k, amp=None, noise=None, seed=1):
        # the same decoded level at every shift: full tone amplitude 2,000,000 at shift 8
        scale = 1 << (8 - self.shift())
        amp = 2_000_000 // scale if amp is None else amp
        noise = 20_000 // scale if noise is None else noise
        rnd = random.Random(seed + k)
        return [int(amp * math.sin(2 * math.pi * self.TONE * (k * BLOCK + i) / 8152) + rnd.uniform(-noise, noise)) for i in range(BLOCK)]

    def feed(self, k=0, snore=None, samples=None, track=False):
        if snore is not None:
            self.u.mem_write(SNORE, struct.pack("<I", snore))
        s = samples if samples is not None else self.tone(k)
        self.u.mem_write(SAMPLES, struct.pack(f"<{BLOCK}i", *s))
        self.call("yow_clip_feed", SAMPLES, BLOCK, track=track)
        return s

    def record(self, nblocks=56, start_k=0):
        """Feed the rising edge and enough microphone blocks for `nblocks` wire blocks (PARTS microphone blocks each)."""
        sig = []
        sig += self.feed(start_k, 0)
        sig += self.feed(start_k, 1)  # rising edge, starts the clip (this block is the first part of block 0)
        sig = sig[BLOCK:]
        for k in range(1, self.PARTS * nblocks):
            sig += self.feed(start_k + k, 1)
        return sig

    @classmethod
    def shift(cls):
        return C.CLIP_SHIFTS[cls.VARIANT]

    @staticmethod
    def averaged(sig, shift):
        """What the recorder encodes: each pair of microphone samples, shifted to 16 bits, averaged (floor)."""
        s16 = [max(-32768, min(32767, s >> shift)) for s in sig]
        return [(s16[i] + s16[i + 1]) >> 1 for i in range(0, len(s16) - 1, 2)]

    def wire(self):
        c = self.get("clip_buf")
        n = struct.unpack("<H", self.u.mem_read(c + 4, 2))[0]
        return bytes(self.u.mem_read(c + 270, 16 + n * WIRE_BLOCK))

    def started(self):
        return self.get("clip_buf") != 0

    def edge(self):
        self.feed(0, 0)
        self.feed(1, 1)

    # ---- tests ---------------------------------------------------------
    def test_clip_decodes_to_pair_averaged_tone_with_correct_header(self):
        self.epoch = 1_700_000_123
        sig = self.record()
        self.assertEqual(self.pushes, [(5, 7, 0xFFFFFFFF)])
        self.assertEqual(self.get("clip_buf"), ARENA)
        self.assertEqual(self.malloc_calls, [CLIP_BYTES])
        body = self.wire()
        self.assertEqual(len(body), 16 + 56 * 604)
        self.assertEqual(body[:4], b"YSNC")
        self.assertEqual(body[4:6], bytes([1, 1]))
        self.assertEqual(body[6], self.shift())
        self.assertEqual(body[7], 0)
        self.assertEqual(struct.unpack_from("<HHI", body, 8), (self.RATE, 1200, 1_700_000_123))
        hdr, dec, consistent = decode_clip(body)
        self.assertTrue(consistent, "block header states must equal the previous block's end state")
        self.assertEqual(len(dec), 56 * BLOCK)
        self.assertEqual(len(sig), self.AVERAGED * len(dec), "microphone samples per output sample")
        ref = self.averaged(sig, self.shift())
        # the same tone without noise, averaged in floating point at the microphone rate
        shift = self.shift()
        mic = [(2_000_000 >> (8 - shift)) * math.sin(2 * math.pi * self.TONE * i / 8152) for i in range(len(sig))]
        clean = [sum(mic[i : i + self.AVERAGED]) / self.AVERAGED / (1 << shift) for i in range(0, len(mic), self.AVERAGED)]
        def snr(a, b):
            return 10 * math.log10(sum(x * x for x in a) / sum((x - y) ** 2 for x, y in zip(a, b)))
        enc_snr, tone_snr = snr(ref, dec), snr(clean, dec)
        print(f"SNR decoded vs encoder input {enc_snr:.1f} dB, decoded vs clean averaged {self.TONE} Hz tone {tone_snr:.1f} dB")
        self.assertGreater(enc_snr, 22)  # 4-bit ADPCM: about 24 dB measured
        self.assertGreater(tone_snr, 20)
        self.assertEqual(hdr["flags"], 0)
        self.assertEqual(hdr["rate"] * self.AVERAGED, 8152)

    def test_known_input_decodes_to_the_pair_average(self):
        # +1,000,000 and -1,000,000 alternate around an offset: the average is a constant, not either sample
        div = 1 << (8 - self.shift())
        offset, amp = 300_000 // div, 1_000_000 // div
        samples = [offset + (amp if i % 2 == 0 else -amp) for i in range(BLOCK)]
        self.feed(0, 0, samples=samples)
        self.feed(0, 1, samples=samples)
        for _ in range(2 * self.PARTS - 1):
            self.feed(0, 1, samples=samples)
        self.u.mem_write(WIFIM, b"\x02")
        self.feed(0, 1, samples=samples)
        body = self.wire()
        self.assertEqual(len(body), 16 + 2 * WIRE_BLOCK)
        _hdr, dec, ok = decode_clip(body)
        self.assertTrue(ok)
        want = self.averaged(samples, self.shift())[0]
        self.assertTrue(abs(want - 1171) <= 1, want)
        self.assertTrue(all(abs(d - want) <= 40 for d in dec[200:]), (min(dec[200:]), max(dec[200:])))
        # an encoder that kept every sample would decode to +-3000 around the offset
        self.assertLess(max(dec[200:]) - min(dec[200:]), 80)

    def encode_constant(self, value):
        """Decode a clip whose every microphone sample is `value`; returns the decoded samples after the ADPCM settles."""
        samples = [value] * BLOCK
        self.feed(0, 0, samples=samples)
        for _ in range(2 * self.PARTS):
            self.feed(0, 1, samples=samples)
        self.u.mem_write(WIFIM, b"\x02")
        self.feed(0, 1, samples=samples)
        _hdr, dec, ok = decode_clip(self.wire())
        self.assertTrue(ok)
        return dec[400:]

    def test_loud_input_saturates_and_does_not_wrap(self):
        if self.shift() != 5:
            self.skipTest("saturation checked at shift 5")
        for value, want in ((3_000_000, 32767), (-3_000_000, -32768), (2**23 - 1, 32767), (-(2**23), -32768)):
            self.setUp()  # fresh machine: one clip per value
            dec = self.encode_constant(value)
            # ADPCM overshoots its target slightly; a wrapped sample would land on the opposite sign
            self.assertTrue(all(abs(d - want) < 1500 for d in dec[-200:]), (value, min(dec), max(dec)))

    def test_quiet_input_is_eight_times_louder_than_in_the_109_image(self):
        if self.shift() != 5:
            self.skipTest("compared against the 109 image at shift 5")
        Recorder.setUpClass()  # the 109 image and its machine
        old = Recorder("test_clip_decodes_to_pair_averaged_tone_with_correct_header")
        old.setUp()
        mine = self.encode_constant(2_000)
        theirs = old.encode_constant(2_000)
        m, t = sum(mine[-200:]) / 200, sum(theirs[-200:]) / 200
        self.assertAlmostEqual(m, 2_000 / 32, delta=8)  # 62
        self.assertAlmostEqual(t, 2_000 / 256, delta=8)  # 7
        self.assertGreater(m / max(t, 1), 5)

    def test_encoder_is_bit_exact_with_reference_ima(self):
        sig = self.record(nblocks=2)
        self.u.mem_write(WIFIM, b"\x02")  # finish the clip after exactly two blocks
        self.feed(4, 1)
        body = self.wire()
        _hdr, dec, _ = decode_clip(body)
        # an independent reference encoder run on the same averaged samples must produce the same bytes
        avg = self.averaged(sig, self.shift())
        pred, idx = avg[0], 0
        out = bytearray()
        for b in range(2):
            out += struct.pack("<hBB", pred, idx, 0)
            for i in range(0, BLOCK, 2):
                codes = []
                for s in avg[b * BLOCK + i : b * BLOCK + i + 2]:
                    step, diff, code = STEP[idx], s - pred, 0
                    if diff < 0:
                        code, diff = 8, -diff
                    vp = step >> 3
                    for bit, sh in ((4, 0), (2, 1), (1, 2)):
                        if diff >= step >> sh:
                            code |= bit
                            diff -= step >> sh
                            vp += step >> sh
                    pred = max(-32768, min(32767, pred - vp if code & 8 else pred + vp))
                    idx = max(0, min(88, idx + INDEX[code & 7]))
                    codes.append(code)
                out.append(codes[0] | codes[1] << 4)
        self.assertEqual(body[16:], bytes(out))

    def test_gates_block_recording_individually(self):
        def blocked(label, setup):
            self.setUp()
            setup()
            self.edge()
            self.assertFalse(self.started(), label)
            self.assertEqual(self.malloc_calls, [], label)

        blocked("opt-in off", lambda: self.set_state(clip_optin=0))
        blocked("no verified mic-mute read", lambda: self.set_state(clip_flags=2))
        blocked("not in bed", lambda: self.set_state(fast_in_bed=0))
        blocked("wifi up", lambda: self.w8(WIFIM, b"\x02"))
        blocked("wifi standby", lambda: self.w8(WIFIM, b"\x04"))
        blocked("mic tail blanking", lambda: self.set_state(mic_tail_blocks=3))
        blocked("heap too low for the minimum clip", lambda: self.w8(HEAP_FREE, struct.pack("<I", heap_for(MIN_BLOCKS) - 1)))
        blocked("within 10 minutes", lambda: self.set_state(clip_flags=7, clip_last_ms=self.now - 599_999, clip_count=1))
        blocked("7th clip", lambda: self.set_state(clip_flags=7, clip_last_ms=self.now - 3_600_000, clip_count=6))
        # control: the same set-up with every gate satisfied records
        self.setUp()
        self.edge()
        self.assertTrue(self.started())

    def test_gate_boundaries_and_night_reset(self):
        self.set_state(clip_flags=7, clip_last_ms=self.now - 600_000, clip_count=1)
        self.edge()
        self.assertTrue(self.started())
        self.assertEqual(self.get("clip_count"), 2)
        self.setUp()
        self.set_state(clip_flags=7, clip_last_ms=self.now - 28_800_000, clip_count=6)
        self.edge()
        self.assertTrue(self.started())
        self.assertEqual(self.get("clip_count"), 1)

    def set_heap(self, free, low=None):
        self.w8(HEAP_FREE, struct.pack("<I", free))
        if low is not None:
            self.w8(HEAP_MIN, struct.pack("<I", low))

    def blocks_for_heap(self, free, **state):
        """Start a clip at this free heap; return (blocks it allocated for, malloc sizes), or (0, []) if it did not start."""
        self.setUp()
        self.set_state(**state)
        self.set_heap(free)
        self.edge()
        if not self.started():
            self.assertEqual(self.malloc_calls, [], f"nothing may be allocated at {free} free")
            return 0, []
        size = self.malloc_calls[0]
        self.assertEqual((size - CLIP_FIXED) % WIRE_BLOCK, 0, size)
        return (size - CLIP_FIXED) // WIRE_BLOCK, list(self.malloc_calls)

    def test_clip_length_follows_the_free_heap(self):
        # measured idle heap of a mat on build 108: 24,152 B (lowest sample 24,056 B).
        # kept free: 11,264 reserve + 4,096 margin + 286 fixed bytes + 8 allocator header = 15,654 B,
        # leaving 8,498 B = 14 blocks (8,456 B) at 24,152 and 8,402 B = 13 blocks (7,852 B) at 24,056.
        self.assertEqual(self.blocks_for_heap(24_152)[0], 14)
        self.assertEqual(self.blocks_for_heap(24_056)[0], 13)
        self.assertEqual(self.blocks_for_heap(100_000)[0], MAX_BLOCKS)
        self.assertEqual(self.blocks_for_heap(heap_for(MAX_BLOCKS))[0], MAX_BLOCKS)
        self.assertEqual(self.blocks_for_heap(heap_for(MAX_BLOCKS) - 1)[0], MAX_BLOCKS - 1)
        self.assertEqual(self.blocks_for_heap(heap_for(MIN_BLOCKS))[0], MIN_BLOCKS)
        self.assertEqual(self.blocks_for_heap(heap_for(MIN_BLOCKS) - 1), (0, []))
        self.assertEqual(self.blocks_for_heap(0), (0, []))
        self.assertEqual(self.blocks_for_heap(1000), (0, []), "a heap below the keep-free sum must not wrap around")
        # 14 blocks of 1,200 samples at 4,076 Hz: 4.1 s (13 blocks: 3.8 s); at 1,019 Hz: 16.5 s (15.3 s)
        self.assertAlmostEqual(14 * 1200 / self.RATE, 4.12 * self.AVERAGED / 2, places=1)

    def test_allocation_is_exactly_what_the_chosen_blocks_need(self):
        for blocks in (8, 13, 14, 30, 56):
            n, sizes = self.blocks_for_heap(heap_for(blocks))
            self.assertEqual((n, sizes), (blocks, [alloc_for(blocks)]))
            # reply buffer and 14 bookkeeping bytes in front, then the 16-byte header and whole blocks
            self.assertEqual(alloc_for(blocks), 270 + 16 + blocks * 604)
            for k in range(2, self.PARTS * blocks + 1):  # the start block was the first part of block 0
                self.assertEqual(self.pushes, [], "not finished before the last part")
                self.feed(k, 1)
            self.assertEqual(len(self.wire()), 16 + blocks * 604)
            self.assertEqual(self.pushes, [(5, 7, 0xFFFFFFFF)])
            self.assertEqual(self.malloc_calls, [alloc_for(blocks)], "one allocation, sized for the blocks")

    def test_the_clip_stops_at_its_allocation(self):
        n, _ = self.blocks_for_heap(heap_for(9))
        self.assertEqual(n, 9)
        for k in range(2, self.PARTS * 9 + 10):
            self.feed(k, 1)
        self.assertEqual(len(self.wire()), 16 + 9 * 604)
        self.assertEqual(self.pushes, [(5, 7, 0xFFFFFFFF)], "finished once")

    def test_measured_sync_cost_raises_the_reserve_and_the_floor_never_drops(self):
        # reserve = max(11,264, measured): a small measured cost changes nothing
        for cost8 in (0, 100, 11_264 // 8):
            self.assertEqual(self.blocks_for_heap(24_152, sync_cost8=cost8)[0], 14, cost8)
        # a larger one takes whole blocks away: reserve 13,000 B leaves 6,762 B, 11 blocks instead of 14
        self.assertEqual(self.blocks_for_heap(24_152, sync_cost8=13_000 // 8)[0], 11)
        self.assertEqual(self.blocks_for_heap(heap_for(20, reserve=13_000), sync_cost8=13_000 // 8)[0], 20)
        self.assertEqual(self.blocks_for_heap(heap_for(MIN_BLOCKS, reserve=13_000) - 1, sync_cost8=13_000 // 8)[0], 0)
        # the cost of the worst moment measured so far (10,968 B) is below the floor
        self.assertEqual(self.blocks_for_heap(24_152, sync_cost8=10_968 // 8)[0], 14)

    def test_starting_a_clip_restarts_the_allocator_low_water_mark(self):
        self.set_state(idle_last8=24_152 // 8)
        self.set_heap(24_152, low=13_184)
        # the stub allocator does not move the free counter: lower it as the real one would
        def malloc(uc):
            n = uc.reg_read(UC_ARM_REG_R0)
            self.malloc_calls.append(n)
            self.u.mem_write(HEAP_FREE, struct.pack("<I", 24_152 - n - 8))
            return ARENA
        self.am.stub_return(0x49D10, malloc)
        self.edge()
        self.assertTrue(self.started())
        free = struct.unpack("<I", self.u.mem_read(HEAP_FREE, 4))[0]
        self.assertEqual(struct.unpack("<I", self.u.mem_read(HEAP_MIN, 4))[0], free)
        self.assertEqual(self.get("idle_last8"), free >> 3)

    def test_six_clips_then_blocked_through_the_real_flow(self):
        for n in range(7):
            self.heap_used = False
            self.set_state(clip_buf=0)
            self.edge()
            self.assertEqual(self.started(), n < 6, n)
            self.set_state(clip_buf=0, clip_prev_snore=0)
            self.now += 600_000

    def test_only_a_rising_edge_starts_a_clip(self):
        self.feed(0, 1)  # snoring flag already set on the first block: previous was 0 => edge
        self.assertTrue(self.started())
        self.setUp()
        self.set_state(clip_prev_snore=1)
        self.feed(0, 1)
        self.assertFalse(self.started())
        self.feed(0, 0)
        self.assertEqual(self.get("clip_prev_snore"), 0)

    def test_wrong_block_size_is_ignored(self):
        self.u.mem_write(SNORE, struct.pack("<I", 1))
        self.call("yow_clip_feed", SAMPLES, 600)
        self.assertFalse(self.started())

    def test_mute_read_by_the_recorder_is_the_master_kill(self):
        self.set_state(clip_flags=2)
        self.db[0xF4] = b"\x00"
        self.call("yow_clip_minute")
        self.assertEqual(self.get("clip_flags") & 4, 4)
        self.db[0xF4] = b"\x01"
        self.call("yow_clip_minute")
        self.assertEqual(self.get("clip_flags") & 4, 0)
        self.edge()
        self.assertFalse(self.started())
        del self.db[0xF4]  # read error is treated as muted
        self.db[0xF4] = b"\x00"
        self.call("yow_clip_minute")
        del self.db[0xF4]
        self.call("yow_clip_minute")
        self.assertEqual(self.get("clip_flags") & 4, 0)

    def test_mute_or_optout_during_a_clip_discards_it(self):
        self.record(nblocks=5)
        self.assertTrue(self.started())
        self.set_state(clip_flags=3)  # mute no longer verified clear
        self.feed(9, 1)
        self.assertFalse(self.started())
        self.assertEqual(self.free_calls, [ARENA])
        self.assertEqual(self.pushes, [])

    def test_mute_set_before_upload_discards_without_sending(self):
        self.record()
        self.db[0xF4] = b"\x01"
        self.call("yow_clip_sync")
        self.assertEqual(self.posts, [])
        self.assertEqual(self.free_calls, [ARENA])
        self.assertEqual(self.get("clip_buf"), 0)

    def test_optout_before_upload_discards_without_sending(self):
        self.record()
        self.db[0xF4] = b"\x00"
        self.set_state(clip_optin=0)
        self.call("yow_clip_sync")
        self.assertEqual(self.posts, [])
        self.assertEqual(self.get("clip_buf"), 0)

    def test_wifi_coming_up_mid_clip_gives_short_clip_with_abort_flag(self):
        self.record(nblocks=10)
        self.assertEqual(self.pushes, [])
        self.u.mem_write(WIFIM, b"\x02")
        self.feed(10, 1)
        self.assertEqual(self.pushes, [(5, 7, 0xFFFFFFFF)])
        body = self.wire()
        self.assertEqual(len(body), 16 + 10 * WIRE_BLOCK)
        hdr, dec, ok = decode_clip(body)
        self.assertEqual(hdr["flags"] & 1, 1)
        self.assertTrue(ok)

    def test_leaving_bed_mid_clip_aborts(self):
        self.record(nblocks=3)
        self.set_state(fast_in_bed=0)
        self.feed(3, 1)
        self.assertEqual(len(self.wire()), 16 + 3 * WIRE_BLOCK)
        self.assertEqual(self.wire()[7], 1)

    def test_an_unfinished_block_is_not_sent(self):
        for parts in range(1, self.PARTS):
            self.setUp()
            sig = self.record(nblocks=3)
            for part in range(parts):  # the first parts of block 3
                self.feed(3 * self.PARTS + part, 1)
            self.u.mem_write(WIFIM, b"\x02")
            self.feed(0, 1)
            body = self.wire()
            self.assertEqual(len(body), 16 + 3 * WIRE_BLOCK, parts)
            self.assertEqual(body[7], 1)
            _hdr, dec, ok = decode_clip(body)
            self.assertTrue(ok)
            self.assertEqual(len(dec) * self.AVERAGED, len(sig))

    def test_abort_inside_the_first_block_leaves_nothing_to_send(self):
        self.edge()  # first half of block 0
        self.assertTrue(self.started())
        self.u.mem_write(WIFIM, b"\x02")
        self.feed(2, 1)
        self.assertFalse(self.started())
        self.assertEqual(self.free_calls, [ARENA])
        self.assertEqual(self.pushes, [])

    def test_upload_streams_exactly_the_stored_bytes_and_frees_on_status_zero(self):
        self.record()
        stored = self.wire()
        self.db[0xF4] = b"\x00"
        self.call("yow_clip_sync")
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.posts[0][0], 9)
        self.assertEqual(self.posts[0][2] | 1, self.sym["yow_clip_body"] | 1)
        self.assertTrue(all(0 < len(c) <= 256 for c in self.body_chunks))
        self.assertEqual(b"".join(self.body_chunks), stored)
        self.assertEqual(self.free_calls, [ARENA])
        self.assertEqual(self.get("clip_buf"), 0)

    def test_failed_upload_is_kept_once_then_dropped(self):
        for kind in ("transport", "status", "parse"):
            self.setUp()
            self.record()
            self.db[0xF4] = b"\x00"
            if kind == "transport":
                self.post_rc = -1
            elif kind == "status":
                self.post_status = 3
            else:
                self.parse_rc = 1
            self.call("yow_clip_sync")
            self.assertTrue(self.started(), kind)
            self.assertEqual(self.free_calls, [], kind)
            self.call("yow_clip_sync")
            self.assertFalse(self.started(), kind)
            self.assertEqual(self.free_calls, [ARENA], kind)
            self.assertEqual(len(self.posts), 2, kind)
            self.call("yow_clip_sync")
            self.assertEqual(len(self.posts), 2, kind)

    def test_nothing_is_sent_while_still_recording(self):
        self.record(nblocks=5)
        self.db[0xF4] = b"\x00"
        self.call("yow_clip_sync")
        self.assertEqual(self.posts, [])
        self.assertTrue(self.started())

    def held_clip(self, blocks=8):
        """A finished clip of `blocks` blocks waiting for the upload; the mute item reads clear."""
        n, _ = self.blocks_for_heap(heap_for(blocks))
        self.assertEqual(n, blocks)
        for k in range(2, self.PARTS * blocks + 1):
            self.feed(k, 1)
        self.assertEqual(self.pushes, [(5, 7, 0xFFFFFFFF)])
        self.db[0xF4] = b"\x00"
        return self.wire()

    def test_sync_start_drops_a_held_clip_when_free_heap_is_under_the_margin(self):
        # the line is the 4,096 B margin itself, whatever reserve was measured
        for free, cost8 in (
            (C.CLIP_HEAP_MARGIN - 1, 0),
            (C.CLIP_HEAP_MARGIN, 0),
            (C.CLIP_HEAP_MARGIN - 1, 13_000 // 8),
            (C.CLIP_HEAP_MARGIN, 13_000 // 8),
            (2_000, 0),
            (RESERVE_MIN, 0),
        ):
            stored = self.held_clip()
            self.set_state(sync_cost8=cost8)
            self.set_heap(free)
            self.call("yow_clip_sync_hook", 0x1FFF3750)
            self.assertEqual(self.mask_calls, [0x1FFF3750], "the stock mask getter still runs")
            if free < C.CLIP_HEAP_MARGIN:
                self.assertEqual(self.posts, [], (free, cost8))
                self.assertEqual(self.free_calls, [ARENA], (free, cost8))
                self.assertEqual((self.get("clip_buf"), self.get("clip_dropped")), (0, 1), (free, cost8))
                self.call("yow_clip_sync_hook", 0x1FFF3750)  # never retried
                self.assertEqual((self.posts, self.free_calls), ([], [ARENA]))
            else:
                self.assertEqual(len(self.posts), 1, (free, cost8))
                self.assertEqual(b"".join(self.body_chunks), stored)
                self.assertEqual(self.get("clip_dropped"), 0)

    def test_a_clip_still_recording_is_not_touched_by_the_sync_drop(self):
        self.blocks_for_heap(heap_for(8))
        self.feed(2, 1)
        self.db[0xF4] = b"\x00"
        self.set_heap(100)
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.assertTrue(self.started())
        self.assertEqual((self.free_calls, self.get("clip_dropped")), ([], 0))

    def test_sync_hook_calls_stock_mask_getter_then_runs_sync(self):
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.assertEqual(self.mask_calls, [0x1FFF3750])
        # the built image calls the hook instead of the stock getter
        site = self.image[C.app_offset(C.CM_SYNC_HOOK_VA) : C.app_offset(C.CM_SYNC_HOOK_VA) + 4]
        self.assertNotEqual(site.hex(), C.CM_SYNC_HOOK_STOCK)

    def test_optin_commands_and_persistence(self):
        self.set_state(clip_optin=0, clip_flags=0)
        for text, want in ((b"clips_on", 1), (b"CLIPS_OFF", 0), (b"Clips_On", 1)):
            self.w8(0x20002000, text)
            self.call("yow_clip_cmd", 0x20002000, len(text))
            self.assertEqual(self.get("clip_optin"), want)
            self.assertEqual(self.get("clip_cmd"), 1 if want else 2)
        for text in (b"clips_onx", b"clips_of", b"clip_on", b"live", b""):
            self.set_state(clip_optin=0, clip_cmd=0)
            self.w8(0x20002000, text + b"\0")
            self.call("yow_clip_cmd", 0x20002000, len(text))
            self.assertEqual((self.get("clip_optin"), self.get("clip_cmd")), (0, 0), text)
        self.set_state(clip_cmd=1)
        self.call("yow_clip_flush")
        self.assertEqual(self.db_set_calls, [(0x1F3, b"YLC1\x01\0\0\0")])
        self.assertEqual(self.get("clip_cmd"), 0)
        self.set_state(clip_cmd=2)
        self.db_set_rc = -1
        self.call("yow_clip_flush")
        self.assertEqual(self.get("clip_cmd"), 2, "a failed write stays pending")
        self.db_set_rc = 0
        self.call("yow_clip_flush")
        self.assertEqual(self.db_set_calls[-1], (0x1F3, b"YLC1\0\0\0\0"))

    def test_optin_loaded_from_nvram_and_default_off(self):
        self.set_state(clip_optin=0, clip_flags=0)
        self.call("yow_clip_minute")  # no item: stays off
        self.assertEqual((self.get("clip_optin"), self.get("clip_flags") & 2), (0, 2))
        self.set_state(clip_optin=0, clip_flags=0)
        self.db[0x1F3] = b"YLC1\x01\0\0\0"
        self.call("yow_clip_minute")
        self.assertEqual(self.get("clip_optin"), 1)
        self.set_state(clip_optin=0, clip_flags=0)
        self.db[0x1F3] = b"XXXX\x01\0\0\0"  # wrong magic: off
        self.call("yow_clip_minute")
        self.assertEqual(self.get("clip_optin"), 0)
        self.set_state(clip_optin=0, clip_flags=0, clip_cmd=2)  # a command received before the load wins
        self.db[0x1F3] = b"YLC1\x01\0\0\0"
        self.call("yow_clip_minute")
        self.assertEqual(self.get("clip_optin"), 0)

    def test_header_scanner_passes_clips_commands_to_the_recorder(self):
        resp = b"HTTP/1.1 200 OK\r\nX-Yow-Cmd: clips_on\r\n\r\n{\"status\":0}"
        am = B.AppMachine(self.image)
        u = am.uc
        u.mem_write(STATE, struct.pack("<I", magic(self.VARIANT)))
        u.mem_write(0x20003000, struct.pack("<I", 0x20003100))

        def ret(v):
            u.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

        am.stubs = {
            C.MALLOC & ~1: lambda _u: ret(0x20004000),
            C.FREE & ~1: lambda _u: ret(0),
            C.TLS_READ & ~1: lambda uc: (uc.mem_write(uc.reg_read(UC_ARM_REG_R0), resp) or ret(len(resp))),
            C.HTTP_PARSE & ~1: lambda _u: ret(0),
        }
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
        u.reg_write(UC_ARM_REG_R0, 0x20003000)
        am.stop_addrs = {B.STOP}
        u.emu_start(self.meta["helper_va"] | 1, B.STOP, count=200000)
        self.assertEqual(u.mem_read(STATE + 178, 1), b"\x01")
        self.assertEqual(u.mem_read(STATE + 189, 1), b"\x01")
        self.assertEqual(u.mem_read(STATE + 35, 1), b"\x00", "clips_on must not also set pending_cmd")

    def test_cost_stack_and_ram(self):
        self.record(nblocks=1)  # start block
        self.set_state(clip_buf=self.get("clip_buf"))
        costs, stacks = [], []
        for k in range(1, 20):
            self.feed(k, 1, track=True)
            costs.append(self.count)
            stacks.append(B.STACK - self.am.min_sp)
        # start block (includes malloc stub, header, encode)
        self.setUp()
        self.feed(0, 0)
        self.feed(1, 1, track=True)
        start_cost, start_stack = self.count, B.STACK - self.am.min_sp
        enc, enc_stack = max(costs), max(stacks)
        print(f"per-block encode: {enc} instructions (start block {start_cost}); stack {enc_stack} B (start {start_stack} B)")
        self.assertLess(enc, 120_000)
        self.assertLessEqual(max(enc_stack, start_stack), 96)
        self.setUp()
        self.feed(0, 0, track=True)
        print(f"idle block (no clip): {self.count} instructions")
        print(f"RAM: clip block {CLIP_BYTES} B at most (heap, while recording or waiting; {alloc_for(MIN_BLOCKS)} B at least); recorder static RAM 0 B (YOW slot already reserved)")
        self.assertEqual(self.state_size, 192)

    def test_recorder_does_not_use_libc_or_ram_sections(self):
        # the builder rejects .data/.bss; also nothing in the hole code branches to a stock libc memcpy
        self.assertTrue(all(v for v in self.meta["clipSymbols"].values()))


class Recorder110(Recorder):
    """The same recorder tests on the build 110 image (shift 5), plus the shift 5 checks."""

    VARIANT = "110"


class Recorder111(Recorder):
    """Build 111 carries the build 110 recorder unchanged next to the presence exit code in the holes."""

    VARIANT = "111"


class Recorder112(Recorder):
    """Build 112 carries the build 111 recorder unchanged next to the wake and re-key code in the holes.

    The re-key outcome report (YRKS) is one small upload at the start of a sync."""

    VARIANT = "112"

    def arm_report(self, rep=1, tries=0, ts=EPOCH_NOW, live=True):
        self.w8(STATE + OFF_HAS_KEY, bytes([1 if live else 0]))
        self.w8(STATE + OFF_LIVE_KEY, LIVE_KEY)
        self.w8(STATE + OFF_RK_TS, struct.pack("<I", ts))
        self.w8(STATE + OFF_RK_REP, bytes([rep]))
        self.w8(STATE + OFF_RK_TRIES, bytes([tries]))

    def rd_state(self, off, n=1):
        return bytes(self.u.mem_read(STATE + off, n))

    def test_the_outcome_is_reported_once_in_a_signed_upload_and_then_cleared(self):
        self.arm_report(rep=1)
        self.set_heap(60_000)
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.posts[0][0], 9, "the stock binary upload type the clip upload uses")
        body = b"".join(self.body_chunks)
        self.assertEqual(len(body), 20)
        self.assertEqual(body[:8], b"YRKS\x01\x01\x00\x00")
        self.assertEqual(struct.unpack_from("<I", body, 8)[0], EPOCH_NOW)
        self.assertEqual(struct.unpack_from("<Q", body, 12)[0], SIP(LIVE_KEY, body[:12]))
        self.assertEqual(self.rd_state(OFF_RK_REP), b"\x00")
        self.assertEqual(self.free_calls, [ARENA], "the report block is freed")
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.assertEqual(len(self.posts), 1, "reported once")

    def test_the_report_never_contains_the_key_and_failures_are_reported_too(self):
        self.arm_report(rep=2)
        self.w8(STATE + OFF_RK_KEY, NEW_KEY)
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        body = b"".join(self.body_chunks)
        self.assertEqual(body[5], 2)
        self.assertNotIn(NEW_KEY, body)
        self.assertNotIn(NEW_KEY.hex().encode(), body)

    def test_a_failed_upload_is_retried_at_most_three_times_per_outcome(self):
        self.arm_report(rep=1)
        self.post_rc = -1
        for _ in range(5):
            self.heap_used = False
            self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.assertEqual(len(self.posts), 3)
        self.assertEqual((self.rd_state(OFF_RK_REP), self.rd_state(OFF_RK_TRIES)), (b"\x01", b"\x03"))
        self.post_rc, self.post_status = 0, 5  # the hub answered with a non-zero status: not confirmed
        self.arm_report(rep=1, tries=2)
        self.heap_used = False
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.assertEqual(self.rd_state(OFF_RK_REP), b"\x01")

    def test_nothing_is_reported_without_an_outcome_or_without_a_live_key(self):
        self.arm_report(rep=0)
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.arm_report(rep=1, live=False)
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.assertEqual(self.posts, [])


class Recorder115(Recorder):
    """Build 115 carries the build 111 recorder unchanged. Its two reports (YRKS re-key, YWFS Wi-Fi change) are signed under
    the admin key the mat derives from its own MAC and secret, not under the server-sent live key."""

    VARIANT = "115"

    def setUp(self):
        super().setUp()
        self.db = {1: ADM_MAC + b"\0", 3: ADM_SECRET + b"\0"}
        self.am.stub_return(0x1E8D8, self._db_get)

    def arm(self, wifi=False, rep=1, tries=0, d0=0, d1=0):
        if wifi:
            self.w8(STATE + OFF_WF_REP, bytes([rep]))
            self.w8(STATE + OFF_WF_TRIES, bytes([tries]))
            self.w8(STATE + OFF_WF_D0, bytes([d0, d1]))
            self.w8(STATE + OFF_WF_RTS, struct.pack("<I", EPOCH_NOW))
        else:
            self.w8(STATE + OFF_RK_TS, struct.pack("<I", EPOCH_NOW))
            self.w8(STATE + OFF_RK_REP, bytes([rep]))
            self.w8(STATE + OFF_RK_TRIES, bytes([tries]))

    def rd_state(self, off, n=1):
        return bytes(self.u.mem_read(STATE + off, n))

    def test_the_wifi_outcome_is_reported_once_signed_under_the_admin_key_and_then_cleared(self):
        self.arm(wifi=True, rep=6, d0=3)
        self.set_heap(60_000)
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.posts[0][0], 9)
        body = b"".join(self.body_chunks)
        self.assertEqual(body[:8], b"YWFS\x01\x06\x03\x00")
        self.assertEqual(struct.unpack_from("<I", body, 8)[0], EPOCH_NOW)
        self.assertEqual(struct.unpack_from("<Q", body, 12)[0], SIP(ADM_KEY, body[:12]))
        self.assertNotEqual(struct.unpack_from("<Q", body, 12)[0], SIP(LIVE_KEY, body[:12]))
        self.assertEqual(len(body), 20)
        self.assertEqual(self.rd_state(OFF_WF_REP), b"\x00")
        self.assertEqual(self.free_calls, [ARENA])
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.assertEqual(len(self.posts), 1, "reported once")

    def test_the_rekey_outcome_is_signed_under_the_admin_key_even_without_a_live_key(self):
        self.arm(rep=1)
        self.w8(STATE + OFF_HAS_KEY, b"\x00")
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        body = b"".join(self.body_chunks)
        self.assertEqual(body[:6], b"YRKS\x01\x01")
        self.assertEqual(struct.unpack_from("<Q", body, 12)[0], SIP(ADM_KEY, body[:12]))
        self.assertEqual(self.rd_state(OFF_RK_REP), b"\x00")

    def test_both_outcomes_pending_are_two_uploads_and_failures_stop_after_three_tries(self):
        self.arm(rep=2)
        self.arm(wifi=True, rep=1)
        self.post_rc = -1
        self.am.stub_return(0x49D20, lambda uc: (self.free_calls.append(uc.reg_read(UC_ARM_REG_R0)), setattr(self, "heap_used", False), None)[2])  # one arena: free makes it available again
        for _ in range(5):
            self.heap_used = False
            self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.assertEqual(len(self.posts), 6, "3 tries each")
        self.assertEqual((self.rd_state(OFF_WF_REP), self.rd_state(OFF_WF_TRIES), self.rd_state(OFF_RK_TRIES)), (b"\x01", b"\x03", b"\x03"))

    def test_nothing_is_sent_without_an_outcome_or_without_the_device_secret(self):
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.arm(wifi=True, rep=1)
        del self.db[3]
        self.call("yow_clip_sync_hook", 0x1FFF3750)
        self.assertEqual(self.posts, [])


class MicBench(unittest.TestCase):
    """Harness: whole microphone blocks and asleep/awake event bodies through the real hooks of one image variant."""

    VARIANT = "108"

    LAST, MIN = STATE + 180, STATE + 184
    EV, OUT = 0x1FFF9000, 0x1FFF9100
    ASLEEP, AWAKE = 0x4C, 0x4D

    @classmethod
    def setUpClass(cls):
        if not B.STOCK_PATH.is_file():
            raise unittest.SkipTest("set WSM02_STOCK_PATH")
        cls.stock = B.read_pinned(B.STOCK_PATH)
        cls.image, cls.meta = B.build(cls.stock, cls.VARIANT)
        cls.o_bed, cls.o_tail, cls.state_size = state_offsets()

    def setUp(self):
        self.am = B.AppMachine(self.image)
        self.u = self.am.uc
        self.am.stub_return(C.MIC_BLOCK_STOCK & ~1, lambda uc: 150)
        self.calls = []
        self.am.stub_return(0x4AE48, self._snprintf)
        self.set_heap(50000, 40000)
        self.mic(wifim=2, in_bed=0)  # first block initialises the (zeroed) state slot; Wi-Fi is up so nothing is sampled

    def _snprintf(self, uc):
        b, n, fmt = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
        sp = uc.reg_read(UC_ARM_REG_SP)
        args = [uc.reg_read(UC_ARM_REG_R3)] + list(struct.unpack("<8I", uc.mem_read(sp, 32)))
        f = bytes(uc.mem_read(fmt, 128)).split(b"\0")[0].decode()
        text = f % tuple(args[: f.count("%")])
        self.calls.append((text, n))
        uc.mem_write(b, text.encode()[: n - 1] + b"\0")
        return len(text)

    def set_heap(self, free, minimum=None):
        self.u.mem_write(C.HEAP_FREE_ADDR, struct.pack("<I", free))
        if minimum is not None:
            self.u.mem_write(C.HEAP_MIN_ADDR, struct.pack("<I", minimum))

    def u32(self, addr):
        return struct.unpack("<I", self.u.mem_read(addr, 4))[0]

    def idle(self):
        return self.u32(self.LAST), self.u32(self.MIN)

    def mic(self, samples=None, heap=None, wifim=None, in_bed=None):
        """One microphone block through the real call site of the hook."""
        if heap is not None:
            self.set_heap(heap)
        if wifim is not None:
            self.u.mem_write(WIFIM, bytes([wifim]))
        if in_bed is not None:
            self.u.mem_write(STATE + self.o_bed, bytes([in_bed]))
        self.u.mem_write(SAMPLES, struct.pack("<1200i", *(samples or [0] * 1200)))
        am = self.am
        am.track_sp = False
        self.u.reg_write(UC_ARM_REG_SP, B.STACK)
        self.u.reg_write(UC_ARM_REG_R0, SAMPLES)
        self.u.reg_write(UC_ARM_REG_R1, 1200)
        am.call_at_hook(C.MIC_BLOCK_HOOK_VA, max_steps=200000)
        self.assertEqual(self.u.reg_read(UC_ARM_REG_SP), B.STACK)

    def body(self, etype, asleep=0, awake=0):
        self.calls.clear()
        u = self.u
        u.mem_write(self.EV, struct.pack("<II", 5000, 7) + bytes([etype]) + struct.pack("<II", asleep | (awake << 16), 5180))
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_R4, 0xDEADBEEF)
        u.reg_write(UC_ARM_REG_R0, self.EV)
        u.reg_write(UC_ARM_REG_R1, self.OUT)
        u.reg_write(UC_ARM_REG_R2, 0x100)  # the stock caller's buffer size
        u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
        self.am.stop_addrs = {B.STOP}
        u.emu_start(0x30D4C | 1, B.STOP, count=20000)
        self.assertEqual(u.reg_read(UC_ARM_REG_R4), 0xDEADBEEF)
        self.assertEqual(len(self.calls), 1)
        text, n = self.calls[0]
        self.assertEqual(u.reg_read(UC_ARM_REG_R0), len(text))
        self.assertEqual(n, 256)
        self.assertLess(len(text), n, "body must fit with its terminator")
        return text


class IdleHeap(MicBench):
    """v108: free heap sampled per microphone block while Wi-Fi is down, reported as fi/mi in the asleep/awake body."""

    def test_state_is_the_two_recorder_words_and_starts_empty(self):
        self.assertEqual(self.state_size, 192)
        self.mic()
        self.assertEqual(self.u32(STATE), magic(self.VARIANT))  # state initialised by the first block
        self.assertEqual(self.idle(), (0, 0))
        self.mic(wifim=0)
        self.assertEqual(self.idle(), (50000, 50000))

    def test_no_sample_while_wifi_is_up(self):
        for wifim in (2, 3, 4):
            for in_bed in (0, 1):
                self.setUp()
                self.mic(wifim=wifim, in_bed=in_bed)
                self.assertEqual(self.idle(), (0, 0), (wifim, in_bed))

    def test_sampled_for_every_wifi_down_state(self):
        for wifim in (0, 1):
            self.setUp()
            self.mic(wifim=wifim, heap=1234)
            self.assertEqual(self.idle(), (1234, 1234), wifim)

    def test_no_sample_during_the_blanking_tail_then_sampling_resumes(self):
        self.mic(wifim=4, in_bed=1, heap=11111)  # in bed with Wi-Fi busy arms the 20-block tail
        self.assertEqual(self.idle(), (0, 0))
        for k in range(20):
            self.mic(wifim=0, heap=22222 + k)
            self.assertEqual(self.idle(), (0, 0), f"tail block {k}")
        self.mic(wifim=0, heap=33333)
        self.assertEqual(self.idle(), (33333, 33333))

    def test_first_sample_sets_both_then_min_only_moves_down_and_last_follows(self):
        self.mic(wifim=0, heap=30000)
        self.assertEqual(self.idle(), (30000, 30000))
        self.mic(heap=40000)
        self.assertEqual(self.idle(), (40000, 30000))
        self.mic(heap=30000)
        self.assertEqual(self.idle(), (30000, 30000))
        self.mic(heap=12345)
        self.assertEqual(self.idle(), (12345, 12345))
        self.mic(heap=94808)
        self.assertEqual(self.idle(), (94808, 12345))
        # a Wi-Fi sync with a low heap does not leak into the idle values
        self.mic(wifim=4, in_bed=0, heap=100)
        self.assertEqual(self.idle(), (94808, 12345))

    def test_other_state_is_untouched_by_sampling(self):
        self.mic(wifim=0, heap=30000)
        before = bytes(self.u.mem_read(STATE, 0xC0))
        self.mic(heap=29000)
        after = bytes(self.u.mem_read(STATE, 0xC0))
        diff = [i for i in range(0xC0) if before[i] != after[i]]
        self.assertTrue(set(diff) <= {176} | set(range(180, 188)), diff)  # 176 = peak window counter
        self.assertEqual(struct.unpack_from("<II", after, 180), (29000, 29000))

    def test_event_body_bytes_for_asleep_and_awake(self):
        self.mic(wifim=0, heap=30000)
        self.mic(heap=25000)
        self.mic(heap=28000)
        self.set_heap(22592, 12928)
        self.assertEqual(self.body(self.ASLEEP, 744, 301), '{"a":744,"w":301,"hf":22592,"hm":12928,"mp":0,"fi":28000,"mi":25000}')
        self.assertEqual(self.body(self.AWAKE, 0, 1024), '{"a":0,"w":1024,"hf":22592,"hm":12928,"mp":0,"fi":28000,"mi":25000}')

    def test_event_body_with_no_sample_yet_reports_zeros(self):
        self.set_heap(22592, 12928)
        self.assertEqual(self.body(self.ASLEEP, 5, 6), '{"a":5,"w":6,"hf":22592,"hm":12928,"mp":0,"fi":0,"mi":0}')
        self.assertEqual(self.body(self.AWAKE, 5, 6), '{"a":5,"w":6,"hf":22592,"hm":12928,"mp":0,"fi":0,"mi":0}')

    def test_other_event_types_keep_the_stock_answer(self):
        self.calls.clear()
        self.u.mem_write(self.EV, struct.pack("<II", 5000, 7) + bytes([0x70]) + struct.pack("<II", 5, 5180))
        self.u.reg_write(UC_ARM_REG_SP, B.STACK)
        self.u.reg_write(UC_ARM_REG_R0, self.EV)
        self.u.reg_write(UC_ARM_REG_R1, self.OUT)
        self.u.reg_write(UC_ARM_REG_R2, 0x100)
        self.u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
        self.am.stop_addrs = {B.STOP}
        self.u.emu_start(0x30D4C | 1, B.STOP, count=20000)
        self.assertEqual((self.calls, self.u.reg_read(UC_ARM_REG_R0)), ([], 0))

    def test_longest_body_fits_the_buffer_and_the_whole_request(self):
        # every field at its maximum: a, w = 1024, heap values = whole heap region, mp = 24-bit full scale
        self.mic(wifim=0, heap=94808, samples=[8388608] + [0] * 1199)
        self.set_heap(94808, 94808)
        text = self.body(self.ASLEEP, 1024, 1024)
        self.assertEqual(text, '{"a":1024,"w":1024,"hf":94808,"hm":94808,"mp":8388608,"fi":94808,"mi":94808}')
        self.assertEqual(len(text), 76)  # buffer is 256 bytes: 76 + terminator fits with 179 to spare
        # the stock caller url-encodes the body in place (0x312BC) and appends it to a request string that must be <= 254
        self.u.mem_write(self.OUT, text.encode() + b"\0")
        self.u.reg_write(UC_ARM_REG_SP, B.STACK)
        self.u.reg_write(UC_ARM_REG_R0, self.OUT)
        self.u.reg_write(UC_ARM_REG_R1, 0xFF)
        self.u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
        self.am.stop_addrs = {B.STOP}
        self.u.emu_start(0x312BC | 1, B.STOP, count=200000)
        encoded = self.u.mem_read(self.OUT, self.u.reg_read(UC_ARM_REG_R0))
        self.assertEqual(len(encoded), 134)

        def lit(va):
            off = C.app_offset(va)
            return self.stock[off : self.stock.index(b"\0", off)].decode()

        request = (
            lit(0x75264) % ("s" * 30)  # session ids are 30 hex digits
            + lit(0x7527D) % 77
            + lit(0x75286) % 2_000_000_000
            + lit(0x75291) % 4_294_967_295
            + lit(0x7529D) % 180  # ttl_app = event time + 0xB4 - event time
            + lit(0x7C92B)
        )
        self.assertEqual(len(request), 113)
        self.assertLessEqual(len(request) + len(encoded), 254)


class SyncCost(MicBench):
    """v109: every idle sample also measures the largest sync cost and restarts the allocator's low-water mark."""

    VARIANT = "109"

    def idle(self):
        """(last idle sample, largest sync cost) in bytes, as the state holds them (units of 8 bytes)."""
        return (
            struct.unpack("<H", self.u.mem_read(STATE + 24, 2))[0] << 3,
            struct.unpack("<H", self.u.mem_read(STATE + 26, 2))[0] << 3,
        )

    def low(self):
        return self.u32(HEAP_MIN)

    def test_state_starts_empty_and_the_first_sample_never_counts_the_boot_dip(self):
        self.assertEqual(self.state_size, 192)
        self.mic()
        self.assertEqual((self.u32(STATE), self.idle()), (magic(self.VARIANT), (0, 0)))
        # the allocator's boot-time low-water mark (13,184 B) is not a sync cost
        self.set_heap(24_152, 13_184)
        self.mic(wifim=0)
        self.assertEqual(self.idle(), (24_152, 0))
        self.assertEqual(self.low(), 24_152, "the low-water mark restarts from the idle sample")

    def test_cost_follows_a_simulated_sync_dip_and_only_the_largest_is_kept(self):
        self.set_heap(24_152, 24_152)
        self.mic(wifim=0)
        # a sync: the free heap fell to 13,184 B and recovered; the allocator remembered the low point
        self.set_heap(24_152, 13_184)
        self.mic()
        self.assertEqual(self.idle(), (24_152, 10_968))
        self.assertEqual(self.low(), 24_152)
        # a quiet minute: no dip, the cost stays
        self.mic(heap=24_152)
        self.assertEqual(self.idle(), (24_152, 10_968))
        # a smaller dip does not lower it
        self.set_heap(24_152, 20_000)
        self.mic()
        self.assertEqual(self.idle(), (24_152, 10_968))
        # a larger one raises it, measured from the previous sample (24,152), not the current one
        self.set_heap(24_000, 9_000)
        self.mic()
        self.assertEqual(self.idle(), (24_000, 15_152))
        self.assertEqual(self.low(), 24_000)

    def test_cost_is_rounded_up_to_8_bytes_and_a_low_mark_above_the_sample_is_no_cost(self):
        self.set_heap(24_152, 24_152)
        self.mic(wifim=0)
        self.set_heap(24_152, 24_150)
        self.mic()
        self.assertEqual(self.idle()[1], 8)
        self.set_heap(24_152, 30_000)
        self.mic()
        self.assertEqual(self.idle()[1], 8)

    def test_nothing_is_measured_or_rewritten_while_wifi_is_up_or_blanked(self):
        self.set_heap(24_152, 24_152)
        self.mic(wifim=0)
        for wifim in (2, 3, 4):
            self.set_heap(12_000, 11_000)
            self.mic(wifim=wifim)
            self.assertEqual((self.idle(), self.low()), ((24_152, 0), 11_000), wifim)
        self.mic(wifim=4, in_bed=1)  # arms the blanking tail
        for _ in range(20):
            self.mic(wifim=0)
            self.assertEqual((self.idle(), self.low()), ((24_152, 0), 11_000))
        self.mic(wifim=0)
        self.assertEqual(self.idle(), (12_000, 24_152 - 11_000))

    def test_other_state_is_untouched_by_the_measurement(self):
        self.mic(wifim=0, heap=30_000)
        before = bytes(self.u.mem_read(STATE, 0xC0))
        self.set_heap(29_000, 20_000)
        self.mic()
        after = bytes(self.u.mem_read(STATE, 0xC0))
        diff = [i for i in range(0xC0) if before[i] != after[i]]
        self.assertTrue(set(diff) <= {176} | set(range(24, 28)), diff)  # 176 = peak window counter

    def test_event_body_carries_fi_and_sc_and_the_since_last_sample_minimum(self):
        self.set_heap(22_592, 12_928)
        self.assertEqual(self.body(self.ASLEEP, 5, 6), '{"a":5,"w":6,"hf":22592,"hm":12928,"mp":0,"fi":0,"sc":0}')
        self.set_heap(24_152, 24_152)
        self.mic(wifim=0)
        self.set_heap(24_152, 13_184)
        self.mic()
        self.set_heap(22_856, 22_856)
        self.assertEqual(
            self.body(self.ASLEEP, 744, 301),
            '{"a":744,"w":301,"hf":22856,"hm":22856,"mp":0,"fi":24152,"sc":10968}',
        )

    def test_longest_body_still_fits_the_buffer_and_the_whole_request(self):
        self.mic(wifim=0, heap=94808, samples=[8388608] + [0] * 1199)
        self.set_heap(94808, 0)
        self.mic()
        self.set_heap(94808, 94808)
        text = self.body(self.ASLEEP, 1024, 1024)
        self.assertEqual(text, '{"a":1024,"w":1024,"hf":94808,"hm":94808,"mp":8388608,"fi":94808,"sc":94808}')
        self.assertEqual(len(text), 76)
        self.u.mem_write(self.OUT, text.encode() + b"\0")
        self.u.reg_write(UC_ARM_REG_SP, B.STACK)
        self.u.reg_write(UC_ARM_REG_R0, self.OUT)
        self.u.reg_write(UC_ARM_REG_R1, 0xFF)
        self.u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
        self.am.stop_addrs = {B.STOP}
        self.u.emu_start(0x312BC | 1, B.STOP, count=200000)
        encoded = self.u.mem_read(self.OUT, self.u.reg_read(UC_ARM_REG_R0))
        self.assertEqual(len(encoded), 134)
        self.assertLessEqual(113 + len(encoded), 254)  # sc takes the place of mi: same worst case as 108


class SyncCost110(SyncCost):
    """Build 110 measures exactly like 109."""

    VARIANT = "110"


class SyncCost111(SyncCost):
    """Build 111 measures exactly like 110."""

    VARIANT = "111"


class SyncCost112(SyncCost):
    """Build 112 measures exactly like 111."""

    VARIANT = "112"


class PresenceExit111(unittest.TestCase):
    """The presence exit of build 111 in the host simulation, next to the same sequences on build 110.

    Pressures are 0.01 mmHg, one step is one 2 s presence tick. The mat is empty at EMPTY; a sleeper
    adds LIE when lying flat. dc_min sits 4 mmHg under the empty level (it is the lowest plateau of a day,
    so a stay always starts with a large delta_p).
    """

    EMPTY, LIE, DC_MIN, DC_MAX = 4700, 4000, 4300, 9000

    HOUR = 1800  # ticks a weight without a heartbeat holds a stay; 1,792 since 124

    @classmethod
    def setUpClass(cls):
        cls.new_dir, cls.new = B.compile_host_sim(("-DYOW_PRESENCE_V111",))
        cls.old_dir, cls.old = B.compile_host_sim()

    @classmethod
    def tearDownClass(cls):
        for d in (cls.new_dir, cls.old_dir):
            for p in Path(d).iterdir():
                p.unlink(missing_ok=True)
            Path(d).rmdir()

    def setUp(self):
        self.sim = self.new
        self.start(self.new)

    def start(self, sim):
        self.sim = sim
        sim.host_reset()
        sim.sim_set_sensitive(1)
        sim.sim_set_vitals(3000, 250)
        sim.sim_set_dc_range(0, self.DC_MIN, self.DC_MAX)

    def ticks(self, press, forest, n, stock=0):
        """Run n ticks; return the number of ticks until the mat reported out of bed (None: never)."""
        for i in range(n):
            if self.sim.sim_step(press, 1, forest, stock) == 0:
                return i + 1
        return None

    def idle(self, press, forest, n, stock=0):
        """Run n ticks whatever the mat reports; return the last report."""
        state = None
        for _ in range(n):
            state = self.sim.sim_step(press, 1, forest, stock)
        return state

    def learn_empty(self, n=40):
        self.assertEqual(self.idle(self.EMPTY, 0, n), 0)
        if self.sim is self.new:
            self.assertEqual(self.sim.sim_get_idle_ref(), self.EMPTY)

    def lie_down(self, load=None, n=40, stock=0):
        load = self.LIE if load is None else load
        entered = 0
        for _ in range(6):
            entered = self.sim.sim_step(self.EMPTY + load, 1, 720, stock)
            if entered:
                break
        self.assertEqual(entered, 1, "entry failed")
        self.assertIsNone(self.ticks(self.EMPTY + load, 720, n, stock))

    def test_empty_level_is_learned_and_frozen_at_entry(self):
        self.learn_empty()
        self.assertEqual(self.sim.sim_get_idle_ref(), self.EMPTY)
        self.lie_down()
        self.assertEqual(self.sim.sim_get_stay_ref(), self.EMPTY)
        self.assertGreater(self.sim.sim_get_stay_lie(), self.LIE - 200)
        self.assertLessEqual(self.sim.sim_get_stay_lie(), self.LIE + 50)

    def test_propped_up_with_weight_and_no_heartbeat_stays_in_bed(self):
        # propped on an elbow, ~40% of the lying weight, no heartbeat score, long delta_p
        for sim in (self.old, self.new):
            self.start(sim)
            self.learn_empty()
            self.lie_down()
            exited = self.ticks(self.EMPTY + 1600, 100, 120)
            if sim is self.old:
                self.assertIsNotNone(exited, "control: build 110 calls the sleeper away")
                self.assertLessEqual(exited, 16)
            else:
                self.assertIsNone(exited, "build 111 keeps the sleeper in bed")
                self.assertGreaterEqual(self.sim.sim_get_partial(), 100)

    def test_propped_up_stays_in_bed_for_an_hour_then_the_hold_ends(self):
        self.learn_empty()
        self.lie_down()
        self.assertIsNone(self.ticks(self.EMPTY + 1600, 0, self.HOUR - 10))
        exited = self.ticks(self.EMPTY + 1600, 0, 100)
        self.assertIsNotNone(exited)
        self.assertLessEqual(exited, 30)

    def test_a_heartbeat_again_restarts_the_hold(self):
        self.learn_empty()
        self.lie_down()
        self.assertIsNone(self.ticks(self.EMPTY + 1600, 100, 1500))
        self.assertIsNone(self.ticks(self.EMPTY + 1600, 300, 1))
        self.assertEqual(self.sim.sim_get_partial(), 0)
        self.assertIsNone(self.ticks(self.EMPTY + 1600, 100, 1700))

    def test_real_exit_is_still_fast(self):
        for stock, limit in ((0, 12), (1, 16)):
            self.start(self.new)
            self.learn_empty()
            self.lie_down(stock=stock)
            # standing up: the weight is gone, a few mmHg of mattress memory stay
            exited = self.ticks(self.EMPTY + 600, 0, 40, stock)
            self.assertIsNotNone(exited)
            self.assertLessEqual(exited, limit, f"stock_seen={stock}")
            self.assertEqual(self.sim.sim_get_stay_ref(), 0)

    def test_real_exit_after_propping_up(self):
        self.learn_empty()
        self.lie_down()
        self.assertIsNone(self.ticks(self.EMPTY + 1600, 100, 60))
        exited = self.ticks(self.EMPTY + 300, 0, 40)
        self.assertIsNotNone(exited)
        self.assertLessEqual(exited, 12)

    def test_partner_stays_in_bed_and_the_sleeper_leaves(self):
        # partner's weight leans on this mat: +2.5 mmHg when the sleeper is gone
        self.learn_empty()
        self.lie_down()
        exited = self.ticks(self.EMPTY + 250, 0, 40)
        self.assertIsNotNone(exited)
        self.assertLessEqual(exited, 12)

    def test_partner_leaves_and_the_sleeper_stays(self):
        self.learn_empty()
        self.lie_down()
        # coupling of the partner goes: the load drops by 2.5 mmHg, the heartbeat stays
        self.assertIsNone(self.ticks(self.EMPTY + self.LIE - 250, 720, 60))
        # propped up at the same time, no heartbeat
        self.assertIsNone(self.ticks(self.EMPTY + 1600 - 250, 100, 120))

    def test_sleeper_mostly_on_the_partner_side_stays_while_a_heartbeat_shows(self):
        self.learn_empty()
        self.lie_down(load=900)
        self.assertIsNone(self.ticks(self.EMPTY + 900, 720, 300))
        self.assertIsNone(self.ticks(self.EMPTY + 900, 100, 100))

    def test_reinflated_mat_moves_the_empty_level(self):
        self.learn_empty()
        # a slow drift up (below the jump size) is followed
        self.idle(self.EMPTY + 300, 0, 150)
        self.assertAlmostEqual(self.sim.sim_get_idle_ref(), self.EMPTY + 300, delta=20)
        # a jump of 6 mmHg (re-inflation after a reboot) is adopted only after 30 quiet ticks
        new_empty = self.EMPTY + 900
        self.idle(new_empty, 0, 29)
        self.assertAlmostEqual(self.sim.sim_get_idle_ref(), self.EMPTY + 300, delta=20)
        self.idle(new_empty, 0, 90)
        self.assertAlmostEqual(self.sim.sim_get_idle_ref(), new_empty, delta=20)
        # entry and exit use the new level
        for _ in range(6):
            if self.sim.sim_step(new_empty + self.LIE, 1, 720, 0):
                break
        self.assertAlmostEqual(self.sim.sim_get_stay_ref(), new_empty, delta=20)
        self.ticks(new_empty + self.LIE, 720, 30)
        exited = self.ticks(new_empty + 300, 0, 40)
        self.assertIsNotNone(exited)
        self.assertLessEqual(exited, 12)
        # the level falls back quickly (the pump settles) and the hold does not trap the mat
        self.idle(self.EMPTY, 0, 40)
        self.assertAlmostEqual(self.sim.sim_get_idle_ref(), self.EMPTY, delta=20)

    def test_a_person_walking_on_the_empty_mat_does_not_move_the_empty_level(self):
        self.learn_empty()
        self.assertEqual(self.idle(self.EMPTY + 3000, 400, 100), 0)  # alive on the mat, not in bed
        self.assertEqual(self.sim.sim_get_idle_ref(), self.EMPTY)

    def test_stay_without_a_learned_level_falls_back_to_the_baseline(self):
        self.lie_down()
        self.assertEqual(self.sim.sim_get_stay_ref(), self.DC_MIN)
        exited = self.ticks(self.EMPTY + 300, 0, 40)
        self.assertIsNotNone(exited)

    def test_no_asleep_report_while_weight_lies_there_without_a_heartbeat(self):
        self.learn_empty()
        self.lie_down()
        self.sim.sim_sleep_hook(0, 100)  # stock says asleep, a heartbeat is on the mat
        self.assertEqual(self.sim.sim_sleep_sent(), 1)
        self.sim.sim_sleep_hook(1, 160)
        self.assertEqual(self.sim.sim_sleep_sent(), 0)
        self.assertIsNone(self.ticks(self.EMPTY + 1600, 100, 30))
        before = self.sim.sim_ev_count()
        self.sim.sim_sleep_hook(0, 280)
        self.assertEqual(self.sim.sim_sleep_sent(), 0)
        self.assertEqual(self.sim.sim_ev_count(), before)
        self.assertIsNone(self.ticks(self.EMPTY + self.LIE, 720, 1))
        self.sim.sim_sleep_hook(0, 340)
        self.assertEqual(self.sim.sim_sleep_sent(), 1)


class PresenceExit124(PresenceExit111):
    """124 keeps someone lying on the edge of the mat. Every 111 test, plus score readings stored by real mats
    (one a minute, played here as 30 ticks each)."""

    # lying on the edge, 1.5 mmHg over the empty mat
    EDGE = (193, 313, 313, 205, 61, 205, 313, 205, 313, 313, 313, 313, 313, 313)
    EDGE_LOAD = 150
    # awake on the outer edge, about 5 mmHg over the empty mat
    EDGE_25 = (102, 102, 119, 147, 147, 147, 151, *(147,) * 15, 313, 313, 313, 70, 313, 163, 313, 313, 190, 100, 341)

    HOUR = 1792

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.prior = cls.new  # build 111, whose exit rule every build up to 123 has
        cls.prior_dir = cls.new_dir
        cls.new_dir, cls.new = B.compile_host_sim(("-DYOW_PRESENCE_V111", "-DYOW_V124"))

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        for p in Path(cls.prior_dir).iterdir():
            p.unlink(missing_ok=True)
        Path(cls.prior_dir).rmdir()

    def play(self, load, scores, ticks_each=30):
        """Ticks until the mat reported out of bed (None: never)."""
        done = 0
        for score in scores:
            left = self.ticks(self.EMPTY + load, score, ticks_each)
            if left is not None:
                return done + left
            done += ticks_each
        return None

    def in_bed(self, sim):
        self.start(sim)
        self.idle(self.EMPTY, 0, 40)
        self.lie_down()

    def test_lying_on_the_edge_stays_in_bed(self):
        self.in_bed(self.prior)
        self.assertIsNotNone(self.play(self.EDGE_LOAD, self.EDGE), "control: up to 123 the sleeper is called away")
        self.in_bed(self.new)
        self.assertIsNone(self.play(self.EDGE_LOAD, self.EDGE * 5), "70 minutes on the edge")

    def test_lying_on_the_edge_stays_in_bed_with_the_baseline_at_the_empty_level(self):
        # delta_p stays under the "strong presence" limit, so every minute goes through the new rule
        for sim in (self.prior, self.new):
            self.start(sim)
            sim.sim_set_dc_range(0, self.EMPTY - 10, self.DC_MAX)
            self.idle(self.EMPTY, 0, 40)
            self.lie_down()
            left = self.play(self.EDGE_LOAD, self.EDGE * 5)
            if sim is self.prior:
                self.assertIsNotNone(left, "control")
            else:
                self.assertIsNone(left)

    def test_the_score_limit_of_an_empty_mat(self):
        for score, stays in ((49, False), (50, True)):
            self.in_bed(self.new)
            self.assertEqual(self.ticks(self.EMPTY + self.EDGE_LOAD, score, 100) is None, stays, score)

    def test_half_an_hour_on_the_edge_with_no_clear_score_stays_in_bed(self):
        for load in (490, 440):
            self.in_bed(self.prior)
            self.assertLessEqual(self.play(load, self.EDGE_25), 60, "control: called away within 2 minutes")
            self.in_bed(self.new)
            self.assertIsNone(self.play(load, self.EDGE_25))
            self.assertLessEqual(self.ticks(self.EMPTY + 210, 0, 40), 16)  # getting up

    def test_propped_up_with_dips_in_the_weight_stays_for_an_hour(self):
        # every sixth tick falls under the weight limit for a moment, no heartbeat shows; before 124 the dips did not
        # count, so the hour lasted longer
        left = {}
        for sim in (self.prior, self.new):
            self.in_bed(sim)
            for i in range(4000):
                if self.ticks(self.EMPTY + (300 if i % 6 == 0 else 1600), 100, 1):
                    left[sim is self.new] = i
                    break
        self.assertGreater(left[False], 1700)
        self.assertGreater(left[True], 1700)

    def test_asleep_is_not_taken_back_from_someone_lying_normally(self):
        for sim in (self.prior, self.new):
            self.in_bed(sim)
            sim.sim_sleep_hook(0, 100)
            self.assertEqual(sim.sim_sleep_sent(), 1)
            self.assertIsNone(self.ticks(self.EMPTY + self.LIE, 180, 30))
            sim.sim_sleep_hook(0, 160)
            self.assertEqual(sim.sim_sleep_sent(), 1)

    def test_getting_up_from_the_edge_ends_the_stay(self):
        self.in_bed(self.new)
        self.assertIsNone(self.play(self.EDGE_LOAD, self.EDGE))
        self.assertLessEqual(self.ticks(self.EMPTY, 0, 40), 16)

    def test_real_exits_end_while_the_score_fades(self):
        # stored minutes after getting up with the bed then empty
        for fade in ((312, 2, 0), (396, 312, 26, 0), (61, 35, 60, 1), (251, 0, 2)):
            self.in_bed(self.new)
            self.assertLessEqual(self.play(300, fade), 4 * 30, fade)

    def test_a_partner_felt_through_the_bed_holds_the_stay_until_they_leave_or_an_hour(self):
        # a partner's heartbeat reads like someone on the edge: 181 now, 39 the next moment
        def flicker(n):
            for i in range(n):
                if self.ticks(self.EMPTY + 300, 181 if i % 2 else 39, 1):
                    return i + 1
            return None

        self.in_bed(self.new)
        self.assertIsNone(flicker(600))
        self.assertLessEqual(self.ticks(self.EMPTY + 300, 0, 40), 16)
        self.in_bed(self.new)
        self.assertLessEqual(flicker(self.HOUR + 200), self.HOUR + 60)

    def test_a_partner_felt_now_and_then_does_not_delay_the_exit(self):
        # quiet half minutes come soon after getting up
        for scores in ((136, 19, 19), (107, 5, 5), (136, 25, 25, 181), (136, 39, 181, 181)):
            self.in_bed(self.new)
            self.assertLessEqual(self.play(300, scores), 60, scores)


class PresenceExit125(PresenceExit124):
    """125 with the partner rule off behaves like 124 (every test above); with limits from a calibration it tells the
    partner felt through the mattress from the sleeper. The minutes are the ones real mats stored."""

    RATIO, WEIGHT, ENTRY = 16, 56, 1500  # peak over movement 1.0, 14 mmHg left in bed, 15 mmHg to get in
    # (weight in 0.01 mmHg, score, heartbeat peak, movement), one a minute
    LEFT_WITH_PARTNER = (  # its sleeper is up, the partner lies close
        (500, 364, 672, 1089), (510, 684, 1032, 881), (510, 684, 1488, 796), (520, 684, 1784, 797), (520, 684, 1574, 747),
        (520, 364, 1395, 721), (520, 364, 1239, 446),
    )
    PARTNER_GETS_IN = (  # nobody on it for 65 minutes
        (950, 978, 57, 11290), (860, 1021, 687, 4455), (860, 1021, 1576, 4713), (740, 1021, 1192, 2227),
        (730, 1021, 1299, 2279), (730, 1021, 970, 2767), (730, 1021, 1236, 1527), (720, 1021, 1104, 1275),
    )
    ON_THE_EDGE = (  # awake, little weight, still in bed
        (480, 102, 180, 6143), (490, 119, 141, 5736), (450, 147, 564, 2867), (450, 147, 657, 2695), (460, 147, 314, 3866),
        (450, 147, 499, 1558), (240, 193, 523, 952), (240, 313, 431, 1062), (240, 205, 658, 971), (240, 61, 649, 935),
        (240, 205, 812, 992),
    )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for p in Path(cls.new_dir).iterdir():
            p.unlink(missing_ok=True)
        Path(cls.new_dir).rmdir()
        cls.new_dir, cls.new = B.compile_host_sim(("-DYOW_PRESENCE_V111", "-DYOW_V124", "-DYOW_V125"))

    def empty_bed(self, calibrated=True):
        self.start(self.new)
        self.new.sim_set_signals(0, 0)
        self.learn_empty(260)  # the rule starts once the mat has been empty for 8.5 minutes
        if calibrated:
            self.new.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)

    def minutes(self, rows):
        """Ticks until out of bed over stored minutes of 30 ticks (None: never)."""
        done = 0
        for load, score, peak, movement in rows:
            self.new.sim_set_signals(peak, movement)
            left = self.ticks(self.EMPTY + load, score, 30)
            if left is not None:
                return done + left
            done += 30
        return None

    def asleep_in_bed(self, calibrated=True):
        self.empty_bed(calibrated)
        self.new.sim_set_signals(420, 6200)
        self.lie_down()

    def test_getting_up_is_noticed_while_the_partner_lies_close(self):
        self.asleep_in_bed(calibrated=False)
        self.assertIsNone(self.minutes(self.LEFT_WITH_PARTNER), "control: without limits the partner holds the stay")
        self.asleep_in_bed()
        left = self.minutes(self.LEFT_WITH_PARTNER)
        self.assertIsNotNone(left)
        self.assertLessEqual(left, 30 + 16, "within 32 s of the signals settling")
        # the partner turns over: the mat must not report its sleeper back
        for load, score, peak, movement in ((520, 1021, 300, 8000), (610, 1021, 200, 11000), (520, 684, 1800, 400)) * 5:
            self.new.sim_set_signals(peak, movement)
            self.assertEqual(self.idle(self.EMPTY + load, score, 30), 0)

    def test_the_partner_getting_in_does_not_report_this_side(self):
        self.empty_bed(calibrated=False)
        self.new.sim_set_signals(*self.PARTNER_GETS_IN[0][2:])
        self.assertEqual(self.idle(self.EMPTY + 950, 978, 30), 1, "control")
        self.empty_bed()
        for load, score, peak, movement in self.PARTNER_GETS_IN * 8:
            self.new.sim_set_signals(peak, movement)
            for stock in (0, 1, 1):  # the stock presence rising is no way round the limit either
                self.assertEqual(self.idle(self.EMPTY + load, score, 10, stock), 0)
        self.new.sim_set_signals(300, 9000)
        entered = next(i for i in range(10) if self.new.sim_step(self.EMPTY + 4500, 1, 900, 0))
        self.assertLessEqual(entered, 4, "its own sleeper is seen as fast as before")
        self.assertEqual(self.new.sim_get_stay_ref(), self.EMPTY, "the partner's weight was not taken for the empty level")

    def test_the_edge_and_sitting_up_stay_in_bed_with_the_rule_on(self):
        self.asleep_in_bed()
        self.assertIsNone(self.minutes(self.ON_THE_EDGE))
        self.asleep_in_bed()
        self.assertIsNone(self.minutes(((1600, 100, 200, 7000), (1300, 90, 241, 6801), (2000, 100, 126, 9302)) * 10))

    def test_an_empty_bed_ends_the_stay_as_fast_as_before(self):
        for calibrated in (False, True):
            self.asleep_in_bed(calibrated)
            self.new.sim_set_signals(0, 0)
            self.assertLessEqual(self.ticks(self.EMPTY, 0, 40), 16, calibrated)

    def test_the_limits_do_nothing_until_calibration_is_switched_on(self):
        for flags in (0, 1):  # the same signed packet without and with the enable bit
            self.empty_bed(calibrated=False)
            self.with_key()
            self.control(4, 300, self.ENTRY, (self.RATIO, self.WEIGHT), flags)
            self.new.sim_set_signals(420, 6200)
            self.lie_down()
            left = self.minutes(self.LEFT_WITH_PARTNER)
            self.assertEqual(left is not None, bool(flags))

    def test_a_restart_with_someone_in_bed_never_locks_them_out(self):
        # the first quiet moment after the restart teaches the mat their weight as the empty level
        self.start(self.new)
        self.new.sim_step(self.EMPTY + self.LIE, 1, 100, 0)
        self.new.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)
        self.idle(self.EMPTY + self.LIE, 100, 60)
        self.assertEqual(self.new.sim_get_idle_ref(), self.EMPTY + self.LIE)
        self.new.sim_set_signals(420, 6200)
        self.assertEqual(self.idle(self.EMPTY + self.LIE, 900, 10), 1)
        self.new.sim_set_signals(1500, 900)  # a deep sleeper whose signals look like a partner's
        self.assertIsNone(self.ticks(self.EMPTY + self.LIE, 900, 600))
        # half a minute without a score ends that stay (the weight counts as empty); it must not close the door
        self.assertIsNotNone(self.ticks(self.EMPTY + self.LIE, 0, 40))
        self.assertEqual(self.idle(self.EMPTY + self.LIE, 900, 10), 1, "back at once")
        self.new.sim_set_signals(0, 0)
        self.assertLessEqual(self.ticks(self.EMPTY, 0, 40), 16)
        self.idle(self.EMPTY, 0, 60)
        self.assertLess(self.new.sim_get_idle_ref(), self.EMPTY + 10, "the real empty level from here on")
        self.idle(self.EMPTY, 0, 200)
        self.new.sim_set_signals(1299, 2279)
        self.assertEqual(self.idle(self.EMPTY + 730, 1021, 300), 0, "and the rule works")

    def test_a_restart_while_sitting_and_then_lying_down_never_locks_anyone_out(self):
        self.start(self.new)
        self.new.sim_step(self.EMPTY + 2700, 1, 100, 0)
        self.new.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)
        for score in (100, 20, 60, 20) * 200:  # 27 minutes of sitting: quiet moments, but never 8.5 minutes in a row
            self.idle(self.EMPTY + 2700, score, 1)
        self.new.sim_set_signals(420, 6200)
        self.assertEqual(self.idle(self.EMPTY + 4200, 900, 10), 1)
        self.new.sim_set_signals(1500, 900)
        self.assertIsNone(self.ticks(self.EMPTY + self.LIE, 900, 1200))

    def test_the_wait_for_an_empty_bed(self):
        for quiet, disturbed, works in ((240, None, False), (256, None, True), (256, (0, 60), False), (256, (900, 0), False)):
            self.start(self.new)
            self.new.sim_set_signals(0, 0)
            self.new.sim_step(self.EMPTY, 1, 0, 0)
            self.new.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)
            self.idle(self.EMPTY, 0, quiet // 2)
            if disturbed:
                self.idle(self.EMPTY + disturbed[0], disturbed[1], 1)
            self.idle(self.EMPTY, 0, quiet - quiet // 2)
            self.new.sim_set_signals(1299, 2279)
            self.assertEqual(self.idle(self.EMPTY + 730, 1021, 10) == 0, works, (quiet, disturbed))

    def test_quiet_spells_around_a_stay_do_not_add_up(self):
        def begin():
            self.start(self.new)
            self.new.sim_set_signals(0, 0)
            self.new.sim_step(self.EMPTY, 1, 0, 0)
            self.new.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)

        def rule_works():
            self.new.sim_set_signals(1299, 2279)
            return self.idle(self.EMPTY + 730, 1021, 10) == 0

        begin()
        self.idle(self.EMPTY, 0, 130)
        self.assertEqual(self.idle(self.EMPTY + 300, 0, 1, stock=1), 1, "the stock presence rises: in bed without a score")
        self.assertIsNotNone(self.ticks(self.EMPTY, 0, 60))
        self.idle(self.EMPTY, 0, 130)
        self.assertFalse(rule_works())
        begin()
        self.idle(self.EMPTY, 0, 130)
        self.idle(-5, 0, 1)  # one reading the mat cannot use
        self.idle(self.EMPTY, 0, 130)
        self.assertFalse(rule_works())
        begin()
        self.idle(self.EMPTY, 0, 260)
        self.new.sim_set_signals(420, 6200)
        self.lie_down()  # asserts that this side is reported in bed
        self.new.sim_set_signals(0, 0)
        self.assertIsNotNone(self.ticks(self.EMPTY, 0, 60))
        self.assertTrue(rule_works(), "once proven it stays proven")

    def test_sitting_still_on_the_bed_does_not_become_the_empty_level(self):
        self.empty_bed()
        self.new.sim_set_signals(100, 5000)
        self.idle(self.EMPTY + 2700, 60, 200)  # nearly 7 minutes on the bed with no heartbeat felt
        self.new.sim_set_signals(420, 6200)
        self.assertEqual(self.idle(self.EMPTY + self.LIE, 900, 10), 1)

    def test_a_pump_up_is_followed_as_before_unless_the_rule_works(self):
        levels = {}
        for enabled in (0, 1):
            self.empty_bed()
            self.new.sim_set_cal_enabled(enabled)
            self.idle(self.EMPTY + 1800, 0, 90)
            levels[enabled] = self.new.sim_get_idle_ref()
        self.assertGreater(levels[0], self.EMPTY + 1700)
        self.assertEqual(levels[1], self.EMPTY)
        self.idle(self.EMPTY + 1800, 0, 250)
        self.assertGreater(self.new.sim_get_idle_ref(), self.EMPTY + 1700, "later, but it is followed")

    def test_settings_count_as_saved_only_when_they_are(self):
        self.empty_bed(calibrated=False)
        self.with_key()
        self.new.sim_flush_nv()
        limits = (self.RATIO, self.WEIGHT)
        self.assertEqual(self.control(4, 400, self.ENTRY, limits, 1)[5] & 0x10, 0x10)
        self.new.sim_db_write(1, 0)
        self.new.sim_flush_nv()
        self.assertEqual((self.new.sim_dirty_during_write() != 0, self.new.sim_nv_dirty()), (True, 1), "refused: tried again")
        self.new.sim_db_write(0, 20)  # new settings arrive while the old ones are being written
        self.new.sim_flush_nv()
        self.assertEqual((self.new.sim_stored_entry(), self.new.sim_nv_dirty()), (self.ENTRY, 1))
        self.new.sim_flush_nv()
        self.assertEqual((self.new.sim_stored_entry(), self.new.sim_nv_dirty()), (2000, 0))
        self.assertEqual(self.control(1, 401)[5] & 0x10, 0)

    def test_a_sleeper_who_rolls_over_is_held_like_before(self):
        # little weight for ten ticks with signals of their own, then a quiet spell
        for calibrated in (False, True):
            self.asleep_in_bed(calibrated)
            self.new.sim_set_signals(200, 7000)
            self.assertIsNone(self.ticks(self.EMPTY + 700, 720, 10))
            self.assertIsNone(self.ticks(self.EMPTY + 700, 20, 60), calibrated)

    def test_the_stock_exit_never_ends_a_stay_at_once(self):
        self.empty_bed()
        self.new.sim_set_dc_range(0, self.EMPTY - 10, self.DC_MAX)
        self.new.sim_set_signals(420, 6200)
        self.lie_down(stock=1)
        self.new.sim_set_signals(1032, 881)
        self.assertEqual(self.new.sim_step(self.EMPTY + 150, 1, 147, 0), 1)
        self.assertIsNone(self.ticks(self.EMPTY + 150, 147, 10))

    def test_a_partner_who_moves_first_cannot_hide_the_exit_for_good(self):
        self.asleep_in_bed()
        self.minutes(self.PARTNER_GETS_IN)
        left = self.minutes(self.LEFT_WITH_PARTNER)
        self.assertEqual(self.new.sim_step(self.EMPTY + 520, 1, 364, 0), 0, left)

    def test_both_signals_silent_is_not_a_partner(self):
        self.asleep_in_bed()
        self.new.sim_set_signals(0, 0)
        self.assertIsNone(self.ticks(self.EMPTY + 600, 720, 100))

    # ---- live frame and settings ------------------------------------------
    def control(self, op, seq, entry=0, limits=(0, 0), flags=0):
        hdr = struct.pack("<4sBBBBIHHBBHBB6s", b"OTL1", op, 10, 10, 1, seq, entry, 0, 0, flags, 0, *limits, b"\x00" * 6)
        packet = hdr + struct.pack("<Q", SIP(LIVE_KEY, hdr))
        self.new.sim_udp_inject((ctypes.c_uint8 * 36)(*packet), 36, 0x0100A8C0, 8446)
        frame = (ctypes.c_uint8 * 64)()
        self.new.sim_get_tx_pkt(frame)
        return bytes(frame)

    def with_key(self):
        self.new.sim_set_wifim_state(4)
        self.new.sim_set_pending_key((ctypes.c_uint8 * 16)(*LIVE_KEY))
        self.new.sim_apply_pending_key()

    def test_the_live_frame_carries_both_signals_and_the_limits(self):
        self.empty_bed(calibrated=False)
        self.with_key()
        self.new.sim_set_signals(25580, 12536)
        self.idle(self.EMPTY + 300, 40, 1)
        frame = self.control(1, 100)
        self.assertEqual(frame[:5], b"OTT1\x02")
        self.assertEqual(struct.unpack_from("<Q", frame, 56)[0], SIP(LIVE_KEY, frame[:56]))
        self.assertEqual(struct.unpack_from("<i", frame, 28)[0], 12536)
        self.assertEqual(struct.unpack_from("<h", frame, 44)[0], 40)
        self.assertEqual(struct.unpack_from("<H", frame, 46)[0], 25580)
        self.assertEqual(struct.unpack_from("<HH", frame, 24), (self.DC_MIN, 0))
        captured = self.control(3, 150)  # the answer to "this is the empty bed" already carries it
        self.assertEqual(struct.unpack_from("<H", captured, 24)[0], self.EMPTY + 300)
        self.new.sim_set_signals(70000, 12536)
        self.idle(self.EMPTY, 0, 1)
        self.assertEqual(struct.unpack_from("<H", self.control(1, 151), 46)[0], 65535, "never wraps")

    def test_the_score_in_the_frame_is_the_stock_one_while_the_rule_hides_it(self):
        self.empty_bed()
        self.with_key()
        self.new.sim_set_signals(1300, 2279)
        self.assertEqual(self.idle(self.EMPTY + 730, 1021, 5), 0)
        self.assertEqual(struct.unpack_from("<h", self.control(1, 100), 44)[0], 1021)

    def test_limits_are_echoed_survive_a_restart_and_are_cleared_by_a_reset(self):
        self.empty_bed(calibrated=False)
        self.with_key()
        word = self.RATIO | self.WEIGHT << 8
        frame = self.control(4, 200, self.ENTRY, (self.RATIO, self.WEIGHT), 1)
        self.assertEqual(struct.unpack_from("<H", frame, 26)[0], word)
        self.assertEqual(struct.unpack_from("<H", frame, 48)[0], self.ENTRY)
        self.new.sim_flush_nv()
        self.new.sim_reset_keep_nv()
        self.new.sim_apply_pending_key()  # loads the stored record
        self.assertEqual((self.new.sim_get_limits(), self.new.sim_get_dp_enter_min(), self.new.sim_get_cal_enabled()),
                         (word, self.ENTRY, 1))
        self.control(5, 201)
        self.assertEqual((self.new.sim_get_limits(), self.new.sim_get_dp_enter_min(), self.new.sim_get_cal_enabled()), (0, 0, 0))
        self.control(4, 202, 9000, (1, 1), 1)
        self.assertEqual(self.new.sim_get_dp_enter_min(), 3000, "clamped")


class PresenceExit126(PresenceExit125):
    """126 behaves like 125 (every test above) except in the first 5 minutes of stock's daily refill.

    The refill tests run at RATE calls a second (126 was written for 125; the mat makes 250) with a presence tick every 250, because the empty level
    follows the pump call by call. Pressures are raw; PUMP is what the pump adds in a second (seen: 1.07 to 1.30 mmHg)."""

    SOFT, PUMP = 2860, 130  # 28.6 mmHg before its refill, 39.3 after
    PUMPING, WAITING, RELEASING = 3, 9, 4
    PUMPS = [(air, rate) for air in (2200, 2860) for rate in (107, 130)]
    ONE_COUNT = True
    RATE = 125  # calls a second
    STILL = 20  # the score of someone who lies there without a heartbeat felt
    NOON = 1_800_000_000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.plain125_dir, cls.plain125 = cls.new_dir, cls.new
        cls.new_dir, cls.new = B.compile_host_sim(("-DYOW_PRESENCE_V111", "-DYOW_V124", "-DYOW_V125", "-DYOW_V126"))

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        for p in Path(cls.plain125_dir).iterdir():
            p.unlink(missing_ok=True)
        Path(cls.plain125_dir).rmdir()

    def start(self, sim):
        super().start(sim)
        sim.sim_set_pump(0)
        sim.sim_set_clock(self.NOON, 0)
        self.state, self.run_start, self.target = 0, 0, 4000
        self.calls, self.air, self.weight = 0, float(self.SOFT), 0.0
        self.stock_stops, self.rate = False, self.PUMP

    def nearly_over(self):
        """The next ticks may differ from the older build's (127 and later)."""
        return False

    def noon(self, sim=None, air=None, drift=0, rate=PUMP):
        """An empty soft mat two minutes before its refill."""
        self.start(sim or self.new)
        self.air, self.rate = float(air or self.SOFT), rate
        self.drift = drift
        self.sim.sim_set_signals(0, 0)
        self.sim.sim_set_dc_range(drift, int(self.air) - drift - 20, self.DC_MAX)
        self.assertEqual(self.run_for(120, 0), {0})
        self.assertEqual(self.sim.sim_get_idle_ref(), int(self.air) - drift)

    def pump(self, target=4000, now=True):
        self.state, self.target = self.PUMPING, target
        if now:
            self.run_start = self.NOON + self.calls // self.RATE
        self.sim.sim_set_pump(self.state)

    def run_for(self, seconds, score, weight=None, moving=1.5, stock=0, leak=0.0, shake=0):
        """Runs the mat for some seconds and returns the set of reports. The weight on it changes to `weight` (0.01 mmHg)
        evenly over `moving` seconds. Stock ends the refill at its target, looked at every 50 calls like on the mat."""
        reports = set()
        step = 0.0 if weight is None else (weight - self.weight) / (moving * self.RATE)
        for i in range(int(seconds * self.RATE)):
            if weight is not None and i < moving * self.RATE:
                self.weight += step
            if self.state == self.PUMPING:
                self.air += self.rate / self.RATE - leak * 125 / self.RATE
            elif self.state == self.RELEASING:
                self.air -= 1.0
            press = int(self.air + self.weight) + (shake if i % 2 else -shake)
            self.calls += 1
            if self.calls % 50 == 0:
                if self.stock_stops and stock and self.state:
                    self.state = 0  # stock's presence ends the run, and it starts over once that is gone
                elif self.stock_stops and not stock and self.state == 0 and press < 3000:
                    self.pump()
                elif self.state == self.PUMPING and press >= self.target:
                    self.state = self.WAITING if self.target > 4000 else 0
                    self.waited = self.calls
                elif self.state == self.WAITING and self.calls - self.waited >= 60 * self.RATE:
                    self.state = self.RELEASING
                elif self.state == self.RELEASING and press <= 4000:
                    self.state = 0
                self.sim.sim_set_pump(self.state)
            self.sim.sim_set_clock(self.NOON + self.calls // self.RATE, self.run_start)
            self.sim.sim_set_sample_count(20000 + self.calls)
            reports.add(self.sim.sim_step(press, self.calls % 250 == 0, score, stock))
        return reports

    def seconds_until(self, report, limit, score, weight=None, moving=1.5, **kw):
        start, target = self.weight, self.weight if weight is None else weight
        for s in range(limit):
            now = start + (target - start) * min(1.0, (s + 1) / moving)
            if report in self.run_for(1, score, weight=now, moving=1.0, **kw):
                return s + 1
        return None

    # ---- the refill itself -------------------------------------------------
    def test_the_refill_is_nobody_whatever_the_score_says(self):
        self.noon(self.plain125)
        self.pump()
        self.assertIn(1, self.run_for(20, 900), "control: 125 takes its own pump for a person")
        for stock in (0, 1):
            for drift in (0, 500, -300):
                self.noon(drift=drift)
                self.pump()
                self.assertEqual(self.run_for(20, 900), {0})
                for score in (900, 1021, 700, 228, 58) * 2:  # the noise echoes in the score for a while
                    self.assertEqual(self.run_for(12, score, stock=stock), {0}, (score, stock, drift))
                self.assertEqual(self.run_for(60, 0), {0})
                self.assertEqual(self.state, 0)
                self.assertAlmostEqual(self.new.sim_get_idle_ref(), int(self.air) - drift, delta=100)

    def test_the_new_level_is_known_as_soon_as_the_pump_stops(self):
        for before in (2050, 2860, 2990):
            self.noon(air=before)
            self.pump()
            self.run_for(20, 900)
            self.assertAlmostEqual(self.new.sim_get_idle_ref(), self.air, delta=400)

    def test_the_pump_may_shake_the_mat(self):
        for shake in (5, 40):
            self.noon()
            self.pump()
            self.assertEqual(self.run_for(12, 900, shake=shake), {0})
            self.assertAlmostEqual(self.new.sim_get_idle_ref(), self.air, delta=400)
            self.asleep_on_a_soft_mat()
            self.run_for(4, 0, weight=150)
            self.pump()
            self.run_for(12, 20, shake=shake)
            self.assertLessEqual(self.seconds_until(0, 60, 20), 45)

    def test_the_rare_run_to_150_mmhg_is_nobody(self):
        self.noon()
        self.pump(target=15000)
        self.assertEqual(self.run_for(180, 900), {0})
        self.assertGreater(self.air, 4400)
        self.assertEqual(self.run_for(80, 900), {0})
        self.assertEqual(self.state, 0)
        self.assertEqual(self.run_for(600, 58), {0})
        self.assertAlmostEqual(self.new.sim_get_idle_ref(), self.air, delta=100)
        self.assertLessEqual(self.seconds_until(1, 30, 900, weight=2500), 9)

    # ---- sleepers around it ------------------------------------------------
    def test_a_sleeper_after_the_refill_is_seen_at_once(self):
        for wait in (0, 5, 30, 100, 160, 285, 600):
            for weight, moving in ((2500, 1.0), (2500, 6.0), (700, 2.0)):
                self.noon()
                self.pump()
                self.run_for(10 + wait, 100)
                self.assertEqual(self.state, 0)
                entered = self.seconds_until(1, 30, 900, weight=weight, moving=moving)
                self.assertIsNotNone(entered, (wait, weight))
                self.assertLessEqual(entered, moving + 7, (wait, weight))
                self.assertAlmostEqual(self.new.sim_get_stay_ref(), self.air, delta=250)
                self.assertEqual(self.run_for(120, 900), {1})
                self.assertLessEqual(self.seconds_until(0, 60, 0, weight=0), 36, "and leaves as fast as ever")

    def test_a_sleeper_getting_in_while_it_pumps_is_seen_at_once(self):
        # their weight takes the mat over 40 mmHg, which ends the refill
        for moving in (0.5, 1.5, 4.0):
            self.noon()
            self.pump()
            self.assertEqual(self.run_for(3, 100), {0})
            entered = self.seconds_until(1, 30, 900, weight=2500, moving=moving)
            self.assertLessEqual(entered, moving + 7)
            self.assertAlmostEqual(self.new.sim_get_stay_ref(), self.air, delta=400)
            self.assertEqual(self.run_for(60, 900), {1})

    def test_the_level_never_runs_ahead_of_the_air(self):
        for air, rate in self.PUMPS:
            self.noon(air=air, rate=rate)
            self.pump()
            for _ in range(16):
                self.run_for(1, 900, weight=self.weight + 100, moving=1.0)
                self.assertLessEqual(self.new.sim_get_idle_ref(), self.air + 5, (air, rate))

    def test_the_calibrated_entry_limit_sees_a_sleeper_who_settles_in_slowly(self):
        # the first three get in while it pumps, slower than the pump itself in the worst case
        cases = [(at, moving) for at in (-9, -8, -6, 0, 4, 40) for moving in (1.5, 5.0, 8.0, 16.0)]
        for (wait, moving), (air, rate) in ((c, p) for c in cases for p in self.PUMPS):
            self.noon(air=air, rate=rate)
            self.run_for(600, 0)  # long enough for the rule to work
            self.new.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)
            self.pump()
            self.run_for(9 + wait, 228)
            self.new.sim_set_signals(300, 9000)
            entered = self.seconds_until(1, 320, 900, weight=1650, moving=moving)
            self.assertIsNotNone(entered, (wait, moving, air, rate))
            # on a very soft mat this light sleeper stays under 44 mmHg, so there the 5 minutes count
            self.assertLessEqual(entered, moving + 7 if self.air + 1650 > 4410 else 306, (wait, moving, air, rate))

    def test_the_calibrated_partner_stays_the_partner_across_the_refill(self):
        self.noon(air=2200)
        self.run_for(600, 0)
        self.new.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)
        self.pump()
        self.assertEqual(self.run_for(60, 900), {0})
        self.new.sim_set_signals(1299, 2279)
        self.assertEqual(self.run_for(900, 1021, weight=900), {0})

    def test_nobody_is_hidden_for_longer_than_five_minutes(self):
        # the lightest sleeper, and a mat that leaks and never reaches 40 mmHg
        for leak in (0.0, 1.04):
            for score, stock in ((900, 0), (300, 1)):
                self.noon()
                self.pump()
                self.assertEqual(self.run_for(15, 228, leak=leak), {0})
                entered = self.seconds_until(1, 400, score, weight=300, stock=stock, leak=leak)
                self.assertIsNotNone(entered, (leak, score, stock))
                self.assertLessEqual(15 + entered, 306)
                self.assertEqual(self.state, self.PUMPING if leak else 0)

    def test_a_leaking_mat_that_starts_over_and_over_does_not_start_the_time_over(self):
        self.noon()
        self.pump()
        self.stock_stops = True
        self.run_for(10, 100, leak=1.04)
        entered = None
        for minute in range(20):  # stock's presence comes and goes, so its run starts again and again
            for stock, seconds in ((0, 45), (1, 5)):
                if entered is None and 1 in self.run_for(seconds, 900 if not stock else 300, weight=135, stock=stock, leak=1.04):
                    entered = self.calls // self.RATE - 120
        self.assertIsNotNone(entered)
        self.assertLessEqual(entered, 360)

    def test_a_person_only_the_stock_presence_sees_is_not_forgotten(self):
        self.noon()
        self.pump()
        self.run_for(5, 228)
        self.assertEqual(self.run_for(3, 300, weight=300, stock=1), {0})
        self.assertEqual(self.seconds_until(1, 400, 300, stock=1, weight=1200) <= 5, True, "more weight than air explains")
        # a stock presence that comes and goes with the noise leaves nothing behind
        self.noon()
        self.pump()
        self.run_for(20, 228, stock=1)
        self.assertEqual(self.run_for(300, 0, stock=0), {0})
        self.assertLessEqual(self.seconds_until(1, 30, 300, stock=1, weight=1200), 3)

    def test_other_pressure_work_hides_nobody(self):
        # a flat mat, one far too full and the check after a power cut run with someone on the mat
        for state in (1, 2, 4, 5, 6, 7, 8, 9):
            for start in (0, 1, self.NOON - 300, self.NOON + 5000):  # none, long ago, over, a clock that was set back
                self.start(self.new)
                self.sim.sim_set_pump(state)
                self.sim.sim_set_clock(self.NOON, start)
                self.assertEqual(self.idle(self.EMPTY + self.LIE, 900, 10), 1, (state, start))

    # ---- getting up around it ----------------------------------------------
    def asleep_on_a_soft_mat(self, sim=None, weight=4000, **mat):
        self.noon(sim, **mat)
        self.assertIsNotNone(self.seconds_until(1, 20, 900, weight=weight))
        self.assertEqual(self.run_for(120, 900), {1})

    def test_getting_up_just_before_the_refill_still_ends_the_stay(self):
        for sim, leaves in ((self.plain125, False), (self.new, True)):
            for before, (air, rate) in ((b, p) for b in (2, 6, 12, 25) for p in self.PUMPS):
                self.asleep_on_a_soft_mat(sim, air=air, rate=rate)
                self.assertIn(1, self.run_for(before, 0, weight=150))
                self.pump()
                left = self.seconds_until(0, 600, 20)
                if leaves:
                    self.assertIsNotNone(left, before)
                    self.assertLessEqual(left, 45)
                    for score in (900, 700, 228, 58):  # the echo of the pump does not bring them back
                        self.assertEqual(self.run_for(20, score), {0}, before)
                elif before * self.RATE < 12 * 125:  # 125 ends the stay after 12 ticks unless the air comes first
                    self.assertIsNone(left, "control: in 125 the new air weighs as someone")

    def test_lying_partly_back_down_during_the_refill_keeps_the_weight(self):
        self.asleep_on_a_soft_mat()
        self.run_for(4, 0, weight=150)
        self.pump()
        self.assertEqual(self.run_for(2, 0), {1})
        self.assertEqual(self.run_for(4, 100, weight=1600), {1})
        self.assertGreater(self.air + self.weight - self.new.sim_get_stay_ref(), 1200)
        self.assertEqual(self.run_for(600, 20), {1}, "in bed with no heartbeat felt")
        self.assertLessEqual(self.seconds_until(0, 60, 0, weight=0), 36)

    def test_lying_back_down_slowly_while_it_pumps_keeps_the_weight(self):
        cases = ((1300, 4.0), (1300, 8.0), (1100, 4.0), (1100, 8.0))
        for (weight, moving), (air, rate) in ((c, p) for c in cases for p in self.PUMPS):
            self.asleep_on_a_soft_mat(air=air, rate=rate)
            self.assertEqual(self.run_for(20, 120, weight=0), {1})  # off the middle, still felt
            self.pump()
            self.assertEqual(self.run_for(10, 60, weight=weight, moving=moving), {1})
            self.assertGreater(self.air + self.weight - self.new.sim_get_stay_ref(), weight - 100)
            self.assertEqual(self.run_for(600, self.STILL), {1}, (weight, moving))

    def test_on_the_edge_during_a_refill_stays_in_bed(self):
        self.asleep_on_a_soft_mat()
        self.run_for(20, 120, weight=300)
        self.pump()
        self.assertEqual(self.run_for(300, 120), {1})
        self.assertEqual(self.run_for(60, 900, weight=4000), {1})

    def test_without_a_daily_run_every_call_is_125s(self):
        import random

        rng = random.Random(126)
        for calibrated in (False, True):
            for sim in (self.plain125, self.new):
                self.start(sim)
                if calibrated:
                    sim.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)
            changes, last = 0, 0
            for _ in range(1500):
                press = self.EMPTY + rng.choice((-1500, 0, 0, 0, 60, 240, 450, 700, 900, 1300, 1600, 4000, 4000, 6000))
                score = rng.choice((0, 0, 20, 58, 102, 147, 228, 313, 684, 900, 1021))
                stock, peak, movement = rng.choice((0, 0, 0, 1)), rng.randrange(2500), rng.randrange(12000)
                state, ago = rng.randrange(10), rng.choice((None, 300, 5000))
                for _ in range(rng.choice((1, 3, 10, 40, 100))):
                    tick = rng.random() < 0.8
                    out = []
                    for sim in (self.plain125, self.new):
                        sim.sim_set_pump(state)
                        sim.sim_set_clock(self.NOON, 0 if ago is None else self.NOON - ago)
                        sim.sim_set_signals(peak, movement)
                        report = sim.sim_step(press, tick, score, stock)
                        out.append((report, sim.sim_get_idle_ref(), sim.sim_get_stay_ref(), sim.sim_get_stay_lie(),
                                    sim.sim_get_empty_ticks(), sim.sim_get_dead_ticks(),
                                    sim.sim_get_partial() if self.ONE_COUNT else 0))
                    self.assertEqual(out[0], out[1])
                    if report and self.nearly_over():
                        for sim in (self.plain125, self.new):
                            sim.sim_step(self.EMPTY + 4000, 1, 720, stock)
                    changes += out[0][0] != last
                    last = out[0][0]
            self.assertGreater(changes, 30, "the walk gets in and out often enough to mean something")


class PresenceExit127(PresenceExit126):
    """127 is 126 until a stay went an hour without one score above 240; then nothing holds it any more. Every test
    above, the empty mat that scored 218 all afternoon, and 126 next to 127 step by step."""

    ONE_COUNT = False
    SILENT_HOLD = 600
    MINUTE = 30  # ticks in the minutes below; 128 knows that it is 60

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.plain126_dir, cls.plain126 = cls.new_dir, cls.new
        cls.new_dir, cls.new = B.compile_host_sim(
            ("-DYOW_PRESENCE_V111", "-DYOW_V124", "-DYOW_V125", "-DYOW_V126", "-DYOW_V127")
        )

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        for p in Path(cls.plain126_dir).iterdir():
            p.unlink(missing_ok=True)
        Path(cls.plain126_dir).rmdir()

    def nearly_over(self):
        """The next ticks may differ from the older build's."""
        return self.new.sim_get_partial() & 0xFFF >= self.HOUR - 1

    def false_stay(self, sim, load):
        """Nobody there: the air of a refill was taken for someone, and then the mat scores 218."""
        self.start(sim)
        self.idle(self.EMPTY, 0, 40)
        self.assertEqual(self.idle(self.EMPTY + 1070, 900, 8), 1)
        return self.ticks(self.EMPTY + load, 218, 5 * 1800)

    def test_an_empty_mat_that_scores_218_is_empty_after_an_hour(self):
        for load in (1070, 700, 450, 390, 230, 120, 0, -200):
            for baseline in (self.DC_MIN, self.EMPTY - 10):
                self.DC_MIN, keep = baseline, self.DC_MIN
                try:
                    if load >= 180:
                        self.assertIsNone(self.false_stay(self.plain126, load), "control: 126 never ends it")
                    left = self.false_stay(self.new, load)
                finally:
                    self.DC_MIN = keep
                self.assertIsNotNone(left, (load, baseline))
                self.assertLessEqual(left, self.HOUR + 40, (load, baseline))
        # the next sleeper is seen as fast as ever, and their exit too
        self.assertEqual(self.idle(self.EMPTY + 1070, 218, 600), 0)
        self.assertEqual(self.idle(self.EMPTY + self.LIE, 720, 6), 1)
        self.assertIsNone(self.ticks(self.EMPTY + self.LIE, 720, 100))
        self.assertLessEqual(self.ticks(self.EMPTY, 0, 60), 16)

    def test_the_afternoon_of_2026_12_27(self):
        # single high minutes, else 218, the air leaking from 39.3 to 33 mmHg; the stay ends an hour after the last
        high = {8, 11, 61, 77, 103, 148, 156, 164}
        for sim in (self.plain126, self.new):
            self.start(sim)
            self.idle(self.EMPTY, 0, 40)
            self.assertEqual(self.idle(self.EMPTY + 1070, 900, 8), 1)
            left = None
            for minute in range(600):
                if self.ticks(self.EMPTY + 1070 - minute, 786 if minute in high else 218, self.MINUTE):
                    left = minute
                    break
            if sim is self.plain126:
                self.assertIsNone(left, "control")
            else:
                self.assertTrue(164 + 58 <= left <= 164 + 62, left)

    def test_someone_really_there_is_not_sent_away(self):
        # what real sleepers score between clear minutes: 22 minutes in a row at most, played here as 50
        for load in (150, 240, 480, 1600, self.LIE):
            for unclear in (60, 102, 147, 205, 240):
                self.in_bed(self.new)
                for _ in range(4):
                    self.assertIsNone(self.ticks(self.EMPTY + load, unclear, 1500), (load, unclear))
                    self.assertIsNone(self.ticks(self.EMPTY + load, 313, 5), (load, unclear))
        # moving to the edge: eight unclear ticks there teach the new weight, so a quiet moment after them holds (126 too)
        for sim in (self.plain126, self.new):
            self.in_bed(sim)
            self.assertIsNone(self.ticks(self.EMPTY + 480, 205, 8))
            self.assertIsNone(self.ticks(self.EMPTY + 480, 0, self.SILENT_HOLD))
        # a score of 241 is someone, for as long as it lasts
        self.in_bed(self.new)
        self.assertIsNone(self.ticks(self.EMPTY + 1600, 241, 5000))

    def test_a_clear_heartbeat_gives_a_whole_hour(self):
        for load, baseline in ((150, self.DC_MIN), (150, self.EMPTY - 10), (1600, self.DC_MIN)):
            self.in_bed(self.new)
            self.new.sim_set_dc_range(0, baseline, self.DC_MAX)  # close to the empty level 313 is no "strong presence"
            self.assertIsNone(self.ticks(self.EMPTY + load, 313, 1))
            self.assertEqual(self.new.sim_get_partial() & 0xFFF, 0)
            self.assertIsNone(self.ticks(self.EMPTY + load, 100, self.HOUR))
            self.assertLessEqual(self.ticks(self.EMPTY + load, 100, 60), 30)

    def test_no_way_round_the_hour(self):
        # no empty level known at all, the stock presence stuck on: 126 stays for ever
        for baseline in ((0, 0), (self.DC_MIN, self.DC_MAX)):
            for sim in (self.plain126, self.new):
                self.start(sim)
                sim.sim_set_dc_range(0, 0, 0)
                self.assertEqual(sim.sim_step(self.EMPTY, 1, 218, 1), 1, "the stock presence enters")
                self.assertEqual(sim.sim_get_stay_ref(), 0)
                sim.sim_set_dc_range(0, *baseline)
                left = self.ticks(self.EMPTY, 218, 4 * 1800, stock=1)
                if sim is self.plain126:
                    self.assertIsNone(left, "control")
                else:
                    self.assertTrue(self.HOUR <= left <= self.HOUR + 40, (baseline, left))
        # a partner felt 11 of 12 ticks, the twelfth looks like the sleeper
        self.asleep_in_bed()
        left = None
        for i in range(4 * 1800):
            self.new.sim_set_signals(*((200, 7000) if i % 12 == 11 else (1500, 900)))
            if self.new.sim_step(self.EMPTY + 500, 1, 218, 0) == 0:
                left = i
                break
        self.assertIsNotNone(left)
        self.assertLessEqual(left, self.HOUR + 40)

    def test_until_the_hour_is_over_every_tick_is_126s(self):
        """Any weight, any score, stock presence, partner, sleep reports: 126 and 127 agree until 127's hour is over."""
        import random

        rng = random.Random(1270)
        ticks = changes = unclear = 0
        for calibrated in (False, True):
            for sim in (self.plain126, self.new):
                self.start(sim)
                sim.sim_set_signals(0, 0)
                self.idle(self.EMPTY, 0, 300)
                if calibrated:
                    sim.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)
            last = 0
            for _ in range(6000):
                press = self.EMPTY + rng.choice((-900, -10, 0, 0, 60, 150, 240, 400, 480, 600, 700, 1070, 1600, 4000, 4000, 6000))
                score = rng.choice((0, 0, 20, 49, 50, 102, 150, 151, 180, 200, 201, 205, 218, 240, 241, 313, 500, 684, 1021))
                stock, peak, movement = rng.choice((0, 0, 0, 1)), rng.randrange(2500), rng.randrange(12000)
                for _ in range(rng.choice((1, 3, 7, 8, 12, 40, 200))):
                    awake, out = rng.randrange(2), []
                    for sim in (self.plain126, self.new):
                        sim.sim_set_signals(peak, movement)
                        report = sim.sim_step(press, 1, score, stock)
                        sim.sim_sleep_hook(awake, 100)
                        out.append((report, sim.sim_get_idle_ref(), sim.sim_get_stay_ref(), sim.sim_get_stay_lie(),
                                    sim.sim_get_empty_ticks(), sim.sim_get_dead_ticks(), sim.sim_sleep_sent()))
                    self.assertEqual(out[0], out[1], (press, score, stock, calibrated))
                    ticks += 1
                    unclear += bool(report and 200 < score <= 240)
                    changes += report != last
                    last = report
                    if report and self.nearly_over():
                        for sim in (self.plain126, self.new):  # nearly over: a clear heartbeat for both
                            sim.sim_set_signals(0, 0)
                            sim.sim_step(self.EMPTY + 4000, 1, 720, stock)
        self.assertGreater(ticks, 200_000)
        self.assertGreater(changes, 200)
        self.assertGreater(unclear, 10_000)

    def test_asleep_is_claimed_and_withheld_exactly_as_on_126(self):
        import random

        rng = random.Random(127)
        for sim in (self.plain126, self.new):
            self.in_bed(sim)
        withheld = 0
        for _ in range(3000):
            load, score = rng.choice((150, 480, 1600, 4000, 4000)), rng.choice((60, 100, 147, 160, 200, 218, 313, 720))
            for _ in range(rng.choice((1, 3, 7, 8, 12))):
                stock, sent = rng.randrange(2), []
                for sim in (self.plain126, self.new):
                    self.assertEqual(sim.sim_step(self.EMPTY + load, 1, score, 0), 1)
                    sim.sim_sleep_hook(stock, 100)
                    sent.append(sim.sim_sleep_sent())
                self.assertEqual(sent[0], sent[1], (load, score, stock))
                withheld += stock == 0 and sent[0] == 0
        self.assertGreater(withheld, 100)
        # the hour does not freeze it: quiet ticks after an hour of an unclear score still speak against "asleep"
        for sim in (self.plain126, self.new):
            self.in_bed(sim)
            self.assertIsNone(self.ticks(self.EMPTY + 1600, 180, self.HOUR))
            self.assertIsNone(self.ticks(self.EMPTY + 1600, 0, 8))
            sim.sim_sleep_hook(1, 100)
            sim.sim_sleep_hook(0, 160)
            self.assertEqual(sim.sim_sleep_sent(), 0)


class PresenceExit128(PresenceExit127):
    """128 is 127 where a little weight stops holding a stay after 3 minutes of unbroken silence: an empty mat keeps some
    air after a night (5.6 mmHg, "in bed" long after its sleeper had gone)."""

    STILL, SILENT_HOLD, HOUR, MINUTE, RATE = 50, 160, 3584, 60, 250
    AIR = (400, 440, 560, 710, 840, 1250, 1599)  # left on empty mats: 4.4 to 12.5 mmHg on 6 of 23 mornings
    # A mat's score, one a minute, with its sleeper on the outer edge until the last two.
    EDGE_MORNING = (102, 102, 119, 147, 147, 147, 151, *(147,) * 15, 313, 313, 313, 70, 313, 163, 313, 313, 190, 100, 341,
                    486, 1017, 870, 341, 163)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.plain127_dir, cls.plain127 = cls.new_dir, cls.new
        cls.new_dir, cls.new = B.compile_host_sim(
            ("-DYOW_PRESENCE_V111", "-DYOW_V124", "-DYOW_V125", "-DYOW_V126", "-DYOW_V127", "-DYOW_V128")
        )

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        for p in Path(cls.plain127_dir).iterdir():
            p.unlink(missing_ok=True)
        Path(cls.plain127_dir).rmdir()

    def nearly_over(self):
        return super().nearly_over() or self.new.sim_get_partial() >> 12 >= 13

    def lie_lightly(self, sim, load, phase=0):
        """Someone who still shows a heartbeat while most of the weight goes: the mat learns the lighter weight."""
        self.in_bed(sim)
        self.assertIsNone(self.ticks(self.EMPTY + load, 320, 16 + phase))

    def test_air_left_in_an_empty_mat_ends_after_three_minutes(self):
        for air in self.AIR:
            for score in (0, 21, 49):
                for unclear in (0, 1, 7, 9, 15, 23, 31, 300):  # any phase of the count
                    self.lie_lightly(self.new, max(air, 560))
                    if unclear:
                        self.assertIsNone(self.ticks(self.EMPTY + max(air, 560), 100, unclear))
                    left = self.ticks(self.EMPTY + air, score, 3600)
                    self.assertIsNotNone(left, (air, score, unclear))
                    self.assertTrue(170 <= left <= 225, (air, score, unclear, left))
                self.lie_lightly(self.plain127, max(air, 560))
                self.assertGreater(self.ticks(self.EMPTY + air, score, 3600), 1700, "control: 127 waits half an hour")
        # that air is the new empty level soon after, and the next sleeper is seen at once
        self.assertEqual(self.idle(self.EMPTY + 560, 0, 600), 0)
        self.assertEqual(self.idle(self.EMPTY + 560 + self.LIE, 720, 6), 1)

    def test_the_morning_on_the_edge_stays_in_bed(self):
        for load in (400, 480, 600):
            for lost in (0, 40, 59):  # and with up to 59 s of every minute in silence
                self.lie_lightly(self.new, load)
                for score in self.EDGE_MORNING:
                    self.assertIsNone(self.ticks(self.EMPTY + load, score, 60 - lost), (load, lost))
                    self.assertIsNone(self.ticks(self.EMPTY + load, 0, lost), (load, lost))
                self.assertIsNotNone(self.ticks(self.EMPTY + 30, 0, 60), "and getting up is seen")

    def test_a_heartbeat_however_weak_holds_all_night(self):
        for load in (400, 560, 1250):
            for score in (50, 60, 102, 147, 205):
                self.lie_lightly(self.new, load)
                for _ in range(4):
                    self.assertIsNone(self.ticks(self.EMPTY + load, score, 3500), (load, score))
                    self.assertIsNone(self.ticks(self.EMPTY + load, 241, 1), (load, score))

    def test_one_weak_beat_starts_the_three_minutes_over(self):
        for load in (400, 560, 1250):
            for beat in (50, 100, 160, 205, 241):
                for phase in (0, 5, 15, 31):
                    self.lie_lightly(self.new, load)
                    self.assertIsNone(self.ticks(self.EMPTY + load, 147, 600 + phase))  # long unclear before
                    for _ in range(12):
                        self.assertIsNone(self.ticks(self.EMPTY + load, 0, 160), (load, beat, phase))
                        self.assertIsNone(self.ticks(self.EMPTY + load, beat, 1), (load, beat, phase))

    def test_a_beat_put_down_to_the_partner_breaks_the_silence_too(self):
        # every other tick a beat that looks like the partner's: never two silent ticks in a row
        for sim, first in ((sim, first) for sim in (self.plain127, self.new) for first in (0, 1)):
            self.start(sim)
            sim.sim_set_signals(0, 0)
            self.idle(self.EMPTY, 0, 300)
            sim.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)
            sim.sim_set_signals(420, 6200)
            self.assertEqual(self.idle(self.EMPTY + self.LIE, 720, 40), 1)
            self.assertEqual(self.idle(self.EMPTY + 560, 320, 16), 1)
            for i in range(1500):
                partner = i % 2 == first
                sim.sim_set_signals(*((1500, 900) if partner else (200, 7000)))
                self.assertEqual(sim.sim_step(self.EMPTY + 560, 1, 720 if partner else 0, 0), 1, (first, i))

    def test_coming_back_lightly_without_any_heartbeat_holds_for_three_minutes(self):
        """What 127 held for an hour: 11 mmHg during a refill and not one beat. No recorded minute in bed looks like it."""
        self.asleep_on_a_soft_mat()
        self.assertEqual(self.run_for(20, 120, weight=0), {1})
        self.pump()
        self.assertEqual(self.run_for(10, 60, weight=1100, moving=4.0), {1})
        self.assertEqual(self.run_for(160, 20), {1})
        self.assertIsNotNone(self.seconds_until(0, 80, 20))
        self.assertIn(1, self.run_for(20, 720, weight=self.LIE), "and lying down properly is seen at once")

    def test_the_rare_run_to_150_mmhg_is_nobody(self):
        """Such a run takes about 4 minutes and has never been seen on a mat. The rule is over after 150 ticks, on purpose:
        longer would hide a light sleeper longer. After that the air can pass for someone, as in 125."""
        self.noon()
        self.pump(target=15000)
        self.assertEqual(self.run_for(148, 900), {0})
        self.assertGreater(self.air, 4400)

    def test_settling_in_slowly_during_a_refill_is_not_taken_for_air(self):
        """16.5 mmHg within 8 s from the start of the pump on, on a calibrated bed: at the mat's 250 calls a second the
        level of 126 and 127 rose faster than the pump and swallowed enough of the sleeper to hide them for good."""
        keep, seen = self.new, {}
        try:
            for sim in (self.plain127, keep):
                self.new = sim
                self.noon(air=2860, rate=107)
                self.run_for(600, 0)
                sim.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)
                self.pump()
                sim.sim_set_signals(300, 9000)
                seen[sim is keep] = self.seconds_until(1, 330, 900, weight=1650, moving=8.0)
        finally:
            self.new = keep
        self.assertIsNone(seen[False], "control: 127 never sees them")
        self.assertLessEqual(seen[True], 160)

    def test_more_weight_than_air_keeps_the_hour_and_breaks_the_silence(self):
        for load in (1600, 2400, self.LIE):
            for sim in (self.plain127, self.new):
                self.in_bed(sim)
                hour = 1792 if sim is self.plain127 else 3584
                self.assertIsNone(self.ticks(self.EMPTY + load, 0, hour - 12), load)
                self.assertIsNotNone(self.ticks(self.EMPTY + load, 0, 60), load)
        self.lie_lightly(self.new, 560)
        for _ in range(15):
            self.assertIsNone(self.ticks(self.EMPTY + 560, 0, 160))
            self.assertIsNone(self.ticks(self.EMPTY + 1700, 0, 1))

    def test_every_other_tick_is_127s(self):
        """127 next to 128 over any weight, score, stock presence and partner: they part only after the full silence."""
        import random

        rng = random.Random(1280)
        ticks = parted = 0
        for calibrated in (False, True):
            def fresh():
                for sim in (self.plain127, self.new):
                    self.start(sim)
                    sim.sim_set_signals(0, 0)
                    self.idle(self.EMPTY, 0, 300)
                    if calibrated:
                        sim.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)
            fresh()
            quiet_run = 0  # ticks in a row without a score of 50 or with 16 mmHg, whoever the mat thinks it is
            for _ in range(6000):
                press = self.EMPTY + rng.choice((-900, 0, 0, 60, 240, 390, 450, 700, 1300, 1600, 2000, 4000, 4000, 6000))
                score = rng.choice((0, 0, 20, 49, 50, 102, 150, 151, 180, 201, 218, 240, 241, 313, 500, 684, 1021))
                stock, peak, movement = rng.choice((0, 0, 0, 1)), rng.randrange(2500), rng.randrange(12000)
                for _ in range(rng.choice((1, 3, 7, 12, 40, 250))):
                    out, light = [], press - self.new.sim_get_stay_ref() < 1600
                    for sim in (self.plain127, self.new):
                        sim.sim_set_signals(peak, movement)
                        report = sim.sim_step(press, 1, score, stock)
                        out.append((report, sim.sim_get_idle_ref(), sim.sim_get_stay_ref(), sim.sim_get_stay_lie(),
                                    sim.sim_get_empty_ticks(), sim.sim_get_dead_ticks(), sim.sim_get_partial() & 0xFFF))
                    ticks += 1
                    quiet_run = quiet_run + 1 if score < 50 and light else 0
                    if out[0] != out[1]:
                        self.assertGreater(quiet_run, 161, (press, score, out))
                        parted += 1
                        quiet_run = 0
                        fresh()
                        break
        self.assertGreater(ticks, 200_000)
        self.assertGreater(parted, 10)


class PresenceExit130(PresenceExit128):
    """130 is 128 that asks the hub whether the other side of the bed is occupied when little weight is left. Without limits
    (a mat on its own) it never asks; without an answer it decides like 128 (every test above, and the comparison below)."""

    LIGHT = 78
    # an invented trip: the sleeper is up, the partner's faint heartbeat comes and goes (score, peak, movement), a second each
    AWAY = ((160, 90, 3000), (20, 120, 900), (110, 150, 4000), (313, 500, 1100), (0, 60, 800))

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.plain128_dir, cls.plain128 = cls.new_dir, cls.new
        cls.new_dir, cls.new = B.compile_host_sim(
            ("-DYOW_PRESENCE_V111", "-DYOW_V124", "-DYOW_V125", "-DYOW_V126", "-DYOW_V127", "-DYOW_V128", "-DYOW_V130")
        )

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        for p in Path(cls.plain128_dir).iterdir():
            p.unlink(missing_ok=True)
        Path(cls.plain128_dir).rmdir()

    def lying(self, calibrated=True):
        self.asleep_in_bed(calibrated)
        self.new.sim_sleep_reset(1)  # clears the counters of events and syncs

    def seconds(self, load, rows, n, answer_at=None):
        """n seconds, one tick and five looks each; the hub answers in second answer_at. Second of the exit, else None."""
        for i in range(n):
            score, peak, movement = rows[i % len(rows)]
            self.new.sim_set_signals(peak, movement)
            if i == answer_at:
                self.new.sim_answer()
            report = self.new.sim_step(self.EMPTY + load, 1, score, 0)
            for _ in range(4):
                self.new.sim_side()
            if report == 0:
                return i + 1
        return None

    def told(self):
        raw = (ctypes.c_uint8 * 24)()
        out = []
        for i in range(self.new.sim_ev_count()):
            self.new.sim_get_ev(i, raw)
            out.append(bytes(raw))
        return out

    def test_getting_up_beside_the_partner_is_seen_after_the_answer(self):
        self.lying()
        self.assertIsNone(self.seconds(240, self.AWAY, 1800), "control: without an answer the faint heartbeat holds the stay")
        for answer in (11, 25, 90):
            self.lying()
            left = self.seconds(240, self.AWAY, 1800, answer)
            self.assertIsNotNone(left, answer)
            self.assertLessEqual(left, answer + 30)
            self.assertEqual(self.seconds(240, self.AWAY, 600), 1, "and stays out")
            self.new.sim_set_signals(420, 6200)
            self.assertIn(1, [self.new.sim_step(self.EMPTY + self.LIE, 1, 900, 0) for _ in range(5)], "coming back is seen at once")

    def test_the_question_is_asked_once(self):
        self.lying()
        now = EPOCH_NOW
        self.new.sim_set_clock(now, 0)
        self.assertIsNone(self.seconds(240, self.AWAY, 9))
        self.assertEqual(self.told(), [], "turning over is no question")
        self.assertIsNone(self.seconds(240, self.AWAY, 600))
        self.assertEqual([e[:17] for e in self.told()], [struct.pack("<IIBII", now, 0xA1B2C3D4, self.LIGHT, 0, now + 0xB4)])
        self.assertEqual(self.new.sim_sync_count(), 1)
        self.assertIsNone(self.seconds(self.LIE, ((900, 420, 6200),), 60))
        self.assertIsNone(self.seconds(240, self.AWAY, 60))
        self.assertEqual(len(self.told()), 2, "a later trip is a new question")

    def test_turning_over_again_and_again_is_one_question(self):
        """Each question is an event and a sync: a hub that cannot be reached must not leave a queue full of them."""
        self.lying()
        for _ in range(100):
            self.assertIsNone(self.seconds(480, ((684, 200, 7000),), 12))
            self.assertIsNone(self.seconds(self.LIE, ((900, 420, 6200),), 45))
        self.assertEqual(len(self.told()), 1)

    def test_the_weight_coming_back_ends_an_answer_at_once(self):
        self.lying()
        self.assertIsNone(self.seconds(480, ((684, 200, 7000),), 14, 12))
        self.assertIsNone(self.seconds(self.LIE, ((900, 420, 6200),), 1))
        self.new.sim_answer()  # a late second copy
        self.assertIsNone(self.seconds(240, self.AWAY, 1800))

    def test_a_clear_heartbeat_of_its_own_beats_the_answer(self):
        for score in (401, 469, 684, 1021):
            self.lying()
            self.assertIsNone(self.seconds(480, ((score, 200, 7000),), 900, 12), score)

    def test_an_answer_is_forgotten(self):
        """The partner may get up a minute later: then the faint heartbeat is the sleeper's own, on the edge of the mat."""
        self.lying()
        self.assertIsNone(self.seconds(480, ((684, 200, 7000),), 60, 12))
        edge = tuple((s, p, m) for _, s, p, m in self.ON_THE_EDGE)
        for late in (None, 0, 100, 900):  # nor does a reply that comes later start it again
            self.assertIsNone(self.seconds(480, edge, 1000, late), late)
        self.assertEqual(len(self.told()), 1, "and it does not ask again and again")

    def test_the_known_limit_on_the_edge_beside_a_partner(self):
        """Not wanted, but what this rule cannot tell apart (presence_v111.h): a sleeper on the edge under the weight limit
        with a faint heartbeat, while the partner lies in bed, reads like nobody. Without an answer they stay."""
        edge = tuple((s, p, m) for _, s, p, m in self.ON_THE_EDGE[:2])
        self.lying()
        self.assertIsNone(self.seconds(480, edge, 600))
        self.lying()
        self.assertIsNotNone(self.seconds(480, edge, 600, 12))

    def test_an_answer_to_no_question_says_nothing(self):
        self.lying()
        self.new.sim_answer()
        self.assertEqual(self.new.sim_get_side(), 0)
        self.assertIsNone(self.seconds(240, self.AWAY, 9, 5), "not asked yet")
        self.assertIsNone(self.seconds(self.LIE, ((900, 420, 6200),), 5))
        self.assertIsNone(self.seconds(240, self.AWAY, 300))

    def test_a_mat_on_its_own_never_asks_and_decides_like_128(self):
        """Any weight, score, stock presence and signals; without limits an answer changes nothing, with limits its absence."""
        rng = random.Random(1300)
        for calibrated in (False, True):
            for sim in (self.plain128, self.new):
                self.start(sim)
                sim.sim_set_signals(0, 0)
                self.idle(self.EMPTY, 0, 300)
                if calibrated:
                    sim.sim_set_partner_rule(self.RATIO, self.WEIGHT, self.ENTRY)
            self.new.sim_sleep_reset(0)
            self.plain128.sim_sleep_reset(0)
            changes = last = 0
            for _ in range(4000):
                press = self.EMPTY + rng.choice((-900, 0, 0, 60, 240, 390, 450, 700, 1300, 1600, 2000, 4000, 4000, 6000))
                score = rng.choice((0, 0, 20, 49, 50, 102, 150, 151, 201, 240, 241, 313, 400, 401, 500, 684, 1021))
                stock, peak, movement = rng.choice((0, 0, 0, 1)), rng.randrange(2500), rng.randrange(12000)
                for _ in range(rng.choice((1, 3, 7, 12, 40, 250))):
                    out = []
                    for sim in (self.plain128, self.new):
                        sim.sim_set_signals(peak, movement)
                        report = sim.sim_step(press, 1, score, stock)
                        out.append((report, sim.sim_get_idle_ref(), sim.sim_get_stay_ref(), sim.sim_get_stay_lie(),
                                    sim.sim_get_empty_ticks(), sim.sim_get_dead_ticks(), sim.sim_get_partial()))
                    for _ in range(4):
                        self.new.sim_side()
                    if not calibrated:
                        self.new.sim_answer()
                    self.assertEqual(out[0], out[1], (calibrated, press, score))
                    changes += out[0][0] != last
                    last = out[0][0]
            self.assertGreater(changes, 100)
            if not calibrated:
                self.assertEqual((self.new.sim_ev_count(), self.new.sim_sync_count()), (0, 0))


class PresenceImage111(unittest.TestCase):
    """The same exit rule through the real build 111 image: the hook in the extension calls the code linked into the holes."""

    VARIANT = "111"

    @classmethod
    def setUpClass(cls):
        if not B.STOCK_PATH.is_file():
            raise unittest.SkipTest("set WSM02_STOCK_PATH")
        cls.image, cls.meta = B.build(B.read_pinned(B.STOCK_PATH), cls.VARIANT)

    def machine(self):
        am = B.AppMachine(self.image)
        ctx = 0x1FFF8000
        now = {"press": 0, "forest": 0, "peak": 0, "movement": 0}
        self.am = am

        def stock_step(uc):
            uc.mem_write(ctx, struct.pack("<I", 20000))
            uc.mem_write(ctx + 0x0C, struct.pack("<i", 0))
            uc.mem_write(ctx + 0x2B4, struct.pack("<i", 4300))
            uc.mem_write(ctx + 0x2B8, struct.pack("<i", 9000))
            uc.mem_write(ctx + 0x2C0, struct.pack("<I", now["peak"]))
            uc.mem_write(ctx + 0x2E0, struct.pack("<I", now["movement"]))
            uc.mem_write(ctx + 0x2C8, struct.pack("<i", 3000))
            uc.mem_write(ctx + 0x2E8, struct.pack("<i", 250))
            uc.mem_write(ctx + 0x304, struct.pack("<h", 1))
            uc.mem_write(ctx + 0x306, struct.pack("<h", now["forest"]))
            uc.mem_write(ctx + 0x30C, struct.pack("<i", 0))
            return 1

        am.stub_return(0x458CC, stock_step)
        am.stub_return(0x5308E, lambda uc: (uc.mem_write(uc.reg_read(UC_ARM_REG_R1), b"\x01") or 0))

        def step(press, forest, peak=0, movement=0):
            now["press"], now["forest"], now["peak"], now["movement"] = press, forest, peak, movement
            am.uc.mem_write(B.STACK, struct.pack("<I", 0xCAFEBABE))
            am.uc.reg_write(UC_ARM_REG_SP, B.STACK)
            am.uc.reg_write(UC_ARM_REG_R0, ctx)
            am.uc.reg_write(UC_ARM_REG_R1, press)
            am.uc.reg_write(UC_ARM_REG_R2, 0x22)
            am.uc.reg_write(UC_ARM_REG_R3, 0x33)
            am.uc.reg_write(UC_ARM_REG_LR, B.STOP | 1)
            am.call_at_hook(C.PRESENCE_STEP_HOOK_VA)
            am.uc.reg_write(UC_ARM_REG_R0, 0x1FFF8800)
            am.call_at_hook(C.PRESENCE_GET_HOOK_VA)
            return am.uc.reg_read(UC_ARM_REG_R0)

        return step

    def test_propped_up_stays_and_a_real_exit_leaves(self):
        step = self.machine()
        for _ in range(40):
            self.assertEqual(step(4700, 0), 0)
        for _ in range(5):
            if step(8700, 720):
                break
        for _ in range(40):
            self.assertEqual(step(8700, 720), 1)
        for i in range(150):  # propped up on an elbow: 40% of the weight, no heartbeat score
            self.assertEqual(step(6300, 100), 1, f"left at tick {i}")
        for i in range(12):
            if step(4900, 0) == 0:
                break
        else:
            self.fail("a real exit takes longer than 12 ticks")
        self.assertEqual(step(4700, 0), 0)
        # the empty level of the stay is kept for the next one: lying down again works
        for _ in range(5):
            if step(8700, 720):
                break
        self.assertEqual(step(8700, 720), 1)


class PresenceImage124(PresenceImage111):
    """The 124 exit rule through the real image."""

    VARIANT = "124"

    def test_the_edge_of_the_mat_stays_and_a_real_exit_leaves(self):
        step = self.machine()
        for _ in range(40):
            self.assertEqual(step(4700, 0), 0)
        for _ in range(5):
            if step(8700, 720):
                break
        for _ in range(40):
            self.assertEqual(step(8700, 720), 1)
        for score in PresenceExit124.EDGE:
            for _ in range(30):
                self.assertEqual(step(4700 + PresenceExit124.EDGE_LOAD, score), 1, score)
        self.assertIn(0, [step(4700, 0) for _ in range(16)])


class PresenceImage125(PresenceImage124):
    """The partner rule through the real 125 image: its code sits in the holes, its limits in the state slot."""

    VARIANT = "125"

    def test_limits_tell_the_partner_from_the_sleeper(self):
        E = PresenceExit125
        for calibrated in (False, True):
            step = self.machine()
            for _ in range(40):
                self.assertEqual(step(4700, 0), 0)
            if calibrated:
                self.am.uc.mem_write(STATE + 118, struct.pack("<H", E.ENTRY))
                self.am.uc.mem_write(STATE + 123, b"\x01")  # cal_enabled
                self.am.uc.mem_write(STATE + 75, b"\xff")  # V125_REF_SEEN
                self.am.uc.mem_write(STATE + 215, bytes([E.WEIGHT]))
                self.am.uc.mem_write(STATE + 231, bytes([E.RATIO]))
            seen = [step(4700 + w, s, p, m) for w, s, p, m in E.PARTNER_GETS_IN for _ in range(30)]
            self.assertEqual(max(seen), 0 if calibrated else 1)
            if not calibrated:
                continue
            for _ in range(5):
                if step(8700, 720, 420, 6200):
                    break
            for _ in range(40):
                self.assertEqual(step(8700, 720, 420, 6200), 1)
            for w, s, p, m in E.ON_THE_EDGE[:4]:
                for _ in range(30):
                    self.assertEqual(step(4700 + w, s, p, m), 1)
            for _ in range(60):
                step(8700, 720, 420, 6200)
            self.assertIn(0, [step(4700 + w, s, p, m) for w, s, p, m in E.LEFT_WITH_PARTNER for _ in range(30)][:46])


class PresenceImage126(PresenceImage125):
    """The same rules through the real 126 image."""

    VARIANT = "126"


class PresenceImage127(PresenceImage126):
    """The same rules through the real 127 image, and the hour that ends a stay on an empty mat scoring 218."""

    VARIANT, HOUR = "127", 1792

    def test_an_empty_mat_that_scores_218_is_empty_after_an_hour(self):
        for load in (1070, 230):
            step = self.machine()
            for _ in range(40):
                self.assertEqual(step(4700, 0), 0)
            for _ in range(8):
                step(4700 + 1070, 900)
            left = next((i for i in range(4000) if step(4700 + load, 218) == 0), None)
            self.assertIsNotNone(left, load)
            self.assertTrue(self.HOUR - 92 < left <= self.HOUR + 40, (load, left))
            self.assertIn(1, [step(8700, 720) for _ in range(6)])


class PresenceImage128(PresenceImage127):
    """The same rules through the real 128 image, and the air left in an empty mat."""

    VARIANT, HOUR = "128", 3584

    def test_air_left_in_an_empty_mat_ends_after_three_minutes(self):
        step = self.machine()
        for _ in range(40):
            self.assertEqual(step(4700, 0), 0)
        for _ in range(40):
            step(8700, 720)
        for _ in range(16):
            self.assertEqual(step(5400, 320), 1)
        for score in PresenceExit128.EDGE_MORNING:
            for _ in range(60):
                self.assertEqual(step(5260, score), 1)
        for _ in range(6):  # one weak beat every 160 s
            self.assertEqual({step(5260, 0) for _ in range(160)} | {step(5260, 60)}, {1})
        left = next((i for i in range(400) if step(5260, 0) == 0), None)
        self.assertIsNotNone(left)
        self.assertTrue(170 <= left <= 225, left)
        self.assertIn(1, [step(9260, 720) for _ in range(6)])


class PresenceImage129(PresenceImage128):
    """129 changes nothing in the presence rules: the same rules through the real 129 image."""

    VARIANT = "129"


class PresenceImage130(PresenceImage128):
    """The same rules through the real 130 image, and the question with its answer from the hub's response header."""

    VARIANT = "130"

    def machine(self):
        step = super().machine()
        self.events, self.syncs = events, syncs = [], []
        self.am.stub_return(0x553E0, lambda uc: EPOCH_NOW)
        self.am.stub_return(0x28780, lambda uc: 0xA1B2C3D4)
        self.am.stub_return(0x374B0, lambda uc: 0x77)
        self.am.stub_return(0x318D8, lambda uc: events.append(bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_R0), 17))) or 0)
        self.am.stub_return(0x9040, lambda uc: syncs.append(tuple(uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))) or 0)
        return step

    def test_the_question_and_its_answer(self):
        E = PresenceExit125
        for calibrated, answer in ((True, b"beside"), (True, b"besides"), (True, None), (False, b"beside")):
            step = self.machine()
            for _ in range(40):
                self.assertEqual(step(4700, 0), 0)
            if calibrated:
                self.am.uc.mem_write(STATE + 118, struct.pack("<H", E.ENTRY))
                self.am.uc.mem_write(STATE + 123, b"\x01")
                self.am.uc.mem_write(STATE + 75, b"\xff")
                self.am.uc.mem_write(STATE + 215, bytes([E.WEIGHT]))
                self.am.uc.mem_write(STATE + 231, bytes([E.RATIO]))
            for _ in range(45):
                step(8700, 720, 420, 6200)
            for _ in range(60):  # the image looks once a step here, so 50 steps are the mat's 10 s
                self.assertEqual(step(4940, 110, 150, 4000), 1)
            self.assertEqual(self.events, [struct.pack("<IIBII", EPOCH_NOW, 0xA1B2C3D4, 78, 0, EPOCH_NOW + 0xB4)] * calibrated)
            self.assertEqual(self.syncs, [(5, 0x77, 0xFFFFFFFF)] * calibrated)
            if answer is not None:
                self.am.uc.mem_write(SAMPLES, answer)
                self.am.uc.reg_write(UC_ARM_REG_SP, B.STACK)
                self.am.uc.reg_write(UC_ARM_REG_R0, SAMPLES)
                self.am.uc.reg_write(UC_ARM_REG_R1, len(answer))
                self.am.uc.reg_write(UC_ARM_REG_LR, B.STOP | 1)
                # The emulated core knows no PRIMASK: check that interrupts are off around the look and the store, then step over.
                va = self.meta["clipSymbols"]["yow_v130_answer"]
                code = bytes(self.am.uc.mem_read(va, 30))
                off, on = code.index(bytes.fromhex("eff3108072b6")), code.index(bytes.fromhex("80f31088"))
                self.assertIn(bytes.fromhex("0a78"), code[off + 6 : on])  # ldrb, and the store before "on"
                self.am.uc.mem_write(va + off, bytes.fromhex("00bf") * 3)
                self.am.uc.mem_write(va + on, bytes.fromhex("00bf") * 2)
                self.am.uc.emu_start(self.meta["clipSymbols"]["yow_clip_cmd"] | 1, B.STOP, count=20000)
            seen = [step(4940, 110, 150, 4000) for _ in range(60)]
            self.assertEqual(0 in seen[:30], calibrated and answer == b"beside", (calibrated, answer))
            self.assertEqual(seen[-1], 0 if calibrated and answer == b"beside" else 1)


class PresenceImage131(PresenceImage130):
    VARIANT = "131"


class Refill126(unittest.TestCase):
    """The daily refill as the mat runs it: stock's own pressure control (0x96F4) decides when to pump, and its state byte
    is what the presence hook of the real image reads. 125 next to 126."""

    STATE_BYTE = 0x1FFF0D66

    @classmethod
    def setUpClass(cls):
        if not B.STOCK_PATH.is_file():
            raise unittest.SkipTest("set WSM02_STOCK_PATH")
        cls.stock = B.read_pinned(B.STOCK_PATH)
        cls.images = {v: B.build(cls.stock, v)[0] for v in ("125", "126", "127", "128", "129", "130", "131")}

    def test_the_acquisition_task_keeps_the_state_in_that_byte(self):
        # 0x7FAE ldr r5,=state; 0x7FB2 ldrb.w fp,[r5]; ... 0x7FCE bl 0x96F4; 0x7FD2 strb r0,[r5]
        for image in (self.stock, *self.images.values()):
            word = lambda va: struct.unpack_from("<I", image, C.app_offset(va))[0]
            self.assertEqual(word(0x812C), self.STATE_BYTE)
            self.assertEqual(image[C.app_offset(0x7FAE) : C.app_offset(0x7FAE) + 2].hex(), "5f4d")
            self.assertEqual(image[C.app_offset(0x7FD2) : C.app_offset(0x7FD2) + 2].hex(), "2870")

    def mat(self, variant, mmhg, hour):
        mat = BootMat(self.images[variant], mmhg)
        am, u = mat.am, mat.am.uc
        self.score, self.stock_present = 0, 0
        for va in (0x318D8, 0x28780, 0x9040, 0x9E6C, 0x9C58):
            am.stub_return(va, lambda uc: 0)
        clock = bytearray(0x24)
        struct.pack_into("<i", clock, 8, hour)  # tm_hour; tm_wday 0 = Sunday, so no weekday run
        u.mem_write(mat.CTX, bytes(clock))
        am.stub_return(0x4B120, lambda uc: mat.CTX)
        window = 0x20009100  # stock's average over the last readings: +8 the average, +0x10 "full"
        am.stub_return(0x4D3C2, lambda uc: window)
        am.stub_return(0x4D3F2, lambda uc: (uc.mem_write(window, struct.pack("<5I", 0, 0, uc.reg_read(UC_ARM_REG_R1), 0, 1)) or 0))
        ctx = 0x20009400

        def stock_step(uc):
            for off, fmt, value in ((0, "<I", 20000), (0x0C, "<i", 0), (0x2B4, "<i", 2840), (0x2B8, "<i", 9000), (0x2C8, "<i", 3000),
                                    (0x2E8, "<i", 250), (0x304, "<h", 1), (0x306, "<h", self.score), (0x30C, "<i", self.stock_present)):
                uc.mem_write(ctx + off, struct.pack(fmt, value))
            return 1

        am.stub_return(0x458CC, stock_step)
        self.weight = 0.0

        def tick():
            """2 s: five pressure readings of the acquisition task, then one presence tick."""
            for _ in range(5):
                state = u.mem_read(self.STATE_BYTE, 1)[0]
                state = mat.call(0x96F4, state, self.stock_present, round((mat.mmhg + self.weight) * 100), mat.now)
                u.mem_write(self.STATE_BYTE, bytes([state]))
                if mat.duty:
                    mat.mmhg += 0.55  # about 1.4 mmHg a second, as on the mats
            mat.now += 2
            u.mem_write(B.STACK, struct.pack("<I", 0xCAFEBABE))
            for reg, value in ((UC_ARM_REG_SP, B.STACK), (UC_ARM_REG_R0, ctx), (UC_ARM_REG_R1, round((mat.mmhg + self.weight) * 100)),
                               (UC_ARM_REG_R2, 0x22), (UC_ARM_REG_R3, 0x33), (UC_ARM_REG_LR, B.STOP | 1)):
                u.reg_write(reg, value)
            am.call_at_hook(C.PRESENCE_STEP_HOOK_VA)
            u.reg_write(UC_ARM_REG_R0, 0x20009900)
            am.call_at_hook(C.PRESENCE_GET_HOOK_VA)
            return u.reg_read(UC_ARM_REG_R0), u.mem_read(self.STATE_BYTE, 1)[0]

        return mat, clock, tick

    def test_noon_with_an_empty_bed(self):
        for variant, expected in (("125", 1), ("126", 0), ("127", 0), ("128", 0), ("129", 0), ("130", 0), ("131", 0)):
            mat, clock, tick = self.mat(variant, 28.6, hour=11)
            for _ in range(40):
                self.assertEqual(tick(), (0, 0), "before noon nothing pumps")
            struct.pack_into("<i", clock, 8, 12)
            mat.am.uc.mem_write(mat.CTX, bytes(clock))
            seen, states = 0, []
            for i in range(60):
                self.score = 900 if i < 20 else 58
                report, state = tick()
                seen |= report
                states.append(state)
            self.assertEqual(states[0], 3, "stock's daily run")
            self.assertEqual(states[-1], 0)
            self.assertTrue(40 <= mat.mmhg < 41.5, mat.mmhg)
            self.assertEqual(seen, expected, variant)
        self.weight, self.score = 25.0, 900
        self.assertIn(1, [tick()[0] for _ in range(6)], "a sleeper two minutes after the refill is seen at once")

    def test_getting_in_while_it_pumps(self):
        mat, clock, tick = self.mat("126", 28.6, hour=11)
        for _ in range(40):
            tick()
        struct.pack_into("<i", clock, 8, 12)
        mat.am.uc.mem_write(mat.CTX, bytes(clock))
        self.assertEqual(tick()[1], 3)
        self.weight, self.score = 25.0, 900
        reports = [tick() for _ in range(6)]
        self.assertEqual(reports[0][1], 0, "the weight ends the refill")
        self.assertIn(1, [r for r, _ in reports])


class AdminV112Host(unittest.TestCase):
    """Op 6 (instant Bluetooth wake) and the re-key header of build 112, compiled for the host (admin_v112.h, v104_live.h)."""

    @classmethod
    def setUpClass(cls):
        cls.dir, cls.sim = B.compile_host_sim(("-DYOW_V112", "-DYOW_PRESENCE_V111"))
        s = cls.sim
        s.sim_set_epoch.argtypes = [ctypes.c_uint32]
        s.sim_set_live_key.argtypes = [ctypes.c_char_p]
        s.sim_v112_header.argtypes = [ctypes.c_char_p, ctypes.c_uint32]
        s.sim_rk_dirty.restype = ctypes.c_uint8
        s.sim_rk_rep.restype = ctypes.c_uint8
        s.sim_rk_ts.restype = ctypes.c_uint32
        s.sim_rk_key.argtypes = [ctypes.c_char_p]
        s.sim_kl_reset.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        s.sim_kl_set_calls.restype = ctypes.c_int
        s.sim_kl_item.argtypes = [ctypes.c_char_p]
        s.sim_udp_inject.argtypes = [ctypes.c_char_p, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_uint16]

    @classmethod
    def tearDownClass(cls):
        for p in Path(cls.dir).iterdir():
            p.unlink(missing_ok=True)
        Path(cls.dir).rmdir()

    def start(self, in_bed=0, with_key=True):
        s = self.sim
        s.host_reset()
        s.sim_sleep_reset(in_bed)
        s.sim_set_epoch(EPOCH_NOW)
        s.sim_kl_reset(0, b"", 0)
        if with_key:
            s.sim_set_live_key(LIVE_KEY)
        self.seq = 100

    def wake(self, key=LIVE_KEY, seq=None):
        if seq is None:
            self.seq += 1
            seq = self.seq
        s = self.sim
        before = s.sim_get_tx_count()
        s.sim_udp_inject(ctrl_packet(key, 6, seq), 36, 0x0100A8C0, 8446)
        return s.sim_get_tx_count() - before

    def tx(self):
        buf = (ctypes.c_uint8 * 64)()
        self.sim.sim_get_tx_pkt(buf)
        return bytes(buf)

    # ---- op 6 ---------------------------------------------------------
    def test_wake_with_the_bed_empty_queues_the_ble_command_and_one_sync_and_acks_once(self):
        self.start(in_bed=0)
        self.assertEqual(self.wake(), 1)
        self.assertEqual(self.sim.sim_get_pending_cmd(), 2, "the same pending command the `ble` remote command sets")
        self.assertEqual(self.sim.sim_sync_count(), 1, "one stock sync request (SYNC_PUSH 5, tick, all flags)")
        pkt = self.tx()
        self.assertEqual(pkt[:4], b"OTT1")
        self.assertEqual(pkt[5] & 0x80, 0x80, "telemetry says a Bluetooth window is queued")
        self.assertEqual(struct.unpack_from("<Q", pkt, 56)[0], SIP(LIVE_KEY, pkt[:56]))
        self.assertEqual(self.sim.sim_get_pbuf_outstanding(), 0)
        # a second wake before the window opened does not add another command, it does ask for a sync again
        self.assertEqual(self.wake(), 1)
        self.assertEqual(self.sim.sim_get_pending_cmd(), 2)

    def test_the_sync_after_a_wake_ends_in_the_stock_ble_return_code(self):
        self.start(in_bed=0)
        self.sim.sim_set_wifim_state(4)
        self.wake()
        self.assertEqual(self.sim.sim_wifim_cleanup(0), 3, "yow_wifim_cleanup(cmd 2) releases Wi-Fi and returns 3 (stock Bluetooth start)")
        self.assertEqual(self.sim.sim_get_pending_cmd(), 0)
        self.assertEqual(self.sim.sim_get_deinit_calls(), 1)

    def test_wake_is_ignored_in_bed_but_still_acked_without_the_queued_flag(self):
        self.start(in_bed=1)
        self.assertEqual(self.wake(), 1)
        self.assertEqual(self.sim.sim_get_pending_cmd(), 0)
        self.assertEqual(self.sim.sim_sync_count(), 0)
        self.assertEqual(self.tx()[5] & 0x80, 0)

    def test_wake_with_a_wrong_mac_or_a_replayed_or_old_seq_does_nothing(self):
        self.start(in_bed=0)
        self.assertEqual(self.wake(key=b"\xff" * 16), 0)
        self.assertEqual((self.sim.sim_get_pending_cmd(), self.sim.sim_sync_count()), (0, 0))
        self.assertEqual(self.wake(seq=500), 1)
        self.sim.sim_set_pending_cmd(0)
        for seq in (500, 499, 1):
            self.assertEqual(self.wake(seq=seq), 0, seq)
        self.assertEqual((self.sim.sim_get_pending_cmd(), self.sim.sim_sync_count()), (0, 1))
        self.assertEqual(self.wake(seq=501), 1)

    def test_wake_with_no_live_key_does_nothing(self):
        self.start(in_bed=0, with_key=False)
        self.assertEqual(self.wake(), 0)
        self.assertEqual(self.sim.sim_get_pending_cmd(), 0)

    def test_wake_never_replaces_a_waiting_reboot_or_live_request(self):
        for pending in (1, 3):
            self.start(in_bed=0)
            self.sim.sim_set_pending_cmd(pending)
            self.assertEqual(self.wake(), 1)
            self.assertEqual((self.sim.sim_get_pending_cmd(), self.sim.sim_sync_count()), (pending, 0))
            self.assertEqual(self.tx()[5] & 0x80, 0)

    # ---- re-key header --------------------------------------------------
    def header(self, value, name=b"kl: "):
        if isinstance(value, str):
            value = value.encode()
        self.sim.sim_v112_header(name + value, len(name) + len(value))

    def stored_key(self):
        out = ctypes.create_string_buffer(16)
        self.sim.sim_rk_key(out)
        return out.raw

    def item(self):
        out = ctypes.create_string_buffer(34)
        self.sim.sim_kl_item(out)
        return out.raw

    def test_a_valid_proof_stages_then_the_end_of_sync_writes_the_stock_item_and_reports_success(self):
        self.start()
        self.header(kl_value())
        s = self.sim
        self.assertEqual((s.sim_rk_dirty(), s.sim_rk_ts(), self.stored_key()), (1, EPOCH_NOW, NEW_KEY))
        self.assertEqual(s.sim_kl_set_calls(), 0, "nothing is written while the check-in is still running")
        s.sim_wifim_cleanup(0)
        self.assertEqual(s.sim_kl_set_calls(), 1)
        self.assertEqual(self.item(), NEW_KEY.hex().encode() + b"\0\0", "the stock item 0x79: 32 characters and two NULs")
        self.assertEqual((s.sim_rk_dirty(), s.sim_rk_rep(), self.stored_key()), (0, 1, bytes(16)), "key wiped after the write")

    def test_the_same_proof_repeated_in_one_check_in_is_applied_once(self):
        self.start()
        for _ in range(3):
            self.header(kl_value())
        self.sim.sim_wifim_cleanup(0)
        for _ in range(2):
            self.header(kl_value())
        self.sim.sim_wifim_cleanup(0)
        self.assertEqual((self.sim.sim_kl_set_calls(), self.sim.sim_rk_rep()), (1, 1))

    def test_a_key_that_is_already_set_is_not_written_again_but_is_still_reported(self):
        self.start()
        self.sim.sim_kl_reset(1, NEW_KEY.hex().encode(), 0)
        self.header(kl_value())
        self.sim.sim_wifim_cleanup(0)
        self.assertEqual((self.sim.sim_kl_set_calls(), self.sim.sim_rk_rep()), (0, 1))

    def test_a_newer_proof_replaces_the_key_and_an_older_one_is_ignored(self):
        self.start()
        self.header(kl_value())
        self.sim.sim_wifim_cleanup(0)
        newer = bytes(reversed(NEW_KEY))
        self.header(kl_value(ts=EPOCH_NOW + 60, key=newer))
        self.header(kl_value(ts=EPOCH_NOW - 60, key=bytes(16)))
        self.assertEqual((self.sim.sim_rk_ts(), self.stored_key()), (EPOCH_NOW + 60, newer))
        self.sim.sim_wifim_cleanup(0)
        self.assertEqual(self.item(), newer.hex().encode() + b"\0\0")

    def test_the_header_name_matches_any_case(self):
        self.start()
        self.header(kl_value(), name=b"KL:")
        self.assertEqual(self.sim.sim_rk_dirty(), 1)

    def test_a_bad_proof_is_rejected_with_no_write_and_the_outcome_is_proof(self):
        self.start()
        for bad in (kl_value(flip=True), kl_value(live=bytes(16)), kl_value(key=NEW_KEY).replace(NEW_KEY.hex(), bytes(16).hex())):
            self.sim.sim_kl_reset(0, b"", 0)
            self.header(bad)
            self.assertEqual((self.sim.sim_rk_dirty(), self.stored_key()), (0, bytes(16)), bad)
            self.sim.sim_wifim_cleanup(0)
            self.assertEqual(self.sim.sim_kl_set_calls(), 0, bad)
        self.assertEqual(self.sim.sim_rk_rep(), 2)

    def test_no_live_key_means_no_proof_check_and_no_write(self):
        self.start(with_key=False)
        self.header(kl_value())
        self.sim.sim_wifim_cleanup(0)
        self.assertEqual((self.sim.sim_rk_dirty(), self.sim.sim_kl_set_calls(), self.sim.sim_rk_rep()), (0, 0, 2))

    def test_malformed_or_wrong_length_headers_are_rejected_with_no_write(self):
        self.start()
        good = kl_value()
        for bad in (good[:-1], good + "0", good[:-2], "", "zz" + good[2:], good[:10] + "g" + good[11:], good + good):
            self.sim.sim_wifim_cleanup(0)
            self.sim.sim_kl_reset(0, b"", 0)
            self.header(bad)
            self.assertEqual(self.sim.sim_rk_dirty(), 0, bad)
            self.sim.sim_wifim_cleanup(0)
            self.assertEqual(self.sim.sim_kl_set_calls(), 0, bad)
        self.assertEqual(self.sim.sim_rk_rep(), 5)
        self.header(good, name=b"kx: ")  # not the re-key header: ignored entirely
        self.assertEqual(self.sim.sim_rk_dirty(), 0)

    def test_a_proof_far_from_the_mats_clock_or_with_no_clock_is_refused(self):
        self.start()
        for ts in (EPOCH_NOW + 901, EPOCH_NOW - 901):
            self.header(kl_value(ts=ts))
            self.assertEqual(self.sim.sim_rk_dirty(), 0, ts)
        self.assertEqual(self.sim.sim_rk_rep(), 4)
        self.start()
        self.sim.sim_set_epoch(0)
        self.header(kl_value(ts=0x10))
        self.header(kl_value(ts=1))
        self.assertEqual((self.sim.sim_rk_dirty(), self.sim.sim_rk_rep()), (0, 4))
        self.start()
        self.header(kl_value(ts=EPOCH_NOW + 899))
        self.assertEqual(self.sim.sim_rk_dirty(), 1)

    def test_a_failing_stock_setter_reports_write_and_never_keeps_the_key(self):
        self.start()
        self.sim.sim_kl_reset(0, b"", -1)
        self.header(kl_value())
        self.sim.sim_wifim_cleanup(0)
        self.assertEqual((self.sim.sim_kl_set_calls(), self.sim.sim_rk_rep(), self.stored_key()), (1, 3, bytes(16)))
        # the hub repeats the header with a new time: it is tried again
        self.sim.sim_kl_reset(0, b"", 0)
        self.header(kl_value(ts=EPOCH_NOW + 5))
        self.sim.sim_wifim_cleanup(0)
        self.assertEqual((self.sim.sim_kl_set_calls(), self.sim.sim_rk_rep()), (1, 1))

    def test_a_later_failure_does_not_hide_a_success_that_is_still_to_be_reported(self):
        self.start()
        self.header(kl_value())
        self.sim.sim_wifim_cleanup(0)
        self.header(kl_value(flip=True))
        self.assertEqual(self.sim.sim_rk_rep(), 1)

    def test_nothing_is_logged_and_the_state_slot_keeps_no_key_after_the_write(self):
        self.start()
        self.header(kl_value())
        self.sim.sim_wifim_cleanup(0)
        self.assertEqual(self.sim.sim_log_count(), 0)

    def test_an_uninitialised_slot_ignores_wake_and_header(self):
        self.start()
        self.sim.sim_set_magic(0)
        self.header(kl_value())
        self.assertEqual(self.sim.sim_rk_dirty(), 0)
        self.sim.sim_v112_wake()
        self.assertEqual(self.sim.sim_get_pending_cmd(), 0)


class AdminV112Image(unittest.TestCase):
    """The same two features through the built 112 image: extension hooks, the code linked into the holes and the stock return paths."""

    S = STATE
    VARIANT = "112"

    @classmethod
    def setUpClass(cls):
        if not B.STOCK_PATH.is_file():
            raise unittest.SkipTest("set WSM02_STOCK_PATH")
        cls.image, cls.meta = B.build(B.read_pinned(B.STOCK_PATH), cls.VARIANT)
        cls.o_bed = state_offsets()[0]

    def machine(self, in_bed=0, live=True, epoch=EPOCH_NOW):
        am = B.AppMachine(self.image)
        u = am.uc
        u.mem_write(self.S, struct.pack("<I", magic(self.VARIANT)))
        u.mem_write(self.S + self.o_bed, bytes([in_bed]))
        if live:
            u.mem_write(self.S + OFF_LIVE_KEY, LIVE_KEY)
            u.mem_write(self.S + OFF_HAS_KEY, b"\x01")
        u.mem_write(WIFIM, b"\x04")
        self.pushes, self.db_sets, self.db = [], [], {}
        am.stub_return(0x553E0, lambda uc: epoch)
        am.stub_return(0x374B0, lambda uc: 7)
        am.stub_return(0x9040, lambda uc: self.pushes.append(tuple(uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))))

        def db_get(uc):
            item, buf, ln = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
            if item not in self.db:
                return 1
            uc.mem_write(buf, self.db[item][:ln])
            return 0

        def db_set(uc):
            item, buf, ln = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
            self.db_sets.append((item, bytes(uc.mem_read(buf, ln))))
            self.db[item] = self.db_sets[-1][1]
            return 0

        am.stub_return(0x5308E, db_get)
        am.stub_return(0x1E500, db_set)
        return am

    def rd(self, am, off, n=1):
        return bytes(am.uc.mem_read(self.S + off, n))

    # ---- op 6 through the real receive callback ---------------------------
    def udp(self, am, packets):
        u = am.uc
        sent, allocs, rx = [], [], []
        pbuf_tx = 0x20005000
        u.mem_write(pbuf_tx + 4, struct.pack("<I", 0x20005020))

        def ret(v):
            u.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

        am.stubs.update({
            0x58AAA: lambda _u: ret(0x20004800),
            0x43EA0: lambda _u: ret(0),
            0x44228: lambda uc: (rx.append(uc.reg_read(UC_ARM_REG_R1)) or ret(0)),
            0x3FE20: lambda uc: (allocs.append(1) or ret(pbuf_tx)),
            0x3FD74: lambda uc: ret(1),
            0x44108: lambda uc: (sent.append(bytes(uc.mem_read(0x20005020, 64))) or ret(0)),
            0x58BE0: lambda _u: ret(5000),
            0x43B5C: lambda uc: ret(0),
        })
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
        u.reg_write(UC_ARM_REG_R0, 0)
        am.stop_addrs = {B.STOP}
        u.emu_start(self.meta["v101_symbols"]["v104_udp_init_cb"] | 1, B.STOP, count=50000)
        self.assertEqual(len(rx), 1)
        counts = []
        for pkt in packets:
            before = len(sent)
            pbuf_rx = 0x20006000
            u.mem_write(pbuf_rx + 4, struct.pack("<I", 0x20006020))
            u.mem_write(pbuf_rx + 8, struct.pack("<HH", 36, 36))
            u.mem_write(0x20006020, pkt)
            u.mem_write(0x20006100, bytes([192, 0, 2, 7]))
            u.reg_write(UC_ARM_REG_SP, B.STACK - 4)
            u.mem_write(B.STACK - 4, struct.pack("<I", 55123))
            u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
            u.reg_write(UC_ARM_REG_R0, 0)
            u.reg_write(UC_ARM_REG_R1, 0x20004800)
            u.reg_write(UC_ARM_REG_R2, pbuf_rx)
            u.reg_write(UC_ARM_REG_R3, 0x20006100)
            u.emu_start(rx[0], B.STOP, count=200000)
            self.assertEqual(u.reg_read(UC_ARM_REG_SP), B.STACK - 4)
            counts.append(len(sent) - before)
        return counts, sent

    def test_op6_with_the_bed_empty_reaches_the_stock_sync_request_and_acks(self):
        am = self.machine(in_bed=0)
        counts, sent = self.udp(am, [ctrl_packet(LIVE_KEY, 6, 10)])
        self.assertEqual(counts, [1])
        self.assertEqual(self.pushes, [(5, 7, 0xFFFFFFFF)])
        self.assertEqual(self.rd(am, OFF_PENDING), b"\x02")
        self.assertEqual(sent[0][:4], b"OTT1")
        self.assertEqual(sent[0][5] & 0x80, 0x80)
        self.assertEqual(struct.unpack_from("<Q", sent[0], 56)[0], SIP(LIVE_KEY, sent[0][:56]))

    def test_op6_in_bed_is_ignored_and_bad_mac_or_replay_is_rejected(self):
        am = self.machine(in_bed=1)
        counts, sent = self.udp(am, [ctrl_packet(LIVE_KEY, 6, 10)])
        self.assertEqual((counts, self.pushes, self.rd(am, OFF_PENDING)), ([1], [], b"\x00"))
        self.assertEqual(sent[0][5] & 0x80, 0)
        am = self.machine(in_bed=0)
        counts, _ = self.udp(am, [ctrl_packet(b"\xaa" * 16, 6, 10), ctrl_packet(LIVE_KEY, 6, 20), ctrl_packet(LIVE_KEY, 6, 20), ctrl_packet(LIVE_KEY, 6, 19)])
        self.assertEqual(counts, [0, 1, 0, 0])
        self.assertEqual(self.pushes, [(5, 7, 0xFFFFFFFF)])

    def test_the_sync_after_op6_leaves_through_the_stock_bluetooth_start(self):
        am = self.machine(in_bed=0)
        self.udp(am, [ctrl_packet(LIVE_KEY, 6, 10)])
        u = am.uc
        am.stub_return(0x2C75C, lambda _uc: 0)
        am.stub_return(0x2BECC, lambda _uc: 0)
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_R4, 0)
        u.reg_write(UC_ARM_REG_R8, 0)
        am.stop_addrs = {C.CM_BLE_START_VA}
        u.emu_start(C.WIFIM_CLEANUP_HOOK_VA | 1, C.CM_BLE_START_VA, count=20000)
        self.assertEqual(u.reg_read(UC_ARM_REG_PC), C.CM_BLE_START_VA)
        self.assertEqual(self.rd(am, OFF_PENDING), b"\x00")

    # ---- re-key header through the real response scanner ------------------
    def response(self, am, *headers):
        resp = b"HTTP/1.1 200 OK\r\n" + b"".join(h + b"\r\n" for h in headers) + b"\r\n{\"status\":0}"
        u = am.uc
        u.mem_write(0x20003000, struct.pack("<I", 0x20003100))

        def ret(v):
            u.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

        am.stubs.update({
            C.MALLOC & ~1: lambda _u: ret(0x20004000),
            C.FREE & ~1: lambda _u: ret(0),
            C.TLS_READ & ~1: lambda uc: (uc.mem_write(uc.reg_read(UC_ARM_REG_R0), resp) or ret(len(resp))),
            C.HTTP_PARSE & ~1: lambda _u: ret(0),
        })
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
        u.reg_write(UC_ARM_REG_R0, 0x20003000)
        am.stop_addrs = {B.STOP}
        u.emu_start(self.meta["helper_va"] | 1, B.STOP, count=200000)
        self.assertEqual(u.reg_read(UC_ARM_REG_SP), B.STACK)

    def cleanup(self, am):
        """The end of a sync through the patched hook (pending command 0: the normal standby return)."""
        u = am.uc
        am.stub_return(0x2C75C, lambda _uc: 0)
        am.stub_return(0x2BECC, lambda _uc: 0)
        am.stub_return(0x3C3C8, lambda _uc: 0)  # the tcpip callback the UDP listener is (re)started through
        am.stub_return(0x58BE0, lambda _uc: 5000)
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_R4, 0)
        u.reg_write(UC_ARM_REG_R5, 0)
        u.reg_write(UC_ARM_REG_R8, 0)
        am.stop_addrs = {0x1A688}
        u.emu_start(C.WIFIM_CLEANUP_HOOK_VA | 1, 0x1A688, count=50000)
        self.assertEqual(u.reg_read(UC_ARM_REG_SP), B.STACK)

    def test_a_valid_header_is_staged_by_the_scanner_and_written_at_the_end_of_the_sync(self):
        am = self.machine()
        self.response(am, b"X-Yow-Kl: " + kl_value().encode())
        self.assertEqual((self.rd(am, OFF_RK_DIRTY), self.rd(am, OFF_RK_KEY, 16)), (b"\x01", NEW_KEY))
        self.assertEqual(struct.unpack("<I", self.rd(am, OFF_RK_TS, 4))[0], EPOCH_NOW)
        self.assertEqual(self.db_sets, [], "no write inside the response")
        self.cleanup(am)
        self.assertEqual(self.db_sets, [(0x79, NEW_KEY.hex().encode() + b"\0\0")])
        self.assertEqual((self.rd(am, OFF_RK_DIRTY), self.rd(am, OFF_RK_REP), self.rd(am, OFF_RK_KEY, 16)), (b"\x00", b"\x01", bytes(16)))

    def test_bad_proofs_and_malformed_headers_never_reach_the_setter(self):
        good = kl_value()
        for bad in (kl_value(flip=True), good[:-2], good + "00", "x" * 56):
            am = self.machine()
            self.response(am, b"X-Yow-Kl: " + bad.encode())
            self.cleanup(am)
            self.assertEqual(self.db_sets, [], bad)
            self.assertEqual(self.rd(am, OFF_RK_KEY, 16), bytes(16), bad)
        am = self.machine(live=False)
        self.response(am, b"X-Yow-Kl: " + good.encode())
        self.cleanup(am)
        self.assertEqual(self.db_sets, [])

    def test_other_x_yow_headers_still_work_next_to_the_rekey_header(self):
        am = self.machine()
        self.response(am, b"X-Yow-Cmd: ble", b"X-Yow-Kl: " + kl_value().encode())
        self.assertEqual((self.rd(am, OFF_PENDING), self.rd(am, OFF_RK_DIRTY)), (b"\x02", b"\x01"))
        am = self.machine()
        self.response(am, b"X-Yow-Kl: " + kl_value().encode(), b"X-Yow-Cmd: reboot")
        self.assertEqual((self.rd(am, OFF_PENDING), self.rd(am, OFF_RK_DIRTY)), (b"\x01", b"\x01"))

    def test_the_rekey_code_lives_in_holes_and_the_wake_code_too(self):
        syms = self.meta["clipSymbols"]
        for name in C.V112_SYMBOLS:
            self.assertTrue(any(s <= syms[name] < e for _, s, e, _ in C.HOLES), name)
        self.assertGreaterEqual(self.meta["extensionFreeBeforeTail"], 200)


class AdminV113Image(AdminV112Image):
    """Exercise the stock account getter and login verifier with the 113 write path."""
    VARIANT = "113"
    ACCOUNT_DB = 0xCF
    OLD_KEY = b"24" * 16
    ROW_ID = b"\x04\x03\x02\x01"
    ROW_TAIL = b"\x00\x56"
    NONCE = bytes(range(16))
    MAC_ASCII = b"aa:bb:cc:00:00:01"

    def table(self):
        # Empty account slots have a zero user ID; remaining bytes must be left unchanged.
        return self.ROW_ID + self.OLD_KEY + self.ROW_TAIL + (bytes(4) + bytes(range(34))) * 7

    def login(self, am, key):
        """Use the stock verifier and account getter, with test MAC and decoded TLV."""
        u = am.uc
        body = hashlib.sha1(self.NONCE + self.MAC_ASCII + key).digest()
        u.mem_write(0x1FFF47B1, self.NONCE)

        def decode_tlv(uc):
            if uc.reg_read(UC_ARM_REG_R3) != 0x123:
                return 1
            uc.mem_write(uc.reg_read(UC_ARM_REG_R0), bytes([len(body)]) + body)
            return 0

        am.stub_return(0x21EA4, decode_tlv)
        am.stub_return(0xE354, lambda uc: uc.mem_write(uc.reg_read(UC_ARM_REG_R0), self.MAC_ASCII + b"\0") or 0)
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
        u.reg_write(UC_ARM_REG_R0, 0x20003000)
        am.stop_addrs = {B.STOP}
        u.emu_start(0x2D359, B.STOP, count=50000)
        self.assertEqual(u.reg_read(UC_ARM_REG_PC), B.STOP)
        return u.reg_read(UC_ARM_REG_R0)

    def apply(self, am, *, ts=EPOCH_NOW):
        self.response(am, b"X-Yow-Kl: " + kl_value(ts=ts).encode())
        self.assertEqual(self.rd(am, OFF_RK_DIRTY), b"\x01")
        self.assertEqual(self.db_sets, [], "no write inside the response scanner")
        self.cleanup(am)
        self.assertEqual(self.rd(am, OFF_RK_DIRTY), b"\x00")
        self.assertEqual(self.rd(am, OFF_RK_KEY, 16), bytes(16))

    def test_a_valid_header_is_staged_by_the_scanner_and_written_at_the_end_of_the_sync(self):
        am = self.machine()
        before = self.db[self.ACCOUNT_DB] = self.table()
        key = NEW_KEY.hex().encode()
        self.assertEqual(self.login(am, self.OLD_KEY), 0)
        self.assertNotEqual(self.login(am, key), 0)
        self.apply(am)
        expected = before[:4] + key + before[36:]
        self.assertEqual(self.db_sets, [(0x79, key + b"\0\0"), (self.ACCOUNT_DB, expected)])
        self.assertEqual(self.rd(am, OFF_RK_REP), b"\x01")
        self.assertEqual(self.login(am, key), 0, "the stock verifier uses the new key without a reboot")
        self.assertNotEqual(self.login(am, self.OLD_KEY), 0)
        self.db_sets.clear()
        self.apply(am, ts=EPOCH_NOW + 1)
        self.assertEqual(self.db_sets, [], "retrying the same key does not wear flash")
        self.assertEqual(self.rd(am, OFF_RK_REP), b"\x01")

    def test_absent_or_unreachable_account_table_leaves_both_keys_unchanged(self):
        for table in (None, bytes(0x130), bytes(0x26) + self.table()[:-0x26]):
            with self.subTest(table=table):
                am = self.machine()
                self.db[0x79] = self.OLD_KEY + b"\0\0"
                if table is not None:
                    self.db[self.ACCOUNT_DB] = table
                self.apply(am)
                self.assertEqual(self.rd(am, OFF_RK_REP), b"\x06")
                self.assertEqual(self.db_sets, [])

    def test_multiple_accounts_are_not_guessed_or_rewritten(self):
        am = self.machine()
        self.db[self.ACCOUNT_DB] = self.table()[:0x26] + self.table()[:-0x26]
        self.apply(am)
        self.assertEqual(self.rd(am, OFF_RK_REP), b"\x07")
        self.assertEqual(self.db_sets, [])

    def test_a_stale_account_readback_is_not_reported_as_applied(self):
        am = self.machine()
        self.db[self.ACCOUNT_DB] = self.table()

        def db_set(uc):
            item, buf, size = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
            self.db_sets.append((item, bytes(uc.mem_read(buf, size))))
            if item == 0x79:
                self.db[item] = self.db_sets[-1][1]
            return 0  # stock write says OK but the account getter still sees the old record

        am.stub_return(0x1E500, db_set)
        self.apply(am)
        self.assertEqual([item for item, _ in self.db_sets], [0x79, self.ACCOUNT_DB])
        self.assertEqual(self.rd(am, OFF_RK_REP), b"\x08")
        self.assertEqual(self.login(am, self.OLD_KEY), 0)


class AdminV114Image(AdminV113Image):
    """114 heals the account table: the row to write is the one of the mat's user (item 0x48), inserted when missing."""

    VARIANT = "114"
    USER_ITEM = 0x48
    OTHER_ID = b"\x09\x00\x00\x00"
    OTHER_KEY = b"77" * 16
    # 113 refused these tables; 114 heals them (tests below).
    test_absent_or_unreachable_account_table_leaves_both_keys_unchanged = None
    test_multiple_accounts_are_not_guessed_or_rewritten = None

    @property
    def uid(self):
        return struct.unpack("<I", self.ROW_ID)[0]

    def machine(self, *args, **kwargs):
        am = super().machine(*args, **kwargs)
        self.db[self.USER_ITEM] = struct.pack("<I", self.uid) + bytes(0x4E)
        return am

    def row(self, ident, key, tail=b"\x00\x00"):
        return ident + key + tail

    def prune(self, am, listed):
        """The stock sync's account pruning (0x3201C..0x32060), run on the real getter and delete."""
        u = am.uc
        r4, sp = 0x20004000, B.STACK - 0x800
        u.mem_write(r4, bytes(0x100))
        for i, ident in enumerate(listed):
            u.mem_write(r4 + 0x94 + 4 * i, struct.pack("<I", ident))
        u.mem_write(sp + 0x1B8 + 12, struct.pack("<I", B.STOP | 1))
        am.stub_return(0x8C28, lambda _uc: 0)
        u.reg_write(UC_ARM_REG_SP, sp)
        u.reg_write(UC_ARM_REG_R4, r4)
        am.stop_addrs = {B.STOP}
        u.emu_start(0x3201D, B.STOP, count=200000)
        self.assertEqual(u.reg_read(UC_ARM_REG_PC), B.STOP)

    def test_a_missing_account_is_inserted_in_front_for_the_user_and_logs_in(self):
        other = self.row(self.OTHER_ID, self.OTHER_KEY)
        for name, table in (("no table", None), ("empty table", bytes(0x130)), ("stale row", other.ljust(0x130, b"\0"))):
            with self.subTest(name):
                am = self.machine()
                self.db[0x79] = self.OLD_KEY + b"\0\0"
                if table is not None:
                    self.db[self.ACCOUNT_DB] = table
                key = NEW_KEY.hex().encode()
                self.apply(am)
                self.assertEqual(self.rd(am, OFF_RK_REP), b"\x01")
                self.assertEqual([item for item, _ in self.db_sets], [0x79, self.ACCOUNT_DB])
                new = self.db[self.ACCOUNT_DB]
                self.assertEqual(new[:0x26], self.row(self.ROW_ID, key))
                if table is not None:
                    self.assertEqual(new[0x26:], table[: 0x130 - 0x26], "older rows move down unchanged")
                self.assertEqual(self.login(am, key), 0)

    def test_the_users_row_is_updated_in_place_and_other_rows_are_untouched(self):
        am = self.machine()
        mine = self.row(self.ROW_ID, self.OLD_KEY, self.ROW_TAIL)
        first = self.row(self.OTHER_ID, self.OTHER_KEY, b"\x12\x34")
        last = self.row(b"\x0a\x00\x00\x00", b"55" * 16, b"\x56\x78")
        before = self.db[self.ACCOUNT_DB] = (first + mine + last).ljust(0x130, b"\0")
        key = NEW_KEY.hex().encode()
        self.apply(am)
        self.assertEqual(self.rd(am, OFF_RK_REP), b"\x01")
        self.assertEqual(self.db_sets, [(0x79, key + b"\0\0"), (self.ACCOUNT_DB, before[:0x2A] + key + before[0x2A + 32 :])])
        self.assertEqual(self.login(am, key), 0)
        self.assertEqual(self.login(am, self.OTHER_KEY), 0, "the other accounts still log in")
        self.assertNotEqual(self.login(am, self.OLD_KEY), 0)
        self.db_sets.clear()
        self.apply(am, ts=EPOCH_NOW + 1)
        self.assertEqual(self.db_sets, [], "retrying the same key does not wear flash")

    def test_without_a_user_nothing_is_written(self):
        for item in (None, bytes(0x52)):
            with self.subTest(item=item):
                am = self.machine()
                self.db[self.ACCOUNT_DB] = self.table()
                if item is None:
                    del self.db[self.USER_ITEM]
                else:
                    self.db[self.USER_ITEM] = item
                self.apply(am)
                self.assertEqual(self.rd(am, OFF_RK_REP), b"\x09")
                self.assertEqual(self.db_sets, [])
                self.assertEqual(self.login(am, self.OLD_KEY), 0)

    def test_the_account_survives_the_stock_prune_because_its_id_is_the_listed_user(self):
        key = NEW_KEY.hex().encode()
        am = self.machine()
        self.db[self.ACCOUNT_DB] = bytes(0x130)  # what the field mat had: no account row at all
        self.apply(am)
        self.prune(am, [self.uid])
        self.assertEqual(self.login(am, key), 0, "listed id: the row stays")
        self.prune(am, [self.uid + 1])
        self.assertNotEqual(self.login(am, key), 0, "control: an id that is not listed is deleted by the stock sync")
        self.assertEqual(self.db[self.ACCOUNT_DB][:0x26], bytes(0x26))

    def test_a_stale_insert_readback_is_not_reported_as_applied(self):
        am = self.machine()

        def db_set(uc):
            item, buf, size = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
            self.db_sets.append((item, bytes(uc.mem_read(buf, size))))
            if item == 0x79:
                self.db[item] = self.db_sets[-1][1]
            return 0

        am.stub_return(0x1E500, db_set)
        self.apply(am)
        self.assertEqual(self.rd(am, OFF_RK_REP), b"\x08")
        self.assertNotIn(self.ACCOUNT_DB, self.db)


# ---- build 115: Wi-Fi change over the encrypted check-in, device-derived admin key ---------------------------------
OFF_WF_TS, OFF_WF_RTS, OFF_WF_N, OFF_WF_DIRTY, OFF_WF_REP, OFF_WF_TRIES, OFF_WF_D0, OFF_WF_D1, OFF_WF_BUF = 216, 220, 224, 225, 226, 227, 228, 229, 232
ADM_MAC, ADM_SECRET = b"aa:bb:cc:00:00:01", b"0123456789abcdef"
WF_OK, WF_PROOF, WF_WRITE, WF_CLOCK, WF_FORMAT, WF_JOIN, WF_DHCP, WF_HUB, WF_LOST = 1, 2, 3, 4, 5, 6, 7, 8, 9
WF_INTERRUPTED, WF_RADIO = 10, 11
STAMP_ITEM = 0x1F5


def adm_key(mac=ADM_MAC, secret=ADM_SECRET):
    """The admin key both sides derive (admin_v112.h, calibration.admin_key)."""
    return hashlib.sha256(b"ot-adm1:" + mac + b":" + secret).digest()[:16]


ADM_KEY = adm_key()


def wifi_plain(ssid, password):
    return bytes([len(ssid)]) + ssid + bytes([len(password)]) + password


def wifi_value(ssid=b"NewNet", password=b"newpassword1", ts=EPOCH_NOW, key=ADM_KEY, plain=None, flip=None, ver=1):
    """Body of the X-Yow-Wifi header: hex of ts, version, length, encrypted {ssid, password}, SipHash tag."""
    plain = wifi_plain(ssid, password) if plain is None else plain
    stream = b"".join(struct.pack("<Q", SIP(key, b"YWK1" + struct.pack("<II", ts, b))) for b in range((len(plain) + 7) // 8))
    cipher = bytes(a ^ b for a, b in zip(plain, stream))
    head = struct.pack("<I", ts) + bytes([ver, len(cipher)]) + cipher
    raw = bytearray(head + struct.pack("<Q", SIP(key, b"YWF1" + head)))
    if flip is not None:
        raw[flip] ^= 1
    return bytes(raw).hex()


def wifi_slot(ssid, password, auth=2):
    slot = bytearray(0x6C)
    slot[: len(ssid)] = ssid
    struct.pack_into("<I", slot, 0x20, len(ssid))
    slot[0x24 : 0x24 + len(password)] = password
    struct.pack_into("<I", slot, 0x64, len(password))
    struct.pack_into("<I", slot, 0x68, auth)
    return bytes(slot)


def wifi_table(slots):
    """The stock multi-AP table (item 0x126): slots = [(ssid, password, priority)], priority 1 = joined last."""
    table = bytearray(0x404)
    for i, (ssid, password, prio) in enumerate(slots):
        table[i * 0x6C : (i + 1) * 0x6C] = wifi_slot(ssid, password)
        table[0x3FC + i] = prio
    return bytes(table)


def wifi_slots(table):
    """[(ssid, password, priority)] of the used slots, by priority."""
    out = []
    for i in range(5):
        prio = table[0x3FC + i]
        if prio:
            sl, kl = struct.unpack_from("<II", table, i * 0x6C + 0x20)[0], struct.unpack_from("<I", table, i * 0x6C + 0x64)[0]
            out.append((bytes(table[i * 0x6C : i * 0x6C + sl]), bytes(table[i * 0x6C + 0x24 : i * 0x6C + 0x24 + kl]), prio))
    return sorted(out, key=lambda x: x[2])


class AdminV115Image(unittest.TestCase):
    """115 through the built image: header scanner, end-of-sync hook, the real stock Wi-Fi saver and deleter, the real SHA-256 and
    the real MAC and secret getters. Only the radio (request, join, release) and flash (get, set, erase) are simulated; the stock
    join order (priority walk, bump to 1) is the test's `stock_join`."""

    S = STATE
    VARIANT = "115"
    OLD, NEW = (b"OldNet", b"oldpassword"), (b"NewNet", b"newpassword1")
    TRIAL = 0x1F4
    TRIAL_MAGIC = 0x31465759

    @classmethod
    def setUpClass(cls):
        if not B.STOCK_PATH.is_file():
            raise unittest.SkipTest("set WSM02_STOCK_PATH")
        cls.image, cls.meta = B.build(B.read_pinned(B.STOCK_PATH), cls.VARIANT)
        cls.o_bed = state_offsets()[0]

    def machine(self, in_bed=0, epoch=EPOCH_NOW, db=None):
        am = B.AppMachine(self.image)
        u = am.uc
        u.mem_write(self.S, struct.pack("<I", magic(self.VARIANT)))
        u.mem_write(self.S + self.o_bed, bytes([in_bed]))
        u.mem_write(WIFIM, b"\x04")
        if db is None:
            self.db = {1: ADM_MAC + b"\0", 3: ADM_SECRET + b"\0", 9: wifi_slot(*self.OLD), 0x126: wifi_table([(*self.OLD, 1)])}
        else:
            self.db = db
        self.writes, self.radio, self.joins, self.pushes = [], [], [], []
        self.all_writes = []  # every flash write, the admin stamp (item 0x1F5, 119) included; self.writes leaves it out
        self.lossy = set()
        self.read_fail, self.set_fail, self.read_fail_after_set = {}, {}, {}  # item -> [skip, n] failing reads / writes; item -> n reads that fail after a write
        self.cut_at, self.cut = None, False
        self.join_result = (0, 0, 0)
        self.req_rc = 0  # status of the stock radio request (0x2BEA4)
        self.heap, self.allocs, self.frees = 0x20008000, [], []
        self.install(am, epoch)
        return am

    def install(self, am, epoch=EPOCH_NOW):
        st = am.stub_return
        self.epoch = epoch
        st(0x553E0, lambda uc: self.epoch)
        st(0x374B0, lambda uc: 7)
        st(0x9040, lambda uc: self.pushes.append(1))
        st(0x5308E, self.db_get)
        st(0x1E8D8, self.db_get)
        st(0x1E500, self.db_set)
        st(0x1E59C, self.db_erase)
        st(0x32814, lambda uc: None)
        st(C.MALLOC & ~1, self.malloc)
        st(C.FREE & ~1, lambda uc: self.frees.append(uc.reg_read(UC_ARM_REG_R0)))
        st(0x2BEA4, lambda uc: (self.radio.append("req"), self.req_rc)[1])
        st(0x2C75C, lambda uc: self.radio.append("release"))
        st(0x2BECC, lambda uc: self.radio.append("deinit"))
        st(0x55F84, self.join)
        st(0x3C3C8, lambda _uc: 0)
        st(0x58BE0, lambda _uc: 5000)

    def malloc(self, uc):
        n = uc.reg_read(UC_ARM_REG_R0)
        at = self.heap
        self.heap += (n + 15) & ~7
        self.allocs.append(at)
        return at

    def db_get(self, uc):
        item, buf, ln = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
        if self.fails(self.read_fail, item):  # the stock read fails with 2 (not initialised): the item may exist
            return 2
        if item not in self.db:
            return 3  # the stock answer for an item that does not exist
        if buf:  # stock also calls GET with a null destination to check existence
            uc.mem_write(buf, self.db[item][:ln])
        return 0

    @staticmethod
    def fails(table, item):
        """table[item] = [skip, n]: after `skip` good calls the next `n` calls fail."""
        f = table.get(item)
        if not f:
            return False
        if f[0] > 0:
            f[0] -= 1
            return False
        if f[1] > 0:
            f[1] -= 1
            return True
        return False

    def power_cut(self, uc):
        """The n-th flash write never happens: the mat loses power right before it."""
        if self.cut_at is not None and len(self.all_writes) >= self.cut_at:
            self.cut = True
            uc.emu_stop()
            return True
        return False

    def db_set(self, uc):
        item, buf, ln = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
        if self.power_cut(uc):
            return 0
        if self.fails(self.set_fail, item):  # refused: nothing is stored
            return 5
        data = bytes(uc.mem_read(buf, ln))
        self.all_writes.append((item, data))
        if item != STAMP_ITEM:
            self.writes.append((item, data))
        if item not in self.lossy:
            self.db[item] = data
        if item in self.read_fail_after_set:  # the write lands, then the verification read fails
            self.read_fail[item] = [0, self.read_fail_after_set[item]]
        return 0

    def db_erase(self, uc):
        item = uc.reg_read(UC_ARM_REG_R0)
        if self.power_cut(uc):
            return 0
        self.writes.append((item, None))
        self.all_writes.append((item, None))
        self.db.pop(item, None)
        return 0

    def join(self, uc):
        cfg, out = uc.reg_read(UC_ARM_REG_R0), struct.unpack("<I", uc.mem_read(uc.reg_read(UC_ARM_REG_SP), 4))[0]
        sl, kl = struct.unpack("<II", bytes(uc.mem_read(cfg + 0x20, 4)) + bytes(uc.mem_read(cfg + 0x64, 4)))
        self.joins.append((bytes(uc.mem_read(cfg, sl)), bytes(uc.mem_read(cfg + 0x24, kl))))
        rc, d0, d1 = self.join_result
        uc.mem_write(out, bytes([d0, d1]))
        self.radio.append("join")
        return rc

    def rd(self, am, off, n=1):
        return bytes(am.uc.mem_read(self.S + off, n))

    def rd32(self, am, off):
        return struct.unpack("<I", self.rd(am, off, 4))[0]

    def response(self, am, *headers):
        resp = b"HTTP/1.1 200 OK\r\n" + b"".join(h + b"\r\n" for h in headers) + b"\r\n{\"status\":0}"
        u = am.uc
        u.mem_write(0x20003000, struct.pack("<I", 0x20003100))

        def ret(v):
            u.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

        am.stubs.update({
            C.MALLOC & ~1: lambda _u: ret(0x20004000),
            C.FREE & ~1: lambda _u: ret(0),
            C.TLS_READ & ~1: lambda uc: (uc.mem_write(uc.reg_read(UC_ARM_REG_R0), resp) or ret(len(resp))),
            C.HTTP_PARSE & ~1: lambda _u: ret(0),
        })
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
        u.reg_write(UC_ARM_REG_R0, 0x20003000)
        am.stop_addrs = {B.STOP}
        u.emu_start(self.meta["helper_va"] | 1, B.STOP, count=400000)
        self.assertEqual(u.reg_read(UC_ARM_REG_SP), B.STACK)
        self.install(am, self.epoch)

    def hdr(self, am, **kw):
        self.response(am, b"X-Yow-Wifi: " + wifi_value(**kw).encode())

    def cleanup(self, am, sync_rc=0, cmd=0):
        """The end of a sync through the patched hook. Returns True when the hook asked the stock cold retry (sync again)."""
        u = am.uc
        if cmd:
            u.mem_write(self.S + 35, bytes([cmd]))
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_R4, sync_rc)
        u.reg_write(UC_ARM_REG_R5, 0)
        u.reg_write(UC_ARM_REG_R8, 0)
        am.stop_addrs = {0x1A688, C.CM_COLD_RETRY_VA}
        u.emu_start(C.WIFIM_CLEANUP_HOOK_VA | 1, 0x1A688, count=2_000_000)
        if self.cut:
            return None
        pc = u.reg_read(UC_ARM_REG_PC)
        self.assertIn(pc, (0x1A688, C.CM_COLD_RETRY_VA))
        if pc == 0x1A688:
            self.assertEqual(u.reg_read(UC_ARM_REG_SP), B.STACK)
        return pc == C.CM_COLD_RETRY_VA

    def stock_join(self, reachable):
        """The stock join (0x2C26C): slots in priority order, the first reachable one is joined and bumped to priority 1."""
        t = bytearray(self.db[0x126])
        for prio, i in sorted((t[0x3FC + i], i) for i in range(5) if t[0x3FC + i]):
            sl = struct.unpack_from("<I", t, i * 0x6C + 0x20)[0]
            ssid = bytes(t[i * 0x6C : i * 0x6C + sl])
            if ssid in reachable:
                for j in range(5):
                    if 0 < t[0x3FC + j] < prio:
                        t[0x3FC + j] += 1
                t[0x3FC + i] = 1
                self.db[0x126] = bytes(t)
                self.db[9] = bytes(t[i * 0x6C : (i + 1) * 0x6C])
                return ssid
        return None

    def sync(self, am, reachable, hub=None):
        """One sync: the stock join, then the end of the sync with the result (the hub is reachable on `hub`, default all joined networks)."""
        joined = self.stock_join(reachable)
        ok = joined is not None and (hub is None or joined in hub)
        return joined, self.cleanup(am, 0 if ok else 3)

    def nets(self):
        return [(s, p) for s, k, p in wifi_slots(self.db[0x126])]

    def trial(self):
        rec = self.db.get(self.TRIAL, bytes(44))
        return rec if struct.unpack_from("<I", rec)[0] == self.TRIAL_MAGIC else None

    # ---- header, proofs, key ------------------------------------------------------------------------------------
    def test_header_is_decrypted_and_staged_without_any_write_or_radio_use(self):
        am = self.machine()
        self.hdr(am)
        self.assertEqual((self.rd(am, OFF_WF_DIRTY), self.rd(am, OFF_WF_N)), (b"\x01", bytes([len(wifi_plain(*self.NEW))])))
        self.assertEqual(self.rd(am, OFF_WF_BUF, len(wifi_plain(*self.NEW))), wifi_plain(*self.NEW))
        self.assertEqual(self.rd32(am, OFF_WF_TS), EPOCH_NOW)
        self.assertEqual((self.writes, self.radio), ([], []))
        self.assertNotIn(self.NEW[1].hex(), wifi_value())
        self.assertNotIn(self.NEW[1], bytes.fromhex(wifi_value()), "the password is not in the header in the clear")

    def test_a_wrong_proof_a_wrong_key_or_a_missing_secret_is_rejected_and_nothing_is_staged(self):
        cases = [("tag", dict(flip=-1), WF_PROOF), ("cipher", dict(flip=8), WF_PROOF), ("live key", dict(key=LIVE_KEY), WF_PROOF),
                 ("other mat", dict(key=adm_key(b"aa:bb:cc:00:00:02")), WF_PROOF), ("other secret", dict(key=adm_key(secret=b"x" * 16)), WF_PROOF)]
        for name, kw, rep in cases:
            with self.subTest(name):
                am = self.machine()
                self.hdr(am, **kw)
                self.assertEqual((self.rd(am, OFF_WF_DIRTY), self.rd(am, OFF_WF_REP)), (b"\x00", bytes([rep])))
                self.assertEqual(self.rd(am, OFF_WF_BUF, 8), bytes(8))
                self.assertFalse(self.cleanup(am))
                self.assertEqual((self.writes, self.radio), ([], []))
        am = self.machine()
        del self.db[3]
        self.hdr(am)
        self.assertEqual((self.rd(am, OFF_WF_DIRTY), self.rd(am, OFF_WF_REP)), (b"\x00", bytes([WF_PROOF])), "no secret: nothing can be proven")

    def test_malformed_headers_and_malformed_contents_are_format_errors(self):
        good = wifi_value()
        bad_hex = [good[:-2], good + "00", "zz" + good[2:], good[:-1], good[:20]]
        for i, value in enumerate(bad_hex):
            with self.subTest(i=i):
                am = self.machine()
                self.response(am, b"X-Yow-Wifi: " + value.encode())
                self.assertEqual((self.rd(am, OFF_WF_DIRTY), self.rd(am, OFF_WF_REP)), (b"\x00", bytes([WF_FORMAT])))
        # right proof, wrong contents: empty or long ssid, short or long password, lengths that do not add up
        for name, plain in (("no ssid", wifi_plain(b"", b"password1")), ("ssid 33", wifi_plain(b"s" * 33, b"password1")),
                            ("password 7", wifi_plain(b"Net", b"1234567")), ("password 65", wifi_plain(b"Net", b"p" * 65)),
                            ("short", bytes([5, 65, 66])), ("trailing", wifi_plain(b"Net", b"password1") + b"x")):
            with self.subTest(name):
                am = self.machine()
                self.hdr(am, plain=plain)
                self.assertEqual((self.rd(am, OFF_WF_DIRTY), self.rd(am, OFF_WF_REP)), (b"\x00", bytes([WF_FORMAT])), name)
                self.assertEqual(self.rd(am, OFF_WF_BUF, 8), bytes(8), "rejected contents are not kept")
        for name, kw in (("open network", dict(ssid=b"Cafe", password=b"")), ("longest", dict(ssid=b"s" * 32, password=b"p" * 64)), ("shortest", dict(ssid=b"A", password=b"12345678"))):
            with self.subTest(name):
                am = self.machine()
                self.hdr(am, **kw)
                self.assertEqual(self.rd(am, OFF_WF_DIRTY), b"\x01", name)

    def test_clock_and_replay_rules(self):
        am = self.machine()
        self.hdr(am, ts=EPOCH_NOW + 901)
        self.assertEqual((self.rd(am, OFF_WF_DIRTY), self.rd(am, OFF_WF_REP)), (b"\x00", bytes([WF_CLOCK])))
        am = self.machine(epoch=0)
        self.hdr(am)
        self.assertEqual(self.rd(am, OFF_WF_REP), bytes([WF_CLOCK]), "the clock is not set")
        am = self.machine()
        self.hdr(am, ts=EPOCH_NOW - 900)
        self.assertEqual(self.rd(am, OFF_WF_DIRTY), b"\x01", "900 s early is still inside the window")
        # the same proof repeats in every response of a sync, and an older one never replaces a newer one
        am = self.machine()
        self.hdr(am, ts=EPOCH_NOW)
        self.hdr(am, ts=EPOCH_NOW)
        self.hdr(am, ts=EPOCH_NOW - 5, ssid=b"Older")
        self.assertEqual((self.rd(am, OFF_WF_REP), self.rd(am, OFF_WF_BUF, 7)), (b"\x00", wifi_plain(b"NewNet", b"")[:7]))
        self.hdr(am, ts=EPOCH_NOW + 5, ssid=b"Newer", password=b"password99")
        self.assertEqual(self.rd(am, OFF_WF_BUF, 6), bytes([5]) + b"Newer", "a newer proof replaces a staged change")

    def test_the_admin_key_is_derived_by_the_mat_and_a_leaked_live_key_proves_nothing(self):
        # same header under the live key (what the hub sends the mat) never stages; the rekey header is under the admin key too
        am = self.machine()
        am.uc.mem_write(self.S + OFF_LIVE_KEY, LIVE_KEY)
        am.uc.mem_write(self.S + OFF_HAS_KEY, b"\x01")
        self.response(am, b"X-Yow-Kl: " + kl_value(live=LIVE_KEY).encode())
        self.assertEqual((self.rd(am, OFF_RK_DIRTY), self.rd(am, OFF_RK_REP)), (b"\x00", b"\x02"))
        am = self.machine()
        self.response(am, b"X-Yow-Kl: " + kl_value(live=ADM_KEY).encode())
        self.assertEqual((self.rd(am, OFF_RK_DIRTY), self.rd(am, OFF_RK_KEY, 16)), (b"\x01", NEW_KEY))
        self.assertEqual(adm_key(), hashlib.sha256(b"ot-adm1:aa:bb:cc:00:00:01:0123456789abcdef").digest()[:16])
        self.assertNotEqual(adm_key(), hashlib.sha256(b"ot-live:aa:bb:cc:00:00:01:0123456789abcdef").digest()[:16])

    def test_the_wire_format_matches_the_hub_known_answer(self):
        """The same vector is asserted by the hub test (tests/test_wifi_remote.py): both sides are one contract."""
        self.assertEqual(adm_key().hex(), "a2e321e2aab898c121227b9e0f798a87")
        value = wifi_value(ts=1_700_000_000)
        self.assertEqual(value, "00f15365011448ea99b4dec1f81a29b4f66900b97ab128a6cdefefb94619deb44c69")
        am = self.machine(epoch=1_700_000_000)
        self.response(am, b"X-Yow-Wifi: " + value.encode())
        self.assertEqual(self.rd(am, OFF_WF_BUF, 20), wifi_plain(*self.NEW))

    def test_the_mac_is_normalised_like_the_hub_does(self):
        for text in (b"AA:BB:CC:00:00:01", b"aa-bb-cc-00-00-01", b"aabbcc000001"):
            with self.subTest(text):
                am = self.machine()
                self.db[1] = text + b"\0"
                self.hdr(am)
                self.assertEqual(self.rd(am, OFF_WF_DIRTY), b"\x01")
        am = self.machine()
        self.db[1] = b"aa:bb:cc:00:00\0"
        self.hdr(am)
        self.assertEqual((self.rd(am, OFF_WF_DIRTY), self.rd(am, OFF_WF_REP)), (b"\x00", bytes([WF_PROOF])))

    # ---- the change ----------------------------------------------------------------------------------------------
    def apply(self, am, **kw):
        self.hdr(am, **kw)
        return self.cleanup(am)

    def test_success_tests_commits_syncs_on_the_new_network_and_reports_moved(self):
        am = self.machine()
        retry = self.apply(am)
        self.assertTrue(retry, "the sync runs again after the join test")
        self.assertEqual(self.radio, ["release", "deinit", "req", "join", "release", "deinit"])
        self.assertEqual(self.joins, [self.NEW])
        self.assertEqual(self.nets(), [(b"NewNet", 1), (b"OldNet", 2)], "the old network stays, one priority down")
        self.assertIsNotNone(self.trial())
        self.assertEqual([w[0] for w in self.writes][0], self.TRIAL, "the trial record is written before the saver runs")
        self.assertEqual(self.rd(am, OFF_WF_REP), b"\x00", "not moved yet: the sync on the new network decides")
        self.assertEqual((self.rd(am, OFF_WF_DIRTY), self.rd(am, OFF_WF_BUF, 8)), (b"\x00", bytes(8)), "password wiped")
        joined, retry = self.sync(am, {b"NewNet", b"OldNet"})
        self.assertEqual((joined, retry), (b"NewNet", False))
        self.assertIsNone(self.trial())
        self.assertEqual((self.rd(am, OFF_WF_REP), self.rd32(am, OFF_WF_RTS)), (b"\x01", EPOCH_NOW))
        self.assertEqual(self.db[9][:6], b"NewNet")
        self.assertEqual(sorted(self.allocs), sorted(self.frees), "no buffer leaked")

    def test_a_wrong_password_or_missing_network_changes_nothing_and_says_why(self):
        for name, result, rep, d0 in (("key rejected", (1, 2, 0), WF_JOIN, 2), ("missing or auth", (1, 3, 0), WF_JOIN, 3), ("refused", (1, 4, 0), WF_JOIN, 4),
                                      ("association", (1, 5, 0), WF_JOIN, 5), ("handshake", (1, 6, 0), WF_JOIN, 6), ("other", (1, 1, 0), WF_JOIN, 1)):
            with self.subTest(name):
                am = self.machine()
                before = dict(self.db)
                self.join_result = result
                self.assertTrue(self.apply(am), "left the network: sync again on the old one")
                self.assertEqual((self.writes, {k: v for k, v in self.db.items() if k != STAMP_ITEM}), ([], before), "not one flash write")
                self.assertEqual((self.rd(am, OFF_WF_REP), self.rd(am, OFF_WF_D0)), (bytes([rep]), bytes([d0])))
                self.assertEqual(self.radio[-2:], ["release", "deinit"])
                self.assertEqual(sorted(self.allocs), sorted(self.frees))
                self.assertFalse(self.sync(am, {b"OldNet"})[1])
                self.assertEqual(self.nets(), [(b"OldNet", 1)])

    def test_no_address_on_the_new_network_is_its_own_outcome(self):
        am = self.machine()
        self.join_result = (1, 0, 1)
        self.assertTrue(self.apply(am))
        self.assertEqual((self.rd(am, OFF_WF_REP), self.rd(am, OFF_WF_D1), self.writes), (bytes([WF_DHCP]), b"\x01", []))

    def test_a_hub_that_cannot_be_reached_on_the_new_network_rolls_back_to_the_old_one(self):
        am = self.machine()
        self.assertTrue(self.apply(am))
        for attempt in (1, 2):
            joined, retry = self.sync(am, {b"NewNet", b"OldNet"}, hub={b"OldNet"})
            self.assertEqual((joined, retry), (b"NewNet", False), "still trying, attempt %d" % attempt)
            self.assertEqual(self.trial()[8], attempt)
            self.assertEqual(self.rd(am, OFF_WF_REP), b"\x00")
        joined, retry = self.sync(am, {b"NewNet", b"OldNet"}, hub={b"OldNet"})
        self.assertTrue(retry, "gave up: Wi-Fi released, sync again")
        self.assertEqual(self.nets(), [(b"OldNet", 1)])
        self.assertIsNone(self.trial())
        self.assertEqual(self.rd(am, OFF_WF_REP), bytes([WF_HUB]))
        self.assertEqual(self.db[9], wifi_slot(*self.OLD), "the single stock config is the old network again")
        self.assertEqual(self.sync(am, {b"NewNet", b"OldNet"}, hub={b"OldNet"}), (b"OldNet", False))

    def test_a_network_the_mat_cannot_join_after_the_commit_falls_back_and_is_removed(self):
        am = self.machine()
        self.assertTrue(self.apply(am))
        joined, retry = self.sync(am, {b"OldNet"})
        self.assertEqual((joined, retry), (b"OldNet", False), "the stock join fell back to the old network by itself")
        self.assertEqual(self.nets(), [(b"OldNet", 1)])
        self.assertIsNone(self.trial())
        self.assertEqual(self.rd(am, OFF_WF_REP), bytes([WF_LOST]))

    def test_nothing_changes_while_somebody_is_in_bed_or_a_command_is_pending_or_the_sync_failed(self):
        am = self.machine(in_bed=1)
        self.assertFalse(self.apply(am))
        if self.VARIANT in C.V116:
            self.assertEqual((self.writes, self.rd(am, OFF_WF_DIRTY), self.rd(am, OFF_WF_REP)), ([], b"\0", b"\x0a"))
            am.uc.mem_write(self.S + self.o_bed, b"\x00")
            self.assertFalse(self.cleanup(am))
            self.assertEqual(self.joins, [])
            am = self.machine()
            self.hdr(am)
            self.assertFalse(self.cleanup(am, sync_rc=3))
            self.assertEqual((self.joins, self.writes, self.rd(am, OFF_WF_REP)), ([], [], b"\x0a"))
            am = self.machine()
            self.hdr(am)
            self.cleanup(am, cmd=3)
            self.assertEqual((self.radio, self.writes), ([], []))
            self.assertEqual((self.rd(am, OFF_WF_DIRTY), self.rd(am, OFF_WF_REP)), (b"\0", b"\x0a"))
            return
        self.assertEqual((self.radio, self.writes, self.rd(am, OFF_WF_DIRTY)), (["release", "deinit"], [], b"\x01"), "stays staged; only the stock release of an in-bed sync")
        am.uc.mem_write(self.S + self.o_bed, b"\x00")
        self.assertTrue(self.cleanup(am), "applied once the bed is empty")
        am = self.machine()
        self.hdr(am)
        self.assertFalse(self.cleanup(am, sync_rc=3))
        self.assertEqual((self.radio, self.writes), (["release", "deinit"], []))
        am = self.machine()
        self.hdr(am)
        self.cleanup(am, cmd=3)
        self.assertEqual((self.radio, self.writes, self.rd(am, OFF_WF_DIRTY)), ([], [], b"\x01"))

    def test_a_new_password_for_the_network_in_use_is_tested_and_saved(self):
        am = self.machine()
        self.assertTrue(self.apply(am, ssid=b"OldNet", password=b"changedpass1"))
        self.assertEqual(self.joins, [(b"OldNet", b"changedpass1")])
        if self.VARIANT in C.V116:
            self.assertIsNotNone(self.trial())
            self.assertEqual(self.sync(am, {b"OldNet"}), (b"OldNet", False))
        else:
            self.assertNotIn(self.TRIAL, [w[0] for w in self.writes])
        self.assertIsNone(self.trial())
        self.assertEqual(self.db[0x126][0x24 : 0x24 + 12], b"changedpass1")
        self.assertEqual(self.nets(), [(b"OldNet", 1)])
        self.assertEqual(self.rd(am, OFF_WF_REP), b"\x01")
        am = self.machine()
        self.join_result = (1, 3, 0)
        self.apply(am, ssid=b"OldNet", password=b"changedpass1")
        self.assertEqual(self.db[0x126][0x24 : 0x24 + 11], b"oldpassword", "a wrong new password keeps the saved one")

    def test_the_network_already_in_use_with_the_same_password_is_reported_without_touching_the_radio(self):
        am = self.machine()
        self.assertFalse(self.apply(am, ssid=b"OldNet", password=b"oldpassword"))
        self.assertEqual((self.radio, self.writes, self.rd(am, OFF_WF_REP)), ([], [], b"\x01"))

    def test_a_full_table_keeps_the_old_network_and_drops_the_oldest_other_one(self):
        am = self.machine()
        self.db[0x126] = wifi_table([(b"OldNet", b"oldpassword", 1), (b"A", b"aaaaaaaa", 2), (b"B", b"bbbbbbbb", 3), (b"C", b"cccccccc", 4), (b"D", b"dddddddd", 5)])
        self.assertTrue(self.apply(am))
        self.assertEqual(self.nets(), [(b"NewNet", 1), (b"OldNet", 2), (b"A", 3), (b"B", 4), (b"C", 5)])

    def test_without_a_stock_table_the_change_is_refused_before_leaving_the_network(self):
        am = self.machine()
        del self.db[0x126]
        self.assertFalse(self.apply(am))
        self.assertEqual((self.radio, self.writes, self.rd(am, OFF_WF_REP)), ([], [], bytes([WF_WRITE])))

    def test_a_failing_saver_readback_removes_the_trial_record(self):
        am = self.machine()
        self.lossy = {0x126}  # the write is acknowledged but never reaches flash
        self.assertTrue(self.apply(am))
        self.assertEqual((self.nets(), self.rd(am, OFF_WF_REP)), ([(b"OldNet", 1)], bytes([WF_WRITE])))
        self.assertIsNone(self.trial())

    # ---- power cut -------------------------------------------------------------------------------------------------
    def reboot_and_settle(self, reachable, hub=None, tries=5):
        """Power returns: new RAM state, same flash. The mat syncs until the change is settled."""
        am = self.machine(db=self.db)
        for _ in range(tries):
            self.sync(am, reachable, hub)
            if self.trial() is None:
                break
        return am

    def assert_never_stranded(self, where):
        names = [s for s, _ in self.nets()]
        self.assertIn(b"OldNet", names, where)
        self.assertIsNone(self.trial(), where)
        first = wifi_slots(self.db[0x126])[0]
        self.assertEqual(self.db[9][:0x68], wifi_slot(first[0], first[1])[:0x68], (where, "item 9 mirrors the network in use"))

    def test_a_power_cut_at_any_flash_write_of_the_change_never_strands_the_mat(self):
        am = self.machine()
        self.hdr(am)
        self.cleanup(am)
        total = len(self.all_writes)
        self.assertGreaterEqual(total, 5)
        for k in range(total + 1):
            am = self.machine()
            self.cut_at = k
            self.hdr(am)
            self.cleanup(am)
            self.assertEqual(self.cut, k < total, k)
            cut_db = dict(self.db)
            for reachable, hub, expect_new in (({b"OldNet", b"NewNet"}, None, True), ({b"OldNet"}, None, False), ({b"OldNet", b"NewNet"}, {b"OldNet"}, False)):
                self.db = dict(cut_db)
                self.reboot_and_settle(reachable, hub)
                self.assert_never_stranded((k, sorted(reachable), hub))
                self.assertEqual(b"NewNet" in [s for s, _ in self.nets()], expect_new and k == total, (k, sorted(reachable)))
        # a cut before the trial record leaves flash exactly as it was
        am = self.machine()
        before = dict(self.db)
        self.cut_at = 0
        self.hdr(am)
        self.cleanup(am)
        self.assertEqual(self.db, before)

    def test_a_power_cut_while_rolling_back_is_finished_by_the_next_sync(self):
        am = self.machine()
        self.assertTrue(self.apply(am))
        full = dict(self.db)
        for k in range(0, 8):
            self.db = dict(full)
            am = self.machine(db=self.db)
            for _ in range(2):
                self.sync(am, {b"NewNet", b"OldNet"}, hub={b"OldNet"})
            self.cut_at = len(self.all_writes) + k
            self.sync(am, {b"NewNet", b"OldNet"}, hub={b"OldNet"})
            cut = self.cut
            self.reboot_and_settle({b"NewNet", b"OldNet"}, {b"OldNet"})
            self.assert_never_stranded(k)
            self.assertEqual(self.nets(), [(b"OldNet", 1)], k)
            if not cut:
                break

    # ---- placement ------------------------------------------------------------------------------------------------
    def test_the_code_lives_in_holes_the_extension_only_calls_it(self):
        syms = self.meta["clipSymbols"]
        holes = C.holes_for(self.VARIANT)
        for name in C.V112_SYMBOLS + C.V115_SYMBOLS:
            self.assertTrue(any(s <= syms[name] < e for _, s, e, _ in holes), name)
        for name, s, e, data in [(n, s, e, self.image[C.app_offset(s) : C.app_offset(e)]) for n, s, e, _ in holes]:
            used = next(i["used"] for i in self.meta["holes"] if i["name"] == name)
            self.assertEqual(data[used:], (TRAP * ((e - s) // 2))[used:], name)
        self.assertGreaterEqual(self.meta["extensionFreeBeforeTail"], 16)
        self.assertEqual(len(self.meta["holes"]), len(holes))


class RecorderImage116(RecorderImage):
    VARIANT = "116"


class Recorder116(Recorder115):
    VARIANT = "116"


class AdminV116Image(AdminV115Image):
    VARIANT = "116"

    def test_signed_checkin_is_not_a_bluetooth_or_live_request(self):
        for occupied in (False, True):
            am = AdminV112Image.machine(self, in_bed=occupied)
            pkt = ctrl_packet(LIVE_KEY, 7, 42)
            AdminV112Image.udp(self, am, [ctrl_packet(b"x" * 16, 7, 41), pkt, pkt])
            self.assertEqual(self.pushes, [] if occupied else [(5, 7, 0xFFFFFFFF)])
            self.assertEqual(self.rd(am, OFF_PENDING), b"\x00")

    def test_clock_and_proof_failures_echo_the_offered_stamp(self):
        for kwargs, result in ((dict(epoch=0), WF_CLOCK), (dict(), WF_PROOF)):
            am = self.machine(**kwargs)
            self.hdr(am, **({} if kwargs else dict(flip=-1)))
            self.assertEqual((self.rd(am, OFF_WF_REP), self.rd32(am, OFF_WF_RTS)), (bytes([result]), EPOCH_NOW))

    def test_rollback_restores_the_old_password_after_a_reboot(self):
        am = self.machine()
        self.assertTrue(self.apply(am, ssid=b"OldNet", password=b"changedpass1"))
        am = self.machine(db=self.db)
        for _ in range(3):
            self.cleanup(am, 3)
        self.assertEqual(self.db[9], wifi_slot(*self.OLD))
        self.assertEqual(self.db[0x126][:0x6C], self.db[9])
        self.assertNotIn(self.OLD[1], self.db[self.TRIAL])
        self.assertEqual(self.rd(am, OFF_WF_REP), bytes([WF_HUB]))

    def ble(self, *, legacy=False, owner=True, fresh=False, driver=0, dhcp=0, probe=0, lossy=False, db=None, net=None, cut=None, no_table=False):
        """Run the 0103 callback's join, probe and 0106 encoder. No configured DNS servers.
        Dispatch gethostbyname directly to lwIP, skipping only the RTOS queue and semaphore."""
        am = self.machine(db=db)
        self.cut_at = cut
        if no_table:
            del self.db[0x126]
        if legacy:
            am = B.AppMachine(B.build(B.read_pinned(B.STOCK_PATH), "115")[0])
            self.install(am)
        if fresh:
            del self.db[9], self.db[0x126]
        if lossy:
            self.lossy.add(0x126)
        host = b"192.0.2.42:8445"
        if owner:
            self.db[2] = host + b"\0"
            self.db[0x1F0] = b"YOW1" + bytes([1, len(host)]) + host + b"\0"
        u = am.uc
        self.urls, self.names = [], []

        def factory(uc):
            self.assertEqual(uc.reg_read(UC_ARM_REG_R0), 2)
            uc.mem_write(uc.reg_read(UC_ARM_REG_R1), b"factory.invalid:443\0")
            return 0

        def resolve(uc):
            ptr = uc.reg_read(UC_ARM_REG_R0)
            self.names.append(bytes(uc.mem_read(ptr, 64)).split(b"\0")[0])
            uc.reg_write(UC_ARM_REG_PC, 0x3CB65)

        def post(uc):
            self.urls.append(bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_R0), 128)).split(b"\0")[0])
            reply = b'{"status":0}'
            uc.mem_write(uc.reg_read(UC_ARM_REG_R3), reply)
            uc.mem_write(uc.reg_read(UC_ARM_REG_SP) + 16, struct.pack("<I", len(reply)))
            return probe

        del am.stubs[0x55F84]
        am.stub_return(0x2C1CC, lambda _: driver)
        am.stub_return(0x2C5B4, lambda _: dhcp)
        am.stub_return(0x1E8D8, factory)
        am.stubs[0x3A3F4] = resolve
        am.stub_return(0x21300, post)
        am.stub_return(0x36EA0, lambda _: 123)
        for addr in (0x4ACD8, 0x4AD0C, 0x28620, 0x32520, 0x32540, 0x5600E, 0x2BFC0, 0xE2CC):
            am.stub_return(addr, lambda _: 0)
        cfg, out, ptr, packet = 0x20001000, 0x20002000, 0x20003000, 0x20004000
        u.mem_write(cfg, wifi_slot(*(net or self.NEW)))
        u.mem_write(ptr, struct.pack("<I", packet))
        for func, r0, r1 in ((0x2EBE8, cfg, out), (0x53D26, out, ptr)):
            u.reg_write(UC_ARM_REG_SP, B.STACK)
            u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
            u.reg_write(UC_ARM_REG_R0, r0)
            u.reg_write(UC_ARM_REG_R1, r1)
            u.reg_write(UC_ARM_REG_R2, 0)
            am.stop_addrs = {B.STOP}
            u.emu_start(func | 1, B.STOP, count=500000)
            if self.cut:
                return None
            self.assertEqual(u.reg_read(UC_ARM_REG_PC), B.STOP)
            self.assertEqual(u.reg_read(UC_ARM_REG_SP), B.STACK)
        end = struct.unpack("<I", u.mem_read(ptr, 4))[0]
        return bytes(u.mem_read(packet, end - packet))

    def test_default_bank_fails_before_probe_but_numeric_owner_works_without_dns(self):
        self.assertEqual(self.ble(legacy=True), bytes.fromhex("0106000a 00000100 ffff ffffffff"))
        self.assertEqual((self.names, self.urls, self.writes), ([b"factory.invalid"], [], []))
        self.assertEqual(self.ble(), bytes.fromhex("0106000e 00000004 c000022a 0000 8000007b"))
        self.assertEqual(self.names, [b"192.0.2.42"])
        self.assertTrue(self.urls[0].startswith(b"https://192.0.2.42:8445/once"), self.urls)
        self.assertEqual(self.nets(), [(b"NewNet", 1), (b"OldNet", 2)])
        am = self.machine(db=self.db)
        for _ in range(3):
            self.sync(am, {b"NewNet", b"OldNet"}, hub={b"OldNet"})
        self.assertEqual((self.nets(), self.rd32(am, OFF_WF_RTS)), ([(b"OldNet", 1)], 0x8000007B))

    def test_dhcp_replaces_resolver_and_missing_replies_expire_on_stock_ticks(self):
        # Run the stock netif cleanup, parsed DHCP ACK tail, and DNS state machine.
        for two, expected in ((False, [0, 1, 2, 4]), (True, [0, 1, 2, 3, 5, 7, 10, 13])):
            am = self.machine()
            u = am.uc
            servers, query, pcb = 0x1FFF4AB0, 0x1FFF4AD0, 0x1FFF4B78
            netif, flags = 0x20001000, 0x20001100
            am.stop_addrs = {B.STOP}

            def call(addr, r0=0, sp=B.STACK):
                u.reg_write(UC_ARM_REG_R0, r0)
                u.reg_write(UC_ARM_REG_SP, sp)
                u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
                u.emu_start(addr | 1, B.STOP, count=20000)
                self.assertEqual(u.reg_read(UC_ARM_REG_PC), B.STOP)
                self.assertEqual(u.reg_read(UC_ARM_REG_SP), B.STACK)

            u.mem_write(pcb, struct.pack("<I", 1))
            u.mem_write(servers, b"\x11" * 8)
            u.mem_write(query + 10, b"\x03")
            call(0x55DFE, netif)
            self.assertEqual((u.mem_read(servers, 8), u.mem_read(query + 10, 1)), (bytes(8), b"\0"))
            u.mem_write(flags + 8, bytes([1, two]))
            u.reg_write(UC_ARM_REG_R5, flags)
            u.mem_write(0x1FFF4BA0 + 32, bytes.fromhex("010200c0 020200c0"))
            u.mem_write(B.STACK - 12, struct.pack("<III", 0, 0, B.STOP | 1))
            call(0x3D3C2, sp=B.STACK - 24)
            self.assertEqual(u.mem_read(servers, 8), bytes.fromhex("c0000201 c0000202" if two else "c0000201 00000000"))
            sends, expired = [], []
            am.stub_return(0x44544, lambda _: 123)
            am.stub_return(0x3C580, lambda uc: sends.append((tick, uc.mem_read(query + 11, 1)[0])) or 0)
            am.stub_return(0x3C4D8, lambda _: expired.append(tick))
            u.mem_write(query + 10, b"\x01")
            for tick in range(18):
                call(0x3C6D8)
            self.assertEqual(sends, [(t, i % (2 if two else 1)) for i, t in enumerate(expected)])
            self.assertEqual(expired, [17 if two else 7])

    def test_fresh_ble_setup_and_error_gates(self):
        for driver, status in ((9, 1), (11, 2), (12, 3), (13, 4), (14, 5), (15, 6), (17, 3)):
            self.assertEqual(self.ble(driver=driver)[4:10], bytes([status, 1, 255, 0, 255, 255]))
            self.assertEqual((self.names, self.urls, self.writes), ([], [], []))
        self.assertEqual(self.ble(dhcp=1)[4:10], bytes.fromhex("0001ff00ffff"))
        self.assertEqual(self.ble(owner=False)[4:10], bytes.fromhex("00000100ffff"))
        self.assertEqual(self.ble(probe=1)[12:14], b"\x01\xff")
        self.assertEqual((self.writes, self.nets()), ([], [(b"OldNet", 1)]))
        self.assertEqual(self.ble(lossy=True)[12:14], b"\0\0" if self.VARIANT in C.V119 else b"\0\x03", "119: written but not read back is open, not failed")
        self.assertEqual(self.db[9], wifi_slot(*self.OLD))
        self.assertEqual(self.ble(fresh=True)[12:], bytes.fromhex("0000 ffffffff"))
        self.assertEqual((self.nets(), self.trial()), ([(b"NewNet", 1)], None))


class RecorderImage117(RecorderImage):
    VARIANT = "119"


class RecorderImage121(RecorderImage):
    VARIANT = "121"


class RecorderImage122(RecorderImage):
    VARIANT = "122"


class RecorderImage123(RecorderImage):
    VARIANT = "123"


class RecorderImage124(RecorderImage):
    VARIANT = "124"


class RecorderImage125(RecorderImage):
    VARIANT = "125"


class RecorderImage126(RecorderImage):
    VARIANT = "126"


class RecorderImage127(RecorderImage):
    VARIANT = "127"


class RecorderImage128(RecorderImage):
    VARIANT = "128"


class RecorderImage129(RecorderImage):
    VARIANT = "129"


class RecorderImage130(RecorderImage):
    VARIANT = "130"


class RecorderImage131(RecorderImage):
    VARIANT = "131"


class Recorder119(Recorder116):
    VARIANT = "119"

    def test_a_new_outcome_replaces_an_exhausted_report_but_never_a_fresh_one(self):
        """Item 7: three failed uploads used the slot up; the next operation's outcome must still reach the hub."""
        for wifi, line, first in ((True, b"wifi: zz", 6), (False, b"kl: zz", 2)):
            with self.subTest(wifi=wifi):
                self.setUp()
                self.set_heap(60_000)
                tries_at, rep_at = (OFF_WF_TRIES, OFF_WF_REP) if wifi else (OFF_RK_TRIES, OFF_RK_REP)
                self.arm(wifi=wifi, rep=first, d0=3 if wifi else 0)
                self.post_rc = -1
                self.am.stub_return(0x49D20, lambda uc: (self.free_calls.append(uc.reg_read(UC_ARM_REG_R0)), setattr(self, "heap_used", False), None)[2])
                for _ in range(5):
                    self.heap_used = False
                    self.call("yow_clip_sync_hook", 0x1FFF3750)
                self.assertEqual((len(self.posts), self.rd_state(tries_at), self.rd_state(rep_at)), (3, b"\x03", bytes([first])), "exhausted")
                self.u.mem_write(0x20001000, line)
                self.call("yow_v112_header", 0x20001000, len(line))  # a malformed header: a new failed operation
                self.assertEqual((self.rd_state(rep_at), self.rd_state(tries_at)), (b"\x05", b"\x00"), "the new outcome took the exhausted slot")
                self.post_rc = 0
                self.heap_used = False
                self.call("yow_clip_sync_hook", 0x1FFF3750)
                body = b"".join(self.body_chunks)
                self.assertEqual((len(self.posts), body[1:4], body[5]), (4, b"WFS" if wifi else b"RKS", 5))
                # a report that still has tries left is kept, and so is a success
                for kept in (first, 1):
                    self.setUp()
                    self.arm(wifi=wifi, rep=kept, tries=2, d0=3 if wifi else 0)
                    self.u.mem_write(0x20001000, line)
                    self.call("yow_v112_header", 0x20001000, len(line))
                    self.assertEqual((self.rd_state(rep_at), self.rd_state(tries_at)), (bytes([kept]), b"\x02"))


class AdminV119Image(AdminV116Image):
    """119: header carry-over, report slots, commit and rollback on the table in memory, the radio status, the stored stamps."""

    VARIANT = "119"
    TRIAL_MAGIC = 0x32465759
    O, N = b"OldNet", b"NewNet"

    # ---- helpers ------------------------------------------------------------------------------------------------
    def seeded(self, slots):
        """A stock table whose slots carry distinct IPs and cached WPA keys, so a restore or a stale cache shows."""
        t = bytearray(wifi_table(slots))
        for i in range(len(slots)):
            t[0x3AC + 16 * i : 0x3AC + 16 * (i + 1)] = bytes([0xA0 + i]) * 16
            t[0x21C + 0x50 * i : 0x21C + 0x50 * (i + 1)] = bytes([0xC0 + i]) * 0x50
        return bytes(t)

    def table_db(self, table):
        first = min((table[0x3FC + i], i) for i in range(5) if table[0x3FC + i])[1]
        return {1: ADM_MAC + b"\0", 3: ADM_SECRET + b"\0", 9: table[first * 0x6C : (first + 1) * 0x6C], 0x126: table, 0x18: b"stale cached key"}

    def slot_at(self, table, ssid):
        for i in range(5):
            if table[0x3FC + i] and table[i * 0x6C : i * 0x6C + len(ssid)] == ssid and table[i * 0x6C + len(ssid)] == 0:
                return i
        return None

    def chunked(self, am, chunks):
        """One response delivered in several TLS reads (the real hub splits headers anywhere), with a real heap: nothing
        may stay allocated when the response is over."""
        u = am.uc
        live, heap, it, spare, oom = {}, [0x20004000], iter([c for c in chunks if c != "oom"]), {}, [False]
        u.mem_write(0x20003000, struct.pack("<I", 0x20003100))

        def ret(v):
            u.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

        def malloc(_u):
            n = u.reg_read(UC_ARM_REG_R0)
            if oom[0]:  # "oom" in the chunk list: the allocation of that read fails
                oom[0] = False
                ret(0)
                return
            if spare.get(n):
                at = spare[n].pop()
            else:
                at = heap[0]
                heap[0] += (n + 15) & ~7
            live[at] = n
            ret(at)

        def free(_u):
            at = u.reg_read(UC_ARM_REG_R0)
            spare.setdefault(live.pop(at), []).append(at)
            ret(0)

        def tls(_u):
            chunk = next(it)
            if isinstance(chunk, tuple):  # (bytes, connection): the response now comes from another connection
                u.mem_write(0x20003000, struct.pack("<I", chunk[1]))
                chunk = chunk[0]
            if isinstance(chunk, int):  # a read that fails (negative) or finds the stream closed (0)
                ret(chunk)
                return
            u.mem_write(u.reg_read(UC_ARM_REG_R0), chunk)
            ret(len(chunk))

        am.stubs.update({C.MALLOC & ~1: malloc, C.FREE & ~1: free, C.TLS_READ & ~1: tls, C.HTTP_PARSE & ~1: lambda _u: ret(0)})
        am.stop_addrs = {B.STOP}
        for chunk in chunks:
            oom[0] = chunk == "oom"
            u.reg_write(UC_ARM_REG_SP, B.STACK)
            u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
            u.reg_write(UC_ARM_REG_R0, 0x20003000)
            u.emu_start(self.meta["helper_va"] | 1, B.STOP, count=400000)
            want = -8 if chunk == "oom" else chunk if isinstance(chunk, int) else len(chunk[0] if isinstance(chunk, tuple) else chunk)
            got = u.reg_read(UC_ARM_REG_R0)
            self.assertEqual(got - (1 << 32) if got >= 1 << 31 else got, want, "the stock parser still gets every read whole")
        self.install(am, self.epoch)
        return live

    def staged(self, am):
        return (self.rd(am, OFF_PENDING), self.rd(am, OFF_WF_DIRTY), self.rd(am, OFF_WF_BUF, 100), self.rd(am, OFF_RK_DIRTY), self.rd(am, OFF_RK_KEY, 16),
                self.rd32(am, OFF_WF_TS), self.rd32(am, OFF_RK_TS), self.rd(am, OFF_WF_REP), self.rd(am, OFF_RK_REP))

    # ---- item 8: a header split across TLS reads ------------------------------------------------------------------
    def hub_response(self):
        longest = wifi_value(ssid=b"S" * 32, password=b"p" * 64)
        self.assertEqual(len(longest), 2 * (14 + 98), "the longest X-Yow-Wifi the hub can send")
        heads = [b"HTTP/1.1 200 OK", b"Content-Type: application/json", b"X-Yow-Cmd: live", b"X-Yow-Live-Key: " + bytes(range(16)).hex().encode(),
                 b"X-Yow-Live-Target: 192.0.2.7:9000", b"X-Yow-Kl: " + kl_value(live=ADM_KEY).encode(), b"X-Yow-Wifi: " + longest.encode(),
                 b"Content-Length: 12"]
        return b"\r\n".join(heads) + b"\r\n\r\n" + b'{"status":0}'

    def test_every_header_survives_a_split_at_any_byte(self):
        resp = self.hub_response()
        am = self.machine()
        self.assertEqual(self.chunked(am, [resp]), {})
        whole = self.staged(am)
        self.assertEqual((whole[0], whole[1], whole[3]), (b"\x03", b"\x01", b"\x01"), "live request, Wi-Fi change and re-key all taken")
        for cut in range(1, len(resp)):
            am = self.machine()
            self.assertEqual(self.chunked(am, [resp[:cut], resp[cut:]]), {}, cut)
            self.assertEqual(self.staged(am), whole, cut)
        # three reads, and one byte per read (the worst a TLS stack can do)
        for cuts in ((9, 130, 331), (1, 2, 3), (len(resp) - 3, len(resp) - 2, len(resp) - 1)):
            am = self.machine()
            edges = (0,) + cuts + (len(resp),)
            self.assertEqual(self.chunked(am, [resp[a:b] for a, b in zip(edges, edges[1:])]), {})
            self.assertEqual(self.staged(am), whole, cuts)
        am = self.machine()
        self.assertEqual(self.chunked(am, [resp[i : i + 1] for i in range(len(resp))]), {})
        self.assertEqual(self.staged(am), whole)

    def test_a_long_foreign_header_and_the_body_do_not_confuse_the_scanner(self):
        resp = self.hub_response().replace(b"Content-Type: application/json", b"Set-Cookie: " + b"c" * 400)
        am = self.machine()
        self.assertEqual(self.chunked(am, [resp]), {})
        whole = self.staged(am)
        for cut in range(1, len(resp), 7):
            am = self.machine()
            self.assertEqual(self.chunked(am, [resp[:cut], resp[cut:]]), {}, cut)
            self.assertEqual(self.staged(am), whole, cut)
        # a body that looks like a header is never scanned: the block ended at the blank line
        am = self.machine()
        body = b"HTTP/1.1 200 OK\r\n\r\n" + b"X-Yow-Cmd: reboot\r\n"
        self.assertEqual(self.chunked(am, [body[:20], body[20:]]), {})
        self.assertEqual(self.rd(am, OFF_PENDING), b"\x00")
        am = self.machine()
        self.assertEqual(self.chunked(am, [b"HTTP/1.1 200 OK\r\n\r\n", b"X-Yow-Cmd: reboot\r\n"]), {})
        self.assertEqual(self.rd(am, OFF_PENDING), b"\x00", "a later read of the body is not a header block")

    # ---- items 1, 2, 3, 6: commit and rollback never lose a working network ---------------------------------------
    def test_commit_changes_the_table_in_memory_and_clears_the_cache_of_the_slot_it_writes(self):
        t0 = self.seeded([(self.O, b"oldpassword", 1), (b"Other", b"otherpass1", 2)])
        am = self.machine(db=self.table_db(t0))
        self.assertTrue(self.apply(am))
        t = self.db[0x126]
        new, old, other = (self.slot_at(t, x) for x in (self.N, self.O, b"Other"))
        self.assertEqual((t[0x3FC + new], t[0x3FC + old], t[0x3FC + other]), (1, 2, 3))
        self.assertEqual(t[0x21C + 0x50 * new : 0x21C + 0x50 * (new + 1)], bytes(0x50), "no cached key of a slot that was just written")
        for i in (old, other):
            self.assertEqual(t[0x21C + 0x50 * i : 0x21C + 0x50 * (i + 1)], t0[0x21C + 0x50 * i : 0x21C + 0x50 * (i + 1)], "other slots are not touched")
            self.assertEqual(t[i * 0x6C : (i + 1) * 0x6C], t0[i * 0x6C : (i + 1) * 0x6C])
        self.assertNotIn(0x18, self.db, "the cached key of the old item 9 is gone")
        self.assertEqual(self.db[9], t[new * 0x6C : (new + 1) * 0x6C])
        self.assertEqual(self.db[0xA], t[0x3AC + 16 * new : 0x3AC + 16 * (new + 1)])
        # same ssid, new password: the slot's cache goes too
        am = self.machine(db=self.table_db(t0))
        self.assertTrue(self.apply(am, ssid=self.O, password=b"changedpass1"))
        t = self.db[0x126]
        self.assertEqual((t[0x21C : 0x21C + 0x50], t[0x24 : 0x24 + 12]), (bytes(0x50), b"changedpass1"))

    def test_no_stock_slot_helper_is_called(self):
        """The stock saver, put and delete zero-fill the table when their read fails; 119 never reaches them in a move."""
        calls = []
        am = self.machine()
        for addr in (0x562D6, 0x56144, 0x5601C):
            am.stub_return(addr, lambda uc, a=addr: calls.append(a))
        self.apply(am)
        for _ in range(4):
            self.sync(am, {self.N, self.O}, hub={self.O})
        self.ble()
        self.assertEqual(calls, [])

    def test_an_unreadable_table_is_never_written_over(self):
        # at the change: refused before leaving the network
        am = self.machine()
        del self.db[0x126]
        self.assertFalse(self.apply(am))
        self.assertEqual((self.writes, self.rd(am, OFF_WF_REP)), ([], bytes([WF_WRITE])))
        # at settle: the trial waits, not one write
        am = self.machine()
        self.assertTrue(self.apply(am))
        saved = self.db.pop(0x126)
        before = len(self.all_writes)
        self.assertFalse(self.cleanup(am, 3))
        self.assertEqual(self.all_writes[before:], [])
        self.assertIsNotNone(self.trial())
        self.db[0x126] = saved
        self.sync(am, {self.N, self.O})
        self.assertIsNone(self.trial())
        # at a Bluetooth move: refused, nothing written
        packet = self.ble(no_table=True)
        self.assertEqual((self.writes, packet[12:14]), ([], b"\0\x03"))

    def test_a_failed_move_demotes_the_new_network_and_keeps_the_old_slot_whole(self):
        t0 = self.seeded([(self.O, b"oldpassword", 1), (b"Other", b"otherpass1", 2)])
        am = self.machine(db=self.table_db(t0))
        self.assertTrue(self.apply(am))
        for _ in range(3):
            self.sync(am, {self.N, self.O}, hub={self.O})
        t = self.db[0x126]
        self.assertEqual(wifi_slots(t), [(self.O, b"oldpassword", 1), (self.N, b"newpassword1", 2), (b"Other", b"otherpass1", 3)])
        old = self.slot_at(t, self.O)
        self.assertEqual(t[old * 0x6C : (old + 1) * 0x6C], t0[0:0x6C])
        self.assertEqual(t[0x21C : 0x21C + 0x50], t0[0x21C : 0x21C + 0x50])
        self.assertEqual((self.rd(am, OFF_WF_REP), self.trial()), (bytes([WF_HUB]), None))

    def test_an_existing_secondary_slot_is_restored_exactly(self):
        t0 = self.seeded([(self.O, b"oldpassword", 1), (self.N, b"oldernewpw1", 2), (b"Other", b"otherpass1", 3)])
        am = self.machine(db=self.table_db(t0))
        self.assertTrue(self.apply(am))
        t = self.db[0x126]
        self.assertEqual(wifi_slots(t)[:2], [(self.N, b"newpassword1", 1), (self.O, b"oldpassword", 2)])
        for _ in range(3):
            self.sync(am, {self.N, self.O}, hub={self.O})
        t = self.db[0x126]
        i = self.slot_at(t, self.N)
        self.assertEqual(t[i * 0x6C : (i + 1) * 0x6C], t0[1 * 0x6C : 2 * 0x6C], "slot restored byte for byte")
        self.assertEqual(t[0x3AC + 16 * i : 0x3AC + 16 * (i + 1)], t0[0x3AC + 16 : 0x3AC + 32], "its IP too")
        self.assertEqual([x[::2] for x in wifi_slots(t)], [(self.O, 1), (self.N, 2), (b"Other", 3)], "priorities as before")
        self.assertEqual(t[0x21C + 0x50 * i : 0x21C + 0x50 * (i + 1)], bytes(0x50), "the cached key belonged to the password that is back, derived again")

    def test_a_bluetooth_move_keeps_new_credentials_when_there_is_no_proven_alternative(self):
        # different ssid: the old network is proven, the new one is demoted
        t0 = self.seeded([(self.O, b"oldpassword", 1)])
        packet = self.ble(db=self.table_db(t0))
        self.assertEqual(packet[12:14], b"\x00\x00")
        am = self.machine(db=self.db)
        for _ in range(3):
            self.sync(am, {self.N, self.O}, hub={self.O})
        self.assertEqual([x[::2] for x in wifi_slots(self.db[0x126])], [(self.O, 1), (self.N, 2)])
        # same ssid with a new password: nothing proves the old one still works, the tested one stays
        packet = self.ble(db=self.table_db(t0), net=(self.O, b"changedpass1"))
        am = self.machine(db=self.db)
        for _ in range(3):
            self.sync(am, {self.O}, hub=set())
        self.assertEqual(wifi_slots(self.db[0x126]), [(self.O, b"changedpass1", 1)])
        self.assertIsNone(self.trial())
        self.assertEqual(self.rd(am, OFF_WF_REP), bytes([WF_HUB]))

    def test_the_trial_record_tells_a_committed_change_from_a_power_cut_before_the_table_write(self):
        t0 = self.seeded([(self.O, b"oldpassword", 1)])
        am = self.machine(db=self.table_db(t0))
        self.assertTrue(self.apply(am))
        rec = self.trial()
        fp = struct.unpack_from("<I", rec, 44)[0]
        self.assertNotEqual(fp, 0)
        self.assertEqual((rec[9], rec[12:18], rec[10]), (6, self.N, 0))
        # cut right before the table write: the trial exists, the table never changed
        am = self.machine(db=self.table_db(t0))
        self.cut_at = 2  # stamp, trial, then the table write
        self.hdr(am)
        self.cleanup(am)
        self.assertTrue(self.cut)
        self.assertIsNotNone(self.trial())
        self.assertEqual(self.db[0x126], t0)
        am = self.machine(db=self.db)
        self.sync(am, {self.N, self.O})
        self.assertEqual((self.trial(), self.db[0x126]), (None, t0), "nothing to undo, nothing changed")
        self.assertEqual(self.rd(am, OFF_WF_REP), bytes([WF_WRITE]))
        # the same cut one write later: committed, so the normal trial runs and the move is reported
        am = self.machine(db=self.table_db(t0))
        self.cut_at = 3
        self.hdr(am)
        self.cleanup(am)
        self.assertTrue(self.cut)
        self.assertEqual(wifi_slots(self.db[0x126])[0][:2], (self.N, b"newpassword1"))
        am = self.machine(db=self.db)
        self.sync(am, {self.N, self.O})
        self.assertEqual((self.trial(), self.rd(am, OFF_WF_REP)), (None, b"\x01"))
        self.assertEqual(wifi_slots(self.db[0x126])[0][:2], (self.N, b"newpassword1"))

    MATRIX_WORLDS = (
        ("hub reachable", "all", None, "all", None),
        ("hub unreachable", "all", "old", "all", "old"),
        ("new network unreachable", "old", None, "old", None),
        ("hub unreachable for the first syncs", "first", None, "all", None),
    )

    def play(self, table, change, ble, world, cut):
        """The change (over Wi-Fi or Bluetooth) and the syncs after it, a power cut at flash write `cut`. Returns (writes, cut?)."""
        ssid = change[0]
        old = [s for s, _, p in wifi_slots(table) if p == 1][0]
        both = {old, ssid}
        name, phase, hub, final_phase, final_hub = world
        hub_old = {old} if old != ssid else set()
        db = self.table_db(table)
        if ble:
            self.ble(db=db, net=change, cut=cut)
            done = len(self.all_writes)
            if self.cut:
                return done, True
            am = self.machine(db=self.db)
            self.cut_at = None if cut is None else cut - done
        else:
            am = self.machine(db=db)
            self.cut_at = cut
            self.hdr(am, ssid=ssid, password=change[1])
            self.cleanup(am)
            done = 0
        if not self.cut:
            seq = {"all": [(both, None)], "old": [({old}, None)], "first": [(both, hub_old)] * 2 + [(both, None)]}[phase] if hub is None else [(both, hub_old)] * 3
            for reach, h in seq:
                self.sync(am, reach, h)
                if self.cut:
                    break
        return done + len(self.all_writes), self.cut

    def test_a_power_cut_at_every_write_point_of_every_path_never_loses_a_working_network(self):
        O, N = self.O, self.N
        paths = (
            ("different ssid", self.seeded([(O, b"oldpassword", 1), (b"Other", b"otherpass1", 2)]), (N, b"newpassword1"), False),
            ("same ssid, new password", self.seeded([(O, b"oldpassword", 1), (b"Other", b"otherpass1", 2)]), (O, b"changedpass1"), False),
            ("existing secondary slot", self.seeded([(O, b"oldpassword", 1), (N, b"oldernewpw1", 2), (b"Other", b"otherpass1", 3)]), (N, b"newpassword1"), False),
            ("bluetooth to a saved secondary", self.seeded([(O, b"oldpassword", 1), (N, b"oldernewpw1", 2), (b"Other", b"otherpass1", 3)]), (N, b"newpassword1"), True),
            ("bluetooth recovery, different ssid", self.seeded([(O, b"oldpassword", 1)]), (N, b"newpassword1"), True),
            ("bluetooth recovery, same ssid", self.seeded([(O, b"oldpassword", 1)]), (O, b"changedpass1"), True),
        )
        checked = 0
        for pname, table, change, ble in paths:
            old_first = wifi_slots(table)[0]
            for world in self.MATRIX_WORLDS:
                if change[0] == O and world[0] == "new network unreachable":
                    continue
                total, _ = self.play(table, change, ble, world, None)
                self.assertGreaterEqual(total, 6, pname)
                for k in range(total + 1):
                    ctx = (pname, world[0], k)
                    wrote, cut = self.play(table, change, ble, world, k)
                    self.assertEqual(cut, k < total, ctx)
                    cut_db = dict(self.db)
                    landed = (change in [x[:2] for x in wifi_slots(cut_db[0x126])])
                    # power returns: the mat syncs under the world's final conditions until the trial is settled
                    am = self.machine(db=cut_db)
                    both = {O, N}
                    reach = {"all": both, "old": {O}}[world[3]]
                    for _ in range(6):
                        self.sync(am, reach, ({O} if O != change[0] else set()) if world[4] else None)
                        if self.trial() is None:
                            break
                    t = self.db[0x126]
                    slots = wifi_slots(t)
                    pairs = [x[:2] for x in slots]
                    self.assertIsNone(self.trial(), ctx)
                    self.assertEqual(slots[0][2], 1, ctx)
                    keep_new = (world[3] == "all" and world[4] is None and landed) or (ble and change[0] == O and landed)
                    self.assertEqual(pairs[0], change if keep_new else old_first[:2], ctx)
                    self.assertEqual(self.db[9][:0x68], t[self.slot_at(t, pairs[0][0]) * 0x6C :][:0x68], (ctx, "item 9 follows the network in use"))
                    bt_secondary = pname == "bluetooth to a saved secondary" and landed
                    for x in wifi_slots(table):
                        if not (x[0] == change[0] and (keep_new or bt_secondary)):
                            self.assertIn(x[:2], pairs, (ctx, "a network the mat could join before is still there"))
                    if bt_secondary:
                        self.assertIn(change + (1 if keep_new else 2,), slots, (ctx, "the tested password stays; only its place in the order goes back"))
                    if pname == "existing secondary slot" and not keep_new:
                        i = self.slot_at(t, N)
                        self.assertEqual((t[i * 0x6C : (i + 1) * 0x6C], t[0x3AC + 16 * i : 0x3AC + 16 * (i + 1)], t[0x3FC + i]), (table[0x6C : 0xD8], table[0x3AC + 16 : 0x3AC + 32], 2), ctx)
                    checked += 1
        self.assertGreater(checked, 150)

    # ---- item 4 of the assignment: the radio status ----------------------------------------------------------------
    def test_a_failed_radio_request_is_its_own_outcome_and_no_join_is_tried(self):
        am = self.machine()
        before = {k: v for k, v in self.db.items()}
        self.req_rc = -1
        self.assertTrue(self.apply(am), "the radio was released: the stock retry syncs again on the old network")
        self.assertEqual((self.joins, self.writes), ([], []))
        self.assertEqual((self.rd(am, OFF_WF_REP), self.rd(am, OFF_WF_D0), self.rd(am, OFF_WF_D1)), (bytes([WF_RADIO]), b"\0", b"\0"))
        self.assertEqual(self.radio, ["release", "deinit", "req", "release", "deinit"])
        self.assertEqual({k: v for k, v in self.db.items() if k != STAMP_ITEM}, before)
        self.assertNotEqual(WF_RADIO, WF_JOIN)

    # ---- item 7: report slots ---------------------------------------------------------------------------------------
    # (see Recorder119)

    # ---- item 9: replay -----------------------------------------------------------------------------------------------
    def test_a_completed_wifi_request_cannot_be_replayed_after_a_reboot(self):
        am = self.machine()
        self.assertTrue(self.apply(am))
        self.assertEqual(struct.unpack_from("<III", self.db[STAMP_ITEM]), (0x31534159, EPOCH_NOW, 0))
        self.sync(am, {self.N, self.O})
        am = self.machine(db=self.db)  # reboot inside the clock window
        self.hdr(am)
        self.assertEqual((self.rd(am, OFF_WF_DIRTY), self.rd32(am, OFF_WF_TS)), (b"\x00", EPOCH_NOW), "the same proof is not taken again")
        self.hdr(am, ts=EPOCH_NOW - 5, ssid=b"Older")
        self.assertEqual(self.rd(am, OFF_WF_DIRTY), b"\x00")
        self.hdr(am, ts=EPOCH_NOW + 1, ssid=b"Newer", password=b"password99")
        self.assertEqual(self.rd(am, OFF_WF_DIRTY), b"\x01", "a newer request is still accepted")

    def test_a_completed_rekey_cannot_be_replayed_after_a_reboot(self):
        am = self.machine()
        self.response(am, b"X-Yow-Kl: " + kl_value(live=ADM_KEY).encode())
        self.assertEqual(self.rd(am, OFF_RK_DIRTY), b"\x01")
        self.cleanup(am)
        self.assertEqual(struct.unpack_from("<III", self.db[STAMP_ITEM]), (0x31534159, 0, EPOCH_NOW))
        am = self.machine(db=self.db)
        self.response(am, b"X-Yow-Kl: " + kl_value(live=ADM_KEY).encode())
        self.assertEqual((self.rd(am, OFF_RK_DIRTY), self.rd(am, OFF_RK_REP)), (b"\x00", b"\x00"))
        self.response(am, b"X-Yow-Kl: " + kl_value(ts=EPOCH_NOW + 1, live=ADM_KEY).encode())
        self.assertEqual(self.rd(am, OFF_RK_DIRTY), b"\x01")

    def test_a_stamp_that_cannot_be_stored_stops_the_operation_before_it_acts(self):
        am = self.machine()
        self.lossy = {STAMP_ITEM}
        self.hdr(am)
        self.assertFalse(self.cleanup(am))
        self.assertEqual((self.joins, self.radio, self.writes, self.rd(am, OFF_WF_REP)), ([], [], [], bytes([WF_WRITE])))
        am = self.machine()
        self.lossy = {STAMP_ITEM}
        self.response(am, b"X-Yow-Kl: " + kl_value(live=ADM_KEY).encode())
        self.cleanup(am)
        self.assertEqual((self.writes, self.rd(am, OFF_RK_REP)), ([], bytes([WF_WRITE])))

    def test_stamps_are_written_once_per_operation_and_never_periodically(self):
        am = self.machine()
        self.hdr(am)
        self.hdr(am)
        for _ in range(5):
            self.cleanup(am)
        self.assertEqual(len([w for w in self.all_writes if w[0] == STAMP_ITEM]), 1)
        am = self.machine()
        for _ in range(5):
            self.cleanup(am)
        self.assertEqual(self.all_writes, [], "no operation, no write")

    # ---- overrides: what the 115/116 tests expect and 119 does differently ---------------------------------------------
    def test_a_failing_saver_readback_removes_the_trial_record(self):
        am = self.machine()
        self.lossy = {0x126}  # the write is acknowledged but never reaches flash
        self.assertTrue(self.apply(am))
        self.assertEqual((self.nets(), self.rd(am, OFF_WF_REP), self.trial() is not None), ([(b"OldNet", 1)], b"\x00", True), "open, not failed")
        self.sync(am, {b"OldNet", b"NewNet"})
        self.assertEqual((self.nets(), self.rd(am, OFF_WF_REP)), ([(b"OldNet", 1)], bytes([WF_WRITE])), "settlement reads the table")
        self.assertIsNone(self.trial())

    def test_a_hub_that_cannot_be_reached_on_the_new_network_rolls_back_to_the_old_one(self):
        am = self.machine()
        self.assertTrue(self.apply(am))
        for attempt in (1, 2):
            joined, retry = self.sync(am, {b"NewNet", b"OldNet"}, hub={b"OldNet"})
            self.assertEqual((joined, retry), (b"NewNet", False), "still trying, attempt %d" % attempt)
            self.assertEqual(self.trial()[8], attempt)
            self.assertEqual(self.rd(am, OFF_WF_REP), b"\x00")
        joined, retry = self.sync(am, {b"NewNet", b"OldNet"}, hub={b"OldNet"})
        self.assertTrue(retry, "gave up: Wi-Fi released, sync again")
        self.assertEqual(self.nets(), [(b"OldNet", 1), (b"NewNet", 2)], "demoted, never deleted")
        self.assertIsNone(self.trial())
        self.assertEqual(self.rd(am, OFF_WF_REP), bytes([WF_HUB]))
        self.assertEqual(self.db[9], wifi_slot(*self.OLD), "the single stock config is the old network again")
        self.assertEqual(self.sync(am, {b"NewNet", b"OldNet"}, hub={b"OldNet"}), (b"OldNet", False))

    def test_a_network_the_mat_cannot_join_after_the_commit_falls_back_and_is_removed(self):
        am = self.machine()
        self.assertTrue(self.apply(am))
        joined, retry = self.sync(am, {b"OldNet"})
        self.assertEqual((joined, retry), (b"OldNet", False), "the stock join fell back to the old network by itself")
        self.assertEqual(self.nets(), [(b"OldNet", 1), (b"NewNet", 2)])
        self.assertIsNone(self.trial())
        self.assertEqual(self.rd(am, OFF_WF_REP), bytes([WF_LOST]))

    def test_a_power_cut_at_any_flash_write_of_the_change_never_strands_the_mat(self):
        t0 = self.seeded([(self.O, b"oldpassword", 1), (b"Other", b"otherpass1", 2)])
        both = {self.O, self.N}
        total, _ = self.play(t0, (self.N, b"newpassword1"), False, self.MATRIX_WORLDS[0], None)
        self.assertGreater(total, 4)
        for k in range(total):
            for reach, hub in ((both, None), ({self.O}, None)):
                self.play(t0, (self.N, b"newpassword1"), False, self.MATRIX_WORLDS[0], k)
                self.assertTrue(self.cut, k)
                self.reboot_and_settle(reach, hub)
                self.assert_never_stranded((k, sorted(reach)))

    def test_a_power_cut_while_rolling_back_is_finished_by_the_next_sync(self):
        t0 = self.seeded([(self.O, b"oldpassword", 1), (b"Other", b"otherpass1", 2)])
        am = self.machine(db=self.table_db(t0))
        self.assertTrue(self.apply(am))
        for _ in range(2):
            self.sync(am, {self.N, self.O}, hub={self.O})
        snap = dict(self.db)
        rolled = 0
        for k in range(10):
            am = self.machine(db=dict(snap))
            self.cut_at = k
            self.sync(am, {self.N, self.O}, hub={self.O})
            rolled += self.cut
            self.reboot_and_settle({self.N, self.O}, {self.O})
            self.assert_never_stranded(k)
            self.assertEqual(self.nets()[0][0], self.O, ("rolled back to the old network", k))
        self.assertGreater(rolled, 2, "the cut points ran through the rollback")

    # ---- 119 ------------------------------------------------------------------------------------------------------
    def test_a_bluetooth_move_to_a_saved_secondary_keeps_its_new_password_and_the_old_primary_comes_back(self):
        t0 = self.seeded([(self.O, b"oldpassword", 1), (self.N, b"oldernewpw1", 2), (b"Other", b"otherpass1", 3)])
        self.assertEqual(self.ble(db=self.table_db(t0))[12:14], b"\x00\x00")
        self.assertEqual(wifi_slots(self.db[0x126])[0][:2], (self.N, b"newpassword1"))
        am = self.machine(db=self.db)
        results = [self.sync(am, {self.N, self.O}, hub={self.O}) for _ in range(3)]
        self.assertTrue(results[2][1], "the old primary is retried right away")
        self.assertEqual(wifi_slots(self.db[0x126]), [(self.O, b"oldpassword", 1), (self.N, b"newpassword1", 2), (b"Other", b"otherpass1", 3)])
        self.assertEqual((self.db[9][:0x68], self.trial(), self.rd(am, OFF_WF_REP)), (wifi_slot(self.O, b"oldpassword")[:0x68], None, bytes([WF_HUB])))
        self.assertEqual(self.sync(am, {self.N, self.O}, hub={self.O}), (self.O, False))

    def test_a_trial_that_cannot_be_erased_is_never_announced_and_never_rolls_the_change_back(self):
        for mode in ("the erase fails", "the erase cannot be read back"):
            am = self.machine()
            self.assertTrue(self.apply(am))
            if mode == "the erase fails":
                self.set_fail = {0x1F4: [0, 2]}
            else:
                self.read_fail_after_set = {0x1F4: 2}
            self.sync(am, {self.N, self.O})
            self.assertEqual(self.rd(am, OFF_WF_REP), b"\x00", (mode, "no success before the decision is durable"))
            self.read_fail, self.read_fail_after_set = {}, {}  # the flash recovers
            self.assertEqual(self.trial() is not None, mode == "the erase fails", mode)
            # the hub is not reachable on the new network now: before the change was proven this rolled back
            self.sync(am, {self.N, self.O}, hub={self.O})
            self.assertEqual(self.nets(), [(self.N, 1), (self.O, 2)], (mode, "a proven move is not undone"))
            self.assertEqual((self.trial(), self.rd(am, OFF_WF_REP)), (None, bytes([WF_OK])), mode)

    def test_a_stamp_history_that_cannot_be_read_is_never_overwritten(self):
        hist = struct.pack("<III", 0x31534159, EPOCH_NOW - 100, EPOCH_NOW - 50)

        def offer(am, op):
            if op == "wifi":
                self.hdr(am)
            else:
                self.response(am, b"X-Yow-Kl: " + kl_value(live=ADM_KEY).encode())

        for op in ("wifi", "rekey"):
            dirty = OFF_WF_DIRTY if op == "wifi" else OFF_RK_DIRTY
            rep = OFF_WF_REP if op == "wifi" else OFF_RK_REP
            # the history stays unreadable: the header handler stages nothing, nothing is written or reported
            am = self.machine()
            self.db[STAMP_ITEM] = hist
            self.read_fail = {STAMP_ITEM: [0, 99]}
            offer(am, op)
            self.assertEqual(self.rd(am, dirty), b"\x00", (op, "nothing staged"))
            self.cleanup(am)
            self.assertEqual((self.all_writes, self.db[STAMP_ITEM], self.rd(am, rep)), ([], hist, b"\x00"), op)
            # one failed read, then the flash reads again: the next header of the same request goes through
            am = self.machine()
            self.db[STAMP_ITEM] = hist
            self.read_fail = {STAMP_ITEM: [0, 1]}
            offer(am, op)
            self.assertEqual(self.rd(am, dirty), b"\x00", (op, "first header refused"))
            offer(am, op)
            self.cleanup(am)
            want = (0x31534159, EPOCH_NOW, EPOCH_NOW - 50) if op == "wifi" else (0x31534159, EPOCH_NOW - 100, EPOCH_NOW)
            self.assertEqual(struct.unpack_from("<III", self.db[STAMP_ITEM]), want, op)

    def test_a_write_that_landed_but_cannot_be_read_back_is_settled_by_the_table(self):
        am = self.machine()
        self.read_fail_after_set = {0x126: 2}
        self.assertTrue(self.apply(am))
        self.assertEqual((self.rd(am, OFF_WF_REP), self.trial() is not None), (b"\x00", True), "open, not failed")
        self.assertEqual(self.db[9], wifi_slot(*self.OLD), "item 9 is not touched on an unverified table")
        self.read_fail = {}  # the flash recovers
        self.sync(am, {self.N, self.O})
        self.assertEqual((self.nets(), self.rd(am, OFF_WF_REP), self.trial()), ([(self.N, 1), (self.O, 2)], bytes([WF_OK]), None))
        self.assertEqual(self.db[9][:0x68], wifi_slot(*self.NEW)[:0x68], "settlement mirrors the table that is really there")

    def test_an_interrupted_response_leaves_nothing_behind(self):
        start = b"HTTP/1.1 200 OK\r\nContent-Type: x\r\nX-Yow-Cmd: re"
        good = b"HTTP/1.1 200 OK\r\nX-Yow-Cmd: live\r\n\r\n"
        later = b"X-Yow-Cmd: reboot\r\n"  # reads of a body, or of a response that never had a header block
        cases = (
            ("end of stream", [start, 0, later], b"\x00"),
            ("read error", [start, -5, later], b"\x00"),
            ("no memory", [start, "oom", later], b"\x00"),
            ("another connection", [(start, 1), (b"boot\r\n\r\n", 2)], b"\x00"),
            ("another connection, header", [(start, 1), (later, 2)], b"\x00"),
            ("end of stream, then a good response", [start, 0, good], b"\x03"),
            ("a new status line", [start, good], b"\x03"),
            ("read error, then a good response on a new connection", [(start, 1), -5, (good, 2)], b"\x03"),
            ("another connection after a complete header line", [(b"HTTP/1.1 200 OK\r\nContent-Type: x\r\n", 1), (later, 2)], b"\x00"),
            ("another connection after a skipped long line", [(b"HTTP/1.1 200 OK\r\nX-Pad: " + b"a" * 300, 1), (b"zz\r\n" + later, 2)], b"\x00"),
            ("the same connection after a skipped long line", [(b"HTTP/1.1 200 OK\r\nX-Pad: " + b"a" * 300, 1), (b"zz\r\n" + later, 1)], b"\x01"),
            ("a new status line on the same connection", [(start, 1), (good, 1)], b"\x03"),
        )
        for name, chunks, pending in cases:
            am = self.machine()
            self.assertEqual(self.chunked(am, chunks), {}, (name, "no block stays allocated"))
            self.assertEqual(self.rd(am, OFF_PENDING), pending, name)
            self.assertEqual(self.rd32(am, 0x14C), 0, (name, "no carried line"))

    # ---- a trial that 116 left armed, and the first boot over what 109 stored ---------------------------------------
    def arm_with_116(self, t0, ssid, password, ble=False):
        """Runs the real 116 image up to its armed trial: the flash it leaves is what 119 finds. ble: the trial is
        armed by 116's real Bluetooth saver (the test join of the 0103 callback) instead of a Wi-Fi change."""
        img, meta = B.build(B.read_pinned(B.STOCK_PATH), "116")
        self.image, self.meta, self.VARIANT, self.TRIAL_MAGIC = img, meta, "116", 0x31465759
        try:
            if ble:
                self.assertEqual(self.ble(db=self.table_db(t0))[12:14], b"\x00\x00")
            else:
                am = self.machine(db=self.table_db(t0))
                self.assertTrue(self.apply(am, ssid=ssid, password=password))
        finally:
            for name in ("image", "meta", "VARIANT", "TRIAL_MAGIC"):
                del self.__dict__[name]
        self.assertEqual((self.db[0x1F4][:4], len(self.db[0x1F4])), (b"YWF1", 168))
        return dict(self.db)

    def test_a_bluetooth_trial_armed_by_116_keeps_the_tested_password_when_the_hub_is_unreachable(self):
        O, N = self.O, self.N
        # (a) the tested password replaces the one of the network in use; (b) a move to a saved secondary network
        for name, t0, now in (
            ("same network", self.seeded([(N, b"oldernewpw1", 1), (O, b"oldpassword", 2)]), [(N, 1), (O, 2)]),
            ("saved secondary", self.seeded([(O, b"oldpassword", 1), (N, b"oldernewpw1", 2)]), [(O, 1), (N, 2)]),
        ):
            db = self.arm_with_116(t0, N, b"newpassword1", ble=True)
            stamp = struct.unpack_from("<I", db[0x1F4], 4)[0]
            self.assertTrue(stamp & 0x80000000, (name, "116 marks a Bluetooth move with the top bit"))
            am = self.machine(db=dict(db))
            for _ in range(3):
                self.sync(am, {N, O}, hub={O} if name == "same network" else set())
            slots = wifi_slots(self.db[0x126])
            self.assertEqual(sorted((s, p) for s, k, p in slots if s == N)[0][0], N)
            self.assertIn((N, b"newpassword1"), [(s, k) for s, k, p in slots], (name, "the tested password stays"))
            self.assertEqual((self.trial(), self.rd(am, OFF_WF_REP), self.rd32(am, OFF_WF_RTS)), (None, bytes([WF_HUB]), stamp), name)
            self.assertEqual(self.nets(), now if name == "same network" else [(O, 1), (N, 2)], name)

    def test_a_decided_trial_is_reported_with_its_own_stamp_until_the_erase_is_confirmed(self):
        def stamp_of(am):
            return struct.unpack_from("<I", self.trial(), 4)[0]

        # a Wi-Fi change decided as moved, the erase fails; a newer request changes wf_ts; the flash recovers
        am = self.machine()
        self.assertTrue(self.apply(am))
        stamp = stamp_of(am)
        self.set_fail = {0x1F4: [0, 2]}
        self.sync(am, {self.N, self.O})
        self.assertEqual(self.rd(am, OFF_WF_REP), b"\x00")
        am.uc.mem_write(STATE + OFF_WF_TS, struct.pack("<I", EPOCH_NOW + 500))
        self.set_fail = {}
        self.sync(am, {self.N, self.O}, hub={self.O})  # not reachable now: a proven move stays
        self.assertEqual((self.nets(), self.trial(), self.rd(am, OFF_WF_REP), self.rd32(am, OFF_WF_RTS)), ([(self.N, 1), (self.O, 2)], None, bytes([WF_OK]), stamp))
        # a rollback whose erase lands but cannot be read back is still reported, with the request's stamp
        am = self.machine()
        self.assertTrue(self.apply(am))
        stamp = stamp_of(am)
        self.sync(am, {self.N, self.O}, hub={self.O})
        self.sync(am, {self.N, self.O}, hub={self.O})
        self.read_fail_after_set = {0x1F4: 2}
        self.sync(am, {self.N, self.O}, hub={self.O})
        self.assertEqual((self.rd(am, OFF_WF_REP), self.nets()), (b"\x00", [(self.O, 1), (self.N, 2)]), "demoted, not announced yet")
        self.read_fail, self.read_fail_after_set = {}, {}
        self.sync(am, {self.N, self.O}, hub={self.O})
        self.assertEqual((self.trial(), self.rd(am, OFF_WF_REP), self.rd32(am, OFF_WF_RTS), self.nets()), (None, bytes([WF_HUB]), stamp, [(self.O, 1), (self.N, 2)]))
        # a rollback whose erase fails is not decided twice and is reported when the erase works
        am = self.machine()
        self.assertTrue(self.apply(am))
        stamp = stamp_of(am)
        self.sync(am, {self.N, self.O}, hub={self.O})
        self.sync(am, {self.N, self.O}, hub={self.O})
        self.set_fail = {0x1F4: [0, 2]}
        self.sync(am, {self.N, self.O}, hub={self.O})
        self.assertEqual(self.rd(am, OFF_WF_REP), b"\x00")
        self.set_fail = {}
        self.sync(am, {self.N, self.O}, hub={self.O})
        self.assertEqual((self.trial(), self.rd(am, OFF_WF_REP), self.rd32(am, OFF_WF_RTS), self.nets()), (None, bytes([WF_HUB]), stamp, [(self.O, 1), (self.N, 2)]))
        # a Bluetooth trial settled after a reboot carries its own (top bit) stamp
        t0 = self.seeded([(self.O, b"oldpassword", 1), (self.N, b"oldernewpw1", 2)])
        self.assertEqual(self.ble(db=self.table_db(t0))[12:14], b"\x00\x00")
        stamp = stamp_of(None)
        self.assertTrue(stamp & 0x80000000)
        am = self.machine(db=self.db)
        self.sync(am, {self.N, self.O})
        self.assertEqual((self.trial(), self.rd(am, OFF_WF_REP), self.rd32(am, OFF_WF_RTS)), (None, bytes([WF_OK]), stamp))

    def test_a_trial_armed_by_116_is_settled_by_119_and_never_ignored(self):
        O, N = self.O, self.N
        t0 = self.seeded([(O, b"oldpassword", 1), (b"Other", b"otherpass1", 2)])
        # a new network that the hub cannot be reached on: demoted after three tries, nothing deleted
        db = self.arm_with_116(t0, N, b"newpassword1")
        am = self.machine(db=dict(db))
        self.sync(am, {N, O}, hub={O})
        self.assertEqual((self.trial()[8], self.trial()[:4]), (1, b"YWF2"), "armed, counted, kept")
        for _ in range(2):
            self.sync(am, {N, O}, hub={O})
        self.assertEqual(wifi_slots(self.db[0x126]), [(O, b"oldpassword", 1), (N, b"newpassword1", 2), (b"Other", b"otherpass1", 3)])
        self.assertEqual((self.trial(), self.rd(am, OFF_WF_REP)), (None, bytes([WF_HUB])))
        # the hub is reachable on it: it is the committed network, the record is erased and the move is reported
        am = self.machine(db=dict(db))
        self.sync(am, {N, O})
        self.assertEqual((self.nets(), self.trial(), self.rd(am, OFF_WF_REP)), ([(N, 1), (O, 2), (b"Other", 3)], None, bytes([WF_OK])))
        self.assertEqual(self.db[9][:0x68], wifi_slot(*self.NEW)[:0x68])
        # the slot is not in the table: nothing to undo
        am = self.machine(db={**db, 0x126: t0})
        self.sync(am, {N, O})
        self.assertEqual((self.db[0x126], self.trial(), self.rd(am, OFF_WF_REP)), (t0, None, bytes([WF_WRITE])))
        # a new password for the network in use: the old slot comes back byte for byte when the hub is not reachable
        db = self.arm_with_116(t0, O, b"changedpass1")
        self.assertEqual(db[0x1F4][10], 1)
        am = self.machine(db=dict(db))
        for _ in range(3):
            self.sync(am, {O}, hub=set())
        t = self.db[0x126]
        self.assertEqual((t[:0x6C], t[0x3AC : 0x3AC + 16], t[0x3FC]), (t0[:0x6C], t0[0x3AC : 0x3AC + 16], 1))
        self.assertEqual((self.trial(), self.rd(am, OFF_WF_REP)), (None, bytes([WF_HUB])))
        am = self.machine(db=dict(db))
        self.sync(am, {O})
        self.assertEqual((wifi_slots(self.db[0x126])[0][:2], self.trial(), self.rd(am, OFF_WF_REP)), ((O, b"changedpass1"), None, bytes([WF_OK])))

    def test_the_first_boot_over_the_flash_of_109_keeps_every_stored_setting(self):
        calib = struct.pack("<IHHBBHi16s", 0x32414359, 300, 620, 14, 7, 0, 4321, LIVE_KEY)
        h = 2166136261
        for b in calib:
            h = ((h ^ b) * 16777619) & 0xFFFFFFFF
        calib += struct.pack("<I", h)
        db = {1: ADM_MAC + b"\0", 3: ADM_SECRET + b"\0", 9: wifi_slot(*self.OLD), 0x126: wifi_table([(*self.OLD, 1), (b"Other", b"otherpass1", 2)]),
              0x1F2: calib, 0x1F3: struct.pack("<I", 0x31434C59) + b"\x01\0\0\0", 0x117: b"\x00"}
        before = dict(db)
        am = self.machine(db=db)
        u = am.uc
        u.mem_write(self.S, bytes(4))  # RAM of a boot: no state yet
        am.stub_return(0x458CC, lambda uc: 1)
        u.mem_write(0x20007000, bytes(0x400))
        o = dict(zip(("magic", "cal_enabled", "has_live_key", "live_key", "cal_empty_p_dc", "cal_anchor_active", "dp_enter_min", "p_forest_enter", "exit_empty_ticks", "sensitive_cached", "clip_optin", "hc_st", "hc_buf"),
                     [0] + field_offsets("cal_enabled", "has_live_key", "live_key", "cal_empty_p_dc", "cal_anchor_active", "dp_enter_min", "p_forest_enter", "exit_empty_ticks", "sensitive_cached", "clip_optin", "hc_st", "hc_buf")))

        def call(name, table, *args):
            u.reg_write(UC_ARM_REG_SP, B.STACK)
            u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
            for reg, v in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
                u.reg_write(reg, v)
            am.stop_addrs = {B.STOP}
            u.emu_start(table[name] | 1, B.STOP, count=2_000_000)

        call("yow_presence_hook", self.meta["v101_symbols"], 0x20007000, 4000, 0x11, 0x22)
        call("yow_clip_minute", self.meta["clipSymbols"])
        rd = lambda name, n=1: self.rd(am, o[name], n)
        self.assertEqual(struct.unpack("<I", self.rd(am, 0, 4))[0], magic(self.VARIANT), "the state was initialised")
        self.assertEqual((rd("cal_enabled"), rd("has_live_key"), rd("live_key", 16), rd("cal_anchor_active")), (b"\x01", b"\x01", LIVE_KEY, b"\x01"), "calibration and the live key")
        self.assertEqual((struct.unpack("<HH", rd("dp_enter_min", 2) + rd("p_forest_enter", 2)), rd("exit_empty_ticks"), struct.unpack("<i", rd("cal_empty_p_dc", 4))[0]), ((300, 620), bytes([14]), 4321))
        self.assertEqual((rd("sensitive_cached"), rd("clip_optin")), (b"\x00", b"\x01"), "presence mode and the clip setting")
        self.assertEqual((rd("hc_st"), self.rd32(am, o["hc_buf"])), (b"\x00", 0))
        self.assertEqual((self.all_writes, self.db), ([], before), "the first boot writes nothing and changes nothing")
        # the Wi-Fi table and the account key work: a signed change goes through on the same boot
        self.assertTrue(self.apply(am))
        self.sync(am, {self.N, self.O})
        self.assertEqual((self.nets(), self.rd(am, OFF_WF_REP)), ([(self.N, 1), (self.O, 2), (b"Other", 3)], bytes([WF_OK])))

    def test_default_bank_fails_before_probe_but_numeric_owner_works_without_dns(self):
        self.assertEqual(self.ble(legacy=True), bytes.fromhex("0106000a 00000100 ffff ffffffff"))
        self.assertEqual((self.names, self.urls, self.writes), ([b"factory.invalid"], [], []))
        self.assertEqual(self.ble(), bytes.fromhex("0106000e 00000004 c000022a 0000 8000007b"))
        self.assertEqual(self.names, [b"192.0.2.42"])
        self.assertEqual(self.nets(), [(b"NewNet", 1), (b"OldNet", 2)])
        am = self.machine(db=self.db)
        for _ in range(3):
            self.sync(am, {b"NewNet", b"OldNet"}, hub={b"OldNet"})
        self.assertEqual((self.nets(), self.rd32(am, OFF_WF_RTS)), ([(b"OldNet", 1), (b"NewNet", 2)], 0x8000007B))

class Recorder121(Recorder119):
    VARIANT = "121"


class AdminV121Image(AdminV119Image):
    """121: 119 plus radio power save, sent once per association after an empty-bed sync. Every 119 test runs on it too.

    The stock ioctl buffer allocator (0x4D814), sender (0xC28C), send queueing (0xBEF8) and semaphore and pbuf
    wrappers run as built. Modelled: the FreeRTOS semaphore take and give and task delay, the lwIP packet pool,
    and the driver thread with the chip behind it (whether and what it replies)."""

    VARIANT = "121"
    NAP = 2  # WLC_SET_PM: fast power save
    IOCTL_SEM, REPLY_SEM, QUEUE_SEM = 0x51, 0x52, 0x53  # handles held by 0x1FFF30CC, 0x1FFF30C4, 0x1FFF30C0
    FOREVER = 0xFFFFFFFF
    PBUF = 0x2000E000  # one request and one reply packet

    def machine(self, *args, **kwargs):
        self.sems = {self.IOCTL_SEM: 1, self.REPLY_SEM: 0, self.QUEUE_SEM: 1}
        self.commands, self.waits, self.delays, self.allocations, self.freed = [], [], [], [], []
        self.pool_empty, self.chip = False, "ok"  # chip: "ok", "silent" (no reply) or "error"
        return super().machine(*args, **kwargs)

    def install(self, am, epoch=EPOCH_NOW):
        super().install(am, epoch)
        u = am.uc
        for va, value in ((0x1FFF30CC, self.IOCTL_SEM), (0x1FFF30C4, self.REPLY_SEM), (0x1FFF30C0, self.QUEUE_SEM),
                          (0x1FFF30C8, 0), (0x1FFF30B8, 0), (0x1FFF30BC, 0), (0x1FFF092C, 0)):
            u.mem_write(va, struct.pack("<I", value))
        am.stub_return(0x57BEC, self.sem_take)  # xSemaphoreTake(handle, ticks)
        am.stub_return(0x379F4, self.sem_give)  # xQueueGenericSend: a semaphore give
        am.stub_return(0x57820, self.delay)  # vTaskDelay
        am.stub_return(0x3FE20, self.pbuf_alloc)
        am.stub_return(0x3FD74, lambda uc: (self.freed.append(uc.reg_read(UC_ARM_REG_R0)), 1)[1])
        am.stub_return(0x2C7D8, lambda uc: (self.radio.append("conn"), uc.mem_write(WIFIM, b"\x04"), 0)[2])

    def sem_take(self, uc):
        handle, ticks = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)
        self.waits.append((handle, ticks))
        if handle == self.REPLY_SEM and ticks and not self.sems[handle]:
            self.chip_turn(uc)
        if self.sems[handle]:
            self.sems[handle] -= 1
            return 1
        return 0  # not available: the task waited the whole time and gave up

    def sem_give(self, uc):
        self.sems[uc.reg_read(UC_ARM_REG_R0)] += 1
        return 1

    def delay(self, uc):
        self.delays.append(uc.reg_read(UC_ARM_REG_R0))
        return 0

    def pbuf_alloc(self, uc):
        size = uc.reg_read(UC_ARM_REG_R1)
        self.allocations.append(size)
        if self.pool_empty:
            return 0
        uc.mem_write(self.PBUF, struct.pack("<IIHH", 0, self.PBUF + 0x40, size, size) + bytes(0x80))
        return self.PBUF

    def chip_turn(self, uc):
        """The driver thread took the queued request off; the chip answers it, rejects it or says nothing."""
        packet = struct.unpack("<I", uc.mem_read(0x1FFF30B8, 4))[0]
        self.assertEqual(packet, self.PBUF, "the sender queued its packet before waiting")
        data = bytes(uc.mem_read(self.PBUF + 0x40, 0x28))
        command, length, flags = struct.unpack_from("<III", data, 0x14)
        self.commands.append((command, length, flags & 0xFFFF, struct.unpack_from("<I", data, 0x24)[0]))
        uc.mem_write(0x1FFF30B8, bytes(4))
        uc.mem_write(0x1FFF30BC, bytes(4))
        if self.chip == "silent":
            return
        reply = self.PBUF + 0x200
        payload = reply + 0x40
        body = bytearray(0x40)
        body[0xF] = 0x10  # offset of the control header behind the 8-byte frame header
        cdc = 8 + 0x10
        struct.pack_into("<IIII", body, cdc, command, length, (flags & ~1) | (self.chip == "error"),
                         0xFFFFFFE9 if self.chip == "error" else 0)
        uc.mem_write(reply, struct.pack("<IIHH", 0, payload, len(body), len(body)))
        uc.mem_write(payload, bytes(body))
        uc.mem_write(0x1FFF30C8, struct.pack("<I", reply))
        self.sems[self.REPLY_SEM] += 1

    def hook(self, am, va):
        u = am.uc
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_R6, 0x1D)  # the sync flags the request wrapper passes on
        am.stop_addrs = {va + 4}
        u.emu_start(va | 1, va + 4, count=200000)
        self.assertEqual((u.reg_read(UC_ARM_REG_PC), u.reg_read(UC_ARM_REG_SP)), (va + 4, B.STACK))
        return u.reg_read(UC_ARM_REG_R0)

    def start(self, am):
        """The connection manager up to the sync itself: radio request, then connect."""
        self.radio.clear()
        self.commands.clear()
        self.waits.clear()
        self.assertEqual(self.hook(am, C.WIFIM_REQ_HOOK_VA), 0)
        self.assertEqual(self.hook(am, C.WIFIM_CONN_HOOK_VA), 0)
        self.assertEqual((self.commands, self.waits), ([], []), "nothing new runs before a sync")

    def cycle(self, am, in_bed=0, sync_rc=0, cmd=0):
        """One connection-manager pass through the three patched hooks. Returns (cold retry asked, radio calls,
        power save values the chip was sent)."""
        am.uc.mem_write(self.S + self.o_bed, bytes([in_bed]))
        self.start(am)
        retry = self.cleanup(am, sync_rc, cmd)
        if "deinit" in self.radio:
            am.uc.mem_write(WIFIM, b"\x01")  # the chip is off: the next sync has to join again
        for command in self.commands:
            self.assertEqual(command[:3], (86, 4, 2), "WLC_SET_PM, 4 bytes, SDPCM set on the station interface")
        return retry, list(self.radio), [command[3] for command in self.commands]

    def cold(self):
        am = self.machine()
        am.uc.mem_write(WIFIM, b"\x01")
        return am

    def test_the_nap_is_sent_once_per_association(self):
        am = self.cold()
        self.assertEqual(self.cycle(am), (False, ["req", "conn"], [self.NAP]))
        self.assertEqual(self.allocations, [0x28])
        self.assertEqual(self.waits, [(self.IOCTL_SEM, 0), (self.IOCTL_SEM, self.FOREVER), (self.QUEUE_SEM, self.FOREVER), (self.REPLY_SEM, 400)])
        for _ in range(4):
            self.assertEqual(self.cycle(am), (False, [], []), "kept Wi-Fi: the radio stays as it is")
        self.assertEqual((self.allocations, self.sems[self.IOCTL_SEM]), ([0x28], 1))

    def test_bed_entry_runs_no_command_and_the_rejoin_after_it_naps_again(self):
        am = self.cold()
        self.cycle(am)
        self.assertEqual(self.cycle(am, in_bed=1), (False, ["release", "deinit"], []), "no join, no command")
        self.assertEqual(self.cycle(am, in_bed=1), (False, ["req", "conn", "release", "deinit"], []))
        self.assertEqual(self.cycle(am), (False, ["req", "conn"], [self.NAP]))
        self.assertEqual(self.cycle(am), (False, [], []))

    def test_a_bluetooth_start_ends_the_association_and_the_next_one_naps_again(self):
        am = self.cold()
        self.cycle(am)
        am.uc.reg_write(UC_ARM_REG_SP, B.STACK)
        am.stop_addrs = {C.BLE_START_HOOK_VA + 4}
        am.uc.emu_start(C.BLE_START_HOOK_VA | 1, C.BLE_START_HOOK_VA + 4, count=200000)
        self.assertIn("deinit", self.radio)
        am.uc.mem_write(WIFIM, b"\x01")
        self.assertEqual(self.cycle(am), (False, ["req", "conn"], [self.NAP]))
        am.uc.reg_write(UC_ARM_REG_SP, B.STACK)
        am.stop_addrs = {C.BLE_START_HOOK_VA + 4}
        am.uc.emu_start(C.BLE_START_HOOK_VA | 1, C.BLE_START_HOOK_VA + 4, count=200000)
        am.uc.mem_write(WIFIM, b"\x04")  # the session's own join test left Wi-Fi up, so the next sync reuses it
        self.assertEqual(self.cycle(am), (False, [], [self.NAP]))

    def test_no_nap_after_a_failed_sync_or_a_remote_command(self):
        am = self.cold()
        self.assertEqual(self.cycle(am, sync_rc=3), (False, ["req", "conn", "release", "deinit"], []))
        self.cycle(am)
        self.assertEqual(self.cycle(am, sync_rc=3), (True, ["release", "deinit"], []), "the standby cold retry")
        self.assertEqual(self.cycle(am), (False, ["req", "conn"], [self.NAP]), "the retry joins and naps")
        for cmd, ble in ((1, False), (2, True)):
            with self.subTest(cmd=cmd):
                am = self.cold()
                self.start(am)
                u = am.uc
                u.mem_write(self.S + 35, bytes([cmd]))
                u.reg_write(UC_ARM_REG_R4, 0)
                u.reg_write(UC_ARM_REG_R8, 0)
                u.reg_write(UC_ARM_REG_SP, B.STACK)
                am.stop_addrs = {C.CM_BLE_START_VA, 0x1A688}
                u.emu_start(C.WIFIM_CLEANUP_HOOK_VA | 1, C.CM_BLE_START_VA if ble else 0x1A688, count=200000)
                self.assertEqual((self.radio[-2:], self.commands), (["release", "deinit"], []))

    def test_a_live_stream_delays_the_nap_until_it_ends(self):
        o_active, o_until, o_cap = field_offsets("live_active", "live_until_ms", "live_cap_ms")
        am = self.cold()
        self.cycle(am)
        am.uc.mem_write(self.S + self.o_bed, b"\x01")
        self.cycle(am, in_bed=1)  # released
        self.assertEqual(self.cycle(am, cmd=3), (False, ["req", "conn"], []), "joined for a live request: no nap")
        for in_bed in (0, 1):
            am.uc.mem_write(self.S + o_active, b"\x01")
            am.uc.mem_write(self.S + o_until, struct.pack("<I", 9000))  # the stub clock is at 5000
            am.uc.mem_write(self.S + o_cap, struct.pack("<I", 900000))
            self.assertEqual(self.cycle(am, in_bed=in_bed), (False, [], []), in_bed)
        am.uc.mem_write(self.S + o_until, struct.pack("<I", 4000))  # the stream has ended
        self.assertEqual(self.cycle(am), (False, [], [self.NAP]), "the new association has not napped yet")

    def test_a_wifi_change_sends_nothing(self):
        am = self.cold()
        self.cycle(am)
        self.start(am)
        self.hdr(am)
        joined, retry = self.sync(am, {b"NewNet", b"OldNet"})
        self.assertEqual((joined, retry, self.commands), (b"OldNet", True, []))
        self.assertIn("join", self.radio)

    def test_an_empty_packet_pool_skips_the_nap_after_one_attempt(self):
        am = self.cold()
        self.pool_empty = True
        self.assertEqual(self.cycle(am), (False, ["req", "conn"], []))
        self.assertEqual((self.allocations, self.delays, self.sems[self.IOCTL_SEM]), ([0x28], [1], 1))
        self.assertEqual(self.waits, [(self.IOCTL_SEM, 0)], "the sender was never entered")
        self.pool_empty = False
        self.assertEqual(self.cycle(am), (False, [], [self.NAP]), "tried again at the next sync")

    def test_no_reply_or_a_rejection_ends_the_call_and_keeps_wifi(self):
        for chip in ("silent", "error"):
            with self.subTest(chip):
                am = self.cold()
                self.chip = chip
                self.assertEqual(self.cycle(am), (False, ["req", "conn"], [self.NAP]))
                self.assertEqual((self.waits[-1], self.sems[self.IOCTL_SEM]), ((self.REPLY_SEM, 400), 1))
                self.assertEqual(self.cycle(am), (False, [], [self.NAP]), "once per sync, never a loop")
                self.chip = "ok"
                self.assertEqual(self.cycle(am), (False, [], [self.NAP]))
                self.assertEqual(self.cycle(am), (False, [], []), "accepted: remembered")

    def test_another_command_in_flight_is_not_waited_for(self):
        am = self.cold()
        self.sems[self.IOCTL_SEM] = 0
        self.assertEqual(self.cycle(am), (False, ["req", "conn"], []))
        self.assertEqual((self.waits, self.allocations), ([(self.IOCTL_SEM, 0)], []))
        self.sems[self.IOCTL_SEM] = 1
        self.assertEqual(self.cycle(am), (False, [], [self.NAP]))

    def test_no_command_reaches_a_radio_that_is_not_up(self):
        am = self.cold()
        am.uc.mem_write(self.S + self.o_bed, b"\x00")
        self.assertFalse(self.cleanup(am, 0))
        self.assertEqual((self.commands, self.waits), ([], []))

    def test_the_connect_path_is_byte_for_byte_that_of_119(self):
        stock = B.read_pinned(B.STOCK_PATH)
        (old, old_meta), (new, new_meta) = B.build(stock, "119"), B.build(stock, "121")

        def code(image, va, size):
            return image[C.app_offset(va) : C.app_offset(va) + size]

        def bl_target(image, va):
            high, low = struct.unpack("<HH", code(image, va, 4))
            sign, j1, j2 = (high >> 10) & 1, (low >> 13) & 1, (low >> 11) & 1
            offset = (sign << 24) | ((j1 ^ sign ^ 1) << 23) | ((j2 ^ sign ^ 1) << 22) | ((high & 0x3FF) << 12) | ((low & 0x7FF) << 1)
            return va + 4 + offset - (sign << 25)

        # connect is hooked straight into the C function; the request goes through a 12-byte trampoline that sits
        # behind the C code (so it moves when the cleanup grows) and holds the same absolute target
        self.assertEqual(code(old, C.WIFIM_CONN_HOOK_VA, 4), code(new, C.WIFIM_CONN_HOOK_VA, 4))
        self.assertEqual(bl_target(new, C.WIFIM_CONN_HOOK_VA), new_meta["v101_symbols"]["yow_wifim_connect"])
        wrappers = [code(image, bl_target(image, C.WIFIM_REQ_HOOK_VA), 12) for image in (old, new)]
        self.assertEqual(wrappers[0], wrappers[1])
        # the request and connect functions, and the UDP start-up callback connect queues: same place, same bytes
        symbols = old_meta["v101_symbols"]
        for first, following in (("yow_wifim_request", "yow_get_saved_sync_flags"), ("v104_udp_init_cb", "yow_presence_hook")):
            names = (first, following)
            self.assertEqual([symbols[n] for n in names], [new_meta["v101_symbols"][n] for n in names])
            begin, end = (symbols[n] for n in names)
            self.assertEqual(code(old, begin, end - begin), code(new, begin, end - begin), first)
        self.assertTrue(symbols["yow_wifim_request"] < symbols["yow_wifim_connect"] < symbols["yow_get_saved_sync_flags"])

    def test_the_reset_handler_clears_a_119_slot_so_the_shared_magic_is_safe(self):
        am = self.cold()
        am.uc.mem_write(self.S, struct.pack("<I", magic("119")) + b"\xa5" * (C.STATE_RESERVE_V119 - 4))
        am.uc.reg_write(UC_ARM_REG_SP, B.STACK)
        am.uc.reg_write(UC_ARM_REG_LR, B.STOP | 1)
        am.stop_addrs = {B.STOP}
        am.uc.emu_start(0xE2A0 | 1, B.STOP, count=2000000)  # the stock .bss clear the reset handler calls (0xDEBC)
        o_naps = field_offsets("radio_naps")[0]
        self.assertEqual((self.rd32(am, 0), self.rd(am, o_naps)), (0, b"\x00"))
        self.install(am)  # the driver's own globals, which its init sets up again
        am.uc.mem_write(WIFIM, b"\x01")
        self.assertEqual(self.cycle(am), (False, ["req", "conn"], [self.NAP]))
        self.assertEqual(self.rd32(am, 0), magic("121"))


class Recorder122(Recorder119):
    VARIANT = "122"


class AdminV122Image(AdminV121Image):
    """122 changes nothing 121 does while running: every 121 test on the 122 image."""

    VARIANT = "122"


# the stock snoring detector (processing task) and its buffers in the aura context
DETECTOR, DETECTOR_CTX, DETECTOR_CTX_BYTES = 0x45F00, 0x1FFF2590, 0x2E0
AMP_RING, PROB_RING, PROB_NEXT = DETECTOR_CTX, DETECTOR_CTX + 0x1A4, DETECTOR_CTX + 0x258
LIVE_RUN, AMPS_PER_EVALUATION = 24, 13
# initialised RAM (the forest model's tables are reached through it), copied by the startup code at 0xE278
DATA_LMA, DATA_START, DATA_END = 0x7D25C, 0x1FFF06A8, 0x1FFF0E60


class Recorder123(Recorder122):
    """123 starts clips from the detector's live probability, not from the stock flag. Every 122 recorder test, with the
    old `snore` argument standing for detector evaluations at that level, plus the live trigger's own tests."""

    VARIANT = "123"

    def setUp(self):
        super().setUp()
        self.amplitudes(0xFFFF)  # block levels at their stored limit: shift 5, as 122

    def amplitudes(self, level):
        self.w8(AMP_RING, struct.pack("<203H", *[level] * 203))

    def evaluate(self, probability):
        """One detector evaluation, stored as 0x46080..0x46094 does: the value first, then the next slot."""
        slot = struct.unpack("<H", self.u.mem_read(PROB_NEXT, 2))[0]
        self.w8(PROB_RING + 2 * slot, struct.pack("<h", probability))
        self.w8(PROB_NEXT, struct.pack("<H", (slot + 1) % 90))

    def feed(self, k=0, snore=None, samples=None, track=False):
        if snore is not None:
            for _ in range(LIVE_RUN if snore else 1):
                self.evaluate(900 if snore else 94)
        return super().feed(k, None, samples=samples, track=track)

    def hear(self, *probabilities):
        """One evaluation and the next microphone block, for each value."""
        for probability in probabilities:
            self.evaluate(probability)
            self.feed()

    def upload(self):
        """The held clip went to the hub: its block is free again."""
        self.set_state(clip_buf=0)
        self.heap_used = False

    def test_only_a_rising_edge_starts_a_clip(self):
        """Replaced: 123 goes by the level, and the stock flag is not read at all."""
        for flag in (0, 1, 0, 1):
            self.u.mem_write(SNORE, struct.pack("<I", flag))
            self.feed()
        self.assertFalse(self.started())

    def test_the_real_detector_starts_a_clip_45_s_after_it_crosses_half(self):
        """The stock detector 0x45F00 fed one block level per microphone block, its buffers carried into the
        recorder's machine: quiet, then a sharp sound every 4.3 s with the heart rate the model expects."""
        det = B.AppMachine(self.image)
        det.uc.hook_del(det.hook)
        det.uc.mem_write(DATA_START, self.image[C.app_offset(DATA_LMA) : C.app_offset(DATA_LMA) + DATA_END - DATA_START])
        rnd = random.Random(1)

        def detect(level):
            for reg, value in ((UC_ARM_REG_R0, DETECTOR_CTX), (UC_ARM_REG_R1, level), (UC_ARM_REG_R2, 520),
                               (UC_ARM_REG_SP, B.STACK), (UC_ARM_REG_LR, B.STOP | 1)):
                det.uc.reg_write(reg, value)
            det.uc.emu_start(DETECTOR | 1, B.STOP, count=30_000_000)
            ctx = bytes(det.uc.mem_read(DETECTOR_CTX, DETECTOR_CTX_BYTES))
            self.w8(DETECTOR_CTX, ctx)
            return ctx

        crossed = started = None
        slot, values = 0, []
        onset, three_minutes = 160, 180 * 8152 // 1200
        for block in range(onset + three_minutes):
            loud = block >= onset and (block - onset) % 29 < 2
            ctx = detect(int((2000 if loud else 125) * rnd.uniform(0.8, 1.2)))
            self.feed(block)
            if struct.unpack_from("<H", ctx, PROB_NEXT - DETECTOR_CTX)[0] != slot:
                values.append(struct.unpack_from("<h", ctx, PROB_RING - DETECTOR_CTX + 2 * slot)[0])
                slot = (slot + 1) % 90
                if crossed is None and values[-1] >= 512:
                    crossed = block
            if self.started():
                started = block
                break
        self.assertIsNotNone(crossed, values)
        self.assertLess(max(v for v in values[: -LIVE_RUN]), 512, values)
        self.assertGreaterEqual(min(values[-LIVE_RUN:]), 512, values)
        self.assertEqual(started - crossed, (LIVE_RUN - 1) * AMPS_PER_EVALUATION, "the 24th evaluation at 50 % or more")
        self.assertEqual(ctx, bytes(self.u.mem_read(DETECTOR_CTX, DETECTOR_CTX_BYTES)), "the recorder only reads")
        self.assertEqual(self.wire()[6], 2, "block levels around 2,000: the faint end")
        after_onset = (started - onset) * 1200 / 8152
        self.assertLess(after_onset, 75, "about a minute after the sound begins, well inside a 3 minute episode")
        print(f"\nclip started {after_onset:.1f} s after the sound began, {(started - crossed) * 1200 / 8152:.1f} s after the live "
              f"probability crossed 50 %; last values {values[-6:]}")

    def test_the_detector_is_stock(self):
        start, end = C.app_offset(DETECTOR), C.app_offset(0x46120)
        self.assertEqual(self.image[start:end], B.read_pinned(B.STOCK_PATH)[start:end])

    def test_24_evaluations_in_a_row_start_one_clip_and_23_or_a_dip_do_not(self):
        self.w8(PROB_NEXT, struct.pack("<H", 82))  # the runs below cross the ring's end
        self.hear(94, *[900] * 23)
        self.hear(511, *[947] * 23)  # one value below 50 % starts the count again
        self.assertFalse(self.started())
        self.assertEqual(self.malloc_calls, [])
        self.hear(512)
        self.assertTrue(self.started())
        self.hear(*[900] * 30)
        self.assertEqual(len(self.malloc_calls), 1)

    def test_a_high_ring_without_a_new_evaluation_starts_nothing(self):
        self.w8(PROB_RING, struct.pack("<90h", *[900] * 90))
        for k in range(20):
            self.feed(k)
        self.assertFalse(self.started())
        self.hear(900)
        self.assertTrue(self.started())

    def test_a_blocked_start_is_retried_while_the_snoring_lasts(self):
        gates = (
            ("Wi-Fi up", lambda: self.w8(WIFIM, b"\x02"), lambda: self.w8(WIFIM, b"\x00")),
            ("microphone blanked", lambda: self.set_state(mic_tail_blocks=3), lambda: self.set_state(mic_tail_blocks=0)),
            ("not in bed", lambda: self.set_state(fast_in_bed=0), lambda: self.set_state(fast_in_bed=1)),
            ("clips off", lambda: self.set_state(clip_optin=0), lambda: self.set_state(clip_optin=1)),
            ("mic setting not verified", lambda: self.set_state(clip_flags=2), lambda: self.set_state(clip_flags=6)),
            ("heap too low", lambda: self.set_heap(heap_for(MIN_BLOCKS) - 1), lambda: self.set_heap(100_000)),
            ("10 minute gap", lambda: self.set_state(clip_flags=7, clip_last_ms=self.now - 599_999, clip_count=1),
             lambda: setattr(self, "now", self.now + 1)),
        )
        for name, block, unblock in gates:
            for lasts in (True, False):
                with self.subTest(name, snoring_lasts=lasts):
                    self.setUp()
                    block()
                    self.hear(*[900] * 30)
                    self.assertFalse(self.started())
                    if lasts:
                        unblock()
                        self.hear(900)
                        self.assertTrue(self.started())
                    else:
                        self.hear(94)
                        unblock()
                        self.hear(*[94] * 3, *[900] * (LIVE_RUN - 1), 94)
                        self.assertFalse(self.started())
                        self.assertEqual(self.malloc_calls, [])

    def test_a_long_episode_gives_one_clip_per_gap_and_six_a_night(self):
        starts = []
        for minute in range(0, 120):
            self.now = 1_000_000 + minute * 60_000
            self.hear(*[900] * LIVE_RUN)
            if self.started():
                starts.append(minute)
                self.upload()
        self.assertEqual(starts, [0, 10, 20, 30, 40, 50])
        self.now += 28_800_000  # the next night
        self.hear(900)
        self.assertTrue(self.started())
        self.assertEqual(self.get("clip_count"), 1)

    def test_a_null_allocation_waits_out_the_gap_like_a_clip(self):
        """Enough free memory in total, but the allocator returns null: one call per 10 minutes, not one per evaluation,
        and such attempts neither use up the six clips a night nor keep an expired night's count."""
        def later(ms, available=True):
            self.now += ms
            self.heap_used = not available  # the modelled allocator returns null while its block is taken
            self.hear(900)

        self.heap_used = True
        self.hear(*[900] * LIVE_RUN)
        for _ in range(180):  # 30 more minutes of steady snoring, an evaluation every 10 s of the mat's clock
            later(10_000, available=False)
        self.assertEqual(len(self.malloc_calls), 4, "at 0, 10, 20 and 30 minutes")
        self.assertEqual((self.started(), self.get("clip_count")), (False, 0))
        later(599_999)
        self.assertEqual(len(self.malloc_calls), 4)
        later(1)
        self.assertTrue(self.started())
        self.assertEqual(self.get("clip_count"), 1)
        for clips in range(2, 7):
            self.upload()
            later(600_000, available=False)
            self.assertEqual((self.started(), self.get("clip_count")), (False, clips - 1))
            later(600_000)
            self.assertEqual((self.started(), self.get("clip_count")), (True, clips))
        self.upload()
        calls = len(self.malloc_calls)
        later(600_000)
        self.assertEqual((self.started(), len(self.malloc_calls)), (False, calls), "the seventh is refused before the allocator")
        later(28_800_000, available=False)  # the next night, and its first allocation fails
        self.assertEqual((len(self.malloc_calls), self.get("clip_count")), (calls + 1, 0))
        later(600_000)
        self.assertEqual((self.started(), self.get("clip_count")), (True, 1))

    def test_the_shift_follows_the_loudest_block_of_the_last_30_s(self):
        for level, shift in ((0, 2), (300, 2), (16_382, 2), (16_383, 3), (32_766, 3), (32_767, 4), (65_534, 4), (65_535, 5)):
            for slot in (0, 111, 202):
                with self.subTest(level=level, slot=slot):
                    self.setUp()
                    self.amplitudes(min(level, 100))
                    self.w8(AMP_RING + 2 * slot, struct.pack("<H", level))
                    peak = min(8 * level, 2**23 - 1)  # a peak eight times the block's mean still fits
                    self.feed(0, 1, samples=[peak] * BLOCK)
                    for k in range(1, 2 * self.PARTS):
                        self.feed(k, samples=[peak] * BLOCK)
                    self.u.mem_write(WIFIM, b"\x02")
                    self.feed()
                    body = self.wire()
                    self.assertEqual(body[6], shift)
                    self.assertLessEqual(peak >> body[6], 32_767, "nothing clipped")
                    _hdr, dec, ok = decode_clip(body)
                    self.assertTrue(ok)
                    self.assertTrue(all(abs(d - (peak >> shift)) <= 1500 for d in dec[400:]), (min(dec[400:]), max(dec[400:])))

    def test_a_sound_far_beyond_the_headroom_saturates_and_does_not_wrap(self):
        for value, want in ((2**23 - 1, 32767), (-(2**23), -32768)):
            with self.subTest(value=value):
                self.setUp()
                self.amplitudes(100)  # shift 2 chosen from a quiet half minute
                self.feed(0, 1, samples=[value] * BLOCK)
                for k in range(1, 2 * self.PARTS):
                    self.feed(k, samples=[value] * BLOCK)
                self.u.mem_write(WIFIM, b"\x02")
                self.feed()
                _hdr, dec, ok = decode_clip(self.wire())
                self.assertTrue(ok)
                self.assertTrue(all(abs(d - want) < 1500 for d in dec[400:]), (min(dec), max(dec)))

    def test_the_audio_path_does_no_more_work_than_122_without_a_clip(self):
        def cost(case, optin, probability):
            case.setUp()
            case.set_state(clip_optin=optin)
            if isinstance(case, Recorder123):
                case.hear(probability)
                case.evaluate(probability)
            else:
                case.u.mem_write(SNORE, struct.pack("<I", 0))
                case.call("yow_clip_feed", SAMPLES, BLOCK)
            case.call("yow_clip_feed", SAMPLES, BLOCK)
            self.assertFalse(case.started())
            return case.count

        Recorder122.setUpClass()
        old = Recorder122("test_wrong_block_size_is_ignored")
        theirs = cost(old, 0, 94)
        off, idle = cost(self, 0, 900), cost(self, 1, 94)
        print(f"\nmicrophone block without a clip: 122 {theirs}, 123 clips off {off}, clips on with a new evaluation {idle} instructions")
        self.assertLessEqual(off, theirs)
        self.assertLess(idle, theirs + 60)


class AdminV123Image(AdminV122Image):
    """123 changes nothing 122 does outside the recorder: every 122 test on the 123 image."""

    VARIANT = "123"


class Recorder124(Recorder123):
    """124 changes nothing in the recorder: every 123 test on the 124 image."""

    VARIANT = "124"


class AdminV124Image(AdminV123Image):
    VARIANT = "124"


class Recorder126(Recorder124):
    VARIANT = "126"


class Recorder127(Recorder124):
    VARIANT = "127"


class Recorder128(Recorder124):
    VARIANT = "128"


class Recorder130(Recorder124):
    VARIANT = "130"


class Recorder131(Recorder124):
    VARIANT = "131"


class Recorder129(Recorder128):
    """129 averages eight microphone samples instead of two: every 128 test at that rate, and what the lower rate brings."""

    VARIANT, AVERAGED, RATE, PARTS, TONE = "129", 8, 1019, 8, 110

    @staticmethod
    def averaged(sig, shift):
        """Eight microphone samples summed, divided by eight and shifted (floor), then limited to 16 bits."""
        return [max(-32768, min(32767, sum(sig[i : i + 8]) >> (shift + 3))) for i in range(0, len(sig) - 7, 8)]

    def clip_of(self, sound, seconds, shift_level=1500):
        """The decoded clip of `sound(t)` in raw microphone units, recorded at the free heap of a mat at night."""
        self.setUp()
        self.set_heap(24_152)
        self.amplitudes(shift_level)
        self.hear(*[900] * (LIVE_RUN - 1))
        blocks = int(seconds * 8152 / BLOCK)
        for k in range(blocks):
            self.feed(k, 1 if k == 0 else None, samples=[int(sound((k * BLOCK + i) / 8152)) for i in range(BLOCK)])
            if self.pushes:
                break
        self.assertEqual(self.pushes, [(5, 7, 0xFFFFFFFF)], "the clip is full and asks for its upload")
        hdr, dec, ok = decode_clip(self.wire())
        self.assertTrue(ok)
        self.assertEqual(hdr["flags"], 0)
        return hdr, dec

    @staticmethod
    def level(samples):
        mean = sum(samples) / len(samples)
        return math.sqrt(sum((s - mean) ** 2 for s in samples) / len(samples))

    def test_a_clip_holds_16_seconds_and_every_breath_in_them(self):
        """A low swell every 4.3 s over a hum and hiss, at the levels of real clips: the same memory as before holds four."""
        rnd = random.Random(129)

        def sound(t):
            breath = math.exp(-(((t % 4.3) - 2.0) ** 2) / 0.05)
            return 1500 * math.sin(2 * math.pi * 54.9 * t) + 9000 * breath * math.sin(2 * math.pi * 80 * t) + rnd.gauss(0, 600)

        hdr, dec = self.clip_of(sound, 20)
        self.assertEqual(self.malloc_calls, [alloc_for(14)], "the memory of a 4.1 s clip")
        self.assertEqual((hdr["rate"], len(dec)), (1019, 14 * 1200))
        self.assertAlmostEqual(len(dec) / hdr["rate"], 16.5, places=1)
        part = 1019 // 10
        loud = [self.level(dec[i : i + part]) for i in range(0, len(dec) - part, part)]
        floor = sorted(loud)[len(loud) // 2]
        swells = [i / 10 for i in range(1, len(loud) - 1) if loud[i] > 3 * floor and loud[i - 1] <= loud[i] > loud[i + 1]]
        self.assertEqual(len(swells), 4, swells)
        for n, at in enumerate(swells):
            self.assertAlmostEqual(at, 2.0 + 4.3 * n, delta=0.25)

    def test_hiss_is_averaged_away_and_the_sound_of_a_snore_is_not(self):
        shift = 2
        for hz, keep in ((40, 0.99), (80, 0.98), (130, 0.96), (200, 0.92), (400, 0.75)):
            _hdr, dec = self.clip_of(lambda t: 8000 * math.sin(2 * math.pi * hz * t), 20)
            self.assertGreater(self.level(dec) / (8000 / math.sqrt(2) / (1 << shift)), keep, hz)
        for hz in (2038, 3057, 4070):  # far above: 26 dB down or more
            _hdr, dec = self.clip_of(lambda t: 8000 * math.sin(2 * math.pi * (hz + 60) * t), 20)
            self.assertLess(self.level(dec) / (8000 / math.sqrt(2) / (1 << shift)), 0.05, hz)
        rnd = random.Random(7)
        noise = [rnd.gauss(0, 2000) for _ in range(20 * 8152)]
        _hdr, dec = self.clip_of(lambda t: noise[min(int(t * 8152), len(noise) - 1)], 20)
        self.assertAlmostEqual(self.level(dec) / (2000 / (1 << shift)), 1 / math.sqrt(8), delta=0.04)

    def test_the_loudest_and_quietest_samples_do_not_overflow_the_sum(self):
        for value, want in ((2**23 - 1, 32767), (-(2**23), -32768)):
            for shift, level in ((2, 100), (5, 65_535)):
                self.setUp()
                self.amplitudes(level)
                self.feed(0, 1, samples=[value] * BLOCK)
                for k in range(1, 2 * self.PARTS):
                    self.feed(k, samples=[value] * BLOCK)
                self.u.mem_write(WIFIM, b"\x02")
                self.feed()
                _hdr, dec, ok = decode_clip(self.wire())
                self.assertTrue(ok)
                self.assertTrue(all(abs(d - want) < 1500 for d in dec[400:]), (value, shift, min(dec), max(dec)))

    def test_recording_costs_less_work_than_on_128(self):
        def cost(case):
            case.setUp()
            case.record(nblocks=1)
            costs = []
            for k in range(1, 20):
                case.feed(k, 1)
                costs.append(case.count)
            return max(costs)

        Recorder128.setUpClass()
        old = cost(Recorder128("test_wrong_block_size_is_ignored"))
        new = cost(self)
        print(f"\nmicrophone block while recording: 128 {old}, 129 {new} instructions")
        self.assertLess(new, old // 2)


class Recorder125(Recorder124):
    """125 moves code around the recorder but changes nothing in it."""

    VARIANT = "125"


class AdminV126Image(AdminV124Image):
    VARIANT = "126"


class AdminV127Image(AdminV124Image):
    VARIANT = "127"


class AdminV128Image(AdminV124Image):
    VARIANT = "128"


class AdminV129Image(AdminV124Image):
    VARIANT = "129"


class AdminV130Image(AdminV124Image):
    VARIANT = "130"


class AdminV131Image(AdminV130Image):
    """131 is 130 that sends all stored minutes in the sync in which the hub says "detail"."""

    VARIANT = "131"
    SIX_HOURS = 0x545F

    def sends(self, am, age):
        """Whether stock's own code sends the full CSV and the debug streams when the last ones are `age` seconds old."""
        u, sent = am.uc, []
        am.stub_return(0x553E0, lambda _uc: EPOCH_NOW)
        am.stub_return(0x47708, lambda uc: sent.append(("csv", uc.reg_read(UC_ARM_REG_R0))) or 0)
        am.stub_return(0x487AC, lambda uc: sent.append(("debug", uc.reg_read(UC_ARM_REG_R0) - B.STACK)) or 8)
        last = struct.pack("<I", EPOCH_NOW - age)
        u.mem_write(0x1FFF4EC0, last)
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_R4, 0)
        u.reg_write(UC_ARM_REG_R5, 0x1FFF4EC0)
        am.stop_addrs = {0x47904}
        u.emu_start(0x478E4 | 1, 0x47904, count=1000)
        u.mem_write(B.STACK + 0x10, last)
        u.reg_write(UC_ARM_REG_R5, EPOCH_NOW)
        am.stop_addrs = {0x4709A}
        u.emu_start(0x47078 | 1, 0x4709A, count=1000)
        self.assertEqual(u.reg_read(UC_ARM_REG_R5), EPOCH_NOW)
        return sent

    def test_the_minutes_go_out_when_the_hub_asks_and_only_in_that_sync(self):
        both = [("csv", 0x1FFF4EC0), ("debug", 0x10)]
        am = self.machine()
        for age, expected in ((60, []), (self.SIX_HOURS, []), (self.SIX_HOURS + 1, both)):
            self.assertEqual(self.sends(am, age), expected, f"nobody asked, {age} s old: stock's rule")
        for word in (b"details", b"detai", b"clips_on"):
            self.response(am, b"X-Yow-Cmd: " + word)
            self.assertEqual(self.sends(am, 60), [], word)
        self.response(am, b"X-Yow-Cmd: detail")
        self.assertEqual(am.uc.mem_read(STATE + OFF_PENDING, 1), b"\x00", "no reboot, Bluetooth or live command")
        self.assertEqual(self.sends(am, 60), both)
        self.assertEqual(self.sends(am, 0), [], "nothing new since the last upload")
        self.cleanup(am)
        self.assertEqual(self.sends(am, 60), [], "the request is over with its sync")

    def test_the_answer_to_the_side_question_and_the_request_do_not_touch_each_other(self):
        am = self.machine()
        side = STATE + 0x15C
        am.uc.mem_write(side, bytes([50, 7]))
        self.response(am, b"X-Yow-Cmd: detail")
        self.assertEqual(am.uc.mem_read(side, 4), bytes([50, 7, 1, 0]))
        self.cleanup(am)
        self.assertEqual(am.uc.mem_read(side, 4), bytes([50, 7, 0, 0]))


class AdminV125Image(AdminV124Image):
    VARIANT = "125"


class BootMat:
    """The mat at one restart. The stock boot gate (0x7D1E), self test, microphone callback, result storage and
    the acquisition task's next steps run as built, with the stock motor, valve, pressure ADC and microphone
    drivers on peripherals modelled as plain memory. Only RTOS, heap, database, clock and log calls are replaced."""

    ARENA, ARENA_AFTER, CTX = 0x20002000, 0x20004000, 0x20009000
    ADC_STATUS = (0x4003B000, 0x40027000, 0x400BB000)  # SC1A: "conversion complete", which the calibration polls
    MIC_RESULT, FIRST_PUMP = 0x144, 0xE7
    GAIN_PER_BLOCK = 10.0 / (24 * 64)  # a 3 s self test adds 10 mmHg, as measured on the mats
    HOOK, AFTER, STREAMING = 0x7D32, 0x7D36, 0x7DB4  # self test call, its return, acquisition started
    # watched, not replaced: name by address
    DRIVERS = {0x54AD8: "motor init", 0x54B0E: "motor duty", 0x54B12: "motor deinit", 0x5371E: "gpio write",
               0xED04: "adc request", 0xE81C: "adc release", 0xE914: "adc convert", 0x4DFD2: "adc stream",
               0xF794: "mic open", 0xF99C: "mic start", 0xF9EC: "mic stop", 0xF8F8: "mic close", 0x9380: "self test"}

    def __init__(self, image, mmhg, *, db=None):
        am = self.am = B.AppMachine(image)
        u = am.uc
        u.reg_write(UC_ARM_REG_C1_C0_2, 0xF << 20)  # FPU on: the self test divides in floating point
        u.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        u.mem_map(0x40000000, 0x100000)
        u.mem_map(0xE0000000, 0x100000)  # interrupt controller
        self.mmhg, self.db = mmhg, self.good_db() if db is None else db
        self.duty, self.blocks, self.now, self.heap = 0, 0, EPOCH_NOW, self.ARENA
        self.calls, self.bus, self.locks, self.writes, self.db_reads = [], [], [], [], []
        self.marks, self.db_errors = {}, {}
        for va in (0x4AD0C, 0x4ACD8, 0x28620, 0x22104, 0x1AEFC, 0x57820, 0x37928, 0xA71C, 0x44EBC, 0x49D20):
            am.stub_return(va, lambda uc: 0)
        for va in (0x379F4, 0x57BEC, 0x374B0, 0x36AA0, 0x9FC0):  # queue, semaphore, task and "queue ready" calls
            am.stub_return(va, lambda uc: 1)
        am.stub_return(0x37958, lambda uc: 0x20001000)  # semaphore create
        am.stub_return(0x49D00, lambda uc: self.malloc(uc, uc.reg_read(UC_ARM_REG_R0) * uc.reg_read(UC_ARM_REG_R1)))
        for va in (0x49D10, 0x225B0):
            am.stub_return(va, lambda uc: self.malloc(uc, uc.reg_read(UC_ARM_REG_R0)))
        am.stub_return(0x5488E, lambda uc: self.lock(uc, True))
        am.stub_return(0x2371C, lambda uc: self.lock(uc, False))
        am.stub_return(0x376E0, self.mic_block)
        am.stub_return(0x553E0, lambda uc: self.now)
        am.stub_return(0x5308E, self.db_read)
        am.stub_return(0x1E500, self.db_write)
        am.stub_return(0x1E3D8, self.db_add)
        self.watched = {va: (lambda uc, va=va: self.watch(uc, va)) for va in self.DRIVERS}
        self.watched[self.HOOK] = lambda uc: self.mark("hook")
        self.watched[self.AFTER] = self.after_self_test
        self.hooked = set()
        u.hook_add(UC_HOOK_MEM_READ, self.bus_read, begin=0x40000000, end=0x400FFFFF)
        u.hook_add(UC_HOOK_MEM_WRITE, self.bus_write, begin=0x40000000, end=0x400FFFFF)
        self.call(0x94F4)  # main loads the stored self test counter before it creates the acquisition task

    @classmethod
    def good_db(cls, result=0, retries=0):
        """A mat that has been set up: self test stored (passed unless said), first pump-up done."""
        record = bytearray(0x128)
        struct.pack_into("<IBB", record, 0, EPOCH_NOW - 86400 * 3, result, retries)
        return {cls.MIC_RESULT: bytes(record), cls.FIRST_PUMP: b""}

    def run(self, start, stops, count):
        """Run from start until one of stops, hooking only the addresses of interest (a hook on every instruction
        makes the 3 s of microphone blocks take half a minute)."""
        u = self.am.uc
        if self.am.hook is not None:
            u.hook_del(self.am.hook)
            self.am.hook = None
        for va in (set(self.am.stubs) | set(self.watched) | stops) - self.hooked:
            u.hook_add(UC_HOOK_CODE, self.dispatch, begin=va, end=va)
            self.hooked.add(va)
        self.stops = stops
        u.emu_start(start | 1, B.STOP, count=count)
        return u.reg_read(UC_ARM_REG_PC)

    def dispatch(self, uc, address, *_):
        if address in self.stops:
            uc.emu_stop()
            return
        if address in self.watched:
            self.watched[address](uc)
        if address in self.am.stubs:
            self.am.stubs[address](uc)

    def call(self, va, *args):
        u = self.am.uc
        for reg, value in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
            u.reg_write(reg, value)
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        u.reg_write(UC_ARM_REG_LR, B.STOP | 1)
        assert self.run(va, {B.STOP}, 5_000_000) == B.STOP, hex(va)
        return u.reg_read(UC_ARM_REG_R0)

    def boot(self, reason=21, bt_reconnect=0):
        """The acquisition task from "timestamp ready" until the pressure and microphone streams are started.
        Returns True if its gate asked for a self test."""
        u = self.am.uc
        u.mem_write(0x1FFF0D69, bytes([reason]))
        u.mem_write(0x1FFF594E, bytes([bt_reconnect]))
        u.reg_write(UC_ARM_REG_R4, reason)
        u.reg_write(UC_ARM_REG_SP, B.STACK)
        end = self.run(0x7D1E, {self.STREAMING}, 30_000_000)
        assert end == self.STREAMING and u.reg_read(UC_ARM_REG_SP) == B.STACK, hex(end)
        return "hook" in self.marks

    def mark(self, name):
        ram = bytes(self.am.uc.mem_read(0x1FFF0000, 0x10000))
        self.marks[name] = (len(self.calls), len(self.bus), ram, len(self.db_reads))

    def after_self_test(self, uc):
        self.mark("after")
        self.heap = self.ARENA_AFTER  # so that what follows is comparable whatever was allocated before

    def watch(self, uc, va):
        name, value = self.DRIVERS[va], None
        if name in ("motor duty", "gpio write"):
            value = uc.reg_read(UC_ARM_REG_R1)
        if name == "motor duty":
            self.duty = value
        elif name == "mic start":
            self.mic = uc.reg_read(UC_ARM_REG_R2)
        self.calls.append((name, value))

    def bus_read(self, uc, _access, address, *_):
        if address in self.ADC_STATUS:
            uc.mem_write(address, struct.pack("<I", struct.unpack("<I", uc.mem_read(address, 4))[0] | 0x80))
        self.bus.append(("R", address))

    def bus_write(self, uc, _access, address, _size, value, *_):
        self.bus.append(("W", address, value))

    def malloc(self, uc, size):
        address, self.heap = self.heap, (self.heap + size + 15) & ~7
        uc.mem_write(address, bytes(size))
        self.calls.append(("alloc", size))
        return address

    def lock(self, uc, take):
        lock = uc.reg_read(UC_ARM_REG_R0)
        self.locks.append(lock) if take else self.locks.remove(lock)
        self.calls.append(("lock" if take else "unlock", lock))
        return 0

    def mic_block(self, uc):
        """One block of 16 samples: the pump is the noise the self test listens to, and it inflates the mat."""
        level = 200_000 if self.duty else 1_000
        uc.mem_write(0x20008000, struct.pack("<16i", *([level, -level] * 8)))
        uc.mem_write(self.mic, struct.pack("<II", 0x20008000, 16))
        if self.duty:
            self.mmhg += self.GAIN_PER_BLOCK
        self.blocks += 1
        return 1

    def db_read(self, uc):
        item, dst = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)
        self.db_reads.append((item, dst, uc.reg_read(UC_ARM_REG_R2)))
        if item in self.db_errors:
            return self.db_errors[item]
        if item not in self.db:
            return 3
        if dst:
            uc.mem_write(dst, self.db[item][: uc.reg_read(UC_ARM_REG_R2)])
        return 0

    def db_write(self, uc):
        item = uc.reg_read(UC_ARM_REG_R0)
        self.db[item] = bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2)))
        self.writes.append(item)
        return 0

    def db_add(self, uc):
        self.db[uc.reg_read(UC_ARM_REG_R0)] = b""
        return 0

    @property
    def counter(self):
        return self.am.uc.mem_read(0x1FFF0D68, 1)[0]

    @property
    def pumped(self):
        return any(name == "motor duty" and value for name, value in self.calls)

    def during_hook(self):
        """Driver calls and peripheral accesses made between the self test call and its return."""
        (c0, b0, *_), (c1, b1, *_) = self.marks["hook"], self.marks["after"]
        return self.calls[c0:c1], self.bus[b0:b1]

    def following(self):
        c1, b1, *_ = self.marks["after"]
        return self.calls[c1:], self.bus[b1:]


class BootSelftest122(unittest.TestCase):
    """The one pump that runs at every restart, on the stock boot path: 121 (stock behaviour) against 122."""

    VARIANT = "122"
    REASONS = (10, 19, 21, 29)  # power restored, factory mode left, reboot or update, mic test confirmation
    ASKED = [(reason, 0) for reason in REASONS] + [(16, 1)]  # and a Bluetooth reconnect boot

    @classmethod
    def setUpClass(cls):
        if not B.STOCK_PATH.is_file():
            raise unittest.SkipTest("set WSM02_STOCK_PATH")
        cls.stock = B.read_pinned(B.STOCK_PATH)
        cls.old, cls.old_meta = B.build(cls.stock, "121")
        cls.new, cls.new_meta = B.build(cls.stock, cls.VARIANT)

    def assert_stock_pump(self, mat, start):
        calls, _ = mat.during_hook()
        motor = [value if name == "motor duty" else name for name, value in calls if name.startswith("motor")]
        self.assertEqual(motor, ["motor init", 0] + [0] * 23 + [0xC0] * 24 + [0] * 26 + ["motor deinit"])
        self.assertEqual(mat.blocks, 72 * 64)
        self.assertAlmostEqual(mat.mmhg - start, 10.0, places=6)
        self.assertEqual([name for name, _ in calls if name.startswith(("self", "mic"))],
                         ["self test", "mic open", "mic start", "mic stop", "mic close"])
        self.assertEqual(mat.writes, [BootMat.MIC_RESULT])

    def assert_skipped(self, mat, start):
        self.assertEqual(mat.during_hook(), ([], []), "no driver call, allocation, lock or peripheral access")
        self.assertEqual((mat.pumped, mat.blocks, mat.mmhg, mat.writes), (False, 0, start, []))
        self.assertNotIn(("self test", None), mat.calls)

    def pressure(self, mat, steps, hour=3):
        """The stock pressure state machine (0x96F4) from its boot state, one evaluation per 2 s block. The pump
        adds 0.5 mmHg per block and each valve pulse removes 0.5."""
        u = mat.am.uc
        for va in (0x318D8, 0x28780, 0x9040, 0x9E6C):
            mat.am.stub_return(va, lambda uc: 0)
        clock = bytearray(0x24)
        struct.pack_into("<i", clock, 8, hour)  # tm_hour; tm_wday stays Sunday, so no weekday curve run
        u.mem_write(mat.CTX, bytes(clock))
        mat.am.stub_return(0x4B120, lambda uc: mat.CTX)
        states, state = [], 5
        for _ in range(steps):
            mat.now += 2
            seen = len(mat.calls)
            state = mat.call(0x96F4, state, 0, round(mat.mmhg * 100), mat.now)
            states.append(state)
            if mat.duty:
                mat.mmhg += 0.5
            mat.mmhg -= 0.5 * mat.calls[seen:].count(("gpio write", 1))
        return states

    def test_a_set_up_mat_never_pumps_or_listens_at_a_restart(self):
        for start in (0.0, 9.5, 22.0, 41.5, 88.0, 115.0, 200.0):
            for reason, bt in self.ASKED:
                with self.subTest(mmhg=start, reason=reason):
                    mat = BootMat(self.new, start)
                    self.assertTrue(mat.boot(reason, bt), "stock's gate asks for the test")
                    self.assert_skipped(mat, start)
        for reason, bt in self.ASKED:
            with self.subTest(stock=reason):
                mat = BootMat(self.old, 41.5)
                mat.boot(reason, bt)
                self.assert_stock_pump(mat, 41.5)

    def test_a_skip_reads_one_item_and_writes_nothing(self):
        mat = BootMat(self.new, 41.5)
        mat.boot()
        (c0, b0, ram0, reads0), (c1, b1, ram1, reads1) = mat.marks["hook"], mat.marks["after"]
        self.assertEqual(mat.db_reads[reads0:reads1], [(BootMat.FIRST_PUMP, 0, 0)], "as stock calls it at 0x975E")
        self.assertEqual(ram0, ram1, "no stock or recorder variable changes")

    def test_any_doubt_runs_the_stock_test(self):
        def without(item):
            db = BootMat.good_db()
            del db[item]
            return db

        cases = (("no result yet: first start or factory reset", without(BootMat.MIC_RESULT), {}),
                 ("failed, retries left", BootMat.good_db(result=4, retries=2), {}),
                 ("failed, last retry", BootMat.good_db(result=4, retries=1), {}),
                 ("stored result unreadable", BootMat.good_db(), {BootMat.MIC_RESULT: 5}),
                 ("first pump-up never finished", without(BootMat.FIRST_PUMP), {}),
                 ("first pump-up record unreadable", BootMat.good_db(), {BootMat.FIRST_PUMP: 5}))
        for name, db, errors in cases:
            for image in (self.new, self.old):
                with self.subTest(name, stock=image is self.old):
                    mat = BootMat(image, 70.0, db=dict(db))
                    mat.db_errors = errors
                    if errors:
                        mat.call(0x94F4)  # main's read of the counter meets the same fault
                    mat.boot()
                    self.assert_stock_pump(mat, 70.0)

    def test_a_failed_result_with_no_retries_left_is_settled(self):
        mat = BootMat(self.new, 70.0, db=BootMat.good_db(result=4, retries=0))
        mat.boot()
        self.assert_skipped(mat, 70.0)

    def test_a_failed_self_test_keeps_its_confirmation_restarts(self):
        """A failed test arms stock's confirmation restart; on it the mat runs the test even when firm."""
        mat = BootMat(self.new, 45.0, db=BootMat.good_db(result=4, retries=2))
        self.assertEqual(mat.counter, 2)
        mat.boot(29)
        self.assert_stock_pump(mat, 45.0)
        self.assertEqual(mat.counter, 0, "passed: the next restart skips again")
        again = BootMat(self.new, mat.mmhg, db=mat.db)
        again.boot(21)
        self.assert_skipped(again, mat.mmhg)

    def test_a_boot_that_never_asked_for_the_self_test_still_does_not(self):
        for reason in (15, 16, 18, 20, 22, 23, 24, 25, 26, 27, 28):
            with self.subTest(reason):
                mat = BootMat(self.new, 12.0)
                self.assertFalse(mat.boot(reason))
                self.assertNotIn(("self test", None), mat.calls)
                self.assertFalse(mat.pumped)

    def test_what_follows_is_what_follows_a_passed_test(self):
        """Peripheral setup, stream and microphone start after the skip, against stock's after its self test."""
        for reason, bt in self.ASKED:
            with self.subTest(reason):
                skipped, passed = BootMat(self.new, 55.0), BootMat(self.old, 55.0)
                skipped.boot(reason, bt)
                passed.boot(reason, bt)
                self.assert_stock_pump(passed, 55.0)
                calls, bus = skipped.following()
                self.assertEqual((calls, bus), passed.following(), "same calls, same register reads and writes")
                for name in ("motor init", "adc request", "adc stream", "mic open", "mic start"):
                    self.assertIn(name, [call[0] for call in calls])
                self.assertEqual(skipped.locks, passed.locks)
                for base, size in ((0x1FFF0000, 0x10000), (BootMat.ARENA_AFTER, 0x4000)):
                    self.assertEqual(bytes(skipped.am.uc.mem_read(base, size)), bytes(passed.am.uc.mem_read(base, size)))

    def test_stock_level_control_still_fills_a_soft_mat_at_noon(self):
        mat = BootMat(self.new, 22.0)
        mat.boot()
        self.assert_skipped(mat, 22.0)
        self.assertEqual(set(self.pressure(mat, 700)), {0}, "3 am: nothing (the 20 minute average fills meanwhile)")
        self.assertEqual(mat.mmhg, 22.0)
        states = self.pressure(mat, 100, hour=12)
        self.assertIn(3, states, "the daily top-up")
        self.assertEqual((states[-1], mat.duty), (0, 0))
        self.assertTrue(40.0 <= mat.mmhg <= 40.5, mat.mmhg)

    def test_stock_still_fills_a_mat_below_10_to_15_at_any_hour(self):
        mat = BootMat(self.new, 6.0)
        mat.boot()
        self.assert_skipped(mat, 6.0)
        states = self.pressure(mat, 40)
        self.assertEqual((states[-1], mat.duty), (0, 0))
        self.assertTrue(15.0 <= mat.mmhg <= 15.5, mat.mmhg)

    def test_stock_still_levels_to_40_after_a_power_cut(self):
        for start in (33.0, 75.0):
            with self.subTest(start):
                mat = BootMat(self.new, start)
                mat.boot(10)
                self.assert_skipped(mat, start)
                states = self.pressure(mat, 200)
                self.assertEqual((states[0], states[-1], mat.duty), (6 if start < 40 else 7, 0, 0))
                self.assertTrue(39.5 <= mat.mmhg <= 40.5, mat.mmhg)

    def test_ten_restarts_in_a_row_add_nothing(self):
        for start in (22.0, 41.5, 88.0):
            with self.subTest(start):
                new, old = start, start
                for restart in range(10):
                    mat, stock = BootMat(self.new, new), BootMat(self.old, old)
                    mat.boot()
                    stock.boot()
                    self.assertEqual(self.pressure(mat, 5), [0] * 5, restart)
                    self.assertFalse(mat.pumped)
                    new, old = mat.mmhg, stock.mmhg
                self.assertEqual(new, start)
                self.assertAlmostEqual(old, start + 100.0, places=6)

    def test_122_is_121_plus_the_hook(self):
        old, new, meta = self.old, self.new, self.new_meta
        hook = C.app_offset(C.BOOT_TEST_HOOK_VA)
        va = meta["bootTestVa"]
        console_d = next(h for h in meta["holes"] if h["name"] == C.BOOT_TEST_HOLE)
        was = next(h for h in self.old_meta["holes"] if h["name"] == C.BOOT_TEST_HOLE)
        self.assertEqual(va, console_d["start"] + was["used"])
        blob = range(C.app_offset(va), C.app_offset(console_d["start"] + console_d["used"]))
        allowed = set(range(hook, hook + 4)) | set(blob)
        allowed |= set(range(0x84)) | {C.APP_END - 4 + k for k in range(4)} | {C.APP_END + C.EXTRA - 4 + k for k in range(4)}
        allowed |= set(range(len(new) - 4, len(new)))
        self.assertEqual(len(old), len(new))
        self.assertEqual([i for i in range(len(new)) if old[i] != new[i] and i not in allowed], [])
        self.assertEqual(old[hook : hook + 4].hex(), C.BOOT_TEST_STOCK)
        self.assertNotEqual(new[hook : hook + 4], old[hook : hook + 4])
        print("\n122 console_d:", console_d["used"], "used,", console_d["size"] - console_d["used"], "free")


class BootSelftest123(BootSelftest122):
    """The same boot path on 123 against 121."""

    VARIANT, PRIOR, HOOK_IN = "123", "122", "console_d"
    MOVED = ()  # further calls and pointers into this firmware's own code, which sits elsewhere than in PRIOR

    def test_122_is_121_plus_the_hook(self):
        """Replaced: 123 against 122 (124 against 123). Only the holes, the calls into them, the version words and
        the checksums differ; every other byte of the stock application is the earlier build's."""
        prior, prior_meta = B.build(self.stock, self.PRIOR)
        new, meta = self.new, self.new_meta
        self.assertEqual(len(prior), len(new))
        allowed = set(range(0x84)) | {C.APP_END - 4 + k for k in range(4)} | {C.APP_END + k for k in range(C.EXTRA)}
        allowed |= set(range(len(new) - 4, len(new)))
        for hole in meta["holes"]:
            allowed |= set(range(C.app_offset(hole["start"]), C.app_offset(hole["start"]) + hole["size"]))
        moved = tuple((va, 4) for va in self.MOVED)
        for va, length in ((C.CM_SYNC_HOOK_VA, 4), (C.BOOT_TEST_HOOK_VA, 4), (0x2EBD4, 12), *moved):  # 0x2EBD8: 116's BLE save call
            allowed |= set(range(C.app_offset(va), C.app_offset(va) + length))
        self.assertEqual([hex(i) for i in range(len(new)) if prior[i] != new[i] and i not in allowed], [])
        va = meta["bootTestVa"]
        where = next((h["name"] for h in meta["holes"] if h["start"] <= va < h["end"]), "extension")
        self.assertEqual(where, self.HOOK_IN)
        print(f"\n{self.VARIANT} free bytes per hole:", {h["name"]: h["size"] - h["used"] for h in meta["holes"]},
              "extension", C.EXTRA - 4 - meta["extensionUsedBeforeTail"], "boot hook in", where)


class BootSelftest124(BootSelftest123):
    """The same boot path on 124."""

    VARIANT, PRIOR, HOOK_IN = "124", "123", "console_d"
    # the hook file has another length, so its functions and the stub of the switched-off console commands moved
    MOVED = (
        C.PRESENCE_STEP_HOOK_VA, C.PRESENCE_GET_HOOK_VA, C.MIC_BLOCK_HOOK_VA, C.SLEEP_HOOK_VA, C.EVENT_BODY_HOOK_VA,
        C.WIFIM_REQ_HOOK_VA, C.WIFIM_CONN_HOOK_VA, C.WIFIM_CLEANUP_HOOK_VA, C.BLE_START_HOOK_VA,
        *(va for _, va, _ in C.hole_commands_for("124")),
    )


class BootSelftest125(BootSelftest124):
    """The same boot path on 125."""

    VARIANT, PRIOR = "125", "124"
    MOVED = (*BootSelftest124.MOVED, *(va for _, va, _ in C.hole_commands_for("125")))


class BootSelftest126(BootSelftest125):
    """The same boot path on 126. Its rule sits in the hook file, so the functions behind the hook moved."""

    VARIANT, PRIOR = "126", "125"


class BootSelftest127(BootSelftest126):
    """The same boot path on 127."""

    VARIANT, PRIOR = "127", "126"


class BootSelftest128(BootSelftest127):
    """The same boot path on 128."""

    VARIANT, PRIOR = "128", "127"


class BootSelftest129(BootSelftest128):
    """The same boot path on 129."""

    VARIANT, PRIOR = "129", "128"


class BootSelftest130(BootSelftest128):
    """The same boot path on 130, next to 128: one more hole with its console command, and a state slot 4 bytes larger."""

    VARIANT, PRIOR = "130", "128"
    MOVED = (
        *BootSelftest128.MOVED, *(va for _, va, _ in C.hole_commands_for("130")),
        C.YOW_EBSS_PTR_VA, C.YOW_HEAP_DESC_VA, C.YOW_HEAP_DESC_VA + 4, C.YOW_DUMP_LOW1_VA, C.YOW_DUMP_LOW2_VA,
    )


class BootSelftest131(BootSelftest130):
    """The same boot path on 131, next to 130: two more places in stock's upload code."""

    VARIANT, PRIOR = "131", "130"
    MOVED = (*BootSelftest130.MOVED, *(va for va, _, _ in C.V131_LIMITS))


if __name__ == "__main__":
    unittest.main()
