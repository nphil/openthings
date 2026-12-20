"""Authenticated SipHash-2-4 UDP protocol codec and placement physics helpers."""

from __future__ import annotations

import hashlib
import hmac
import struct
from statistics import median
from typing import Any

from .const import normalize_mac

CTRL_MAGIC = b"OTL1"
TELEM_MAGIC = b"OTT1"
CTRL_FMT = "<4sBBBBIHHBBH8s"
TELEM_FMT = "<4sBBBBIIiiiiiiihHHHIQ"

OP_START = 1
OP_STOP = 2
OP_CAPTURE_BASELINE = 3
OP_SET_CALIB = 4
OP_RESET_CALIB = 5
OP_BLE_WAKE = 6  # firmware >= 112: start the Bluetooth window now (ignored while in bed)
OP_CHECKIN = 7  # firmware >= 116: request a sync without switching to Bluetooth

_MASK64 = 0xFFFFFFFFFFFFFFFF


def _rotl64(x: int, bits: int) -> int:
    return ((x << bits) | (x >> (64 - bits))) & _MASK64


def _sipround(v0: int, v1: int, v2: int, v3: int) -> tuple[int, int, int, int]:
    v0 = (v0 + v1) & _MASK64
    v1 = _rotl64(v1, 13) ^ v0
    v0 = _rotl64(v0, 32)
    v2 = (v2 + v3) & _MASK64
    v3 = _rotl64(v3, 16) ^ v2
    v0 = (v0 + v3) & _MASK64
    v3 = _rotl64(v3, 21) ^ v0
    v2 = (v2 + v1) & _MASK64
    v1 = _rotl64(v1, 17) ^ v2
    v2 = _rotl64(v2, 32)
    return v0, v1, v2, v3


def siphash24(key: bytes, data: bytes) -> int:
    """Compute standard 64-bit SipHash-2-4 matching WSM02 v104 firmware."""
    if len(key) != 16:
        raise ValueError("SipHash-2-4 requires a 16-byte key")
    k0, k1 = struct.unpack("<QQ", key)
    v0 = 0x736F6D6570736575 ^ k0
    v1 = 0x646F72616E646F6D ^ k1
    v2 = 0x6C7967656E657261 ^ k0
    v3 = 0x7465646279746573 ^ k1

    n_blocks = len(data) // 8
    for idx in range(n_blocks):
        m = struct.unpack_from("<Q", data, idx * 8)[0]
        v3 ^= m
        v0, v1, v2, v3 = _sipround(v0, v1, v2, v3)
        v0, v1, v2, v3 = _sipround(v0, v1, v2, v3)
        v0 ^= m

    b = (len(data) & 0xFF) << 56
    for i, byte in enumerate(data[n_blocks * 8 :]):
        b |= byte << (8 * i)
    v3 ^= b
    v0, v1, v2, v3 = _sipround(v0, v1, v2, v3)
    v0, v1, v2, v3 = _sipround(v0, v1, v2, v3)
    v0 ^= b
    v2 ^= 0xFF
    for _ in range(4):
        v0, v1, v2, v3 = _sipround(v0, v1, v2, v3)
    return (v0 ^ v1 ^ v2 ^ v3) & _MASK64


def derive_live_key(mac: str, secret: str) -> bytes:
    """Derive 16-byte live calibration key bound to device MAC and secret."""
    sec = str(secret or "").strip()
    norm = normalize_mac(mac)
    if not sec or not norm:
        return b""
    digest = hashlib.sha256(f"ot-live:{norm}:{sec}".encode("utf-8")).digest()
    return digest[:16]


def admin_key(mac: str, secret: str) -> bytes:
    """The 16-byte admin key of a mat (firmware 115 and newer), checked by the mat itself.

    ``sha256("ot-adm1:" + mac + ":" + secret)[:16]`` with the MAC in lowercase colon form and the
    secret stripped, a different label than the live key so one never proves the other. The mat
    builds the same value from its own MAC and device secret in flash (`admin_v112.h`), so it
    does not depend on any key the hub sent it. It signs the Bluetooth-key and Wi-Fi change
    proofs and the mat's reports.
    """
    sec = str(secret or "").strip()
    norm = normalize_mac(mac)
    if not sec or not norm:
        return b""
    return hashlib.sha256(f"ot-adm1:{norm}:{sec}".encode("utf-8")).digest()[:16]


def rekey_proof(live_key: bytes, ts: int, kl_secret: str) -> str:
    """The `X-Yow-Kl` header value (56 hex characters) that tells a mat to take a new Bluetooth key.

    `ts` (u32 LE) + the 16 key bytes + SipHash-2-4 (u64 LE) over ``b"RKY1" + ts + key`` under the
    mat's live key. The mat checks the proof, the clock (+-900 s) and that `ts` is newer than the
    last one it took.
    """
    key = bytes.fromhex(kl_secret)
    if len(key) != 16:
        raise ValueError("a Bluetooth key is 32 hex characters")
    stamp = struct.pack("<I", ts & 0xFFFFFFFF)
    tag = siphash24(live_key, b"RKY1" + stamp + key)
    return (stamp + key + struct.pack("<Q", tag)).hex()


def encode_control_packet(
    key: bytes,
    *,
    op: int,
    seq: int,
    rate_hz: int = 5,
    ttl_s: int = 12,
    flags: int = 0,
    dp_enter_min: int = 0,
    p_forest_enter: int = 0,
    exit_empty_ticks: int = 0,
    calib_flags: int = 0,
    reply_port: int = 0,
) -> bytes:
    """Encode signed 36-byte OTL1 control packet for WSM02 v104."""
    header = struct.pack(
        CTRL_FMT,
        CTRL_MAGIC,
        max(1, min(255, int(op))),
        max(1, min(10, int(rate_hz))),
        max(1, min(30, int(ttl_s))),
        int(flags) & 0xFF,
        int(seq) & 0xFFFFFFFF,
        max(0, min(65535, int(dp_enter_min))),
        max(0, min(65535, int(p_forest_enter))),
        max(0, min(255, int(exit_empty_ticks))),
        int(calib_flags) & 0xFF,
        max(0, min(65535, int(reply_port))),
        b"\x00" * 8,
    )
    tag = siphash24(key, header)
    return header + struct.pack("<Q", tag)


def decode_telemetry_packet(payload: bytes, key: bytes) -> dict[str, Any] | None:
    """Verify SipHash-2-4 tag and decode 64-byte OTT1 telemetry frame."""
    if len(payload) < 64 or len(key) != 16 or payload[:4] != TELEM_MAGIC:
        return None
    fields = struct.unpack_from(TELEM_FMT, payload, 0)
    expected_tag = siphash24(key, payload[:56])
    got_tag_bytes = payload[56:64]
    exp_tag_bytes = struct.pack("<Q", expected_tag)
    if not hmac.compare_digest(got_tag_bytes, exp_tag_bytes):
        return None

    (
        _magic,
        version,
        flags,
        calib_rev,
        exit_empty_ticks,
        tx_seq,
        uptime_ms,
        press_mmhg100,
        p_dc,
        base_p,
        delta_p,
        bcg_amp,
        hr2,
        dp_norm,
        p_forest,
        mic_rms,
        dp_enter_min,
        p_forest_enter,
        echo_seq,
        _tag,
    ) = fields

    return {
        "version": int(version),
        "in_bed": bool(flags & 0x01),
        "stock_in_bed": bool(flags & 0x02),
        "baseline_ready": bool(flags & 0x04),
        "cal_enabled": bool(flags & 0x08),
        "nv_dirty": bool(flags & 0x10),
        "cal_anchor_active": bool(flags & 0x20),
        "live_active": bool(flags & 0x40),
        "ble_window_queued": bool(flags & 0x80),
        "calib_rev": int(calib_rev),
        "exit_empty_ticks": int(exit_empty_ticks),
        "tx_seq": int(tx_seq),
        "uptime_ms": int(uptime_ms),
        "press_mmhg100": int(press_mmhg100),
        "press_mmhg": round(press_mmhg100 / 100.0, 2),
        "p_dc": int(p_dc),
        "base_p": int(base_p),
        "base_mmhg": round(base_p / 100.0, 2) if base_p > 0 else None,
        "delta_p": int(delta_p),
        "delta_mmhg": round(delta_p / 100.0, 2),
        "bcg_amp": int(bcg_amp),
        "hr2": int(hr2),
        "dp_norm": int(dp_norm),
        "p_forest": int(p_forest),
        "ml_pct": max(0, min(100, round(max(0, p_forest) / 10.24))),
        "mic_rms": int(mic_rms),
        "dp_enter_min": int(dp_enter_min),
        "dp_enter_min_mmhg": round(dp_enter_min / 100.0, 1) if dp_enter_min > 0 else None,
        "p_forest_enter": int(p_forest_enter),
        "echo_seq": int(echo_seq),
    }


# A recording that caught fewer live frames than this says nothing about the spot.
MIN_SPOT_SAMPLES = 5


def compute_spot_recommendation(
    empty_mmhg: float | None,
    occ_samples: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute material/Z-height-agnostic placement score and calibrated thresholds."""
    if len(occ_samples) < MIN_SPOT_SAMPLES:
        raise ValueError(
            f"At least {MIN_SPOT_SAMPLES} live samples are needed to score a spot "
            f"(got {len(occ_samples)})"
        )

    occ_press = [float(s["press_mmhg"]) for s in occ_samples if s.get("press_mmhg") is not None]
    if not occ_press:
        raise ValueError("Occupied samples are missing press_mmhg")
    occ_med = float(median(occ_press))

    if empty_mmhg is not None:
        delta_med = max(0.0, occ_med - float(empty_mmhg))
    else:
        deltas = [float(s["delta_mmhg"]) for s in occ_samples if s.get("delta_mmhg") is not None]
        delta_med = max(0.0, float(median(deltas))) if deltas else 0.0

    bcgs = sorted(max(0.0, float(s.get("bcg_amp") or 0.0)) for s in occ_samples)
    bcg_p75 = bcgs[min(len(bcgs) - 1, int(0.75 * len(bcgs)))]
    mls = [max(0.0, min(100.0, float(s.get("ml_pct") or 0.0))) for s in occ_samples]
    ml_peak = max(mls) if mls else 0.0

    # Headroom: only penalize near sensor saturation (> 85 mmHg), never low empty preload.
    if occ_med <= 85.0:
        headroom_pts = 25.0
    elif occ_med <= 100.0:
        headroom_pts = max(5.0, 25.0 - (occ_med - 85.0) * 1.25)
    else:
        headroom_pts = max(0.0, 5.0 - (occ_med - 100.0) * 0.5)

    # Dynamic weight contrast across sleeper's mattress + Z-height stack.
    if delta_med >= 10.0:
        contrast_pts = 35.0
    elif delta_med >= 4.0:
        contrast_pts = 26.0 + (delta_med - 4.0) * (9.0 / 6.0)
    elif delta_med >= 2.0:
        contrast_pts = 16.0 + (delta_med - 2.0) * 5.0
    else:
        contrast_pts = max(0.0, delta_med * 8.0)

    # Cardiorespiratory BCG coupling through the mattress stack.
    if bcg_p75 >= 220.0:
        bcg_pts = 25.0
    elif bcg_p75 >= 140.0:
        bcg_pts = 18.0 + (bcg_p75 - 140.0) * (7.0 / 80.0)
    elif bcg_p75 >= 80.0:
        bcg_pts = 10.0 + (bcg_p75 - 80.0) * (8.0 / 60.0)
    else:
        bcg_pts = max(0.0, bcg_p75 * (10.0 / 80.0))

    ml_pts = 15.0 * min(1.0, ml_peak / 75.0)
    score = max(0, min(100, round(headroom_pts + contrast_pts + bcg_pts + ml_pts)))

    rec_dp = round(max(1.5, min(7.0, 0.35 * delta_med)), 1)
    if delta_med < 2.2:
        rec_pf = 520
        profile_label = "Plush / Deep Attenuation"
    elif delta_med < 8.0:
        rec_pf = 580
        profile_label = "Balanced Coupling"
    elif delta_med < 18.0:
        rec_pf = 620
        profile_label = "Responsive Layer"
    else:
        rec_pf = 660
        profile_label = "Direct / High Contrast"

    if occ_med > 95.0:
        coaching = (
            "Peak pressure is near the sensor ceiling; check for a slat edge, hinge pinch, or tight crease."
        )
    elif delta_med < 2.2 or bcg_p75 < 100.0:
        coaching = (
            "Signal is heavily damped here; center under chest or try moving closer to the top layer for stronger breathing and BCG contrast."
        )
    elif score >= 80:
        coaching = (
            "Strong weight contrast, clean breathing wave, and clear BCG coupling at this depth."
        )
    else:
        coaching = (
            "Readable signal with moderate damping; saved calibration adjusts entry sensitivity to match this spot."
        )

    return {
        "score": score,
        "empty_mmhg": round(float(empty_mmhg), 2) if empty_mmhg is not None else None,
        "occupied_mmhg": round(occ_med, 2),
        "delta_mmhg": round(delta_med, 2),
        "headroom_mmhg": round(max(0.0, 110.0 - occ_med), 1),
        "bcg_p75": round(bcg_p75),
        "ml_peak": round(ml_peak),
        "recommended_dp_enter_min_mmhg": rec_dp,
        "recommended_p_forest_enter": rec_pf,
        "recommended_exit_empty_ticks": 15,
        "profile_label": profile_label,
        "coaching": coaching,
    }
