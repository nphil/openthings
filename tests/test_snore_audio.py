"""Listening to a snoring clip: the room's steady noise goes down, the snoring stays (snore_audio.py).

The room and the snoring are made up: a motor hum with mains hum, low rumble and hiss, at the proportions of real clips,
and bursts of throat flutter. Both are known apart, so the tests can tell what happened to each.
"""

from __future__ import annotations

import io
import math
from pathlib import Path
import sys
import wave

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings.snore_audio import PLAYER_RATE_HZ, clean_wav, original_wav

# (rate, seconds) of the clips firmware 109 to 128 and 129 record
SHORT, LONG = (4076, 4.12), (1019, 16.49)
BREATH_S = 4.3


def room(rate: int, seconds: float, seed: int = 1, level: float = 300.0) -> np.ndarray:
    """A noise machine through a mattress: steady all the time."""
    rng = np.random.default_rng(seed)
    count = round(rate * seconds)
    t = np.arange(count) / rate
    hz = np.fft.rfftfreq(count, 1 / rate)
    shape = 1 / (1 + (hz / 45) ** 2) + 0.05
    noise = np.fft.irfft(np.fft.rfft(rng.normal(size=count)) * shape, count)
    hum = sum(a * np.sin(2 * math.pi * f * t + rng.uniform(0, 6)) for f, a in ((54.9, 1.0), (109.8, 0.15), (119.4, 0.3)))
    both = noise / noise.std() + 0.8 * hum
    return both * level / both.std()


def snoring(rate: int, seconds: float, level: float, lasts: float = 1.4, pitch: float = 72.0, first: float = 1.0) -> np.ndarray:
    """Throat flutter with a few overtones, once a breath, ``level`` at its loudest (RMS)."""
    t = np.arange(round(rate * seconds)) / rate
    since = (t - first) % BREATH_S
    breath = np.where((t >= first) & (since < lasts), np.sin(math.pi * np.clip(since / lasts, 0, 1)) ** 0.5, 0.0)
    flutter = sum(np.sin(2 * math.pi * pitch * k * t + k) / k**2 for k in range(1, 6))
    return breath * flutter * level / flutter.std()


def to_clip(sound: np.ndarray) -> list[int]:
    return np.rint(sound).clip(-32768, 32767).astype(int).tolist()


def heard(wav: bytes) -> tuple[int, np.ndarray]:
    with wave.open(io.BytesIO(wav)) as w:
        return w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float)


def band(sound: np.ndarray, rate: int, low: float, high: float) -> np.ndarray:
    hz = np.fft.rfftfreq(len(sound), 1 / rate)
    return np.fft.irfft(np.fft.rfft(sound) * ((hz >= low) & (hz < high)), len(sound))


def level(sound: np.ndarray, rate: int, moments: np.ndarray) -> float:
    """RMS over the moments given as a mask of tenths of a second."""
    step = rate // 10
    rows = sound[: len(sound) // step * step].reshape(-1, step)[: len(moments)]
    return float(np.sqrt((rows[moments[: len(rows)]] ** 2).mean()))


def moments(rate: int, seconds: float, lasts: float = 1.4, first: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """(in the middle of a snore, well between two snores), a tenth of a second each."""
    t = np.arange(int(seconds * 10)) / 10 + 0.05
    since = (t - first) % BREATH_S
    middle = (t >= first) & (since > 0.25 * lasts) & (since < 0.75 * lasts)
    between = (t > 0.3) & (t < seconds - 0.4) & np.where(t < first, t < first - 0.4, (since > lasts + 0.4) & (since < BREATH_S - 0.4))
    return middle, between


def db(ratio: float) -> float:
    return 20 * math.log10(ratio)


@pytest.mark.parametrize(("rate", "seconds"), [SHORT, LONG])
@pytest.mark.parametrize("times_the_room", [1.5, 3, 10, 40])
def test_the_noise_between_snores_goes_down_and_the_snoring_keeps_its_level(
    rate: int, seconds: float, times_the_room: float
) -> None:
    noise, snore = room(rate, seconds), snoring(rate, seconds, 300 * times_the_room)
    clip = to_clip(noise + snore)
    during, between = moments(rate, seconds)
    out_rate, clean = heard(clean_wav(rate, clip, 2))
    _, before = heard(original_wav(rate, clip))

    def contrast(sound: np.ndarray, low: float, high: float) -> float:
        part = band(sound, out_rate, low, high)
        return db(level(part, out_rate, during) / level(part, out_rate, between))

    # the snoring's own pitches: louder against the room than before, by about as much as the room went down
    assert contrast(clean, 60, 200) - contrast(before, 60, 200) > 9
    # and the snoring itself: compare the shape of every breath with the one that went in
    step = out_rate // 10
    known = np.interp(np.arange(len(clean)) / out_rate, np.arange(len(snore)) / rate, np.abs(snore))[: len(clean) // step * step]
    went_in = known.reshape(-1, step).max(1)[: len(during)]
    came_out = np.abs(band(clean, out_rate, 60, 200))[: len(clean) // step * step].reshape(-1, step).max(1)[: len(during)]
    ratio = came_out[during[: len(came_out)]] / went_in[during[: len(went_in)]]
    assert db(ratio.min() / np.median(ratio)) > (-4 if times_the_room < 2 else -2.5), "no breath, and no part of one, is cut"


@pytest.mark.parametrize(("rate", "seconds"), [SHORT, LONG])
def test_steady_noise_alone_plays_quieter_than_before_not_louder(rate: int, seconds: float) -> None:
    clip = to_clip(room(rate, seconds))
    out_rate, clean = heard(clean_wav(rate, clip, 2))
    _, before = heard(original_wav(rate, clip))
    everywhere = np.ones(int(seconds * 10) - 4, dtype=bool)
    for low, high in ((40, 100), (100, 130), (130, 500)):
        change = db(level(band(clean, out_rate, low, high), out_rate, everywhere) / level(band(before, out_rate, low, high), out_rate, everywhere))
        assert change < -13, (low, high, change)


@pytest.mark.parametrize(("rate", "seconds"), [SHORT, LONG])
def test_a_clip_that_is_all_snoring_keeps_it_when_the_night_tells_what_the_room_sounds_like(rate: int, seconds: float) -> None:
    """Without a pause there is no quiet moment in the clip itself; another clip of the night has them."""
    t = np.arange(round(rate * seconds)) / rate
    flutter = sum(np.sin(2 * math.pi * 72 * k * t + k) / k**2 for k in range(1, 6))
    breath = 0.55 + 0.45 * np.sin(2 * math.pi * t / 2.1)  # in and out: down to a tenth, never silent
    clip = to_clip(room(rate, seconds) + 1500 * breath * flutter)
    other = to_clip(room(rate, seconds, seed=2) + snoring(rate, seconds, 900))
    before = heard(original_wav(rate, clip))[1]
    everywhere = np.ones(int(seconds * 10) - 4, dtype=bool)

    def played(night: list) -> float:
        """Loudness of the snoring's pitch against the untouched recording."""
        out_rate, clean = heard(clean_wav(rate, clip, 2, night))
        return db(level(band(clean, out_rate, 68, 76), out_rate, everywhere) / level(band(before, out_rate, 68, 76), out_rate, everywhere))

    alone, with_night = played([]), played([(rate, other, 2)])
    assert with_night > -6, "it only makes room for its overtones"
    assert played([(rate, [0] * len(other), 2)]) == alone, "a clip without sound tells nothing about the room"


@pytest.mark.parametrize(("rate", "seconds"), [SHORT, LONG])
@pytest.mark.parametrize("noise", ["hiss", "motor at 100 Hz", "motor at 250 Hz"])
def test_a_machine_that_ran_during_this_clip_only_is_still_noise(rate: int, seconds: float, noise: str) -> None:
    """Heating or a fan: the rest of the night shows a much quieter room, but what never changes is no snoring."""
    t = np.arange(round(rate * seconds)) / rate
    machine = 3 * room(rate, seconds, seed=5) if noise == "hiss" else 900 * np.sin(2 * math.pi * float(noise.split()[2]) * t)
    clip = to_clip(room(rate, seconds) + machine)
    night = [(rate, to_clip(room(rate, seconds, seed=seed) / 3 + snoring(rate, seconds, 900)), 2) for seed in (7, 8)]
    out_rate, clean = heard(clean_wav(rate, clip, 2, night))
    _, before = heard(original_wav(rate, clip))
    everywhere = np.ones(int(seconds * 10) - 4, dtype=bool)
    for low, high in ((40, 130), (130, 500), (40, 2000)):
        change = db(level(band(clean, out_rate, low, high), out_rate, everywhere) / level(band(before, out_rate, low, high), out_rate, everywhere))
        assert change < -12, (low, high, change)


@pytest.mark.parametrize(("rate", "seconds"), [SHORT, LONG])
def test_the_order_of_the_other_clips_does_not_matter(rate: int, seconds: float) -> None:
    t = np.arange(round(rate * seconds)) / rate
    long_snore = 2000 * (0.55 + 0.45 * np.sin(2 * math.pi * t / 2.1)) * np.sin(2 * math.pi * 72 * t)
    clip = to_clip(room(rate, seconds) + long_snore)
    others = [(rate, to_clip(room(rate, seconds, seed=n) * loud + 400 * np.sin(2 * math.pi * hum * t)), 2) for n, loud, hum in ((3, 0.1, 150), (4, 0.6, 300), (5, 0.3, 72))]
    assert clean_wav(rate, clip, 2, others) == clean_wav(rate, clip, 2, others[::-1])


def test_clips_recorded_at_another_level_are_compared_by_their_real_loudness() -> None:
    """The mat divides a loud clip by more: shift 4 instead of 2 stores the same room four times quieter."""
    rate, seconds = LONG
    t = np.arange(round(rate * seconds)) / rate
    long_snore = 1500 * (0.55 + 0.45 * np.sin(2 * math.pi * t / 2.1)) * np.sin(2 * math.pi * 72 * t)
    clip = to_clip(room(rate, seconds) + long_snore)
    other = room(rate, seconds, seed=2)
    alone = clean_wav(rate, clip, 2)

    def differs(one: bytes, two: bytes) -> float:
        (_, a), (_, b) = heard(one), heard(two)
        return float(np.abs(a - b).max() / np.abs(a).max())

    known = clean_wav(rate, clip, 2, [(rate, to_clip(other), 2)])
    assert differs(known, alone) > 0.1, "the room tells the snore from noise"
    assert differs(known, clean_wav(rate, clip, 2, [(rate, to_clip(other / 4), 4)])) < 0.02, "the same room at shift 4"
    assert differs(known, clean_wav(rate, clip, 2, [(rate, to_clip(other / 4), 2)])) > 0.05, "control: a quieter room"
    # clips that cannot be compared are left out
    assert clean_wav(rate, clip, 2, [(4076, to_clip(other), 2)]) == alone
    assert clean_wav(rate, clip, 2, [(rate, to_clip(other)[:500], 2)]) == alone
    assert clean_wav(rate, clip, None, [(rate, to_clip(other), 2)]) == alone


@pytest.mark.parametrize(("rate", "seconds"), [SHORT, LONG])
def test_a_small_speaker_can_play_what_stood_out(rate: int, seconds: float) -> None:
    """Snoring with nothing above 200 Hz, as a mattress leaves it: a phone's speaker starts at about 300 Hz."""
    t = np.arange(round(rate * seconds)) / rate
    low = snoring(rate, seconds, 900)
    clip = to_clip(room(rate, seconds) + band(low, rate, 0, 200))
    during, between = moments(rate, seconds)
    del t
    out_rate, clean = heard(clean_wav(rate, clip, 2))
    _, before = heard(original_wav(rate, clip))
    contrast = [db(level(s, out_rate, during) / level(s, out_rate, between)) for s in (band(x, out_rate, 300, 2000) for x in (before, clean))]
    assert contrast[0] < 4 and contrast[1] > 15, contrast


def test_sound_that_has_its_own_overtones_gets_none_added() -> None:
    rate, seconds = SHORT
    t = np.arange(round(rate * seconds)) / rate
    bright = snoring(rate, seconds, 600) + snoring(rate, seconds, 1200, pitch=430)
    clip = to_clip(room(rate, seconds) + bright)
    during, _ = moments(rate, seconds)
    out_rate, clean = heard(clean_wav(rate, clip, 2))
    _, before = heard(original_wav(rate, clip))
    del t
    ratio = [level(band(s, out_rate, 200, 900), out_rate, during) / level(band(s, out_rate, 60, 200), out_rate, during) for s in (before, clean)]
    assert abs(db(ratio[1] / ratio[0])) < 1, ratio


@pytest.mark.parametrize(("rate", "seconds"), [SHORT, LONG, (4076, 0.5), (1019, 1.2), (8000, 3.0)])
def test_every_clip_becomes_a_wav_of_the_same_length_that_browsers_play(rate: int, seconds: float) -> None:
    clip = to_clip(room(rate, seconds) + snoring(rate, seconds, 900, first=0.2))
    for wav in (clean_wav(rate, clip, 2), original_wav(rate, clip)):
        out_rate, sound = heard(wav)
        assert out_rate in (PLAYER_RATE_HZ, 8000)
        assert len(sound) / out_rate == pytest.approx(len(clip) / rate, abs=1e-9)
        assert np.abs(sound).max() > 1000


def test_a_clip_too_short_to_judge_plays_as_recorded() -> None:
    clip = to_clip(room(4076, 0.9) + snoring(4076, 0.9, 900, first=0.1))
    assert clean_wav(4076, clip, 2) == original_wav(4076, clip)


def test_the_original_is_the_recording_only_louder() -> None:
    for rate, seconds in (SHORT, LONG):
        clip = to_clip(room(rate, seconds) + snoring(rate, seconds, 900))
        out_rate, sound = heard(original_wav(rate, clip))
        every = sound[:: out_rate // rate][: len(clip)]
        gain = float(np.dot(every, clip) / np.dot(clip, clip))
        assert np.abs(every - gain * np.array(clip)).max() < 0.02 * np.abs(every).max()
        assert 22000 < np.abs(every).max() <= 23700


def test_silence_and_full_scale_stay_in_range() -> None:
    for rate, seconds in (SHORT, LONG):
        silent = [0] * round(rate * seconds)
        assert not heard(clean_wav(rate, silent, 2))[1].any()
        square = [32767 if (i // 9) % 2 else -32768 for i in range(round(rate * seconds))]
        for wav in (clean_wav(rate, square, 5), original_wav(rate, square)):
            assert np.isfinite(heard(wav)[1]).all()
        loud = to_clip(room(rate, seconds) + snoring(rate, seconds, 60000))
        sound = heard(clean_wav(rate, loud, 4))[1]
        assert np.abs(sound).max() <= 23001
