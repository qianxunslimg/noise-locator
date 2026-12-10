"""Thorough test suite for the NL01 protocol, DSP analyzer, simulator and API."""

import io
import math

import numpy as np
import pytest
from fastapi.testclient import TestClient
from scipy.io import wavfile

from server import app as app_module
from server import analyzer, protocol, simulator, storage
from server.analyzer import (
    analyze_event,
    analyze_piezo,
    bandpass_150_4000,
    detect_onset,
    extract_waveform_window,
    gcc_phat,
    parabolic_interp,
)
from server.protocol import (
    HEADER_SIZE,
    MAGIC,
    NL01Event,
    NL01Header,
    decode_event,
    encode_event,
)
from server.simulator import generate_event

client = TestClient(app_module.app)


# ---------------------------------------------------------------------------
# NL01 protocol
# ---------------------------------------------------------------------------
def _random_event(mic_n=200, piezo_n=100):
    header = NL01Header(
        timestamp_ms=123456789,
        mic_samples=mic_n,
        piezo_samples=piezo_n,
        pre_trigger_ms=100,
    )
    rng = np.random.RandomState(3)
    mic = (rng.randint(-32768, 32767, size=(mic_n, 2))).astype(np.int16)
    piezo = (rng.randint(-32768, 32767, size=(piezo_n, 2))).astype(np.int16)
    return NL01Event(header=header, mic_data=mic, piezo_data=piezo)


def test_header_size():
    assert HEADER_SIZE == 48


def test_encode_decode_roundtrip():
    ev = _random_event()
    raw = encode_event(ev)
    expected = HEADER_SIZE + (200 * 2 + 100 * 2) * 2
    assert len(raw) == expected

    out = decode_event(raw)
    assert out.header.timestamp_ms == ev.header.timestamp_ms
    assert out.header.mic_sample_rate == 48000
    assert out.header.piezo_sample_rate == 20000
    assert out.header.mic_spacing_mm == 800
    assert out.header.piezo_spacing_mm == 2800
    assert out.header.mic_valid and out.header.piezo_valid
    assert np.array_equal(out.mic_data, ev.mic_data)
    assert np.array_equal(out.piezo_data, ev.piezo_data)


def test_magic_and_version_defaults():
    header = NL01Header()
    assert header.magic == MAGIC == b"NL01"
    assert header.version == 1
    assert header.mic_sample_rate == 48000
    assert header.piezo_sample_rate == 20000
    assert header.mic_spacing_mm == 800
    assert header.piezo_spacing_mm == 2800


def test_decode_rejects_bad_magic():
    ev = _random_event()
    raw = encode_event(ev)
    raw = b"NOPE" + raw[4:]
    with pytest.raises(ValueError):
        decode_event(raw)


def test_decode_rejects_wrong_version():
    ev = _random_event()
    raw = encode_event(ev)
    raw = raw[:4] + (2).to_bytes(2, "little") + raw[6:]
    with pytest.raises(ValueError):
        decode_event(raw)


def test_decode_rejects_truncated():
    ev = _random_event()
    raw = encode_event(ev)
    with pytest.raises(ValueError):
        decode_event(raw[:HEADER_SIZE + 10])
    with pytest.raises(ValueError):
        decode_event(b"")
    with pytest.raises(ValueError):
        decode_event(b"short")


def test_decode_rejects_length_mismatch():
    ev = _random_event()
    raw = encode_event(ev)
    with pytest.raises(ValueError):
        decode_event(raw[:-2])  # drop one int16
    with pytest.raises(ValueError):
        decode_event(raw + b"\x00\x00")  # extra bytes


def test_decode_rejects_nonzero_reserved():
    ev = _random_event()
    raw = encode_event(ev)
    # reserved is the final 7 bytes of the header
    raw = raw[: HEADER_SIZE - 7] + b"\x01\x00\x00\x00\x00\x00\x00" + raw[HEADER_SIZE:]
    with pytest.raises(ValueError):
        decode_event(raw)


# ---------------------------------------------------------------------------
# GCC-PHAT delay accuracy
# ---------------------------------------------------------------------------
def _bandlimited_noise(n, fs, seed):
    rng = np.random.RandomState(seed)
    x = rng.randn(n)
    sos = analyzer._bandpass_sos(150.0, 4000.0, fs)
    from scipy.signal import sosfiltfilt

    return sosfiltfilt(sos, x)


def _fractional_delay(x, fs, delay_samples):
    """Apply a pure fractional delay via FFT phase shift (bandlimited)."""
    n = len(x)
    X = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    X = X * np.exp(-2j * np.pi * freqs * (delay_samples / fs))
    return np.fft.irfft(X, n)


def _gcc_lag(x, y, fs):
    cc, lags = gcc_phat(x, y, fs=fs)
    pk = int(np.argmax(np.abs(cc)))
    return float(lags[pk]) + parabolic_interp(cc, pk)


@pytest.mark.parametrize("true_delay", [0, 5, 24, 37, 112])
def test_gcc_phat_integer_delay_accuracy(true_delay):
    fs = 48000
    n = 16384
    x = _bandlimited_noise(n, fs, seed=5)
    # gaussian envelope so circular wrap is negligible
    t = np.arange(n)
    env = np.exp(-((t - n // 2) ** 2) / (2 * (n // 8) ** 2))
    x = x * env

    y = np.zeros_like(x)
    if true_delay >= 0:
        y[true_delay:] = x[: n - true_delay]
    else:
        y[: n + true_delay] = x[-true_delay:]
    y += np.random.RandomState(9).randn(n) * x.std() * 0.001

    lag = _gcc_lag(x, y, fs)
    error_ms = abs(lag - true_delay) / fs * 1000.0
    assert error_ms < 0.15, f"delay error {error_ms:.4f} ms (lag={lag}, true={true_delay})"


def test_gcc_phat_subsample_delay_accuracy():
    fs = 48000
    n = 16384
    x = _bandlimited_noise(n, fs, seed=6)
    t = np.arange(n)
    env = np.exp(-((t - n // 2) ** 2) / (2 * (n // 8) ** 2))
    x = x * env

    true_delay = 24.5  # fractional
    y = _fractional_delay(x, fs, true_delay)
    lag = _gcc_lag(x, y, fs)
    error_ms = abs(lag - true_delay) / fs * 1000.0
    assert error_ms < 0.15, f"fractional delay error {error_ms:.4f} ms"


def test_gcc_phat_positive_means_first_arg_leads():
    # x has a spike earlier than y -> x leads y -> positive lag
    x = np.array([0.0, 1.0, 0.0, 0.0, 0.0, 0.0])
    y = np.array([0.0, 0.0, 1.0, 0.0, 0.0, 0.0])
    cc, lags = gcc_phat(x, y)
    pk = int(np.argmax(np.abs(cc)))
    assert lags[pk] > 0


# ---------------------------------------------------------------------------
# piezo energy ratio & onset detection
# ---------------------------------------------------------------------------
def _piezo_impact(fs, delay_s, amp, noise=4.0, seed=7, n=8000):
    rng = np.random.RandomState(seed)
    x = rng.randn(n) * noise
    k = int(0.1 * fs) + int(round(delay_s * fs))
    dur = int(0.06 * fs)
    tt = np.arange(dur) / fs
    ring = amp * np.sin(2 * np.pi * 260.0 * tt) * np.exp(-tt * 90.0)
    x[k : k + dur] += ring
    return x


def test_detect_onset_finds_first_arrival():
    fs = 20000
    x = _piezo_impact(fs, 0.0, 8000.0, n=8000)
    onset = detect_onset(x, int(0.1 * fs))
    expected = int(0.1 * fs)
    assert onset is not None
    assert abs(onset - expected) < 5


def test_detect_onset_none_on_pure_noise():
    fs = 20000
    rng = np.random.RandomState(11)
    x = rng.randn(4000) * 4.0
    assert detect_onset(x, int(0.1 * fs)) is None


def test_piezo_energy_ratio_and_dt():
    fs = 20000
    atten = 10 ** (-15.0 / 20.0)
    ceiling = _piezo_impact(fs, 0.0, 8000.0, seed=21)
    floor = _piezo_impact(fs, 0.0008, 8000.0 * atten, seed=22)  # floor arrives later & quieter
    res = analyze_piezo(ceiling, floor, fs, pre_trigger_ms=100)

    assert res["active"]
    # positive dt_ms = ceiling arrived first
    assert 0.3 < res["dt_ms"] < 1.3, f"dt_ms={res['dt_ms']}"
    # ceiling louder -> positive energy ratio (~+15 dB)
    assert 8.0 < res["energy_ratio_db"] < 22.0, f"energy_ratio={res['energy_ratio_db']}"

    # mirrored case -> negative
    res2 = analyze_piezo(floor, ceiling, fs, pre_trigger_ms=100)
    assert res2["dt_ms"] < 0
    assert res2["energy_ratio_db"] < 0


# ---------------------------------------------------------------------------
# simulated scenarios classification
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "scenario,expected",
    [
        ("upstairs_impact", "UPSTAIRS"),
        ("downstairs_impact", "DOWNSTAIRS"),
        ("upstairs_airborne", "UPSTAIRS"),
        ("same_floor", "SAME_FLOOR"),
    ],
)
def test_scenario_classification(scenario, expected):
    ev = generate_event(scenario)
    a = analyze_event(ev)
    assert a["decision"]["classification"] == expected
    assert 0.0 <= a["decision"]["confidence"] <= 100.0


def test_scenario_physical_delays():
    ev = generate_event("upstairs_impact")
    a = analyze_event(ev)
    # piezo dt ~ +0.8 ms, mic dt ~ +2.33 ms
    assert 0.4 < a["piezo"]["dt_ms"] < 1.2
    assert 2.0 < a["mic"]["dt_ms"] < 2.7
    assert a["mic"]["elevation_deg"] > 45.0


# ---------------------------------------------------------------------------
# waveform window extraction
# ---------------------------------------------------------------------------
def test_extract_waveform_window_exact_when_zoomed():
    ev = generate_event("upstairs_impact")
    w = extract_waveform_window(ev, -5.0, 5.0, max_points=1200)
    # zoomed window should not need decimation -> t and channels same length
    assert w["start_ms"] == -5.0 and w["end_ms"] == 5.0
    assert len(w["t_mic_ms"]) == len(w["mic_top"]) == len(w["mic_bottom"])
    assert len(w["t_piezo_ms"]) == len(w["piezo_ceiling"]) == len(w["piezo_floor"])


def test_extract_waveform_window_decimates_long_window():
    ev = generate_event("upstairs_impact")
    w = extract_waveform_window(ev, -20.0, 80.0, max_points=600)
    assert len(w["mic_top"]) <= 600
    assert len(w["mic_bottom"]) <= 600
    assert len(w["piezo_ceiling"]) <= 600
    assert len(w["piezo_floor"]) <= 600


def test_extract_waveform_window_rejects_bad_range():
    ev = generate_event("upstairs_impact")
    with pytest.raises(ValueError):
        extract_waveform_window(ev, 10.0, 10.0)
    with pytest.raises(ValueError):
        extract_waveform_window(ev, 20.0, 10.0)


# ---------------------------------------------------------------------------
# API: simulate + ingest + list + get + waveform + audio + delete
# ---------------------------------------------------------------------------
def _simulate(scenario):
    resp = client.post("/api/simulate", json={"scenario": scenario})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_api_simulate_all_scenarios():
    for sc in ["upstairs_impact", "downstairs_impact", "upstairs_airborne", "same_floor"]:
        data = _simulate(sc)
        assert data["id"]
        assert data["decision"]["classification"] in (
            "UPSTAIRS",
            "DOWNSTAIRS",
            "SAME_FLOOR",
            "UNCERTAIN",
        )


def test_api_simulate_rejects_unknown_scenario():
    resp = client.post("/api/simulate", json={"scenario": "bogus"})
    assert resp.status_code == 400


def test_api_ingest_raw_bytes():
    ev = generate_event("downstairs_impact")
    resp = client.post(
        "/api/events/ingest",
        content=ev.encode(),
        headers={"content-type": "application/octet-stream"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["decision"]["classification"] == "DOWNSTAIRS"


def test_api_ingest_rejects_invalid_bytes():
    resp = client.post(
        "/api/events/ingest",
        content=b"garbage-not-nl01",
        headers={"content-type": "application/octet-stream"},
    )
    assert resp.status_code == 400


def test_api_list_events():
    _simulate("upstairs_impact")
    resp = client.get("/api/events")
    assert resp.status_code == 200
    assert isinstance(resp.json()["events"], list)
    assert len(resp.json()["events"]) >= 1


def test_api_get_event_with_waveforms():
    data = _simulate("upstairs_impact")
    eid = data["id"]
    resp = client.get(f"/api/events/{eid}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["decision"]["classification"] == "UPSTAIRS"
    assert "waveforms" in body
    assert "overview" in body["waveforms"]
    assert "onset_zoom" in body["waveforms"]
    for key in ("mic_top", "mic_bottom", "piezo_ceiling", "piezo_floor"):
        assert key in body["waveforms"]["onset_zoom"]


def test_api_waveform_zoom_endpoint():
    data = _simulate("upstairs_airborne")
    eid = data["id"]
    resp = client.get(
        f"/api/events/{eid}/waveform",
        params={"start_ms": -10.0, "end_ms": 10.0, "max_points": 600},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["start_ms"] == -10.0
    assert body["end_ms"] == 10.0
    assert len(body["mic_top"]) <= 600
    assert len(body["piezo_ceiling"]) <= 600


def test_api_waveform_rejects_bad_range():
    data = _simulate("same_floor")
    eid = data["id"]
    resp = client.get(
        f"/api/events/{eid}/waveform",
        params={"start_ms": 10.0, "end_ms": 5.0},
    )
    assert resp.status_code == 400


def test_api_audio_wav_endpoint():
    data = _simulate("upstairs_impact")
    eid = data["id"]
    resp = client.get(f"/api/events/{eid}/audio.wav")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("audio/wav")
    assert resp.content[:4] == b"RIFF"

    # parse and check it is a 48 kHz stereo int16 WAV
    sr, arr = wavfile.read(io.BytesIO(resp.content))
    assert sr == 48000
    assert arr.ndim == 2 and arr.shape[1] == 2
    assert arr.dtype == np.int16


def test_api_delete_event():
    data = _simulate("same_floor")
    eid = data["id"]
    resp = client.delete(f"/api/events/{eid}")
    assert resp.status_code == 200
    assert client.get(f"/api/events/{eid}").status_code == 404
    assert client.delete(f"/api/events/{eid}").status_code == 404


# ---------------------------------------------------------------------------
# calibration API
# ---------------------------------------------------------------------------
def test_calibration_defaults_and_update():
    resp = client.get("/api/calibration")
    assert resp.status_code == 200
    cal = resp.json()
    assert cal["piezo_ceiling_gain"] == 1.0
    assert cal["mic_top_gain"] == 1.0

    resp = client.post(
        "/api/calibration",
        json={"mic_top_gain": 2.5, "piezo_floor_gain": 0.5},
    )
    assert resp.status_code == 200
    cal = resp.json()
    assert cal["mic_top_gain"] == 2.5
    assert cal["piezo_floor_gain"] == 0.5
    # unmodified keys retain defaults
    assert cal["piezo_ceiling_gain"] == 1.0

    # persisted
    assert client.get("/api/calibration").json()["mic_top_gain"] == 2.5


def test_calibration_rejects_non_object():
    resp = client.post("/api/calibration", json=["not", "a", "dict"])
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# storage: on-disk layout
# ---------------------------------------------------------------------------
def test_storage_writes_event_files():
    ev = generate_event("upstairs_impact")
    a = analyze_event(ev)
    result = storage.save_event(ev, a)
    eid = result["id"]
    folder = storage._event_folder(eid)
    import os

    assert os.path.exists(os.path.join(folder, "event.nl01"))
    assert os.path.exists(os.path.join(folder, "audio.wav"))
    assert os.path.exists(os.path.join(folder, "analysis.json"))
    assert os.path.exists(storage.DB_PATH)
    assert os.path.exists(storage.CALIBRATION_PATH)
