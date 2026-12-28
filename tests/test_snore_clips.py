"""Tests for the opt-in snoring audio clips (parse, decode, store, hub gates, access)."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import json
import logging
import math
import os
import struct
import sys
import time
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings.debug_streams import SECTION_HEADERS
from custom_components.openthings.snore_clips import (
    MAGIC,
    MAX_BODY_BYTES,
    ClipError,
    SnoreClipStore,
    parse_clip,
    wav_bytes,
)
from custom_components.openthings.storage import DebugStreamStore

MAC_A = "aa:bb:cc:dd:ee:66"  # firmware 109
MAC_B = "aa:bb:cc:dd:ee:67"  # firmware 105

RATE = 4076
SPB = 1200

needs_hub = pytest.mark.skipif(
    importlib.util.find_spec("aiohttp") is None, reason="hub tests need aiohttp"
)

# Standard IMA ADPCM tables (https://wiki.multimedia.cx/index.php/IMA_ADPCM), typed in
# here on purpose so a typo in the module cannot hide behind a matching typo in the test.
STEPS = [
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
    5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
]
INDEX_ADJ = [-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8]


def encode_ima(samples: list[int], spb: int = SPB) -> bytes:
    """Reference encoder: blocks of int16 predictor, u8 index, u8 zero, packed nibbles."""
    pred, index = 0, 0
    out = bytearray()
    for start in range(0, len(samples) - spb + 1, spb):
        out += struct.pack("<hBB", pred, index, 0)
        nibbles = []
        for s in samples[start : start + spb]:
            step = STEPS[index]
            diff = s - pred
            nib = 0
            if diff < 0:
                nib = 8
                diff = -diff
            if diff >= step:
                nib |= 4
                diff -= step
            if diff >= step >> 1:
                nib |= 2
                diff -= step >> 1
            if diff >= step >> 2:
                nib |= 1
            # Track the decoder's state exactly.
            d = step >> 3
            if nib & 4:
                d += step
            if nib & 2:
                d += step >> 1
            if nib & 1:
                d += step >> 2
            pred = max(-32768, min(32767, pred - d if nib & 8 else pred + d))
            index = max(0, min(88, index + INDEX_ADJ[nib]))
            nibbles.append(nib)
        for lo, hi in zip(nibbles[0::2], nibbles[1::2]):
            out.append(lo | (hi << 4))
    return bytes(out)


def tone(n: int, amp: int = 6000, hz: float = 220.0) -> list[int]:
    return [
        round(amp * math.sin(2 * math.pi * hz * i / RATE) * (0.6 + 0.4 * math.sin(i / 900)))
        for i in range(n)
    ]


def make_body(
    start: int,
    blocks: int = 56,
    *,
    aborted: bool = False,
    version: int = 1,
    codec: int = 1,
    magic: bytes = MAGIC,
    rate: int = RATE,
    spb: int = SPB,
    samples: list[int] | None = None,
) -> bytes:
    pcm = samples if samples is not None else tone(blocks * spb)
    header = magic + bytes([version, codec, 8, 1 if aborted else 0])
    header += struct.pack("<HHI", rate, spb, start)
    return header + encode_ima(pcm, spb)


def snr_db(ref: list[int], got: list[int]) -> float:
    sig = sum(x * x for x in ref)
    err = sum((a - b) ** 2 for a, b in zip(ref, got)) or 1
    return 10 * math.log10(sig / err)


# ---------------------------------------------------------------------------
# Pure parse / decode / WAV
# ---------------------------------------------------------------------------


def test_round_trip_tone_and_wav_header() -> None:
    pcm = tone(56 * SPB)
    body = make_body(1_800_000_000, samples=pcm)
    assert len(body) == 16 + 56 * (4 + SPB // 2) and len(body) < 40 * 1024
    clip = parse_clip(body)
    assert clip.start_epoch == 1_800_000_000
    assert clip.sample_rate == RATE and clip.shift == 8 and clip.aborted is False
    assert len(clip.samples) == 56 * SPB
    assert clip.duration_s == 16.5
    assert snr_db(pcm, clip.samples) > 25

    wav = wav_bytes(clip.samples, clip.sample_rate)
    assert wav[:4] == b"RIFF" and wav[8:16] == b"WAVEfmt "
    assert struct.unpack_from("<I", wav, 4)[0] == len(wav) - 8
    with wave.open(io.BytesIO(wav)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, RATE)
        assert w.getnframes() == 56 * SPB
        assert list(struct.unpack(f"<{w.getnframes()}h", w.readframes(w.getnframes()))) == clip.samples


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b"XSNC" + b[4:],  # wrong magic
        lambda b: b[:4] + bytes([2]) + b[5:],  # unknown version
        lambda b: b[:5] + bytes([2]) + b[6:],  # unknown codec
        lambda b: b[:8] + struct.pack("<H", 999) + b[10:],  # below any rate a mat records at
        lambda b: b[:8] + struct.pack("<H", 16001) + b[10:],  # above it
        lambda b: b[:10] + struct.pack("<H", 70000 & 0xFFFF) + b[12:],  # absurd block size
        lambda b: b[:10] + struct.pack("<H", 1201) + b[12:],  # odd block size
        lambda b: b[:18] + b"\xff" + b[19:],  # step index beyond the table
        lambda b: b[:16],  # header only
        lambda b: b[:10],  # shorter than the header
        lambda b: b"",
        lambda b: b + b"\x00" * MAX_BODY_BYTES,  # oversize
    ],
)
def test_bad_bodies_are_rejected(mutate: Any) -> None:
    body = make_body(1_800_000_000, 3)
    with pytest.raises(ClipError):
        parse_clip(mutate(body))


def test_too_many_blocks_rejected() -> None:
    with pytest.raises(ClipError):
        parse_clip(make_body(1_800_000_000, 65, spb=200))


def test_aborted_short_clip_and_trailing_partial_block() -> None:
    body = make_body(1_800_000_100, 3, aborted=True)
    clip = parse_clip(body)
    assert clip.aborted is True and len(clip.samples) == 3 * SPB
    assert clip.duration_s == round(3 * SPB / RATE, 1)
    # A cut-off upload loses only the incomplete last block.
    cut = parse_clip(body[:-200])
    assert len(cut.samples) == 2 * SPB and cut.aborted is True
    # Less than one whole block is not a clip.
    with pytest.raises(ClipError):
        parse_clip(body[: 16 + 4 + SPB // 2 - 1])


# Two blocks recorded by the firmware 109 emulator (tone input, aborted after block 2) and the
# sha256 of the samples an independent decoder (firmware/wsm02_v107/test_v107.py) makes from them.
FIRMWARE_109_CLIP = bytes.fromhex(
    "59534e4301010801ec0fb0047bf15365110500007077f7ff4f24b8bd194482c9ab313590bd895213b9ad183482db9a40"
    "24a0bc1a5312c9ac203481bc8c4133b8bd196382b9ac302591bc8a5223b9bd184482ca9b4024a0db894313c9ac283482"
    "bc8c3125a8bc094402c9ab383591db8b5213b8bc194402caab403490cc0a4213c8ac183482cb9c4123a0bd095303c99c"
    "283481bc8c4123b0bd196302baac303491cc8a4214b8bc184482ca9b4024a0db094213c9ac283482bc8c3125a8bc0934"
    "04c9ab383591db8b5222b8bc194483ca9c303490cc894213c8ac285301cb9b4124a0bc0a3404b9ad203481cc8a4123b0"
    "bd094402ba9d2034a1db8a4214b8bc184482ca9b4024a0db894313c9ac283482bc8c3125a8bc093404c9ab383591db8b"
    "4214b0bc194402caab312591cc0a4213c8ac183482da9b4133a0ae0a4313d9ab282681cb9a4233b8ae095302c9ab3035"
    "90db8a4223c8ac194482ca9b402490bc8a5313c9bb284581ca9b412498bc1a5303cabb302681db8a4123b8bd185302ca"
    "ab403490cc0a4213c8ac183402db9b311690cb0a5312c9ab283592db8b4124a8bc094402ba9d383491cc8a4223c8ac18"
    "5382ca9b402490bc8a5313b9ae102482cb9b4124a0cc094303c9ac203481cc8a3215a8bc194402caab312591cc0a4213"
    "c8ac183402db9b3135a0bd094313c9ac284481cb8b4114a0bc094402ba9d203491cc8a4223b9ad194482ca9b402490bc"
    "8a5313b9bd283581cb9b4124a0cc094303c99c283481cc8a3215a8bc194402caab404390db0a4213c8ac183402db9b31"
    "35a0bd094313c9ac284481cb8b4114a0bc094402ba9d203491cc8a4223c8ac295382ca9b402490bc8a5313b903094100"
    "bd283581cb9b4124a0cc094303c99c283481cc8a3215a8bc194402caab404390db0a4213c8ac183402db9b3135a0ad0a"
    "4313d9ab283592db8b4124a8bc094402ba9d383491cc8a4223c8cb185382ca9b402490bc8a5313c8ac285381ca9b4124"
    "a0bc1a5303d99b283591db8a4123a8ae194302caab302691bc8a5313c8ac183402db9b4024a0db094213c9ac283492db"
    "9a4124a8bc094402c9ab382691cb8a4223b8ae193402db9b402490bc8a5313b9ad294401cb9b4124a0bc1a5312c9ac20"
    "3481cc8a4123b0bd196382c9aa302591bc0b5223b9bd184401ca9b4024a0db094213c9ac283492db9a4124a8bc094402"
    "c9ab383591bc8b6213b8ad193483daab312690ac8a4323c9bc284481ca9b4124a0bc0a4402b9ad203481cc8a4123b0bd"
    "196382c9aa303491cc8a5222b9bc293582da9b402490bc8a3414c9bb203581db8b4114a0bc093404c9ab383591bc8b52"
    "14a8bc194482d99a3024a1bc0b6312b8ad183482db8b4024a0bc1a5303c9ac203481cc8a4123b0bd195303da9b303491"
    "bd8a5223b9bd183501cbab4134a0cc094213c9ac283482bc8c3125a8bc094402c9ab383591db8b5213b8bc195401ba9c"
    "302590db0a4213c8ac183402bc9c4133a8bd095303c99c283481bc8c4123b0bd193403da9c203491cc0a4123c8ac1853"
    "82ca9b3125a1cc894313c9ac283482bc8c3125a8bc094402c9ab203591db8b5213b8bc194402ca9c303490cc894213c8"
    "ac285301cb9b4124a0bc0a3404b9ad203481cc8a4123b0bd195312daaa303491cc8a4223c8bc184482ca9b402490bc0a"
    "6212b9ac283482cc9a4114a0bc094402c9ab383591db9a42"
)
FIRMWARE_109_SAMPLES_SHA256 = "d44ce8681b38492d622d16cbb558e565d5133dcad695e9cadef84618459537aa"


# The same from the firmware 129 emulator, which records at an eighth of the microphone rate.
FIRMWARE_129_CLIP = bytes.fromhex(
    "59534e4301010501fb03b00481f15365c90800007077ffff4f14c8cb285301cb8b4024a0bc0a3404b99d283481cc8a41"
    "23b0bd195312ca9c2034a1db8a4223c8ac194482ca9b402490bc8a5313b9ae102482db9a4133a8bd1a5303c99c283481"
    "cc8a3215a8bc194402caab312591cc0a4213c8ac183402db9b312698ac0a5312c9bb203592db8b4114a0bc094402ba9d"
    "203491cc8a4223b9ad194482ca9b402490bc8a5313b9ae102482cb9b4124a0cc094303c9ac203481cc8a3215a8bc1944"
    "02caab312591cc0a4213c8ac183402db9b3135a0bd094313c9ac284481cb8b4124a8bc094402ba9d383491cc8a4223b9"
    "ad194482ca9b402490bc8a5313b9bd283581cb9b4124a0cc094303c99c283481cc8a3215a8bc194402caab312591cc0a"
    "4213c8ac183402db9b3135a0bd094313c9ac284481cb8b4114a0bc094402ba9d203491cc8a4223c8ac185382ca9b4043"
    "90bc8a5313b9ae104382db9a4123a0bd1a5303c9ac203481cc8a3215b0bc194402caab404390db0a4213c8ac183402db"
    "9b3125a1ad0a4313c9ac283482cc8b4124a8bc094402c9ab484391bc8a4224a9ad193402cb9c302590bc0a5313c9ac28"
    "3482bc8c3134b0bd095303c99c283481cc8a3215b0bc194402caab404390db0a4213c8ac183402db9b3125a1ad0a4313"
    "c9ac283482cc8b4124a8bc094402c9ab203591bc8b6213b8ad193483daab312690bc894323c9bc282582cb9b4124a0bc"
    "0a4403c9ac203481cc8a4123b0bd193403ea9b303491bd8a4314b8ad183482da9b4024a0db094213baad283482cc9a41"
    "24a8bc094402c9ab383591eb0a4122b8ad193483daab313590cc0a4213c8ac283482bc9c4133a8bd095303c901044400"
    "9c283481bc8c3215b0bc194402caab404390db894213c8cb183402db9b3135a0cc094213baad283482cc9a4124a8bc09"
    "4402c9ab383591eb0a4122b8ad193483daab313590cc0a4213c8ac285301cb9b4124a0bc1a5312c9ac203481cc8a4123"
    "b0bd196382c9aa303491cc8a4214b8bc184482ca9b4024a0db094213c9ac283492db9a4124a8bc094402c9ab383591db"
    "8b5213b8bc194402ca9c303490cc894213c8ac285381ca9b4124a0bc1a5312c9ac203481cc8a4123b0bd195303da9b30"
    "3491cc8a4214b8bc184401ca9b4024a0db094213c9ac283482cc8a3125a8bc093404c9ab383591eb0a3124b8ad193402"
    "daab313590cc0a4213c8ac285301cb9b4124a0bc0a3404b9ad203481cc8a4123a8bd195303da9b303491cc8a4214b8bc"
    "184401ca9b4024a0db094213c9ac283482bc8c3125a8bc094402c9ab383591db8b5222b8bc193502daab313590cc0a42"
    "13c8ac285381ca9b4124a0bc1a5312c99c283481cc8a4123b0bd195312daaa303491cc8a4223c8bc184482ca9b402490"
    "bc8a6312b9ac283482cc9a4124a8bc093404c9ab383591db8b4214a8bc295302ca9c303490cc894213c8ac183402db9b"
    "4133a0be095312c9bb203581db8b4124a8bc094402ba9d2034a1db8a4223c8ac194482ca9b402490bc8a5313b9ae1024"
    "82cb9b4124a0ad1a4313daab203581cc8a3215a8bc194402caab312591cc0a4213c8ac183402db9b311690cb0a5312c9"
    "ab283592db8b4124a8bc094402ba9d2034a1db8a4223c8ac194482ca9b402490bc8a5313b9ae102482cb9b4124a0cc09"
    "4303c9ac203481cc8a3215a8bc194402caab312591cc0a42"
)
FIRMWARE_129_SAMPLES_SHA256 = "a116e9bf222a5800d8f22ccada18b1596c6abca330ec20d02fae29d7a5f3b53b"


@pytest.mark.parametrize(
    ("body", "header", "seconds", "samples_sha256"),
    [
        (FIRMWARE_109_CLIP, (4076, 8, True, 1_700_000_123), 0.6, FIRMWARE_109_SAMPLES_SHA256),
        (FIRMWARE_129_CLIP, (1019, 5, True, 1_700_000_129), 2.4, FIRMWARE_129_SAMPLES_SHA256),
    ],
)
def test_decodes_a_clip_made_by_the_firmware_emulator(
    body: bytes, header: tuple[int, int, bool, int], seconds: float, samples_sha256: str
) -> None:
    clip = parse_clip(body)
    assert (clip.sample_rate, clip.shift, clip.aborted, clip.start_epoch) == header
    assert len(clip.samples) == 2 * SPB and clip.duration_s == seconds
    assert hashlib.sha256(struct.pack(f"<{len(clip.samples)}h", *clip.samples)).hexdigest() == samples_sha256
    with wave.open(io.BytesIO(wav_bytes(clip.samples, clip.sample_rate)), "rb") as w:
        assert w.getframerate() == header[0]


# ---------------------------------------------------------------------------
# Store: files, retention, escapes
# ---------------------------------------------------------------------------

NOW = 1_800_000_000
DAY = 86400


def test_a_sixteen_second_clip_is_stored_as_recorded_and_played_at_a_rate_browsers_know(tmp_path: Path) -> None:
    """Fourteen blocks at 1,019 Hz are what a mat on firmware 129 has memory for."""
    store = SnoreClipStore(tmp_path / "snore_clips")
    assert store.ingest_sync(MAC_A, make_body(NOW - 100, 14, rate=1019), NOW)["stored"] is True
    (item,) = store.list_sync(MAC_A)
    assert item["duration_s"] == 16.5
    for sound, rate in (("raw", 1019), ("original", 8152), ("clean", 8152)):
        wav = store.read_wav_sync(MAC_A, NOW - 100, sound, NOW)
        assert wav is not None
        with wave.open(io.BytesIO(wav)) as w:
            assert (w.getframerate(), w.getnframes()) == (rate, 14 * SPB * rate // 1019), sound


def test_the_noise_of_the_room_is_learned_from_the_clips_of_the_same_night_and_mat(tmp_path: Path) -> None:
    """One long snore without a pause: the clip alone does not tell how loud the room is."""
    snore = [
        round(3000 * (0.55 + 0.45 * math.sin(i / 340)) * math.sin(2 * math.pi * 80 * i / 1019)) for i in range(14 * SPB)
    ]
    quiet = [round(40 * math.sin(2 * math.pi * 80 * i / 1019)) for i in range(14 * SPB)]

    def played(others: list[tuple[str, int]], now: int = NOW) -> bytes:
        store = SnoreClipStore(tmp_path / f"clips_{now}_{others}".replace(":", ""))
        store.ingest_sync(MAC_A, make_body(NOW - 100, rate=1019, samples=snore), NOW)
        for mac, start in others:
            store.ingest_sync(mac, make_body(start, rate=1019, samples=quiet), NOW)
        wav = store.read_wav_sync(MAC_A, NOW - 100, "clean", now)
        assert wav is not None
        return wav

    alone = played([])
    assert played([(MAC_A, NOW - 100 - 2 * 3600)]) != alone, "two hours earlier"
    assert played([(MAC_A, NOW - 100 - 20 * 3600)]) == alone, "the night before"
    assert played([(MAC_B, NOW - 100 - 2 * 3600)]) == alone, "the other side of the bed"
    assert played([(MAC_A, NOW - 100 - 2 * 3600)], NOW + 7 * DAY - 3600) == alone, "past its week, though not deleted yet"


def test_a_stored_file_without_usable_sound_is_served_as_it_is(tmp_path: Path) -> None:
    store = SnoreClipStore(tmp_path / "snore_clips")
    folder = tmp_path / "snore_clips" / "aabbccddee66"
    folder.mkdir(parents=True)
    for epoch, wav in ((NOW - 300, wav_bytes([], RATE)), (NOW - 200, wav_bytes(tone(SPB), 5))):
        (folder / f"{epoch}.wav").write_bytes(wav)
        for sound in ("clean", "original", "raw"):
            assert store.read_wav_sync(MAC_A, epoch, sound, NOW) == wav, sound


def test_store_writes_wav_and_index(tmp_path: Path) -> None:
    store = SnoreClipStore(tmp_path / "snore_clips")
    res = store.ingest_sync(MAC_A, make_body(NOW - 100, 4, aborted=True), NOW)
    assert res["stored"] is True and res["epoch"] == NOW - 100
    path = tmp_path / "snore_clips" / "aabbccddee66" / f"{NOW - 100}.wav"
    assert path.is_file() and path.read_bytes()[:4] == b"RIFF"
    (item,) = store.list_sync(MAC_A)
    level = {k: item.pop(k) for k in ("peak", "rms", "clipped_pct")}
    assert item == {
        "epoch": NOW - 100,
        "duration_s": round(4 * SPB / RATE, 1),
        "aborted": True,
        "size": path.stat().st_size,
        "shift": 8,
    }
    # The level is the mat's own: the test tone peaks near 6000 of 32768.
    assert 5000 < level["peak"] < 7000 and 1500 < level["rms"] < level["peak"]
    assert level["clipped_pct"] == 0
    assert store.read_wav_sync(MAC_A, NOW - 100) == path.read_bytes()
    assert store.read_wav_sync(MAC_A, NOW - 99) is None
    # Junk is reported, not stored, and leaves the earlier clip alone.
    bad = store.ingest_sync(MAC_A, b"YSNC" + b"\x00" * 40, NOW)
    assert bad["stored"] is False and bad["reason"]
    assert len(store.list_sync(MAC_A)) == 1


def test_retention_by_age_applies_on_ingest(tmp_path: Path) -> None:
    store = SnoreClipStore(tmp_path)
    old = NOW - 7 * DAY - 10
    # An old clip stored back when it was fresh.
    assert store.ingest_sync(MAC_A, make_body(old, 1), old + 60)["stored"]
    assert (tmp_path / "aabbccddee66" / f"{old}.wav").exists()
    # The next ingest, a week later, removes it.
    res = store.ingest_sync(MAC_A, make_body(NOW - 60, 1), NOW)
    assert [c["epoch"] for c in res["index"]] == [NOW - 60]
    assert not (tmp_path / "aabbccddee66" / f"{old}.wav").exists()
    # An upload that is already past retention is not stored at all.
    late = store.ingest_sync(MAC_A, make_body(old, 1), NOW)
    assert late["stored"] is False
    # An upload dated far in the future is clock garbage.
    assert store.ingest_sync(MAC_A, make_body(NOW + 3 * DAY, 1), NOW)["stored"] is False


def test_retention_by_count_drops_oldest_first(tmp_path: Path) -> None:
    store = SnoreClipStore(tmp_path)
    assert store.max_clips == 60 and store.keep_seconds == 7 * DAY
    for i in range(62):
        store.ingest_sync(MAC_A, make_body(NOW - 3600 + i * 10, 1), NOW)
    epochs = [c["epoch"] for c in store.list_sync(MAC_A)]
    assert len(epochs) == 60
    assert epochs[0] == NOW - 3600 + 2 * 10 and epochs[-1] == NOW - 3600 + 61 * 10
    assert len(list((tmp_path / "aabbccddee66").glob("*.wav"))) == 60
    # Another mat has its own budget.
    store.ingest_sync(MAC_B, make_body(NOW - 60, 1), NOW)
    assert len(store.list_sync(MAC_B)) == 1


def test_startup_pass_applies_retention_and_heals_index(tmp_path: Path) -> None:
    store = SnoreClipStore(tmp_path)
    for t in (NOW - 600, NOW - 300):
        store.ingest_sync(MAC_A, make_body(t, 1), NOW)
    old = NOW - 9 * DAY
    store.ingest_sync(MAC_B, make_body(old, 1), old)
    # Corrupt index + a stray file that is not a clip.
    (tmp_path / "aabbccddee66" / "index.json").write_text("{not json")
    (tmp_path / "aabbccddee66" / "notes.txt").write_text("keep me")
    loaded = store.load_all_sync(NOW)
    assert [c["epoch"] for c in loaded["aabbccddee66"]] == [NOW - 600, NOW - 300]
    assert loaded["aabbccddee67"] == []
    assert not (tmp_path / "aabbccddee67" / f"{old}.wav").exists()
    assert (tmp_path / "aabbccddee66" / "notes.txt").exists()


def test_delete_one_and_all(tmp_path: Path) -> None:
    store = SnoreClipStore(tmp_path)
    for t in (NOW - 300, NOW - 200, NOW - 100):
        store.ingest_sync(MAC_A, make_body(t, 1), NOW)
    store.ingest_sync(MAC_B, make_body(NOW - 100, 1), NOW)
    res = store.delete_sync(MAC_A, NOW - 200)
    assert res["deleted"] == 1 and [c["epoch"] for c in res["index"]] == [NOW - 300, NOW - 100]
    assert store.delete_sync(MAC_A, NOW - 200)["deleted"] == 0
    res = store.delete_sync(MAC_A)
    assert res["deleted"] == 2 and res["index"] == []
    assert store.list_sync(MAC_A) == []
    assert len(store.list_sync(MAC_B)) == 1


@pytest.mark.parametrize("mac", ["../etc", "aa:bb:cc:dd:ee", "aabbccddee6g", "aa/bb/cc/dd/ee/66", ""])
def test_store_refuses_bad_macs(tmp_path: Path, mac: str) -> None:
    store = SnoreClipStore(tmp_path)
    with pytest.raises(ValueError):
        store.clip_path(mac, NOW)


@pytest.mark.parametrize("epoch", ["../1", "1/../../x", "-5", "12345678901", "0", True, 1.5, None, "1e9"])
def test_store_refuses_bad_epochs(tmp_path: Path, epoch: Any) -> None:
    store = SnoreClipStore(tmp_path)
    with pytest.raises(ValueError):
        store.clip_path(MAC_A, epoch)


def _wav_peak(wav: bytes) -> int:
    with wave.open(io.BytesIO(wav)) as w:
        data = struct.unpack(f"<{w.getnframes()}h", w.readframes(w.getnframes()))
    return max(abs(s) for s in data)


@pytest.mark.parametrize(
    ("amp", "check"),
    [
        # Near silence: the gain stops at its limit instead of turning noise into full volume.
        (30, lambda raw, loud: loud == pytest.approx(raw * 256, rel=0.03)),
        # Quiet: raised to the listening level.
        (2000, lambda raw, loud: loud == pytest.approx(23000, rel=0.03)),
        # Already loud: served as stored.
        (30000, lambda raw, loud: loud == pytest.approx(raw, rel=0.03)),
    ],
)
def test_quiet_clips_are_served_louder_and_the_file_keeps_the_mats_level(
    tmp_path: Path, amp: int, check: Any
) -> None:
    store = SnoreClipStore(tmp_path / "snore_clips")
    store.ingest_sync(MAC_A, make_body(NOW - 100, samples=tone(4 * SPB, amp=amp)), NOW)
    stored = (tmp_path / "snore_clips" / "aabbccddee66" / f"{NOW - 100}.wav").read_bytes()
    raw = store.read_wav_sync(MAC_A, NOW - 100)
    loud = store.read_wav_sync(MAC_A, NOW - 100, "original")
    assert raw == stored
    (item,) = store.list_sync(MAC_A)
    assert item["peak"] == _wav_peak(raw), "the listed level is the recorded one, not the boosted one"
    assert check(_wav_peak(raw), _wav_peak(loud)), (_wav_peak(raw), _wav_peak(loud))


def test_a_clip_stored_before_levels_were_kept_gets_its_level_on_the_next_read(tmp_path: Path) -> None:
    store = SnoreClipStore(tmp_path / "snore_clips")
    store.ingest_sync(MAC_A, make_body(NOW - 100, 4), NOW)
    (fresh,) = store.list_sync(MAC_A)
    index = tmp_path / "snore_clips" / "aabbccddee66" / "index.json"
    old = {"v": 1, "clips": {str(NOW - 100): {k: fresh[k] for k in ("duration_s", "aborted", "size")}}}
    index.write_text(json.dumps(old))
    (item,) = store.purge_sync(MAC_A, NOW)
    assert (item["peak"], item["rms"], item["clipped_pct"]) == (fresh["peak"], fresh["rms"], 0)
    assert "shift" not in item, "the shift is only known from the upload"
    assert json.loads(index.read_text())["clips"][str(NOW - 100)]["peak"] == fresh["peak"]


def test_retention_removes_files_the_index_cannot_list_and_empty_folders(tmp_path: Path) -> None:
    store = SnoreClipStore(tmp_path)
    old = NOW - 7 * DAY - 10
    folder = tmp_path / "aabbccddee66"
    assert store.ingest_sync(MAC_A, make_body(old, 1), old + 60)["stored"]
    # Audio the store cannot decode is still audio: it must not outlive the week either.
    (folder / f"{old - 5}.wav").write_bytes(b"not a wav at all")
    fresh_junk = folder / f"{NOW - 60}.wav"
    fresh_junk.write_bytes(b"not a wav either")
    os.utime(fresh_junk, (NOW - 60, NOW - 60))
    (folder / ".crashed.wav.1.tmp").write_bytes(b"half")
    os.utime(folder / ".crashed.wav.1.tmp", (old, old))
    assert store.purge_sync(MAC_A, NOW) == []
    assert sorted(p.name for p in folder.iterdir()) == [fresh_junk.name], "only the recent file is left"
    # Once that one has aged out too, the folder and its index go away completely.
    assert store.purge_sync(MAC_A, NOW + 8 * DAY) == []
    assert not folder.exists()
    assert store.folders_sync() == []


def test_hourly_pass_also_expires_the_clips_of_a_mat_that_is_no_longer_configured(tmp_path: Path) -> None:
    async def _run() -> None:
        hub = _bare_hub(tmp_path)
        gone = "aa:bb:cc:dd:ee:99"
        old = int(time.time()) - 8 * DAY
        store = hub._clip_store
        store.ingest_sync(gone, make_body(old, 1), old + 60)
        (store.root_dir / "aabbccddee99" / f"{old - 1}.wav").write_bytes(b"damaged")
        await _put_clip(hub, MAC_A, int(time.time()) - 600)
        assert sorted(store.folders_sync()) == ["aabbccddee66", "aabbccddee99"]

        hub._clip_purge_at = -10**9
        await hub._purge_snore_clips_if_due()

        assert store.folders_sync() == ["aabbccddee66"], "the removed mat's folder is gone"
        assert len(hub._clip_index[MAC_A]) == 1, "a configured mat keeps its fresh clip"
        assert "aa:bb:cc:dd:ee:99" not in hub._clip_index

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# HTTP view and WebSocket commands (need Home Assistant installed)
# ---------------------------------------------------------------------------


def _bare_hub(tmp_path: Path, *, fw_a: int | None = 109, fw_b: int | None = 105) -> Any:
    from custom_components.openthings.const import MODEL_WSM02
    from custom_components.openthings.hub import OpenThingsHub

    hub = OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        enable_http=True,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {"mac": MAC_A, "name": "Left", "model": MODEL_WSM02, "secret": "secret_a", "user_id": 42},
            {"mac": MAC_B, "name": "Right", "model": MODEL_WSM02, "secret": "secret_b", "user_id": 43},
        ],
    )
    hub.devices[MAC_A].firmware_version = fw_a
    hub.devices[MAC_B].firmware_version = fw_b
    hub._clip_store = SnoreClipStore(tmp_path / "data" / "snore_clips")
    return hub


async def _put_clip(hub: Any, mac: str, start: int, blocks: int = 2) -> None:
    hub.set_hardware_setting(mac, "snore_clips", True)
    await hub._handle_clip_upload(hub.devices[mac], make_body(start, blocks))


def _unwrap(fn: Any) -> Any:
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    return fn


class _Req(dict):
    """Minimal aiohttp request stand-in for the clip view."""

    def __init__(self, hub: Any, user: Any, query: dict[str, str] | None = None) -> None:
        super().__init__()
        self.query = query or {}
        if user is not None:
            self["hass_user"] = user
        self.app = {"hass": SimpleNamespace(config_entries=SimpleNamespace(
            async_entries=lambda _d: [SimpleNamespace(runtime_data=hub)]
        ))}


def test_http_view_serves_wav_to_admin_only_and_refuses_escapes(tmp_path: Path) -> None:
    pytest.importorskip("homeassistant")
    from custom_components.openthings.websocket_api import OpenThingsSnoreClipView

    async def _run() -> None:
        hub = _bare_hub(tmp_path)
        start = int(time.time()) - 600
        await _put_clip(hub, MAC_A, start, blocks=8)
        # A file outside the clip folder that a path escape would reach.
        (tmp_path / "data" / "secret.wav").write_bytes(b"RIFFsecret")
        view = OpenThingsSnoreClipView()
        admin = SimpleNamespace(is_admin=True)

        resp = await view.get(_Req(hub, admin), MAC_A, str(start))
        assert resp.status == 200
        assert resp.content_type == "audio/wav"
        assert resp.headers["Cache-Control"] == "no-store"
        assert resp.body[:4] == b"RIFF"
        assert (await view.get(_Req(hub, admin), "aabbccddee66", str(start))).status == 200
        # The player gets the version with the steady noise turned down unless it asks for another one.
        stored = (tmp_path / "data" / "snore_clips" / "aabbccddee66" / f"{start}.wav").read_bytes()
        by_name = {
            name: (await view.get(_Req(hub, admin, {"sound": name}), MAC_A, str(start))).body
            for name in ("clean", "original", "raw")
        }
        assert by_name["raw"] == stored and by_name["clean"] == resp.body
        assert len({resp.body, by_name["original"], stored}) == 3
        assert (await view.get(_Req(hub, admin, {"sound": "loud"}), MAC_A, str(start))).status == 400

        assert (await view.get(_Req(hub, SimpleNamespace(is_admin=False)), MAC_A, str(start))).status == 403
        assert (await view.get(_Req(hub, None), MAC_A, str(start))).status == 403
        assert (await view.get(_Req(hub, admin), MAC_A, str(start + 1))).status == 404
        assert (await view.get(_Req(hub, admin), MAC_B, str(start))).status == 404
        assert (await view.get(_Req(hub, admin), "11:22:33:44:55:66", str(start))).status == 404

        for mac, epoch in (
            ("..", "1"),
            ("../..", str(start)),
            (MAC_A, "../secret"),
            (MAC_A, "..%2fsecret"),
            (MAC_A, f"{start}/../../secret"),
            (MAC_A, "-1"),
            (MAC_A, "123456789012"),
            ("aa:bb:cc:dd:ee:66/../..", str(start)),
            ("aa:bb:cc:dd:ee:66\x00", str(start)),
            (MAC_A, "1e9"),
        ):
            assert (await view.get(_Req(hub, admin), mac, epoch)).status == 400, (mac, epoch)

    asyncio.run(_run())


def test_websocket_list_and_delete_clips(tmp_path: Path) -> None:
    pytest.importorskip("homeassistant")
    from custom_components.openthings import websocket_api as ws

    async def _run() -> None:
        hub = _bare_hub(tmp_path)
        t = int(time.time()) - 3000
        for i in range(3):
            await _put_clip(hub, MAC_A, t + i * 100)
        sent: list[tuple[str, Any]] = []
        conn: Any = SimpleNamespace(
            send_result=lambda _i, res: sent.append(("result", res)),
            send_error=lambda _i, code, _m: sent.append(("error", code)),
        )
        orig = ws._get_hub_and_entry
        ws._get_hub_and_entry = lambda _h: (hub, None)  # type: ignore[assignment]
        try:
            ls = _unwrap(ws.ws_list_snore_clips)
            rm = _unwrap(ws.ws_delete_snore_clips)
            await ls(None, conn, {"id": 1, "mac": MAC_A.upper()})
            await ls(None, conn, {"id": 2, "mac": MAC_A, "start_ts": t + 100, "end_ts": t + 100})
            await ls(None, conn, {"id": 3, "mac": "aa:bb:cc:00:00:00"})
            await rm(None, conn, {"id": 4, "mac": MAC_A, "epoch": t + 100})
            await rm(None, conn, {"id": 5, "mac": MAC_A, "epoch": -4})
            await rm(None, conn, {"id": 6, "mac": MAC_A})
            await ls(None, conn, {"id": 7, "mac": MAC_A})
        finally:
            ws._get_hub_and_entry = orig  # type: ignore[assignment]
        assert sent[0][0] == "result"
        first = sent[0][1]["clips"]
        assert [c["epoch"] for c in first] == [t, t + 100, t + 200]
        assert set(first[0]) == {
            "epoch", "duration_s", "aborted", "size", "peak", "rms", "clipped_pct", "shift"
        }
        assert [c["epoch"] for c in sent[1][1]["clips"]] == [t + 100]
        assert sent[2] == ("error", "not_found")
        assert sent[3][1]["deleted"] == 1
        assert sent[4] == ("error", "invalid_format")
        assert sent[5][1]["deleted"] == 2
        assert sent[6][1]["clips"] == []

    asyncio.run(_run())


def test_device_summary_reports_support_and_count(tmp_path: Path) -> None:
    pytest.importorskip("homeassistant")
    from custom_components.openthings.websocket_api import _serialize_device_summary

    async def _run() -> None:
        hub = _bare_hub(tmp_path)
        await _put_clip(hub, MAC_A, int(time.time()) - 60)
        a = _serialize_device_summary(hub.devices[MAC_A], None, hub)
        b = _serialize_device_summary(hub.devices[MAC_B], None, hub)
        assert (a["supports_snore_clips"], a["snore_clip_count"]) == (True, 1)
        assert (b["supports_snore_clips"], b["snore_clip_count"]) == (False, 0)
        assert a["hardware_settings"]["snore_clips"] is True
        assert b["hardware_settings"]["snore_clips"] is False

    asyncio.run(_run())


def test_switch_is_unavailable_below_firmware_109(tmp_path: Path) -> None:
    pytest.importorskip("homeassistant")
    from custom_components.openthings.switch import SWITCH_DESCRIPTIONS, OpenThingsSwitch

    hub = _bare_hub(tmp_path)
    desc = next(d for d in SWITCH_DESCRIPTIONS if d.key == "snore_clips")
    assert desc.name == "Snoring clips" and desc.setting_key == "snore_clips"
    hub.devices[MAC_A].firmware_version = None
    siblings = [OpenThingsSwitch(hub, MAC_A, d) for d in SWITCH_DESCRIPTIONS if d.key != "snore_clips"]
    assert all(s.available for s in siblings)  # firmware never matters for the others
    for fw, expect in ((None, False), (105, False), (107, False), (108, False), (109, True), (110, True)):
        hub.devices[MAC_A].firmware_version = fw
        sw = OpenThingsSwitch(hub, MAC_A, desc)
        assert sw.available is expect, fw
        assert sw.is_on is False


# ---------------------------------------------------------------------------
# Night detail
# ---------------------------------------------------------------------------


def test_night_detail_lists_only_clips_inside_the_night(tmp_path: Path) -> None:
    async def _run() -> None:
        hub = _bare_hub(tmp_path)
        now = int(time.time())
        night_start, night_end = now - 8 * 3600, now - 3600
        detail = {
            "night_id": "n1",
            "start_ts": night_start,
            "end_ts": night_end,
            "sleep_start_ts": night_start + 600,
            "sleep_end_ts": night_end - 300,
            "series": {"t": [night_start, night_end]},
        }
        hub.devices[MAC_A].engine.get_night_detail = lambda _nid=None: dict(detail)  # type: ignore[method-assign]
        assert "snore_clips" not in hub.get_night_detail(MAC_A)

        inside = [night_start + 1800, night_start + 3600]
        for e in [night_start - 600, *inside, night_end + 600]:
            await _put_clip(hub, MAC_A, e, 2)
        got = hub.get_night_detail(MAC_A)["snore_clips"]
        assert [c["epoch"] for c in got] == inside
        assert set(got[0]) == {"epoch", "duration_s"} and got[0]["duration_s"] == round(2 * SPB / RATE, 1)
        # Another mat's clips never show up on this mat's night.
        hub.devices[MAC_B].engine.get_night_detail = lambda _nid=None: dict(detail)  # type: ignore[method-assign]
        assert "snore_clips" not in hub.get_night_detail(MAC_B)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Hub over HTTP: gates, status 0, commands, debug streams untouched
# ---------------------------------------------------------------------------


async def _hub(tmp_path: Path) -> Any:
    hub = _bare_hub(tmp_path)
    hub._debug_store = DebugStreamStore(tmp_path / "data")
    hub.set_hardware_setting(MAC_A, "debug_streams", True)
    await hub.async_start()
    return hub


async def _session(http: Any, base: str, mac: str, secret: str, fw: int) -> tuple[dict[str, Any], str | None]:
    async with http.get(f"{base}/cgi-bin/once", params={"action": "get"}) as r:
        once = (await r.json())["body"]["once"]
    digest = hashlib.sha256(f"{mac}:{secret}:{once}".encode()).hexdigest()
    async with http.post(
        f"{base}/cgi-bin/session",
        data={"action": "new", "auth": mac, "hash": digest, "currentfw": fw},
    ) as r:
        return (await r.json())["body"], r.headers.get("X-Yow-Cmd")


async def _post(
    http: Any, base: str, sid: str, body: bytes, *, mtype: int = 9
) -> tuple[dict[str, Any], str | None]:
    async with http.post(
        f"{base}/cgi-bin/maint",
        params={"action": "store", "source": 1, "type": mtype, "format": "bin"},
        headers={"Content-Type": "application/x-binary", "Binary-Param": "data", "Session-Id": sid},
        data=body,
    ) as r:
        return await r.json(content_type=None), r.headers.get("X-Yow-Cmd")


def _debug_body(start: int) -> bytes:
    lines = []
    for name, header in SECTION_HEADERS.items():
        cols = [c for c in header.split(",") if c]
        row = ",".join(str(start) if c == "start_time" else "1" for c in cols)
        lines += [f"--- Begin of CSV for debug : {name} ---", header, row,
                  f"--- End of CSV for debug : {name} ---"]
    return ("\n".join(lines) + "\n").encode()


@needs_hub
def test_clip_is_stored_only_with_both_settings_on_and_always_acked(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def _run() -> None:
        import aiohttp

        hub = await _hub(tmp_path)
        try:
            base = f"http://127.0.0.1:{hub.bound_http_port}"
            start = int(time.time()) - 600
            body = make_body(start, 3)
            async with aiohttp.ClientSession() as http:
                sid, _ = await _session(http, base, MAC_A, "secret_a", 109)
                sid = sid["sessionid"]
                ack = {"status": 0, "body": {}}

                # 1. Setting off (default): dropped, status 0, one info line without contents.
                caplog.set_level(logging.INFO, logger="custom_components.openthings.hub")
                caplog.clear()
                assert (await _post(http, base, sid, body))[0] == ack
                assert hub.list_snore_clips(MAC_A) == []
                assert not (tmp_path / "data" / "snore_clips" / "aabbccddee66").exists()
                lines = [r.getMessage() for r in caplog.records if "Snoring clip" in r.getMessage()]
                assert len(lines) == 1 and "dropped" in lines[0]
                assert str(start) not in lines[0] and "RIFF" not in lines[0]

                # 2. Clips on, microphone off: still dropped.
                hub.set_hardware_setting(MAC_A, "snore_clips", True)
                hub.set_hardware_setting(MAC_A, "microphone_snoring", False)
                assert (await _post(http, base, sid, body))[0] == ack
                assert hub.list_snore_clips(MAC_A) == []

                # 3. Both on: stored.
                hub.set_hardware_setting(MAC_A, "microphone_snoring", True)
                assert (await _post(http, base, sid, body))[0] == ack
                (item,) = hub.list_snore_clips(MAC_A)
                assert item["epoch"] == start and item["aborted"] is False
                assert hub.snore_clip_count(MAC_A) == 1

                # 4. Junk, wrong magic, type 9 without the magic, truncated: all status 0.
                for junk in (b"", b"\xff\x00junk", b"YSNC\x09" + b"\x00" * 30, body[:20], b"\x00" * 100):
                    assert (await _post(http, base, sid, junk))[0] == ack
                assert (await _post(http, base, sid, body, mtype=3))[0] == ack
                assert len(hub.list_snore_clips(MAC_A)) == 1

                # 5. Turning the setting off keeps stored clips and drops new ones.
                hub.set_hardware_setting(MAC_A, "snore_clips", False)
                assert (await _post(http, base, sid, make_body(start + 100, 1)))[0] == ack
                assert [c["epoch"] for c in hub.list_snore_clips(MAC_A)] == [start]

                # 6. Unknown session keeps the normal answer.
                assert (await _post(http, base, "nosuchsession", body))[0]["status"] == 2555

                # 7. The other mat (clips off by default) stores nothing.
                sid_b = (await _session(http, base, MAC_B, "secret_b", 105))[0]["sessionid"]
                assert (await _post(http, base, sid_b, body))[0] == ack
                assert hub.list_snore_clips(MAC_B) == []
        finally:
            await hub.async_stop()

    asyncio.run(_run())


@needs_hub
def test_debug_stream_type_4_upload_is_unchanged(tmp_path: Path) -> None:
    async def _run() -> None:
        import aiohttp

        hub = await _hub(tmp_path)
        csv_calls: list[str] = []
        for dev in hub.devices.values():
            dev.engine.ingest_maint_csv = lambda s, _c=csv_calls: _c.append(s) or 0  # type: ignore[method-assign]
        try:
            base = f"http://127.0.0.1:{hub.bound_http_port}"
            now = int(time.time()) // 60 * 60
            async with aiohttp.ClientSession() as http:
                sid = (await _session(http, base, MAC_A, "secret_a", 109))[0]["sessionid"]
                # Even with clips fully on, a type 4 body goes to the debug parser only.
                hub.set_hardware_setting(MAC_A, "snore_clips", True)
                resp, _ = await _post(http, base, sid, _debug_body(now - 600), mtype=4)
                assert resp == {"status": 0, "body": {}}
                stored = hub._debug_store.query_sync(MAC_A, limit=10)
                assert all(stored[n]["count"] == 1 for n in SECTION_HEADERS)
                assert hub.list_snore_clips(MAC_A) == []
                # A clip body mislabelled as type 4 is junk to the debug parser, never a clip.
                resp, _ = await _post(http, base, sid, make_body(now - 60, 2), mtype=4)
                assert resp == {"status": 0, "body": {}}
                assert hub.list_snore_clips(MAC_A) == []
                assert csv_calls == []
        finally:
            await hub.async_stop()

    asyncio.run(_run())


@needs_hub
def test_clips_commands_only_for_firmware_109_and_reasserted_each_session(tmp_path: Path) -> None:
    async def _run() -> None:
        import aiohttp

        hub = await _hub(tmp_path)
        try:
            base = f"http://127.0.0.1:{hub.bound_http_port}"
            junk = b"\x00" * 8
            async with aiohttp.ClientSession() as http:
                # v109 mat: the new session re-asserts the current value (off by default).
                body, cmd = await _session(http, base, MAC_A, "secret_a", 109)
                sid = body["sessionid"]
                assert cmd == "clips_off"
                assert (await _post(http, base, sid, junk))[1] is None  # delivered once

                # Turning it on queues clips_on for the next response, once.
                hub.set_hardware_setting(MAC_A, "snore_clips", True)
                assert (await _post(http, base, sid, junk))[1] == "clips_on"
                assert (await _post(http, base, sid, junk))[1] is None

                # A later session re-asserts it again.
                assert (await _session(http, base, MAC_A, "secret_a", 109))[1] == "clips_on"

                # Microphone off is the master kill: clips_off, and a new session keeps saying so.
                hub.set_hardware_setting(MAC_A, "microphone_snoring", False)
                assert (await _post(http, base, sid, junk))[1] == "clips_off"
                assert (await _session(http, base, MAC_A, "secret_a", 109))[1] == "clips_off"
                # Microphone back on with clips still on: clips_on again.
                hub.set_hardware_setting(MAC_A, "microphone_snoring", True)
                assert (await _post(http, base, sid, junk))[1] == "clips_on"

                # Turning it off again.
                hub.set_hardware_setting(MAC_A, "snore_clips", False)
                assert (await _post(http, base, sid, junk))[1] == "clips_off"

                # v105 mat: never any clips command, whatever the settings say.
                sid_b = None
                body_b, cmd_b = await _session(http, base, MAC_B, "secret_b", 105)
                sid_b = body_b["sessionid"]
                assert cmd_b is None
                hub.set_hardware_setting(MAC_B, "snore_clips", True)
                hub.set_hardware_setting(MAC_B, "microphone_snoring", False)
                assert (await _post(http, base, sid_b, junk))[1] is None
                assert hub.get_pending_command(MAC_B) is None
                assert (await _session(http, base, MAC_B, "secret_b", 105))[1] is None

                # A pending reboot is not replaced by, and does not block, a clips command.
                hub.queue_device_command(MAC_A, "reboot")
                hub.set_hardware_setting(MAC_A, "snore_clips", True)
                assert (await _post(http, base, sid, junk))[1] == "reboot"
                assert (await _post(http, base, sid, junk))[1] == "clips_on"
        finally:
            await hub.async_stop()

    asyncio.run(_run())


@needs_hub
def test_startup_loads_index_and_applies_retention(tmp_path: Path) -> None:
    async def _run() -> None:
        hub = _bare_hub(tmp_path)
        now = int(time.time())
        store = hub._clip_store
        store.ingest_sync(MAC_A, make_body(now - 600, 1), now)
        store.ingest_sync(MAC_A, make_body(now - 9 * DAY, 1), now - 9 * DAY)
        await hub._load_snore_clips()
        assert [c["epoch"] for c in hub.list_snore_clips(MAC_A)] == [now - 600]
        assert not (tmp_path / "data" / "snore_clips" / "aabbccddee66" / f"{now - 9 * DAY}.wav").exists()
        assert await hub.async_delete_snore_clips(MAC_A) == 1
        assert hub.snore_clip_count(MAC_A) == 0

    asyncio.run(_run())
