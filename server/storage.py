"""SQLite 元数据、原始采样归档与标定快照；重试通过幂等键去重。"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import uuid
import zipfile
from typing import Optional

import numpy as np
from scipy.io import wavfile

from .calibration import DEFAULT_CALIBRATION, validate_calibration
from .protocol import NL01Event

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("NOISE_LOCATOR_DATA_DIR", os.path.join(BASE_DIR, "data"))
EVENTS_DIR = os.path.join(DATA_DIR, "events")
DB_PATH = os.path.join(DATA_DIR, "events.db")
CALIBRATION_PATH = os.path.join(DATA_DIR, "calibration.json")
_LOCK = threading.RLock()
_LOG = logging.getLogger(__name__)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    timestamp_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    simulated INTEGER NOT NULL DEFAULT 0,
    classification TEXT,
    confidence REAL,
    onset_ms REAL,
    folder TEXT NOT NULL,
    request_key TEXT,
    raw_sha256 TEXT
);
"""


class IdempotencyConflict(ValueError):
    """同一幂等键被用于不同的原始数据。"""


def ensure_dirs() -> None:
    os.makedirs(EVENTS_DIR, exist_ok=True)


def _connect() -> sqlite3.Connection:
    ensure_dirs()
    with _LOCK:
        conn = sqlite3.connect(DB_PATH, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(_SCHEMA)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(events)")}
        for column in ("request_key", "raw_sha256"):
            if column not in columns:
                conn.execute(f"ALTER TABLE events ADD COLUMN {column} TEXT")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_request_key ON events(request_key)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_created_at ON events(created_at DESC, id DESC)")
        conn.commit()
        return conn


def _event_folder(event_id: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{32}", event_id):
        raise ValueError("invalid event id")
    return os.path.join(EVENTS_DIR, event_id)


def _atomic_json(path: str, data: dict) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".write-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, allow_nan=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_calibration() -> dict:
    ensure_dirs()
    with _LOCK:
        if os.path.exists(CALIBRATION_PATH):
            try:
                with open(CALIBRATION_PATH, encoding="utf-8") as fh:
                    return validate_calibration(json.load(fh))
            except (json.JSONDecodeError, OSError, ValueError, TypeError):
                _LOG.warning("标定文件无效，本次使用默认值；原文件保留以便排查")
                return dict(DEFAULT_CALIBRATION)
        cal = dict(DEFAULT_CALIBRATION)
        _atomic_json(CALIBRATION_PATH, cal)
        return cal


def save_calibration(calibration: dict) -> dict:
    with _LOCK:
        cal = validate_calibration(calibration, load_calibration())
        _atomic_json(CALIBRATION_PATH, cal)
        return cal


def _write_audio_wav(event: NL01Event, path: str) -> None:
    mic = event.mic_data
    if mic.size == 0:
        mic = np.zeros((1, 2), dtype=np.int16)
    wavfile.write(path, event.header.mic_sample_rate, mic.astype(np.int16))


def save_event(event: NL01Event, analysis: dict, audio_wav: Optional[bytes] = None,
               *, raw: bytes | None = None, request_key: str | None = None) -> dict:
    ensure_dirs()
    raw = raw if raw is not None else event.encode()
    digest = hashlib.sha256(raw).hexdigest()
    with _LOCK:
        conn = _connect()
        temporary = None
        folder = None
        committed = False
        try:
            # 与文件发布共用写事务；多进程的同键重试也不会生成重复事件。
            conn.execute("BEGIN IMMEDIATE")
            if request_key:
                prior = conn.execute("SELECT * FROM events WHERE request_key = ?", (request_key,)).fetchone()
                if prior:
                    if prior["raw_sha256"] != digest:
                        raise IdempotencyConflict("idempotency key already used for another payload")
                    saved = load_analysis(prior["id"])
                    if saved is None:
                        raise OSError("existing event archive is missing")
                    return {**saved, "id": prior["id"], "created_at": prior["created_at"]}
            event_id = uuid.uuid4().hex
            folder = _event_folder(event_id)
            temporary = tempfile.mkdtemp(prefix=".event-", dir=EVENTS_DIR)
            with open(os.path.join(temporary, "event.nl01"), "wb") as fh:
                fh.write(raw)
            if audio_wav is None:
                _write_audio_wav(event, os.path.join(temporary, "audio.wav"))
            else:
                with open(os.path.join(temporary, "audio.wav"), "wb") as fh:
                    fh.write(audio_wav)
            _atomic_json(os.path.join(temporary, "analysis.json"), analysis)
            created_at = _now_iso()
            os.replace(temporary, folder)
            temporary = None
            conn.execute(
                "INSERT INTO events (id, timestamp_ms, created_at, simulated, classification, "
                "confidence, onset_ms, folder, request_key, raw_sha256) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (event_id, event.header.timestamp_ms, created_at, int(event.header.simulated),
                 analysis["decision"]["classification"], analysis["decision"]["confidence"],
                 analysis["onset_ms"], folder, request_key, digest),
            )
            conn.commit()
            committed = True
        finally:
            conn.close()
            if temporary:
                shutil.rmtree(temporary, ignore_errors=True)
            if folder and not committed:
                shutil.rmtree(folder, ignore_errors=True)
        # 默认不删除历史数据；用户显式设置上限后才执行留存策略。
        try:
            apply_retention()
        except (OSError, sqlite3.Error, ValueError):
            _LOG.exception("留存清理失败，已保存的事件不受影响")
        return {**analysis, "id": event_id, "created_at": created_at}


def _now_iso() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def list_events(limit: int = 50, offset: int = 0) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, timestamp_ms, created_at, simulated, classification, confidence, onset_ms "
            "FROM events ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (max(1, int(limit)), max(0, int(offset))),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_event_record(event_id: str) -> Optional[dict]:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _read_file(event_id: str, filename: str) -> bytes | None:
    try:
        with open(os.path.join(_event_folder(event_id), filename), "rb") as fh:
            return fh.read()
    except (FileNotFoundError, ValueError):
        return None


def load_event_bytes(event_id: str) -> Optional[bytes]:
    return _read_file(event_id, "event.nl01")


def load_analysis(event_id: str) -> Optional[dict]:
    raw = _read_file(event_id, "analysis.json")
    return json.loads(raw) if raw is not None else None


def load_audio_bytes(event_id: str) -> Optional[bytes]:
    return _read_file(event_id, "audio.wav")


def export_event(event_id: str) -> bytes | None:
    with _LOCK:
        record = get_event_record(event_id)
        if record is None:
            return None
        files = {name: _read_file(event_id, name) for name in ("event.nl01", "audio.wav", "analysis.json")}
        if any(data is None for data in files.values()):
            return None
        manifest = {
            "id": event_id, "created_at": record["created_at"],
            "timestamp_ms": record["timestamp_ms"], "simulated": bool(record["simulated"]),
            "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        }
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        return buffer.getvalue()


def delete_event(event_id: str) -> bool:
    with _LOCK:
        record = get_event_record(event_id)
        if record is None:
            return False
        conn = _connect()
        try:
            conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
            conn.commit()
        finally:
            conn.close()
        shutil.rmtree(_event_folder(event_id), ignore_errors=True)
        return True


def apply_retention() -> int:
    """可选的事件数上限；0 为无限制。只清理已登记事件，保留最新记录。"""
    maximum = int(os.environ.get("NOISE_LOCATOR_MAX_EVENTS", "0"))
    if maximum <= 0:
        return 0
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute("SELECT id FROM events ORDER BY created_at DESC, id DESC LIMIT -1 OFFSET ?", (maximum,)).fetchall()
        finally:
            conn.close()
        return sum(delete_event(row["id"]) for row in rows)
