"""Synthetic NL01 event generator for the four canonical scenarios.

Physical model:
- structure-borne (piezo) delay = piezo_spacing / 3500 m/s
- airborne (mic) delay       = mic_spacing / 343 m/s
- ceiling/floor attenuation 12-18 dB for impacts
- damped ringing + room echoes + background noise
"""

from __future__ import annotations

import numpy as np
from scipy.signal import butter, sosfiltfilt

from .protocol import (
    NL01Event,
    NL01Header,
    FLAG_SIMULATED,
    TRIGGER_MANUAL,
)

SPEED_OF_SOUND = 343.0
SPEED_OF_CONCRETE = 3500.0

MIC_SR = 48000
PIEZO_SR = 20000
MIC_SPACING_MM = 800
PIEZO_SPACING_MM = 2800

SCENARIOS = ("upstairs_impact", "downstairs_impact", "upstairs_airborne", "same_floor")

DURATION_S = 0.40
PRE_TRIGGER_MS = 100
TOTAL_SAMPLES_MIC = int(MIC_SR * DURATION_S)
TOTAL_SAMPLES_PIEZO = int(PIEZO_SR * DURATION_S)


def _bandpass_sos(low, high, fs):
    nyq = 0.5 * fs
    return butter(4, [low / nyq, high / nyq], btype="bandpass", output="sos")


def _resonant_impact(fs: int, n: int, f0: float, decay: float, rng: np.random.RandomState) -> np.ndarray:
    """A broadband transient convolved with a damped resonator + a decaying mode."""
    t = np.arange(n) / fs
    sig = np.zeros(n)
    sig[0] = 1.0
    # resonant band (broad)
    sos = _bandpass_sos(max(60.0, f0 * 0.3), f0 * 2.5, fs)
    sig = sosfiltfilt(sos, sig)
    # decaying sinusoid component
    ring = np.exp(-t * decay) * np.sin(2.0 * np.pi * f0 * t)
    sig = sig + 0.6 * ring
    # random phase jitter for realism
    sig = sig * (1.0 + 0.05 * rng.randn(n))
    return sig


def _acoustic_burst(fs: int, n: int, rng: np.random.RandomState, seed: int) -> np.ndarray:
    """Band-limited (150-4000 Hz) noise burst with a short envelope."""
    burst = rng.randn(n)
    sos = _bandpass_sos(150.0, 4000.0, fs)
    burst = sosfiltfilt(sos, burst)
    # short attack / decay envelope (~30 ms)
    env = np.ones(n)
    attack = int(fs * 0.003)
    release = int(fs * 0.030)
    env[:attack] = np.linspace(0.0, 1.0, attack)
    if n > attack + release:
        env[attack + release :] = 0.0
        env[attack : attack + release] = np.linspace(1.0, 0.0, release)
    burst = burst * env
    burst /= np.max(np.abs(burst)) + 1e-12
    return burst


def _place(sig: np.ndarray, delay_samples: int, gain: float) -> np.ndarray:
    """Insert a signal at a sample delay with linear gain, returning a same-length buffer."""
    out = np.zeros_like(sig)
    n = len(sig)
    start = max(0, delay_samples)
    src_start = max(0, -delay_samples)
    length = min(n - start, n - src_start)
    if length > 0:
        out[start : start + length] = sig[src_start : src_start + length] * gain
    return out


def _add_echoes(sig: np.ndarray, fs: int, echoes: list[tuple[int, float]], rng) -> np.ndarray:
    out = sig.copy()
    for delay_samples, amp in echoes:
        out += _place(sig, delay_samples, amp)
    return out


def _db_to_lin(db: float) -> float:
    return 10.0 ** (db / 20.0)


def _build_event(
    scenario: str,
    timestamp_ms: int,
    seed: int,
) -> NL01Event:
    rng = np.random.RandomState(seed)

    mic_n = TOTAL_SAMPLES_MIC
    piezo_n = TOTAL_SAMPLES_PIEZO

    mic_top = np.zeros(mic_n)
    mic_bottom = np.zeros(mic_n)
    piezo_ceiling = np.zeros(piezo_n)
    piezo_floor = np.zeros(piezo_n)

    # background noise
    mic_top += rng.randn(mic_n) * 8.0
    mic_bottom += rng.randn(mic_n) * 8.0
    piezo_ceiling += rng.randn(piezo_n) * 4.0
    piezo_floor += rng.randn(piezo_n) * 4.0

    # physical delays (in seconds), positive = top/ceiling leads
    piezo_dt_s = PIEZO_SPACING_MM / 1000.0 / SPEED_OF_CONCRETE  # ~0.8 ms
    mic_dt_s = MIC_SPACING_MM / 1000.0 / SPEED_OF_SOUND  # ~2.33 ms

    impact_amp = 24000.0  # int16-scale amplitude
    airborne_amp = 12000.0

    if scenario == "upstairs_impact":
        piezo_c = _resonant_impact(PIEZO_SR, piezo_n, 260.0, 90.0, rng) * impact_amp
        piezo_f = _resonant_impact(PIEZO_SR, piezo_n, 260.0, 90.0, rng) * impact_amp * _db_to_lin(-15.0)
        delay_c = int(PRE_TRIGGER_MS / 1000.0 * PIEZO_SR)
        delay_f = delay_c + int(round(piezo_dt_s * PIEZO_SR))
        piezo_ceiling += _place(piezo_c, delay_c, 1.0)
        piezo_floor += _place(piezo_f, delay_f, 1.0)

        burst = _acoustic_burst(MIC_SR, mic_n, rng, seed) * airborne_amp
        mic_top += _add_echoes(
            _place(burst, int(PRE_TRIGGER_MS / 1000.0 * MIC_SR), 1.0),
            MIC_SR, [(int(0.015 * MIC_SR), 0.35), (int(0.030 * MIC_SR), 0.2)], rng,
        )
        mic_bottom += _place(
            burst * _db_to_lin(-3.0),
            int(PRE_TRIGGER_MS / 1000.0 * MIC_SR) + int(round(mic_dt_s * MIC_SR)),
            1.0,
        )

    elif scenario == "downstairs_impact":
        piezo_c = _resonant_impact(PIEZO_SR, piezo_n, 260.0, 90.0, rng) * impact_amp * _db_to_lin(-15.0)
        piezo_f = _resonant_impact(PIEZO_SR, piezo_n, 260.0, 90.0, rng) * impact_amp
        delay_f = int(PRE_TRIGGER_MS / 1000.0 * PIEZO_SR)
        delay_c = delay_f + int(round(piezo_dt_s * PIEZO_SR))
        piezo_ceiling += _place(piezo_c, delay_c, 1.0)
        piezo_floor += _place(piezo_f, delay_f, 1.0)

        burst = _acoustic_burst(MIC_SR, mic_n, rng, seed) * airborne_amp
        mic_bottom += _add_echoes(
            _place(burst, int(PRE_TRIGGER_MS / 1000.0 * MIC_SR), 1.0),
            MIC_SR, [(int(0.015 * MIC_SR), 0.35), (int(0.030 * MIC_SR), 0.2)], rng,
        )
        mic_top += _place(
            burst * _db_to_lin(-3.0),
            int(PRE_TRIGGER_MS / 1000.0 * MIC_SR) + int(round(mic_dt_s * MIC_SR)),
            1.0,
        )

    elif scenario == "upstairs_airborne":
        # very faint structure-borne coupling (noise-like), strong acoustic signal
        piezo_ceiling += rng.randn(piezo_n) * 4.0
        piezo_floor += rng.randn(piezo_n) * 4.0

        burst = _acoustic_burst(MIC_SR, mic_n, rng, seed) * airborne_amp
        top_delay = int(PRE_TRIGGER_MS / 1000.0 * MIC_SR)
        mic_top += _add_echoes(
            _place(burst, top_delay, 1.0),
            MIC_SR, [(int(0.020 * MIC_SR), 0.4), (int(0.040 * MIC_SR), 0.25)], rng,
        )
        mic_bottom += _place(
            burst * _db_to_lin(-2.0),
            top_delay + int(round(mic_dt_s * MIC_SR)),
            1.0,
        )

    elif scenario == "same_floor":
        # source horizontally adjacent: near-simultaneous arrival at top/bottom
        piezo_c = _resonant_impact(PIEZO_SR, piezo_n, 300.0, 80.0, rng) * impact_amp * 0.5
        piezo_f = _resonant_impact(PIEZO_SR, piezo_n, 300.0, 80.0, rng) * impact_amp * 0.5
        delay = int(PRE_TRIGGER_MS / 1000.0 * PIEZO_SR)
        piezo_ceiling += _place(piezo_c, delay + 1, 1.0)
        piezo_floor += _place(piezo_f, delay, 1.0)

        burst = _acoustic_burst(MIC_SR, mic_n, rng, seed) * airborne_amp
        base = int(PRE_TRIGGER_MS / 1000.0 * MIC_SR)
        mic_top += _add_echoes(
            _place(burst, base, 1.0),
            MIC_SR, [(int(0.020 * MIC_SR), 0.4), (int(0.045 * MIC_SR), 0.3)], rng,
        )
        mic_bottom += _add_echoes(
            _place(burst, base + 1, 0.9),
            MIC_SR, [(int(0.018 * MIC_SR), 0.4), (int(0.042 * MIC_SR), 0.3)], rng,
        )

    else:
        raise ValueError(f"unknown scenario: {scenario}")

    # clip to int16 range
    def _to_i16(x):
        return np.clip(np.round(x), -32768, 32767).astype(np.int16)

    mic = np.stack([_to_i16(mic_top), _to_i16(mic_bottom)], axis=1)
    piezo = np.stack([_to_i16(piezo_ceiling), _to_i16(piezo_floor)], axis=1)

    header = NL01Header(
        timestamp_ms=timestamp_ms,
        flags=FLAG_SIMULATED,
        mic_sample_rate=MIC_SR,
        mic_samples=mic_n,
        piezo_sample_rate=PIEZO_SR,
        piezo_samples=piezo_n,
        pre_trigger_ms=PRE_TRIGGER_MS,
        mic_spacing_mm=MIC_SPACING_MM,
        piezo_spacing_mm=PIEZO_SPACING_MM,
        trigger_source=TRIGGER_MANUAL,
    )
    return NL01Event(header=header, mic_data=mic, piezo_data=piezo)


def generate_event(scenario: str, timestamp_ms: int = 0, seed: int = 42) -> NL01Event:
    """Generate a synthetic NL01Event for the given scenario."""
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario: {scenario!r} (expected one of {SCENARIOS})")
    return _build_event(scenario, timestamp_ms, seed)
