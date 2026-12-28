"""A snoring clip made ready for listening: the room's steady noise turned down, the snoring left alone.

A noise machine, a fan or mains hum sounds the same all the time; snoring has pauses (the mat only records sound that
comes and goes like breathing). So the quietest tenth of a clip tells, pitch by pitch, how loud the steady noise is.
What rises above that keeps its level, the rest is turned down by 18 dB, never to silence. Where a clip has no pause, the
other clips of the same night tell what the room sounds like, so one long snore is not taken for noise.

What a mattress lets through of a snore lies mostly below 200 Hz, where the speaker of a phone plays nothing. The sound
that stood out therefore also gets overtones, the way small speakers make bass audible.

Method, numbers and tests: ``docs/ARCHITECTURE.md``, "Listening to a clip". This module needs numpy and is imported only
when a clip is played. It never changes a stored clip.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import math

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .snore_clips import wav_bytes

# The rate handed to the player: browsers do not play the 1,019 Hz of a long clip.
PLAYER_RATE_HZ = 8152
# A quiet clip is played louder, up to this peak and this gain.
TARGET_PEAK = 23000
MAX_GAIN = 256.0
# A shorter clip does not tell snoring from noise and is played as recorded.
MIN_SECONDS = 1.0

_WINDOW_S = 0.25  # tells the pitches of a hum apart and is shorter than a snore
_QUIETEST, _LOUDEST = 0.10, 0.90  # shares of the moments: the first tells how loud the steady noise is
_QUIETEST_OF_STEADY = 0.52  # the quietest tenth of a steady noise has this share of its mean power
_TURNED_DOWN = 10 ** (-18 / 20)
# From which power above the steady noise a sound begins to pass and from which it passes whole: at one pitch, and
# as the mean of 13 neighbouring pitches, where a faint but broad sound shows earlier.
_ONE_PITCH = (1, 2.2, 4.5)
_MANY_PITCHES = (6, 1.5, 2.6)
# The night's other clips: over 25 pitches (100 Hz) together 2 dB of difference is taken as chance, at a single pitch
# 6 dB, against the loudest of the five around it (a hum does not keep its pitch to the hertz).
_NIGHT_BROAD = (12, 1.6)
_NIGHT_SINGLE = (2, 4.0)
# They only count where the sound is uneven. A noise that holds its level through the whole clip is the room's, also when
# it ran during this clip only (heating, a fan). Its loudest tenth has 3 times the power of its quietest (seldom 5), a
# snore without a pause 6 to 30 times: from which ratio on they count and from which fully, over 13 pitches and at one.
_UNEVEN = ((6, 4.0, 6.0), (0, 8.0, 12.0))
_LOWEST_HZ = 30
_SNORE_HZ = (35, 200)
_OVERTONES_HZ = (200, 900)
# The coder's smallest step is 7: a clip that never leaves it holds no sound (a muted microphone) and tells nothing.
_SILENT_PEAK = 8


def _around(values: np.ndarray, reach: int, axis: int) -> np.ndarray:
    """Each value averaged with its ``reach`` neighbours on both sides."""
    pad = [(0, 0), (0, 0)]
    pad[axis] = (reach, reach)
    return sliding_window_view(np.pad(values, pad, mode="edge"), 2 * reach + 1, axis=axis).mean(axis=-1)


def _window(size: int) -> np.ndarray:
    return np.sqrt(np.hanning(size + 1)[:size])


def _spectrum(samples: Sequence[int], size: int) -> np.ndarray:
    """Moments (rows, a quarter window apart) by pitches (columns)."""
    hop = size // 4
    padded = np.concatenate([np.zeros(size), np.asarray(samples, dtype=float), np.zeros(size + hop)])
    starts = hop * np.arange((len(padded) - size) // hop)
    return np.fft.rfft(padded[starts[:, None] + np.arange(size)] * _window(size), axis=1)


def _sound(spectrum: np.ndarray, size: int, times: int, length: int) -> np.ndarray:
    """The ``length`` samples of a spectrum again, at ``times`` their rate."""
    long, hop = size * times, size * times // 4
    wide = np.zeros((len(spectrum), long // 2 + 1), dtype=complex)
    wide[:, : size // 2] = spectrum[:, : size // 2]
    out = np.zeros(hop * len(spectrum) + long)
    for row, moment in enumerate(np.fft.irfft(wide, long, axis=1) * _window(long) * times):
        out[hop * row : hop * row + long] += moment
    return out[long : long + length * times] / 2  # four overlapping squared windows add up to 2


def _steady_level(spectrum: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Power of the steady noise at each pitch, from the quietest moments that lie wholly inside the clip, and how many
    times louder the loudest moments are."""
    power = _around(_around(np.abs(spectrum) ** 2, 2, 0), 1, 1)[4:-4] + 1e-9
    quietest, loudest = np.quantile(power, (_QUIETEST, _LOUDEST), axis=0)
    return quietest / _QUIETEST_OF_STEADY, loudest / quietest


def _nearby(ratio: np.ndarray, reach: int) -> np.ndarray:
    """Geometric mean of each ratio and its ``reach`` neighbours on both sides."""
    return np.exp(_around(np.log(ratio)[None], reach, 1)[0])


def _held_down(own: np.ndarray, swing: np.ndarray, others: Sequence[np.ndarray]) -> np.ndarray:
    """``own`` steady level, lowered at the uneven pitches where another clip of the night shows a quieter room."""
    lowest = own
    for other in others:
        reach, chance = _NIGHT_BROAD
        lowest = np.minimum(lowest, own * _nearby(other / own, reach) * chance)
        reach, chance = _NIGHT_SINGLE
        around = sliding_window_view(np.pad(other, reach, mode="edge"), 2 * reach + 1)
        lowest = np.minimum(lowest, around.max(axis=-1) * chance)
    uneven = np.max([(_nearby(swing, reach) - some) / (full - some) for reach, some, full in _UNEVEN], axis=0)
    return own * (lowest / own) ** uneven.clip(0, 1)


def _standing_out(loudness: np.ndarray) -> np.ndarray:
    """0 (steady noise) to 1 (stands out) for every moment and pitch; ``loudness`` is power over the steady level."""
    calm = _around(loudness, 2, 0)
    share = np.zeros_like(loudness)
    for reach, closed, whole in (_ONE_PITCH, _MANY_PITCHES):
        root = np.sqrt(_around(calm, reach, 1))
        share = np.maximum(share, (root - math.sqrt(closed)) / (math.sqrt(whole) - math.sqrt(closed)))
    # open one moment early and close one moment late: the first and last bit of a snore are its faintest
    return sliding_window_view(np.pad(share.clip(0, 1), ((1, 1), (0, 0))), 3, axis=0).max(axis=-1)


def _band(sound: np.ndarray, rate: int, low: float, high: float) -> np.ndarray:
    hz = np.fft.rfftfreq(len(sound), 1 / rate)
    keep = np.clip(4 * hz / low - 3, 0, 1) * np.clip(5 - 4 * hz / high, 0, 1)
    return np.fft.irfft(np.fft.rfft(sound) * keep, len(sound))


def _overtones(sound: np.ndarray, rate: int) -> np.ndarray:
    """Overtones two to eight of what ``sound`` has at the pitches of a snore, as far as it lacks its own."""
    low = _band(sound, rate, *_SNORE_HZ)
    turning = np.fft.fft(low)
    turning[len(low) // 2 + 1 :] = 0
    turning[1 : (len(low) + 1) // 2] *= 2
    turning = np.fft.ifft(turning)
    level = np.abs(turning)
    turn = turning / np.maximum(level, 1e-9)
    tones, order_turn = np.zeros(len(low)), turn
    for order in range(2, 9):
        order_turn = order_turn * turn
        # the phases are spread so that the overtones do not add up to sharp peaks
        tones += np.real(level * order_turn * np.exp(1j * math.pi * order**2 / 7)) / math.sqrt(order)
    tones = _band(tones, rate, *_OVERTONES_HZ)
    missing = (low**2).sum() / 2 - (_band(sound, rate, *_OVERTONES_HZ) ** 2).sum()
    return tones * math.sqrt(max(0.0, missing) / max((tones**2).sum(), 1e-9))


def _sizes(rate: int) -> tuple[int, int]:
    """Samples in a window (a power of two) and how many times its rate the clip is played at."""
    return 2 ** round(math.log2(rate * _WINDOW_S)), max(1, round(PLAYER_RATE_HZ / rate))


def _peak(samples: Sequence[int]) -> int:
    return max(max(samples), -min(samples))


def playback_gain(samples: Sequence[int]) -> float:
    """Factor the untouched clip is played with (1.0 = as recorded)."""
    return max(1.0, min(MAX_GAIN, TARGET_PEAK / max(1, _peak(samples))))


def _wav(sound: np.ndarray, rate: int) -> bytes:
    return wav_bytes(np.rint(sound).clip(-32768, 32767).astype(int).tolist(), rate)


def original_wav(rate: int, samples: Sequence[int]) -> bytes:
    """The clip as recorded, only louder."""
    size, times = _sizes(rate)
    return _wav(_sound(_spectrum(samples, size), size, times, len(samples)) * playback_gain(samples), rate * times)


def clean_wav(
    rate: int,
    samples: Sequence[int],
    shift: int | None = None,
    night: Iterable[tuple[int, Sequence[int], int]] = (),
) -> bytes:
    """The clip with the room's steady noise turned down. Apart from the overtones nothing in it is louder than in
    ``original_wav``, so a clip of nothing but noise plays quietly.

    ``night`` holds ``(rate, samples, shift)`` of the other clips of that night. The shift is the one the mat recorded
    with: it makes clips of different level comparable. Without one, and for clips at another rate, nothing is compared.
    """
    if len(samples) < rate * MIN_SECONDS:
        return original_wav(rate, samples)
    size, times = _sizes(rate)
    spectrum = _spectrum(samples, size)
    steady, swing = _steady_level(spectrum)
    if shift is not None:
        steady = _held_down(
            steady,
            swing,
            [
                _steady_level(_spectrum(other, size))[0] * 4.0 ** (other_shift - shift)
                for other_rate, other, other_shift in night
                if other_rate == rate and len(other) >= rate * MIN_SECONDS and _peak(other) > _SILENT_PEAK
            ],
        )
    share = _standing_out(np.abs(spectrum) ** 2 / steady)
    spectrum[:, : math.ceil(_LOWEST_HZ * size / rate)] = 0
    clean = spectrum * np.maximum(share, _TURNED_DOWN)
    sound = _sound(clean, size, times, len(samples))
    sound += _overtones(_sound(clean * share, size, times, len(samples)), rate * times)
    return _wav(sound * min(TARGET_PEAK / max(1.0, np.abs(sound).max()), playback_gain(samples)), rate * times)
