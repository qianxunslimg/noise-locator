"""真实审查问题的回归用例；每个用例使用独立的数据目录。"""

import io
import json
import zipfile

import numpy as np
import pytest
from fastapi.testclient import TestClient

from server import analyzer, storage
from server.app import app
from server.protocol import NL01Event, NL01Header
from server.simulator import generate_event


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path, monkeypatch):
    for key, value in {
        "DATA_DIR": tmp_path,
        "EVENTS_DIR": tmp_path / "events",
        "DB_PATH": tmp_path / "events.db",
        "CALIBRATION_PATH": tmp_path / "calibration.json",
    }.items():
        monkeypatch.setattr(storage, key, str(value))


@pytest.fixture
def client():
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.mark.parametrize("confidence", [30, 90, 100])
@pytest.mark.parametrize("direction", [-1, 1])
def test_opposite_modalities_are_uncertain(confidence, direction):
    piezo = {"active": True, "dt_ms": direction * 0.8,
             "ceiling": {"snr_db": 40}, "floor": {"snr_db": 40}}
    mic = {"active": True, "dt_ms": -direction * 800 / 343,
           "gcc_confidence": confidence}
    decision = analyzer.fuse(piezo, mic, 2800, 800)
    assert decision["classification"] == "UNCERTAIN"
    assert decision["confidence"] <= 40


def test_missing_onsets_cannot_be_same_floor():
    piezo = {"active": True, "dt_ms": None,
             "ceiling": {"snr_db": 40}, "floor": {"snr_db": 40}}
    mic = {"active": False, "dt_ms": None, "gcc_confidence": 0}
    assert analyzer.fuse(piezo, mic, 2800, 800)["classification"] == "UNCERTAIN"


@pytest.mark.parametrize("delay", [-37.2, -24.5, 24.25, 24.5, 37.2])
def test_production_mic_analysis_refines_fractional_delay_in_correct_direction(delay):
    fs, count = 48000, 16384
    top = analyzer.bandpass_150_4000(np.random.default_rng(123).normal(size=count), fs)
    top *= np.hanning(count)
    spectrum = np.fft.rfft(top) * np.exp(-2j * np.pi * np.fft.rfftfreq(count) * delay)
    bottom = np.fft.irfft(spectrum, count)
    observed = analyzer.analyze_mic(top, bottom, fs, 800)["dt_ms"] * fs / 1000
    assert abs(observed - delay) < 0.1  # 单位为采样点，覆盖原有插值符号反向问题。


def test_calibration_spacing_used_and_snapshotted(client):
    assert client.post("/api/calibration", json={"mic_spacing_mm": 600,
                                               "piezo_spacing_mm": 2500}).status_code == 200
    cal = client.get("/api/calibration").json()
    assert cal["mic_spacing_mm"] == 600
    data = client.post("/api/simulate", json={"scenario": "same_floor"}).json()
    assert data["spacing_mm"] == {"mic": 600, "piezo": 2500}
    client.post("/api/calibration", json={"mic_spacing_mm": 900})
    old = client.get("/api/events/" + data["id"]).json()
    assert old["calibration"]["mic_spacing_mm"] == 600


def test_partial_calibration_preserves_previous_values(client):
    client.post("/api/calibration", json={"mic_top_gain": 2.5})
    result = client.post("/api/calibration", json={"piezo_floor_gain": 0.5}).json()
    assert result["mic_top_gain"] == 2.5
    assert result["piezo_floor_gain"] == 0.5


@pytest.mark.parametrize("payload", [
    {"mic_top_gain": "abc"}, {"mic_top_gain": None}, {"mic_top_gain": True},
    {"mic_top_gain": -1}, {"mic_top_gain": "NaN"}, {"mic_top_gain": "Infinity"},
    {"mic_spacing_mm": 0}, {"mic_spacing_mm": 3.5}, {"unknown_gain": 2},
    {"mic_top_gain": 10**400},
])
def test_invalid_calibration_does_not_poison_saved_values(client, payload):
    before = client.get("/api/calibration").json()
    assert client.post("/api/calibration", json=payload).status_code == 400
    assert client.get("/api/calibration").json() == before


@pytest.mark.parametrize("samples,rate,pre", [(0, 48000, 0), (3, 48000, 0),
                                               (100, 8000, 0), (100, 48000, 500)])
def test_invalid_analysis_packet_is_400(client, samples, rate, pre):
    event = NL01Event(NL01Header(mic_sample_rate=rate, pre_trigger_ms=pre),
                      np.zeros((samples, 2), np.int16), np.zeros((samples, 2), np.int16))
    response = client.post("/api/events/ingest", content=event.encode())
    assert response.status_code == 400
    assert client.get("/api/events").json()["events"] == []


@pytest.mark.parametrize("value", ["bad", -1, None, True, 1.5, 2**64])
def test_invalid_simulation_timestamp_is_400(client, value):
    response = client.post("/api/simulate", json={"scenario": "same_floor", "timestamp_ms": value})
    assert response.status_code == 400


def test_decimation_preserves_actual_peak_times():
    t = np.arange(40, dtype=float)
    x = np.zeros(40)
    y = np.zeros(40)
    x[11] = 9
    y[18] = 8
    times, xs, ys = analyzer._minmax_decimate_pair(t, x, y, 8)
    assert len(times) <= 8
    assert times[np.argmax(xs)] == 11
    assert times[np.argmax(ys)] == 18
    np.testing.assert_array_equal(xs, x[times.astype(int)])
    np.testing.assert_array_equal(ys, y[times.astype(int)])


def test_waveform_before_recording_is_empty():
    event = generate_event("same_floor")
    result = analyzer.extract_waveform_window(event, -150, -110)
    assert result["t_mic_ms"] == result["mic_top"] == result["mic_bottom"] == []
    assert result["t_piezo_ms"] == result["piezo_ceiling"] == []


def test_waveform_has_relative_markers_and_real_mic_peaks(client):
    data = client.post("/api/simulate", json={"scenario": "downstairs_impact"}).json()
    detail = client.get("/api/events/" + data["id"]).json()
    assert detail["mic_top_peak"] == detail["mic"]["top"]["peak"]
    waveform = client.get(f"/api/events/{data['id']}/waveform?start_ms=-5&end_ms=5").json()
    assert min(waveform["markers_ms"].values()) == 0
    assert waveform["markers_ms"]["piezo_floor"] == 0
    assert waveform["markers_ms"]["piezo_ceiling"] > 0


def test_ingest_retries_are_idempotent(client):
    raw = generate_event("upstairs_impact").encode()
    headers = {"Idempotency-Key": "device-boot-event-1"}
    first = client.post("/api/events/ingest", content=raw, headers=headers)
    second = client.post("/api/events/ingest", content=raw, headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    assert len(client.get("/api/events").json()["events"]) == 1
    different = generate_event("downstairs_impact").encode()
    assert client.post("/api/events/ingest", content=different, headers=headers).status_code == 409


def test_export_contains_raw_data_and_calibration(client):
    data = client.post("/api/simulate", json={"scenario": "same_floor"}).json()
    result = client.get(f"/api/events/{data['id']}/export.zip")
    assert result.status_code == 200
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        assert {"event.nl01", "audio.wav", "analysis.json", "manifest.json"} <= set(archive.namelist())
        assert "calibration" in json.loads(archive.read("analysis.json"))


def test_optional_retention_and_pagination(client, monkeypatch):
    monkeypatch.setenv("NOISE_LOCATOR_MAX_EVENTS", "2")
    ids = [client.post("/api/simulate", json={"scenario": "same_floor"}).json()["id"] for _ in range(3)]
    first = client.get("/api/events?limit=1").json()
    second = client.get("/api/events?limit=1&offset=1").json()
    assert first["has_more"] and not second["has_more"]
    assert [first["events"][0]["id"], second["events"][0]["id"]] == ids[:0:-1]
    assert client.get("/api/events/" + ids[0]).status_code == 404


def test_failed_file_write_can_retry_same_key(client, monkeypatch):
    writer = storage._write_audio_wav
    def fail(*args):
        raise OSError("simulated disk failure")
    monkeypatch.setattr(storage, "_write_audio_wav", fail)
    raw = generate_event("same_floor").encode()
    headers = {"Idempotency-Key": "recoverable-write"}
    assert client.post("/api/events/ingest", content=raw, headers=headers).status_code == 500
    assert client.get("/api/events").json()["events"] == []
    monkeypatch.setattr(storage, "_write_audio_wav", writer)
    assert client.post("/api/events/ingest", content=raw, headers=headers).status_code == 200


def test_legacy_database_migrates_without_losing_events(client):
    import sqlite3
    storage.ensure_dirs()
    with sqlite3.connect(storage.DB_PATH) as conn:
        conn.execute("CREATE TABLE events (id TEXT PRIMARY KEY, timestamp_ms INTEGER NOT NULL, "
                     "created_at TEXT NOT NULL, simulated INTEGER NOT NULL DEFAULT 0, "
                     "classification TEXT, confidence REAL, onset_ms REAL, folder TEXT NOT NULL)")
        conn.execute("INSERT INTO events VALUES (?,0,'2026-01-01',0,'UNCERTAIN',20,100,?)",
                     ("a" * 32, storage._event_folder("a" * 32)))
    events = client.get("/api/events").json()["events"]
    assert events[0]["id"] == "a" * 32
    assert client.post("/api/simulate", json={"scenario": "same_floor"}).status_code == 200


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_nonfinite_waveform_range_is_400(client, value):
    eid = client.post("/api/simulate", json={"scenario": "same_floor"}).json()["id"]
    assert client.get(f"/api/events/{eid}/waveform?start_ms={value}&end_ms=5").status_code == 400


def test_huge_finite_waveform_range_is_clipped(client):
    eid = client.post("/api/simulate", json={"scenario": "same_floor"}).json()["id"]
    response = client.get(f"/api/events/{eid}/waveform?start_ms=-1e300&end_ms=1e300")
    assert response.status_code == 200
    assert 0 < len(response.json()["t_mic_ms"]) <= 1200


def test_ingest_missing_valid_flag_is_rejected(client):
    raw = bytearray(generate_event("same_floor").encode())
    raw[6:8] = (0).to_bytes(2, "little")
    assert client.post("/api/events/ingest", content=bytes(raw)).status_code == 400
