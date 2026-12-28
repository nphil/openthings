"""Opt-in snoring audio clips from the WSM02 (firmware v109 and newer).

Pure module (no Home Assistant imports). Wire format, storage and privacy rules:
``docs/ARCHITECTURE.md`` (section "Snoring audio clips").

The mat uploads one clip per POST (``maint?action=store&source=1&type=9&format=bin``):
a 16-byte header followed by IMA ADPCM blocks. This module parses and validates the body,
decodes it to 16-bit PCM, writes a WAV file and keeps a small per-mat store with a short
retention. Nothing here may log or expose audio contents. Every ``*_sync`` method does
blocking disk I/O and is meant for the executor.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import math
import os
from pathlib import Path
import re
import struct
import time
import uuid
from typing import Any

_LOGGER = logging.getLogger(__name__)

# The mat only offers clips from this firmware on; older mats ignore the commands.
SNORE_CLIPS_MIN_FIRMWARE = 109

MAGIC = b"YSNC"
HEADER_LEN = 16
SUPPORTED_VERSION = 1
CODEC_IMA_ADPCM = 1
FLAG_ABORTED = 0x01
# The mat sends 8 to 56 blocks of 1200 samples (up to about 34 KB), as many as its free memory allows: at
# 4,076 Hz 14 of them are 4 s, at 1,019 Hz (firmware 129 and newer) 16 s. Anything larger is not a clip.
MAX_BLOCKS = 64
MAX_BODY_BYTES = 64 * 1024
MIN_RATE_HZ = 1000
MAX_RATE_HZ = 16000
MAX_SAMPLES_PER_BLOCK = 4096

KEEP_SECONDS = 7 * 86400
MAX_CLIPS_PER_MAT = 60
# Clip start times further ahead of "now" than this are clock garbage, not clips.
MAX_FUTURE_S = 86400
MIN_EPOCH = 1_000_000_000

_INDEX_FILE = "index.json"
_CLIP_FILE_RE = re.compile(r"(\d{1,10})\.wav")
_MAC_KEY_RE = re.compile(r"[0-9a-f]{12}")
_WAV_HEADER_LEN = 44
# What a player can ask for (snore_audio.py): "clean", the room's steady noise turned down; "original", as recorded,
# only louder; "raw", the stored file. That file keeps the level the mat recorded, as do `peak` and `rms` in the index.
SOUNDS = ("clean", "original", "raw")
# Clips this close to each other are of the same night: the room's steady noise is learned from all of them.
SAME_NIGHT_S = 8 * 3600
_LEVEL_KEYS = ("peak", "rms", "clipped_pct", "shift")

_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230,
    253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327,
    3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442,
    11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794,
    32767,
)
_INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)


class ClipError(ValueError):
    """The body is not a usable clip (the message names the problem, never the audio)."""


@dataclass(frozen=True)
class ParsedClip:
    """Header fields plus the decoded 16-bit mono samples."""

    start_epoch: int
    sample_rate: int
    shift: int
    aborted: bool
    samples: list[int]

    @property
    def duration_s(self) -> float:
        return round(len(self.samples) / self.sample_rate, 1)


def parse_clip(body: bytes) -> ParsedClip:
    """Validate and decode one upload body. Raises ``ClipError`` for anything unusable.

    A trailing partial block (an upload cut short) is dropped; the whole blocks before it
    are kept. A clip with no whole block is rejected.
    """
    if len(body) < HEADER_LEN:
        raise ClipError("body shorter than the clip header")
    if len(body) > MAX_BODY_BYTES:
        raise ClipError("body too large")
    if body[:4] != MAGIC:
        raise ClipError("wrong magic")
    version, codec, shift, flags = body[4], body[5], body[6], body[7]
    rate, spb, start = struct.unpack_from("<HHI", body, 8)
    if version != SUPPORTED_VERSION:
        raise ClipError(f"unsupported version {version}")
    if codec != CODEC_IMA_ADPCM:
        raise ClipError(f"unsupported codec {codec}")
    if shift > 24:
        raise ClipError("implausible sample shift")
    if not MIN_RATE_HZ <= rate <= MAX_RATE_HZ:
        raise ClipError("implausible sample rate")
    if spb < 2 or spb > MAX_SAMPLES_PER_BLOCK or spb % 2:
        raise ClipError("implausible block size")
    block_len = 4 + spb // 2
    blocks = (len(body) - HEADER_LEN) // block_len
    if blocks < 1:
        raise ClipError("no complete block")
    if blocks > MAX_BLOCKS:
        raise ClipError("too many blocks")
    samples: list[int] = []
    pos = HEADER_LEN
    for _ in range(blocks):
        samples.extend(_decode_block(body, pos, spb))
        pos += block_len
    return ParsedClip(
        start_epoch=start,
        sample_rate=rate,
        shift=shift,
        aborted=bool(flags & FLAG_ABORTED),
        samples=samples,
    )


def _decode_block(body: bytes, pos: int, spb: int) -> list[int]:
    pred, index = struct.unpack_from("<hB", body, pos)
    if index > 88:
        raise ClipError("step index out of range")
    out: list[int] = []
    step_table = _STEP_TABLE
    index_table = _INDEX_TABLE
    for byte in body[pos + 4 : pos + 4 + spb // 2]:
        for nib in (byte & 0x0F, byte >> 4):  # low nibble first
            step = step_table[index]
            diff = step >> 3
            if nib & 1:
                diff += step >> 2
            if nib & 2:
                diff += step >> 1
            if nib & 4:
                diff += step
            pred += -diff if nib & 8 else diff
            if pred > 32767:
                pred = 32767
            elif pred < -32768:
                pred = -32768
            index += index_table[nib]
            if index < 0:
                index = 0
            elif index > 88:
                index = 88
            out.append(pred)
    return out


def wav_bytes(samples: list[int], sample_rate: int) -> bytes:
    """Mono 16-bit PCM WAV file (RIFF) for the samples."""
    data = struct.pack(f"<{len(samples)}h", *samples)
    return (
        b"RIFF"
        + struct.pack("<I", 36 + len(data))
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16)
        + b"data"
        + struct.pack("<I", len(data))
        + data
    )


def clip_level(samples: list[int]) -> dict[str, Any]:
    """How loud the mat recorded a clip: peak and RMS of the 16-bit samples (0 to 32768,
    RMS around the mean) and the share of samples at the 16-bit limit, in percent."""
    if not samples:
        return {"peak": 0, "rms": 0.0, "clipped_pct": 0.0}
    count = len(samples)
    mean = sum(samples) / count
    at_limit = sum(1 for s in samples if s >= 32767 or s <= -32768)
    return {
        "peak": max(max(samples), -min(samples)),
        "rms": round(math.sqrt(sum((s - mean) ** 2 for s in samples) / count), 1),
        "clipped_pct": round(100 * at_limit / count, 2),
    }


def _wav_samples(wav: bytes) -> tuple[int, list[int]] | None:
    """(sample_rate, samples) of a WAV written by ``wav_bytes``, or None when unusable."""
    if len(wav) < _WAV_HEADER_LEN or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
        return None
    rate = struct.unpack_from("<I", wav, 24)[0]
    count = (len(wav) - _WAV_HEADER_LEN) // 2
    if not MIN_RATE_HZ <= rate <= MAX_RATE_HZ or not count:
        return None
    return rate, list(struct.unpack_from(f"<{count}h", wav, _WAV_HEADER_LEN))


def _wav_info(path: Path) -> tuple[int, int] | None:
    """(sample_rate, samples) read from a stored WAV header, or None when unusable."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(_WAV_HEADER_LEN)
        size = path.stat().st_size
    except OSError:
        return None
    if len(head) < _WAV_HEADER_LEN or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        return None
    rate = struct.unpack_from("<I", head, 24)[0]
    if rate <= 0:
        return None
    return rate, max(0, (size - _WAV_HEADER_LEN) // 2)


def mac_key(mac: str) -> str:
    """Folder name for a mat: its MAC without colons, lowercase. Raises ``ValueError``."""
    key = str(mac).replace(":", "").lower()
    if not _MAC_KEY_RE.fullmatch(key):
        raise ValueError("invalid mac")
    return key


def valid_epoch(value: Any) -> int:
    """A clip start time as int. Raises ``ValueError`` unless it is a plain 10-digit epoch."""
    if isinstance(value, bool):
        raise ValueError("invalid epoch")
    if isinstance(value, int):
        epoch = value
    elif isinstance(value, str) and re.fullmatch(r"\d{1,10}", value):
        epoch = int(value)
    else:
        raise ValueError("invalid epoch")
    if not MIN_EPOCH <= epoch <= 9_999_999_999:
        raise ValueError("invalid epoch")
    return epoch


def _atomic_write(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


class SnoreClipStore:
    """One WAV per clip under ``<root>/<mac without colons>/<epoch>.wav`` plus ``index.json``.

    Retention: ``keep_seconds`` (7 days) and at most ``max_clips`` per mat, oldest first,
    applied on every ingest and by ``load_all_sync`` at startup.
    """

    def __init__(
        self,
        root_dir: Path,
        *,
        keep_seconds: int = KEEP_SECONDS,
        max_clips: int = MAX_CLIPS_PER_MAT,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.keep_seconds = keep_seconds
        self.max_clips = max_clips

    # -- paths ---------------------------------------------------------------------------

    def mat_dir(self, mac: str) -> Path:
        return self.root_dir / mac_key(mac)

    def clip_path(self, mac: str, epoch: Any) -> Path:
        """Path of one clip. Both parts are validated, so it can never leave ``root_dir``."""
        return self.mat_dir(mac) / f"{valid_epoch(epoch)}.wav"

    # -- index ---------------------------------------------------------------------------

    def _read_index(self, mdir: Path) -> dict[int, dict[str, Any]]:
        """Index entries reconciled with the folder: missing files dropped, strays adopted."""
        saved: dict[int, dict[str, Any]] = {}
        try:
            raw = json.loads((mdir / _INDEX_FILE).read_text("utf-8"))
            for key, val in raw["clips"].items():
                saved[int(key)] = {
                    "duration_s": float(val["duration_s"]),
                    "aborted": bool(val["aborted"]),
                    "size": int(val["size"]),
                    **{k: val[k] for k in _LEVEL_KEYS if isinstance(val.get(k), (int, float))},
                }
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            saved = {}
        found: dict[int, dict[str, Any]] = {}
        try:
            names = os.listdir(mdir)
        except OSError:
            return found
        for name in names:
            m = _CLIP_FILE_RE.fullmatch(name)
            if not m:
                continue
            path = mdir / name
            if path.is_symlink() or not path.is_file():
                continue
            epoch = int(m.group(1))
            entry = saved.get(epoch)
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if entry is None or entry["size"] != size:
                info = _wav_info(path)
                if info is None:
                    continue
                rate, count = info
                entry = {
                    "duration_s": round(count / rate, 1),
                    "aborted": bool(entry["aborted"]) if entry else False,
                    "size": size,
                }
            if "peak" not in entry:
                # A clip stored before levels were kept, or a file adopted from the folder.
                try:
                    parsed = _wav_samples(path.read_bytes())
                except OSError:
                    parsed = None
                if parsed is not None:
                    entry = {**entry, **clip_level(parsed[1])}
            found[epoch] = entry
        return found

    def _write_index(self, mdir: Path, entries: dict[int, dict[str, Any]]) -> None:
        payload = {"v": 1, "clips": {str(e): entries[e] for e in sorted(entries)}}
        _atomic_write(mdir / _INDEX_FILE, json.dumps(payload, separators=(",", ":")).encode())

    @staticmethod
    def _as_list(entries: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"epoch": e, **entries[e]} for e in sorted(entries)]

    def _apply_retention(
        self, mdir: Path, entries: dict[int, dict[str, Any]], now: int
    ) -> bool:
        """Delete expired and surplus clips in place. True when anything was removed."""
        cutoff = now - self.keep_seconds
        doomed = [e for e in entries if e < cutoff]
        keep = sorted(e for e in entries if e >= cutoff)
        if len(keep) > self.max_clips:
            doomed.extend(keep[: len(keep) - self.max_clips])
        for epoch in doomed:
            try:
                (mdir / f"{epoch}.wav").unlink()
            except FileNotFoundError:
                pass
            except OSError:
                _LOGGER.warning("Could not delete expired snoring clip file", exc_info=True)
                continue
            entries.pop(epoch, None)
        return bool(doomed)

    # -- public (blocking) ---------------------------------------------------------------

    def ingest_sync(self, mac: str, body: bytes, now: int | None = None) -> dict[str, Any]:
        """Parse, decode and store one upload.

        Returns ``{"stored": bool, "reason": str, "epoch": int, "index": [...]}``.
        ``reason`` is a short problem description when nothing was stored.
        """
        now = int(time.time()) if now is None else int(now)
        mdir = self.mat_dir(mac)
        try:
            clip = parse_clip(body)
        except ClipError as err:
            return {"stored": False, "reason": str(err), "index": self.list_sync(mac)}
        epoch = clip.start_epoch
        if not MIN_EPOCH <= epoch <= now + MAX_FUTURE_S:
            return {"stored": False, "reason": "implausible clip time", "index": self.list_sync(mac)}
        if epoch < now - self.keep_seconds:
            return {"stored": False, "reason": "older than retention", "index": self.list_sync(mac)}
        wav = wav_bytes(clip.samples, clip.sample_rate)
        _atomic_write(mdir / f"{epoch}.wav", wav)
        entries = self._read_index(mdir)
        entries[epoch] = {
            "duration_s": clip.duration_s,
            "aborted": clip.aborted,
            "size": len(wav),
            **clip_level(clip.samples),
            "shift": clip.shift,
        }
        self._apply_retention(mdir, entries, now)
        self._write_index(mdir, entries)
        return {
            "stored": epoch in entries,
            "reason": "" if epoch in entries else "over the per-mat limit",
            "epoch": epoch,
            "entry": entries.get(epoch),
            "index": self._as_list(entries),
        }

    def list_sync(self, mac: str) -> list[dict[str, Any]]:
        """Stored clips of one mat, oldest first (no retention is applied)."""
        return self._as_list(self._read_index(self.mat_dir(mac)))

    def _sweep_unlisted(self, mdir: Path, entries: dict[int, dict[str, Any]], now: int) -> None:
        """Delete what retention cannot see: past-retention ``<epoch>.wav`` files the index
        cannot read (damaged or not a WAV) and temp files a crash left behind."""
        cutoff = now - self.keep_seconds
        try:
            names = os.listdir(mdir)
        except OSError:
            return
        for name in names:
            m = _CLIP_FILE_RE.fullmatch(name)
            epoch = int(m.group(1)) if m is not None else None
            stray_clip = epoch is not None and epoch not in entries
            stray_temp = name.startswith(".") and name.endswith(".tmp")
            if not (stray_clip or stray_temp):
                continue
            path = mdir / name
            try:
                if not path.is_symlink() and not path.is_file():
                    continue
                if (stray_clip and epoch < cutoff) or path.lstat().st_mtime < cutoff:  # type: ignore[operator]
                    path.unlink()
            except OSError:
                _LOGGER.warning("Could not delete a stray snoring clip file", exc_info=True)

    def purge_sync(self, mac: str, now: int | None = None) -> list[dict[str, Any]]:
        """Apply retention to one mat and return what is left.

        Retention also removes files the index cannot list, and a mat folder with nothing
        left is removed whole (its index file too), so no audio outlives the week.
        """
        now = int(time.time()) if now is None else int(now)
        mdir = self.mat_dir(mac)
        entries = self._read_index(mdir)
        self._apply_retention(mdir, entries, now)
        self._sweep_unlisted(mdir, entries, now)
        if entries:
            self._write_index(mdir, entries)
        elif mdir.is_dir():
            try:
                (mdir / _INDEX_FILE).unlink()
            except FileNotFoundError:
                pass
            except OSError:
                _LOGGER.warning("Could not delete an empty snoring clip index", exc_info=True)
            try:
                mdir.rmdir()  # fails (and is ignored) while a file is still inside
            except OSError:
                pass
        return self._as_list(entries)

    def folders_sync(self) -> list[str]:
        """Every mat folder on disk (``mac without colons``), configured or not."""
        try:
            names = sorted(os.listdir(self.root_dir))
        except OSError:
            return []
        return [n for n in names if _MAC_KEY_RE.fullmatch(n) and (self.root_dir / n).is_dir()]

    def load_all_sync(self, now: int | None = None) -> dict[str, list[dict[str, Any]]]:
        """Startup: apply retention to every mat folder; ``{mac without colons: clips}``."""
        out: dict[str, list[dict[str, Any]]] = {}
        for name in self.folders_sync():
            try:
                out[name] = self.purge_sync(name, now)
            except OSError:
                _LOGGER.warning("Could not load snoring clips for one mat", exc_info=True)
        return out

    def delete_sync(self, mac: str, epoch: Any = None) -> dict[str, Any]:
        """Delete one clip, or every clip of the mat when ``epoch`` is None."""
        mdir = self.mat_dir(mac)
        entries = self._read_index(mdir)
        targets = list(entries) if epoch is None else [valid_epoch(epoch)]
        deleted = 0
        for e in targets:
            try:
                (mdir / f"{e}.wav").unlink()
                deleted += 1
            except FileNotFoundError:
                pass
            entries.pop(e, None)
        if entries or (mdir / _INDEX_FILE).exists():
            self._write_index(mdir, entries)
        return {"deleted": deleted, "index": self._as_list(entries)}

    def read_wav_sync(
        self, mac: str, epoch: Any, sound: str = "raw", now: int | None = None
    ) -> bytes | None:
        """WAV bytes of one clip in one of ``SOUNDS``, or None when it does not exist."""
        wav = self._read_file(mac, epoch)
        parsed = None if wav is None or sound == "raw" else _wav_samples(wav)
        if parsed is None:
            return wav
        from .snore_audio import clean_wav, original_wav  # numpy, only loaded when a clip is played

        if sound == "original":
            return original_wav(*parsed)
        entries = self._read_index(self.mat_dir(mac))
        own = valid_epoch(epoch)
        oldest = max(own - SAME_NIGHT_S, (int(time.time()) if now is None else int(now)) - self.keep_seconds)
        night = [
            (*other, entries[e]["shift"])
            for e in entries
            if e != own and oldest <= e <= own + SAME_NIGHT_S and "shift" in entries[e]
            if (other := _wav_samples(self._read_file(mac, e) or b"")) is not None
        ]
        return clean_wav(*parsed, entries.get(own, {}).get("shift"), night)

    def _read_file(self, mac: str, epoch: Any) -> bytes | None:
        path = self.clip_path(mac, epoch)
        if path.is_symlink():
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None
