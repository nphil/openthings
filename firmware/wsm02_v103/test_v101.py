#!/usr/bin/env python3
"""Verification suite for WSM02 v101 firmware: container, host C simulation, and ARM Unicorn emulation."""

import ctypes
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import constants as C
from build import build, make_recipe, read_pinned, validate_container
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_THUMB, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R5,
    UC_ARM_REG_R6,
    UC_ARM_REG_R8,
    UC_ARM_REG_R9,
    UC_ARM_REG_SP,
)

STOCK_PATH = Path(
    os.environ.get("WSM02_STOCK_PATH") or str(HERE / "wsm02_6201_stock.bin")
)
APP_EMU_SIZE = C.APP_SIZE + C.EXTRA
STOP = 0x100000
STACK = 0x2000F000

HOST_HARNESS_C = r"""
#include <stdint.h>
#include <string.h>

uint8_t host_ctx[0x400];
uint8_t host_db_sp = 1;
int host_db_rc = 0;
int32_t host_next_ret = 0;
int32_t host_next_stock_pres = 0;
int16_t host_next_forest = 0;
int16_t host_next_baseline_ready = 1;
int32_t host_next_drift = 0;
int32_t host_next_dc_min = 4000;
int32_t host_next_dc_max = 5000;
int32_t host_next_hr2 = 4500;
int32_t host_next_bcg_amp = 40;
int32_t host_next_dp_norm = 0;
uint32_t host_sample_count = 20000;
int host_stock_presence_get_val = 0;
int host_wifim_req_calls = 0;
int host_wifim_conn_calls = 0;
int host_wifim_release_calls = 0;
int host_wifim_deinit_calls = 0;
int host_led_calls = 0;
int host_last_led_code = -1;
int host_mic_calls = 0;
uint16_t host_mic_ret = 150;
void *host_last_fp = 0;

int host_db_get(uint16_t id, void *buf, uint16_t len);
int host_presence_step(void *ctx, int32_t press_mmhg100, void *r2, void *r3, void *fp);
int host_presence_get(void *aura_ctx);
int host_wifim_req(void);
int host_wifim_conn(void);
void host_wifim_release(void);
void host_wifim_deinit(void);
void host_led_set(int code);
uint16_t host_mic_block(int32_t *samples, int32_t count);

#include "v101_features.c"

yow_state_t host_yow_state;
uint8_t host_wifim_state = 0;
uint32_t host_session_ts = 0;
uint32_t host_rms_sum = 0;
uint32_t host_rms_cnt = 0;

void host_reset(void) {
    memset(&host_yow_state, 0, sizeof(host_yow_state));
    memset(host_ctx, 0, sizeof(host_ctx));
    host_db_sp = 1;
    host_db_rc = 0;
    host_next_ret = 0;
    host_next_stock_pres = 0;
    host_next_forest = 0;
    host_next_baseline_ready = 1;
    host_next_drift = 0;
    host_next_dc_min = 4000;
    host_next_dc_max = 5000;
    host_next_hr2 = 4500;
    host_next_bcg_amp = 40;
    host_next_dp_norm = 0;
    host_sample_count = 20000;
    host_stock_presence_get_val = 0;
    host_wifim_state = 0;
    host_session_ts = 12345;
    host_rms_sum = 0;
    host_rms_cnt = 0;
    host_wifim_req_calls = 0;
    host_wifim_conn_calls = 0;
    host_wifim_release_calls = 0;
    host_wifim_deinit_calls = 0;
    host_led_calls = 0;
    host_last_led_code = -1;
    host_mic_calls = 0;
    host_mic_ret = 150;
    host_last_fp = 0;
}

int host_db_get(uint16_t id, void *buf, uint16_t len) {
    if (id == 0x117 && len >= 1 && host_db_rc == 0) {
        *(uint8_t *)buf = host_db_sp;
        return 0;
    }
    return -1;
}

int host_presence_step(void *ctx, int32_t press_mmhg100, void *r2, void *r3, void *fp) {
    (void)press_mmhg100;
    (void)r2;
    (void)r3;
    host_last_fp = fp;
    uint8_t *cb = (uint8_t *)ctx;
    *(int32_t *)cb = host_sample_count;
    *(int32_t *)(cb + 0x0c) = host_next_drift;
    *(int32_t *)(cb + 0x2b4) = host_next_dc_min;
    *(int32_t *)(cb + 0x2b8) = host_next_dc_max;
    *(int32_t *)(cb + 0x2c8) = host_next_hr2;
    *(int32_t *)(cb + 0x2e8) = host_next_bcg_amp;
    *(int32_t *)(cb + 0x2f8) = host_next_dp_norm;
    *(int16_t *)(cb + 0x304) = host_next_baseline_ready;
    *(int16_t *)(cb + 0x306) = host_next_forest;
    *(int32_t *)(cb + 0x30c) = host_next_stock_pres;
    return host_next_ret;
}

int host_presence_get(void *aura_ctx) {
    (void)aura_ctx;
    return host_stock_presence_get_val;
}

int host_wifim_req(void) {
    host_wifim_req_calls++;
    host_wifim_state = 2;
    return 0;
}

int host_wifim_conn(void) {
    host_wifim_conn_calls++;
    host_wifim_state = 4;
    return 0;
}

void host_wifim_release(void) {
    host_wifim_release_calls++;
    if (host_wifim_state >= 3) {
        host_wifim_state = 2;
    }
}

void host_wifim_deinit(void) {
    host_wifim_deinit_calls++;
    host_wifim_state = 1;
}

void host_led_set(int code) {
    host_led_calls++;
    host_last_led_code = code;
}

uint16_t host_mic_block(int32_t *samples, int32_t count) {
    (void)samples;
    (void)count;
    host_mic_calls++;
    return host_mic_ret;
}

int sim_step(int32_t press_mmhg100, int is_tick, int16_t forest, int stock_pres) {
    host_next_ret = is_tick;
    host_next_forest = forest;
    host_next_stock_pres = stock_pres;
    yow_presence_hook(host_ctx, press_mmhg100, (void *)0x11, (void *)0x22, (void *)0x33);
    return yow_presence_get(0);
}

uint16_t sim_mic(uint32_t energy_add, uint16_t raw_amp) {
    host_rms_sum += energy_add;
    host_rms_cnt += 1;
    host_mic_ret = raw_amp;
    return yow_mic_block(0, 1200);
}

void sim_reset_mic_window(void) {
    host_rms_sum = 0;
    host_rms_cnt = 0;
}

int sim_wifim_req(uint32_t sync_flags) { return yow_wifim_request(sync_flags); }
int sim_wifim_conn(void) { return yow_wifim_connect(); }
int sim_wifim_cleanup(int rc) { return yow_wifim_cleanup(rc); }
void sim_ble_prestart(int code) { yow_ble_prestart(code); }
void sim_set_sensitive(uint8_t val) { host_db_sp = val; host_db_rc = 0; }
void sim_set_vitals(int32_t hr2, int32_t bcg_amp) { host_next_hr2 = hr2; host_next_bcg_amp = bcg_amp; }
void sim_set_dp_norm(int32_t dp_norm) { host_next_dp_norm = dp_norm; }
void sim_set_dc_range(int32_t drift, int32_t dc_min, int32_t dc_max) {
    host_next_drift = drift;
    host_next_dc_min = dc_min;
    host_next_dc_max = dc_max;
}
void sim_set_sample_count(uint32_t cnt) { host_sample_count = cnt; }
void sim_set_pending_cmd(uint8_t cmd) { host_yow_state.pending_cmd = cmd; }
uint8_t sim_get_pending_cmd(void) { return host_yow_state.pending_cmd; }
void sim_set_wifim_state(uint8_t st) { host_wifim_state = st; }
uint8_t sim_get_wifim_state(void) { return host_wifim_state; }
uint32_t sim_get_session_ts(void) { return host_session_ts; }
uint32_t sim_get_rms_sum(void) { return host_rms_sum; }
uint32_t sim_get_rms_cnt(void) { return host_rms_cnt; }
int sim_get_req_calls(void) { return host_wifim_req_calls; }
int sim_get_conn_calls(void) { return host_wifim_conn_calls; }
int sim_get_rel_calls(void) { return host_wifim_release_calls; }
int sim_get_deinit_calls(void) { return host_wifim_deinit_calls; }
int sim_get_led_calls(void) { return host_led_calls; }
int sim_get_mic_calls(void) { return host_mic_calls; }
uint8_t sim_get_used_standby(void) { return host_yow_state.used_standby; }
uint8_t sim_get_empty_ticks(void) { return host_yow_state.empty_ticks; }
uint8_t sim_get_dead_ticks(void) { return host_yow_state.dead_ticks; }
uint32_t sim_get_saved_sync_flags(void) { return yow_get_saved_sync_flags(); }
"""


def compile_host_sim():
    """Compile v101_features.c + host harness into a temporary shared object."""
    td = tempfile.mkdtemp(prefix="v101-host-")
    c_path = Path(td) / "harness.c"
    so_path = Path(td) / "libv101sim.so"
    c_path.write_text(HOST_HARNESS_C)
    zig_bin = os.environ.get("ZIG_BIN") or shutil.which("zig") or "zig"
    subprocess.run(
        [
            zig_bin,
            "cc",
            "-DHOST_TEST",
            "-shared",
            "-fPIC",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-I{HERE}",
            str(c_path),
            "-o",
            str(so_path),
        ],
        check=True,
        capture_output=True,
    )
    lib = ctypes.CDLL(str(so_path))
    lib.sim_step.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.c_int16, ctypes.c_int]
    lib.sim_step.restype = ctypes.c_int
    lib.sim_mic.argtypes = [ctypes.c_uint32, ctypes.c_uint16]
    lib.sim_mic.restype = ctypes.c_uint16
    lib.sim_wifim_req.argtypes = [ctypes.c_uint32]
    lib.sim_wifim_req.restype = ctypes.c_int
    lib.sim_wifim_conn.restype = ctypes.c_int
    lib.sim_wifim_cleanup.argtypes = [ctypes.c_int]
    lib.sim_wifim_cleanup.restype = ctypes.c_int
    lib.sim_ble_prestart.argtypes = [ctypes.c_int]
    lib.sim_set_sensitive.argtypes = [ctypes.c_uint8]
    lib.sim_set_vitals.argtypes = [ctypes.c_int32, ctypes.c_int32]
    lib.sim_set_dp_norm.argtypes = [ctypes.c_int32]
    lib.sim_set_dc_range.argtypes = [ctypes.c_int32, ctypes.c_int32, ctypes.c_int32]
    lib.sim_set_sample_count.argtypes = [ctypes.c_uint32]
    lib.sim_set_pending_cmd.argtypes = [ctypes.c_uint8]
    lib.sim_get_pending_cmd.restype = ctypes.c_uint8
    lib.sim_set_wifim_state.argtypes = [ctypes.c_uint8]
    lib.sim_get_wifim_state.restype = ctypes.c_uint8
    lib.sim_get_session_ts.restype = ctypes.c_uint32
    lib.sim_get_rms_sum.restype = ctypes.c_uint32
    lib.sim_get_rms_cnt.restype = ctypes.c_uint32
    lib.sim_get_req_calls.restype = ctypes.c_int
    lib.sim_get_conn_calls.restype = ctypes.c_int
    lib.sim_get_rel_calls.restype = ctypes.c_int
    lib.sim_get_deinit_calls.restype = ctypes.c_int
    lib.sim_get_led_calls.restype = ctypes.c_int
    lib.sim_get_mic_calls.restype = ctypes.c_int
    lib.sim_get_used_standby.restype = ctypes.c_uint8
    lib.sim_get_empty_ticks.restype = ctypes.c_uint8
    lib.sim_get_dead_ticks.restype = ctypes.c_uint8
    lib.sim_get_saved_sync_flags.restype = ctypes.c_uint32
    return td, lib


class AppMachine:
    """Minimal ARM Cortex-M4 Thumb Unicorn runner for built wsm02_yow_101.bin."""

    def __init__(self, image):
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        self.uc.mem_map(0, 0x110000)
        self.uc.mem_map(0x1FFF0000, 0x20000)
        self.uc.mem_write(C.APP_VA, image[C.APP_FILE : C.APP_FILE + APP_EMU_SIZE])
        self.stubs = {}
        self.stop_addrs = {STOP}
        self.uc.hook_add(UC_HOOK_CODE, self._dispatch_hook)

    def _dispatch_hook(self, uc, address, _size, _user):
        if address in self.stop_addrs:
            uc.emu_stop()
            return
        fn = self.stubs.get(address)
        if fn is not None:
            fn(uc)

    def stub_return(self, addr, fn):
        """Intercept a stock Thumb routine at entry and simulate bx lr."""
        def _wrap(uc):
            ret = fn(uc)
            if ret is not None:
                uc.reg_write(UC_ARM_REG_R0, ret & 0xFFFFFFFF)
            lr = uc.reg_read(UC_ARM_REG_LR)
            uc.reg_write(UC_ARM_REG_PC, lr | 1)
        self.stubs[addr & ~1] = _wrap

    def call_at_hook(self, bl_site_va, max_steps=100000):
        """Start execution directly at a patched BL site and stop at next instruction."""
        self.stop_addrs = {STOP, bl_site_va + 4}
        self.uc.reg_write(UC_ARM_REG_PC, bl_site_va | 1)
        self.uc.emu_start(bl_site_va | 1, bl_site_va + 4, count=max_steps)


class TestWsm02V101(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stock = read_pinned(STOCK_PATH) if STOCK_PATH.is_file() else None
        if cls.stock is not None:
            cls.image, cls.meta = build(cls.stock)
        else:
            cls.image, cls.meta = None, None
        cls.sim_dir, cls.sim = compile_host_sim()

    @classmethod
    def tearDownClass(cls):
        for p in Path(cls.sim_dir).iterdir():
            p.unlink(missing_ok=True)
        Path(cls.sim_dir).rmdir()

    def test_01_container_memory_map_and_recipe(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")
        parts = validate_container(self.image)
        self.assertEqual(struct.unpack_from("<I", self.image, 8)[0], C.YOW_VERSION)
        self.assertEqual(parts[0][4], C.YOW_VERSION)
        self.assertLess(self.meta["extensionUsedBeforeTail"], C.EXTRA - 4)
        self.assertEqual(
            self.image[C.app_offset(0x1A5F4) : C.app_offset(0x1A5F4) + 4],
            bytes.fromhex("4ff6ff73"),
        )

        ebss = struct.unpack_from("<I", self.image, C.app_offset(C.YOW_EBSS_PTR_VA))[0]
        heap_start, heap_size = struct.unpack_from("<II", self.image, C.app_offset(C.YOW_HEAP_DESC_VA))
        dump1 = struct.unpack_from("<I", self.image, C.app_offset(C.YOW_DUMP_LOW1_VA))[0]
        dump2 = struct.unpack_from("<I", self.image, C.app_offset(C.YOW_DUMP_LOW2_VA))[0]
        self.assertEqual(ebss, 0x1FFF5CA4)
        self.assertEqual(heap_start, 0x1FFF5CA8)
        self.assertEqual(heap_start + heap_size, 0x20000000)
        self.assertEqual(dump1, heap_start)
        self.assertEqual(dump2, heap_start)

        recipe = make_recipe(self.stock, self.image)
        rebuilt = bytearray(
            self.stock[: recipe["expansionAt"]]
            + bytes(recipe["expansionSize"])
            + self.stock[recipe["expansionAt"] :]
        )
        for cp in recipe["sourceCopies"]:
            s, d, n = cp["sourceOffset"], cp["offset"], cp["length"]
            rebuilt[d : d + n] = self.stock[s : s + n]
        for w in recipe["writes"]:
            o, n = w["offset"], w["length"]
            self.assertEqual(hashlib.sha256(rebuilt[o : o + n]).hexdigest(), w["beforeSha256"])
            rebuilt[o : o + n] = bytes.fromhex(w["hex"])
        self.assertEqual(bytes(rebuilt), self.image)

    def _enter_human(self, press=4700, hr2=3000, bcg_amp=250, p_forest=720, stock_pres=0):
        self.sim.sim_set_vitals(hr2, bcg_amp)
        for idx in range(1, 501):
            is_tick = 1 if idx in (250, 500) else 0
            st = self.sim.sim_step(press, is_tick, p_forest if is_tick else 0, stock_pres)
            if idx < 500:
                self.assertEqual(st, 0, f"entered early at sample {idx}")
            else:
                self.assertEqual(st, 1, "human entry failed at sample 500")

    def test_02_sim_fast_enter_and_noise_rejection(self):
        # 1. Heavy inanimate object (+1000, p_forest=3, bcg_amp=40, hr2=4500) held for 1000 samples stays 0
        self.sim.host_reset()
        self.sim.sim_set_vitals(4500, 40)
        for idx in range(1, 1001):
            is_tick = 1 if (idx % 250 == 0) else 0
            self.assertEqual(self.sim.sim_step(5000, is_tick, 3 if is_tick else 0, 0), 0)

        # 2. Cat walking across (+400 brief) and cat curled up (+400, p_forest=2, bcg_amp=90, hr2=4500) stay 0
        self.sim.host_reset()
        self.sim.sim_set_vitals(4500, 90)
        for idx in range(1, 151):
            self.assertEqual(self.sim.sim_step(4400, 0, 0, 0), 0)
        for idx in range(1, 1001):
            is_tick = 1 if (idx % 250 == 0) else 0
            self.assertEqual(self.sim.sim_step(4400, is_tick, 2 if is_tick else 0, 0), 0)

        # 3. Intermittent kneeling / changing sheets (+600 for 2.0s + 1 high tick, 10-sample lift-off, +600 again)
        self.sim.host_reset()
        self.sim.sim_set_vitals(3500, 250)
        for idx in range(1, 251):
            is_tick = 1 if idx == 250 else 0
            self.assertEqual(self.sim.sim_step(4600, is_tick, 700 if is_tick else 0, 0), 0)
        for _ in range(10):
            self.assertEqual(self.sim.sim_step(4050, 0, 0, 0), 0)
        for idx in range(1, 251):
            is_tick = 1 if idx == 250 else 0
            self.assertEqual(self.sim.sim_step(4600, is_tick, 700 if is_tick else 0, 0), 0)

        # 4. Slammed heavy suitcase (+1000, hr2=4500, bcg_amp decaying 250->215->185->158->135) blocked by free_decay
        self.sim.host_reset()
        decay_trace = [(250, 694), (215, 694), (185, 694), (158, 694), (135, 3)]
        for bcg, pf in decay_trace:
            self.sim.sim_set_vitals(4500, bcg)
            for idx in range(1, 251):
                is_tick = 1 if idx == 250 else 0
                self.assertEqual(self.sim.sim_step(5000, is_tick, pf if is_tick else 0, 0), 0)

        # 5. Real human lying down (Sensitive ON): 0 at 2.0s (tick 1), 1 at 4.0s (tick 2)
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4450, hr2=3500, bcg_amp=250, p_forest=720)

        # 6. Thick-mattress subtle-pressure fallback (+150 < 300, hr2=2000, bcg_amp=90, p_forest=950 -> tick 3 = 6.0s)
        self.sim.host_reset()
        self.sim.sim_set_vitals(2000, 90)
        for idx in range(1, 751):
            is_tick = 1 if (idx % 250 == 0) else 0
            st = self.sim.sim_step(4150, is_tick, 950 if is_tick else 0, 0)
            self.assertEqual(st, 1 if idx >= 750 else 0, f"fallback mismatch at sample {idx}")

        # 7. Sensitive OFF rejects +350 / p_forest=600 and enters on +450 / p_forest=700 at tick 2 (4.0s)
        self.sim.host_reset()
        self.sim.sim_set_sensitive(0)
        self.sim.sim_set_vitals(3500, 250)
        for idx in range(1, 501):
            is_tick = 1 if idx in (250, 500) else 0
            self.assertEqual(self.sim.sim_step(4350, is_tick, 600 if is_tick else 0, 0), 0)
        self._enter_human(press=4450, hr2=3500, bcg_amp=250, p_forest=700)

        # 8. 90s boot-warmup guard: first 11249 samples reject entry even with high pressure + ML
        self.sim.host_reset()
        self.sim.sim_set_sample_count(1000)
        self.sim.sim_set_vitals(0, 250)
        for idx in range(1, 501):
            is_tick = 1 if idx in (250, 500) else 0
            self.assertEqual(self.sim.sim_step(4700, is_tick, 950 if is_tick else 0, 1), 0)
        self.sim.sim_set_sample_count(11250)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)

    def test_03_sim_conservative_anti_roll_exit_and_standing_guard(self):
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)

        # First 78s after fast enter while stock stock_pres==0 still stays 1 unless empty>=20 ticks
        for _ in range(10):
            self.assertEqual(self.sim.sim_step(4600, 1, 800, 0), 1)

        # 16s of empty bed followed by a roll back onto mat resets empty_ticks to 0
        for _ in range(8):
            self.assertEqual(self.sim.sim_step(4020, 1, 0, 0), 1)
        self.assertEqual(self.sim.sim_get_empty_ticks(), 8)
        self.assertEqual(self.sim.sim_step(4300, 1, 600, 0), 1)
        self.assertEqual(self.sim.sim_get_empty_ticks(), 0)

        # Sitting upright (p_forest=300, live bcg_amp=250) does not advance empty_ticks or dead_ticks
        self.sim.sim_set_vitals(3000, 250)
        for _ in range(25):
            self.assertEqual(self.sim.sim_step(4100, 1, 300, 0), 1)
        self.assertEqual(self.sim.sim_get_empty_ticks(), 0)
        self.assertEqual(self.sim.sim_get_dead_ticks(), 0)

        # Continuous empty (Sensitive ON -> 12 ticks = 24s)
        self.sim.sim_set_dp_norm(0)
        for idx in range(11):
            self.assertEqual(self.sim.sim_step(4000, 1, 0, 0), 1, f"exited early at tick {idx}")
        self.assertEqual(self.sim.sim_step(4000, 1, 0, 0), 0)

        # Conservative Sensitive OFF -> 18 ticks = 36s
        self.sim.host_reset()
        self.sim.sim_set_sensitive(0)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        for idx in range(17):
            self.assertEqual(self.sim.sim_step(4000, 1, 0, 0), 1, f"exited early off at tick {idx}")
        self.assertEqual(self.sim.sim_step(4000, 1, 0, 0), 0)

        # Static inanimate weight left on bed (+500, p_forest=10):
        # Case A: stock_seen_in_bed == 1 -> clears at 16 ticks (32s, Sensitive ON) instead of sticking forever
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        self.assertEqual(self.sim.sim_step(4700, 1, 750, 1), 1)
        for idx in range(15):
            self.assertEqual(self.sim.sim_step(4500, 1, 10, 1), 1, f"cleared early at tick {idx}")
            self.assertEqual(self.sim.sim_get_empty_ticks(), 0)
            self.assertEqual(self.sim.sim_get_dead_ticks(), idx + 1)
        self.assertEqual(self.sim.sim_step(4500, 1, 10, 1), 0)

        # Case B: stock_seen_in_bed == 0 -> rolls back cleanly at 12 ticks (24s)
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        for idx in range(11):
            self.assertEqual(self.sim.sim_step(4500, 1, 10, 0), 1, f"rolled back early at tick {idx}")
            self.assertEqual(self.sim.sim_get_dead_ticks(), idx + 1)
        self.assertEqual(self.sim.sim_step(4500, 1, 10, 0), 0)

        # Case C: Exact 23:07:04 exit-bounce regression test:
        # Human enters, stock catches up (stock_pres 0->1), human exits while stock_pres stays 1,
        # empties for 12 ticks -> fast_in_bed becomes 0 on tick 12, THEN stock_pres=1 continues decaying -> MUST stay 0!
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        self.assertEqual(self.sim.sim_step(4700, 1, 800, 1), 1)
        for idx in range(11):
            self.assertEqual(self.sim.sim_step(4000, 1, 0, 1), 1, f"bounce test exited early at {idx}")
        self.assertEqual(self.sim.sim_step(4000, 1, 0, 1), 0)
        for idx in range(1, 251):
            is_tick = 1 if (idx % 50 == 0) else 0
            self.assertEqual(self.sim.sim_step(4000, is_tick, 0, 1), 0, f"bounced back on sample {idx}")
        self.assertEqual(self.sim.sim_step(4000, 1, 0, 0), 0)

        # Case D (v103): Post-exit RF tail in low-weight Branch 2b (p_forest=362, delta_p=150, dp_norm=150,
        # bcg_amp decaying 10%/tick from 500) exits cleanly at tick 12 (24s) instead of stalling for stock hr2 EMA!
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=2200, bcg_amp=500, p_forest=800)
        self.sim.sim_set_dp_norm(150)
        bcg = 500
        for idx in range(11):
            bcg = int(bcg * 0.90)
            self.sim.sim_set_vitals(2200, bcg)
            self.assertEqual(self.sim.sim_step(4150, 1, 362, 0), 1, f"RF tail exited early at tick {idx}")
        bcg = int(bcg * 0.90)
        self.sim.sim_set_vitals(2200, bcg)
        self.assertEqual(self.sim.sim_step(4150, 1, 362, 0), 0)

        # Case E (v103): Slow latex rebound crossing delta_p=200 (6 dead ticks then 6 empty ticks) exits at tick 12
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        self.sim.sim_set_vitals(4200, 60)
        for idx in range(6):
            self.assertEqual(self.sim.sim_step(4215, 1, 10, 0), 1, f"rebound early at dead tick {idx}")
        for idx in range(5):
            self.assertEqual(self.sim.sim_step(4150, 1, 10, 0), 1, f"rebound early at empty tick {idx}")
        self.assertEqual(self.sim.sim_step(4150, 1, 10, 0), 0)

        # Case F (v103): Deep still sleeper (p_forest=1021), rolled-to-edge (dp_norm=350, p_forest=789),
        # and weak-BCG thick-latex sleeper (delta_p=250, p_forest=250) stay in_bed=1 indefinitely
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=2200, bcg_amp=180, p_forest=1021)
        self.sim.sim_set_dp_norm(1024)
        for _ in range(40):
            self.assertEqual(self.sim.sim_step(5024, 1, 1021, 1), 1)
        self.sim.sim_set_vitals(2200, 200)
        self.sim.sim_set_dp_norm(350)
        for _ in range(40):
            self.assertEqual(self.sim.sim_step(4350, 1, 789, 1), 1)
        self.sim.sim_set_vitals(2500, 120)
        self.sim.sim_set_dp_norm(250)
        for _ in range(40):
            self.assertEqual(self.sim.sim_step(4250, 1, 250, 0), 1)

        # Case G (v103): Partner-crosstalk entry rejection, Branch 2a crosstalk exit, and bedrest guard
        # G1: Single sleeper alone in bed (drift=40, dc_min=5340, dc_max=6600, press=5420 -> delta_p=+40, dp_norm=30, p_forest=722)
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self.sim.sim_set_dc_range(40, 5340, 6600)
        self.sim.sim_set_dp_norm(30)
        self.sim.sim_set_vitals(3000, 250)
        for idx in range(30):
            self.assertEqual(self.sim.sim_step(5420, 1, 722, 0), 0, f"G1 false entry at tick {idx}")

        # G2: Human enters (press=6540 -> delta_p=+1160), exits to crosstalk (press=5450 -> delta_p=+70,
        # dp_norm=55, steady p_forest=722) -> exits cleanly on tick 12 and stays 0 for 30 more ticks
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self.sim.sim_set_dc_range(40, 5340, 6600)
        self.sim.sim_set_dp_norm(800)
        self._enter_human(press=6540, hr2=3000, bcg_amp=250, p_forest=850)
        self.sim.sim_set_dp_norm(55)
        self.sim.sim_set_vitals(3000, 250)
        for idx in range(11):
            self.assertEqual(self.sim.sim_step(5450, 1, 722, 0), 1, f"G2 exited early at tick {idx}")
        self.assertEqual(self.sim.sim_step(5450, 1, 722, 0), 0)
        for idx in range(30):
            self.assertEqual(self.sim.sim_step(5450, 1, 722, 0), 0, f"G2 bounced back at tick {idx}")

        # G3: 24h bedrest / booted-in-bed guard (dc_span=50 < 300, delta_p=+20, dp_norm=0, p_forest=600 -> stays 1)
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=6500, hr2=3000, bcg_amp=250, p_forest=850)
        self.sim.sim_set_dc_range(0, 6400, 6450)
        self.sim.sim_set_dp_norm(0)
        for idx in range(30):
            self.assertEqual(self.sim.sim_step(6420, 1, 600, 1), 1, f"G3 exited during bedrest at tick {idx}")

    def test_04_sim_wifi_standby_and_mic_blanking(self):
        # Out of bed (fast_in_bed=0): stays in WIFIM_STATE=4 across syncs
        self.sim.host_reset()
        self.sim.sim_set_wifim_state(4)
        self.assertEqual(self.sim.sim_wifim_req(0x1D), 0)
        self.assertEqual(self.sim.sim_get_used_standby(), 1)
        self.assertEqual(self.sim.sim_get_req_calls(), 0)
        self.assertEqual(self.sim.sim_wifim_conn(), 0)
        self.assertEqual(self.sim.sim_get_conn_calls(), 0)
        self.assertEqual(self.sim.sim_wifim_cleanup(0), 0)
        self.assertEqual(self.sim.sim_get_rel_calls(), 0)
        self.assertEqual(self.sim.sim_get_deinit_calls(), 0)

        # If standby sync fails (rc != 0), tears down, resets session_ts, and requests 1 cold retry
        self.assertEqual(self.sim.sim_wifim_req(0x1A), 0)
        self.assertEqual(self.sim.sim_wifim_cleanup(10), 1)
        self.assertEqual(self.sim.sim_get_rel_calls(), 1)
        self.assertEqual(self.sim.sim_get_deinit_calls(), 1)
        self.assertEqual(self.sim.sim_get_session_ts(), 0)
        self.assertEqual(self.sim.sim_get_saved_sync_flags(), 0x1A)

        # In bed (fast_in_bed=1): tears down Wi-Fi after sync and blanks mic during burst + tail
        self.sim.host_reset()
        self.sim.sim_set_wifim_state(1)
        self.assertEqual(self.sim.sim_mic(100, 120), 120)
        self.assertEqual(self.sim.sim_mic(100, 120), 120)
        self.assertEqual(self.sim.sim_get_rms_sum(), 200)
        self.assertEqual(self.sim.sim_get_rms_cnt(), 2)

        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        self.sim.sim_set_wifim_state(4)
        self.assertEqual(self.sim.sim_mic(50000, 28000), 120)
        self.assertEqual(self.sim.sim_get_rms_sum(), 200)
        self.assertEqual(self.sim.sim_get_rms_cnt(), 2)
        self.assertEqual(self.sim.sim_get_mic_calls(), 2)

        # Minute rollover during wifi_busy must stay zeroed and safe
        self.sim.sim_reset_mic_window()
        self.assertEqual(self.sim.sim_mic(50000, 29000), 120)
        self.assertEqual(self.sim.sim_get_rms_sum(), 0)
        self.assertEqual(self.sim.sim_get_rms_cnt(), 1)

        # Cleanup when fast_in_bed=1 powers Wi-Fi down cleanly
        self.assertEqual(self.sim.sim_wifim_cleanup(0), 0)
        self.assertEqual(self.sim.sim_get_wifim_state(), 1)

        # BLE prestart tears down Wi-Fi if active
        self.sim.sim_set_wifim_state(4)
        self.sim.sim_ble_prestart(4)
        self.assertEqual(self.sim.sim_get_wifim_state(), 1)
        self.assertEqual(self.sim.sim_get_led_calls(), 1)

        # Remote commands pending_cmd=1 (reboot -> rc=2) and 2 (ble -> rc=3) tear down Wi-Fi & clear cmd
        self.sim.host_reset()
        self.sim.sim_set_wifim_state(4)
        self.assertEqual(self.sim.sim_wifim_req(0x1D), 0)
        self.sim.sim_set_pending_cmd(1)
        self.assertEqual(self.sim.sim_wifim_cleanup(0), 2)
        self.assertEqual(self.sim.sim_get_pending_cmd(), 0)
        self.assertEqual(self.sim.sim_get_wifim_state(), 1)

        self.sim.sim_set_wifim_state(4)
        self.assertEqual(self.sim.sim_wifim_req(0x1D), 0)
        self.sim.sim_set_pending_cmd(2)
        self.assertEqual(self.sim.sim_wifim_cleanup(0), 3)
        self.assertEqual(self.sim.sim_get_pending_cmd(), 0)
        self.assertEqual(self.sim.sim_get_wifim_state(), 1)

    def test_05_arm_unicorn_hooks_and_abi(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")
        # 1. Verify highfreqsync returns 120s (0x78) in ARM Unicorn when DB key 0x18e == 1
        am = AppMachine(self.image)
        am.stub_return(
            0x5308E,
            lambda uc: (uc.mem_write(uc.reg_read(UC_ARM_REG_R1), b"\x01") or 0),
        )
        am.uc.reg_write(UC_ARM_REG_SP, STACK)
        am.uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        am.uc.emu_start(0x4D2C2 | 1, STOP, count=10000)
        self.assertEqual(am.uc.reg_read(UC_ARM_REG_R0), 120)
        self.assertEqual(am.uc.reg_read(UC_ARM_REG_SP), STACK)

        # 2. Verify 0x44E02 presence_step_wrapper preserves 5th stack arg fp and flows to 0x0A456
        am2 = AppMachine(self.image)
        ctx = 0x1FFF8000
        seen = {}

        def _stock_step_factory():
            calls = [0]

            def _stock_step(uc):
                calls[0] += 1
                is_tick = 1 if calls[0] in (250, 500) else 0
                r0 = uc.reg_read(UC_ARM_REG_R0)
                r1 = uc.reg_read(UC_ARM_REG_R1)
                sp = uc.reg_read(UC_ARM_REG_SP)
                fp = struct.unpack("<I", uc.mem_read(sp, 4))[0]
                seen["step"] = (r0, r1, fp)
                uc.mem_write(ctx, struct.pack("<I", 20000))
                uc.mem_write(ctx + 0x0C, struct.pack("<i", 0))
                uc.mem_write(ctx + 0x2B4, struct.pack("<i", 4000))
                uc.mem_write(ctx + 0x2B8, struct.pack("<i", 5000))
                uc.mem_write(ctx + 0x2C8, struct.pack("<i", 3000))
                uc.mem_write(ctx + 0x2E8, struct.pack("<i", 250))
                uc.mem_write(ctx + 0x304, struct.pack("<h", 1))
                uc.mem_write(ctx + 0x306, struct.pack("<h", 720 if is_tick else 0))
                uc.mem_write(ctx + 0x30C, struct.pack("<i", 0))
                return is_tick

            return _stock_step

        am2.stub_return(0x458CC, _stock_step_factory())
        am2.stub_return(0x5308E, lambda uc: (uc.mem_write(uc.reg_read(UC_ARM_REG_R1), b"\x01") or 0))
        # Ensure yow_presence_hook clears 0x1fff5c68..+0x40 cleanly and confirms at sample 500 (not 250)
        am2.uc.mem_write(STACK, struct.pack("<I", 0xCAFEBABE))
        am2.uc.reg_write(UC_ARM_REG_SP, STACK)
        am2.uc.reg_write(UC_ARM_REG_R0, ctx)
        am2.uc.reg_write(UC_ARM_REG_R1, 4700)
        am2.uc.reg_write(UC_ARM_REG_R2, 0x22)
        am2.uc.reg_write(UC_ARM_REG_R3, 0x33)
        am2.uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        for sample_idx in range(1, 501):
            am2.uc.reg_write(UC_ARM_REG_R0, ctx)
            am2.uc.reg_write(UC_ARM_REG_R1, 4700)
            am2.uc.reg_write(UC_ARM_REG_LR, STOP | 1)
            am2.uc.mem_write(STACK, struct.pack("<I", 0xCAFEBABE))
            am2.call_at_hook(C.PRESENCE_STEP_HOOK_VA)
            self.assertEqual(am2.uc.reg_read(UC_ARM_REG_SP), STACK)
            if sample_idx == 250:
                am2.uc.reg_write(UC_ARM_REG_R0, 0x1FFF8800)
                am2.call_at_hook(C.PRESENCE_GET_HOOK_VA)
                self.assertEqual(am2.uc.reg_read(UC_ARM_REG_R0), 0)
        self.assertEqual(seen["step"], (ctx, 4700, 0xCAFEBABE))

        am2.uc.reg_write(UC_ARM_REG_R0, 0x1FFF8800)
        am2.call_at_hook(C.PRESENCE_GET_HOOK_VA)
        self.assertEqual(am2.uc.reg_read(UC_ARM_REG_R0), 1)

        # 3. Verify WIFIM retry wrapper restores r4=2, r6=0x1D, r8=0x1fff3754, r3=0 and branches to 0x1A4E6
        am3 = AppMachine(self.image)
        am3.uc.mem_write(0x1FFF4694, b"\x04")
        am3.uc.mem_write(0x1FFF374C, struct.pack("<I", 9999))
        am3.stub_return(0x2C75C, lambda _uc: 0)
        am3.stub_return(0x2BECC, lambda _uc: 0)
        am3.uc.reg_write(UC_ARM_REG_SP, STACK)
        am3.uc.reg_write(UC_ARM_REG_R6, 0x1D)
        am3.call_at_hook(C.WIFIM_REQ_HOOK_VA)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R0), 0)

        am3.stop_addrs = {C.CM_COLD_RETRY_VA}
        am3.uc.reg_write(UC_ARM_REG_R4, 10)
        am3.uc.reg_write(UC_ARM_REG_R5, 1)
        am3.uc.reg_write(UC_ARM_REG_R6, 0)
        am3.uc.reg_write(UC_ARM_REG_R8, 0)
        am3.uc.reg_write(UC_ARM_REG_PC, C.WIFIM_CLEANUP_HOOK_VA | 1)
        am3.uc.emu_start(C.WIFIM_CLEANUP_HOOK_VA | 1, C.CM_COLD_RETRY_VA, count=10000)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_PC), C.CM_COLD_RETRY_VA)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R4), 2)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R6), 0x1D)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R8), 0x1FFF3754)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R3), 0)
        self.assertEqual(struct.unpack("<I", am3.uc.mem_read(0x1FFF374C, 4))[0], 0)

        # 4. Verify wifim_cleanup_wrapper handles pending_cmd=1 (r5=1 return) & 2 (jump 0x1A5A4)
        am3.uc.mem_write(0x1FFF5C68 + 35, b"\x01")
        am3.uc.reg_write(UC_ARM_REG_SP, STACK)
        am3.uc.reg_write(UC_ARM_REG_R4, 0)
        am3.uc.reg_write(UC_ARM_REG_R5, 0)
        am3.stop_addrs = {0x1A688}
        am3.uc.emu_start(C.WIFIM_CLEANUP_HOOK_VA | 1, 0x1A688, count=10000)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_PC), 0x1A688)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R5), 1)
        self.assertEqual(am3.uc.mem_read(0x1FFF5C68 + 35, 1), b"\x00")

        am3.uc.mem_write(0x1FFF5C68 + 35, b"\x02")
        am3.uc.reg_write(UC_ARM_REG_SP, STACK)
        am3.uc.reg_write(UC_ARM_REG_R4, 0)
        am3.uc.reg_write(UC_ARM_REG_R8, 0)
        am3.stop_addrs = {C.CM_BLE_START_VA}
        am3.uc.emu_start(C.WIFIM_CLEANUP_HOOK_VA | 1, C.CM_BLE_START_VA, count=10000)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_PC), C.CM_BLE_START_VA)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R8), 0x1FFF3754)
        self.assertEqual(am3.uc.mem_read(0x1FFF5C68 + 35, 1), b"\x00")

        # 5. Verify v100_http_read_parse sets pending_cmd on HTTP/ responses and ignores non-HTTP binary chunks
        for resp_bytes, exp_val in (
            (b"HTTP/1.1 200 OK\r\nX-Yow-Cmd: reboot\r\n\r\n{}", 1),
            (b"HTTP/1.1 200 OK\r\nX-Yow-Cmd: ble\r\n\r\n{}", 2),
            (b"WSM2\x00\x00\r\nX-Yow-Cmd: reboot\r\n\r\n{}", 0),
        ):
            am4 = AppMachine(self.image)
            u4 = am4.uc
            u4.mem_write(0x1FFF5C68, struct.pack("<I", 0x31303159))
            u4.mem_write(0x1FFF5C68 + 35, b"\x00")
            u4.mem_write(0x20003000, struct.pack("<I", 0x20003100))
            parsed_calls = []

            def _ret4(v):
                u4.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
                u4.reg_write(UC_ARM_REG_PC, u4.reg_read(UC_ARM_REG_LR))

            am4.stubs = {
                C.MALLOC & ~1: lambda _u: _ret4(0x20004000),
                C.FREE & ~1: lambda _u: _ret4(0),
                C.TLS_READ & ~1: lambda u, rb=resp_bytes: (u.mem_write(u.reg_read(UC_ARM_REG_R0), rb) or _ret4(len(rb))),
                C.HTTP_PARSE & ~1: lambda u: (parsed_calls.append(u.reg_read(UC_ARM_REG_R3)) or _ret4(0)),
            }
            u4.reg_write(UC_ARM_REG_SP, STACK)
            u4.reg_write(UC_ARM_REG_LR, STOP | 1)
            u4.reg_write(UC_ARM_REG_R0, 0x20003000)
            am4.stop_addrs = {STOP}
            u4.emu_start(self.meta["helper_va"] | 1, STOP, count=20000)
            self.assertEqual(u4.reg_read(UC_ARM_REG_R0), len(resp_bytes))
            self.assertEqual(parsed_calls, [len(resp_bytes)])
            self.assertEqual(u4.mem_read(0x1FFF5C68 + 35, 1), bytes([exp_val]))

    def test_06_v100_owner_tls_and_ota_preserved(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")
        # Verify v100 TLS 1.3 patches, native Wi-Fi OTA enabled, WPP 0x170 dispatch, and URL hook all work
        self.assertEqual(
            self.image[C.app_offset(C.OTA_HANDOFF_BL_VA) : C.app_offset(C.OTA_HANDOFF_BL_VA) + 4],
            bytes.fromhex("00f022fa"),
        )
        self.assertEqual(
            self.image[C.app_offset(C.OTA_DRIVER_VA) : C.app_offset(C.OTA_DRIVER_VA) + 2],
            bytes.fromhex("124b"),
        )
        self.assertEqual(
            self.image[C.app_offset(0x3218C) : C.app_offset(0x3218C) + 2],
            bytes.fromhex("00bf"),
        )
        self.assertEqual(
            self.image[C.app_offset(0x1A976) : C.app_offset(0x1A976) + 2],
            bytes.fromhex("00bf"),
        )
        self.assertEqual(
            self.image[C.app_offset(0x46D88) : C.app_offset(0x46D88) + 4],
            bytes.fromhex("41f21609"),
        )
        self.assertEqual(
            self.image[C.app_offset(0x167E0) : C.app_offset(0x167E0) + 4],
            bytes.fromhex("00207047"),
        )
        # Dispatched WPP 0x170 GET returns stock v101 status cleanly
        am = AppMachine(self.image)
        uc = am.uc
        dblib = {
            0x1F0: struct.pack("<IBB", 0x31574F59, 1, 15) + b"192.0.2.10:8445" + b"\x00" * 51,
            2: b"192.0.2.10:8445" + b"\x00" * 49,
        }
        uc.mem_write(0x20001000, bytes.fromhex("017000020100"))
        uc.mem_write(0x20001200, b"\x00" * 64)
        uc.mem_write(C.WPP_STATE_ADDR, b"\x02")
        replies = []

        def _ret(v):
            uc.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

        am.stubs = {
            C.DB_GET & ~1: lambda u: (
                _ret(1)
                if dblib.get(u.reg_read(UC_ARM_REG_R0)) is None
                else (u.mem_write(u.reg_read(UC_ARM_REG_R1), dblib[u.reg_read(UC_ARM_REG_R0)][:u.reg_read(UC_ARM_REG_R2)]) or _ret(0))
            ),
            C.SETUP_ACTIVE & ~1: lambda _u: _ret(0),
            C.REPLY_INIT & ~1: lambda u: (
                u.mem_write(u.reg_read(UC_ARM_REG_R0), bytes(C.REPLY_LEN_OFFSET) + struct.pack("<H", 5))
                or _ret(u.reg_read(UC_ARM_REG_R0))
            ),
            C.WPP_CONTEXT & ~1: lambda _u: _ret(0x20000200),
            C.WPP_REPLY & ~1: lambda u: (
                replies.append(
                    bytes(
                        u.mem_read(
                            u.reg_read(UC_ARM_REG_R2) + 5,
                            struct.unpack("<H", u.mem_read(u.reg_read(UC_ARM_REG_R2) + C.REPLY_LEN_OFFSET, 2))[0] - 5,
                        )
                    )
                )
                or _ret(0)
            ),
        }
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.reg_write(UC_ARM_REG_R0, 0x170)
        uc.reg_write(UC_ARM_REG_R1, 0x20001000)
        uc.reg_write(UC_ARM_REG_R2, 6)
        am.stop_addrs = {STOP}
        uc.emu_start(C.DISPATCH | 1, STOP, count=200000)
        self.assertEqual(uc.reg_read(UC_ARM_REG_R0), 0)
        self.assertEqual(len(replies), 1)
        self.assertIn(b"192.0.2.10:8445", replies[0])

        # URL wrapper resolves stored host
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.reg_write(UC_ARM_REG_R0, 0x20001200)
        uc.reg_write(UC_ARM_REG_R1, 64)
        uc.emu_start(self.meta["url_va"] | 1, STOP, count=200000)
        self.assertEqual(uc.reg_read(UC_ARM_REG_R0), 1)
        self.assertTrue(bytes(uc.mem_read(0x20001200, 15)) == b"192.0.2.10:8445")

        # BLE SMP gate accepts pairing in all modes (movs r0, #0; bx lr)
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.reg_write(UC_ARM_REG_R0, 0xDEADBEEF)
        am.stop_addrs = {STOP}
        uc.emu_start(0x167E0 | 1, STOP, count=100)
        self.assertEqual(uc.reg_read(UC_ARM_REG_R0), 0)
        self.assertEqual(uc.reg_read(UC_ARM_REG_SP), STACK)

    def test_07_onboarding_wpp_0134_and_0113(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")

        # 1. Verify WPP 0x0134 (WPP_CMD_ACCOUNT_SECRET_SET @ 0x10944) stores user_id + kl_secret in NVRAM
        am = AppMachine(self.image)
        uc = am.uc
        db_writes = []
        acct_writes = []
        wpp_replies = []

        def _ret(v):
            uc.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

        def _db_set(u):
            key = u.reg_read(UC_ARM_REG_R0)
            buf = bytes(u.mem_read(u.reg_read(UC_ARM_REG_R1), u.reg_read(UC_ARM_REG_R2)))
            db_writes.append((key, buf))
            return _ret(0)

        def _acct_save(u):
            ptr = u.reg_read(UC_ARM_REG_R0)
            uid = struct.unpack("<I", u.mem_read(ptr, 4))[0]
            kl = bytes(u.mem_read(ptr + 4, 33))
            acct_writes.append((uid, kl))
            return _ret(0)

        am.stubs = {
            C.DB_GET & ~1: lambda _u: _ret(-1),
            C.DB_SET & ~1: _db_set,
            0x4E96E: _acct_save,
            0x56460: lambda u: (
                wpp_replies.append((u.reg_read(UC_ARM_REG_R0), u.reg_read(UC_ARM_REG_R1), u.reg_read(UC_ARM_REG_R2), u.reg_read(UC_ARM_REG_R3)))
                or _ret(0)
            ),
        }
        kl_bytes = b"a1b2c3d4" * 4
        tlv_0135 = struct.pack(">HHIB", 0x0135, 5 + len(kl_bytes), 5484030, len(kl_bytes)) + kl_bytes
        tlv_0136 = struct.pack(">HHB", 0x0136, 1 + len(kl_bytes), len(kl_bytes)) + kl_bytes
        payload_0134 = tlv_0135 + tlv_0136
        uc.mem_write(0x20001000, payload_0134)
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.reg_write(UC_ARM_REG_R0, 0x20001000)
        uc.reg_write(UC_ARM_REG_R1, len(payload_0134))
        am.stop_addrs = {STOP}
        uc.emu_start(0x10944 | 1, STOP, count=200000)
        self.assertEqual(uc.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(acct_writes, [(5484030, kl_bytes + b"\x00")])
        self.assertIn((0x79, kl_bytes + b"\x00\x00"), db_writes)
        self.assertEqual(len(wpp_replies), 1)
        self.assertEqual(wpp_replies[0][1], 0x0134)

        # 2. Verify WPP 0x0113 (WPP_CMD_SETUP_OK @ 0x2ddd8) clears factory mode key 0xA2=0 and replies 0x0113
        am2 = AppMachine(self.image)
        u2 = am2.uc
        db_writes2 = []
        replies2 = []

        def _ret2(v):
            u2.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            u2.reg_write(UC_ARM_REG_PC, u2.reg_read(UC_ARM_REG_LR))

        am2.stubs = {
            0x55E38: lambda _u: _ret2(1),
            0x32814: lambda _u: _ret2(0),
            0x28620: lambda _u: _ret2(0),
            0x535A4: lambda _u: _ret2(0),
            0x5357A: lambda _u: _ret2(0),
            C.DB_SET & ~1: lambda u: (
                db_writes2.append((u.reg_read(UC_ARM_REG_R0), bytes(u.mem_read(u.reg_read(UC_ARM_REG_R1), u.reg_read(UC_ARM_REG_R2)))))
                or _ret2(0)
            ),
            0x2DBAC: lambda u: (
                replies2.append((u.reg_read(UC_ARM_REG_R0), u.reg_read(UC_ARM_REG_R2)))
                or _ret2(0)
            ),
        }
        u2.reg_write(UC_ARM_REG_SP, STACK)
        u2.reg_write(UC_ARM_REG_LR, STOP | 1)
        u2.reg_write(UC_ARM_REG_R0, 0x20002000)
        am2.stop_addrs = {STOP}
        u2.emu_start(0x2DDD8 | 1, STOP, count=200000)
        self.assertEqual(u2.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(db_writes2, [(0xA2, b"\x00")])
        self.assertEqual(replies2, [(0x20002000, 0x0113)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
