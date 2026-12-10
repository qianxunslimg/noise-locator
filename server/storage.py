"""SQLite-backed event storage + per-event file folders + calibration persistence."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from typing import Optional

import numpy as np
from scipy.io import wavfile

from .analyzer import DEFAULT_CALIBRATION
from .protocol import NL01Event

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("NOISE_LOCATOR_DATA_DIR", os.path.join(BASE_DIR, "data"))
EVENTS_DIR = os.path.join(DATA_DIR, "events")
DB_PATH = os.path.join(DATA_DIR, "events.db")
CALIBRATION_PATH = os.path.join(DATA_DIR, "calibration.json")

_LOCK = threading.RLock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    timestamp_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    simulated INTEGER NOT NULL DEFAULT 0,
    classification TEXT,
    confidence REAL,
    onset_ms REAL,
    folder TEXT NOT NULL
);
"""


def ensure_dirs() -> None:
    os.makedirs(EVENTS_DIR, exist_ok=True)


def _connect() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(_SCHEMA)
    conn.commit()
    return conn


def _event_folder(event_id: str) -> str:
    return os.path.join(EVENTS_DIR, event_id)


def load_calibration() -> dict:
    """Load calibration gains, creating the default file if absent."""
    ensure_dirs()
    with _LOCK:
        if os.path.exists(CALIBRATION_PATH):
            try:
                with open(CALIBRATION_PATH, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                cal = dict(DEFAULT_CALIBRATION)
                cal.update({k: float(v) for k, v in data.items() if k in cal})
                return cal
            except (json.JSONDecodeError, OSError, ValueError):
                pass
        cal = dict(DEFAULT_CALIBRATION)
        save_calibration(cal)
        return cal


def save_calibration(calibration: dict) -> dict:
    """Persist calibration gains (validated, floats)."""
    cal = dict(DEFAULT_CALIBRATION)
    for k in cal:
        if k in calibration:
            cal[k] = float(calibration[k])
    ensure_dirs()
    with _LOCK:
        with open(CALIBRATION_PATH, "w", encoding="utf-8") as fh:
            json.dump(cal, fh, ensure_ascii=False, indent=2)
    return cal


def _write_audio_wav(event: NL01Event, path: str) -> None:
    """Write 48 kHz 16-bit stereo WAV from the mic channels [top, bottom]."""
    sr = event.header.mic_sample_rate
    mic = event.mic_data  # (N, 2) int16 [top, bottom]
    if mic.size == 0:
        mic = np.zeros((1, 2), dtype=np.int16)
    wavfile.write(path, sr, mic.astype(np.int16))


def save_event(event: NL01Event, analysis: dict, audio_wav: Optional[bytes] = None) -> dict:
    """Persist an event: raw bytes, analysis JSON, audio WAV, and a DB row.

    Returns the analysis dict augmented with the assigned ``id``.
    """
    ensure_dirs()
    event_id = uuid.uuid4().hex
    folder = _event_folder(event_id)
    os.makedirs(folder, exist_ok=True)

    with open(os.path.join(folder, "event.nl01"), "wb") as fh:
        fh.write(event.encode())

    if audio_wav is None:
        _write_audio_wav(event, os.path.join(folder, "audio.wav"))
    else:
        with open(os.path.join(folder, "audio.wav"), "wb") as fh:
            fh.write(audio_wav)

    with open(os.path.join(folder, "analysis.json"), "w", encoding="utf-8") as fh:
        json.dump(analysis, fh, ensure_ascii=False, indent=2)

    created_at = _now_iso()

    with _LOCK:
        conn = _connect()
        conn.execute(
            """
            INSERT INTO events
                (id, timestamp_ms, created_at, simulated, classification,
                 confidence, onset_ms, folder)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                event.header.timestamp_ms,
                created_at,
                1 if event.header.simulated else 0,
                analysis.get("decision", {}).get("classification"),
                analysis.get("decision", {}).get("confidence"),
                analysis.get("onset_ms"),
                folder,
            ),
        )
        conn.commit()
        conn.close()

    result = dict(analysis)
    result["id"] = event_id
    result["created_at"] = created_at
    return result


def _now_iso() -> str:
    import datetime

    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def list_events(limit: int = 50) -> list[dict]:
    """Return recent events, newest first."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, timestamp_ms, created_at, simulated, classification, "
            "confidence, onset_ms FROM events ORDER BY created_at DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_event_record(event_id: str) -> Optional[dict]:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id, timestamp_ms, created_at, simulated, classification, "
            "confidence, onset_ms, folder FROM events WHERE id = ?",
            (event_id,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def load_event_bytes(event_id: str) -> Optional[bytes]:
    folder = _event_folder(event_id)
    path = os.path.join(folder, "event.nl01")
    if not os.path.exists(path):
        return None
    with open(path, "rb") as fh:
        return fh.read()


def load_analysis(event_id: str) -> Optional[dict]:
    folder = _event_folder(event_id)
    path = os.path.join(folder, "analysis.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def load_audio_bytes(event_id: str) -> Optional[bytes]:
    folder = _event_folder(event_id)
    path = os.path.join(folder, "audio.wav")
    if not os.path.exists(path):
        return None
    with open(path, "rb") as fh:
        return fh.read()


def delete_event(event_id: str) -> bool:
    """Delete DB row and the event folder. Returns True if it existed."""
    record = get_event_record(event_id)
    if record is None:
        return False
    with _LOCK:
        conn = _connect()
        conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
        conn.commit()
        conn.close()
    import shutil

    folder = record["folder"]
    if os.path.isdir(folder):
        shutil.rmtree(folder, ignore_errors=True)
    return True
