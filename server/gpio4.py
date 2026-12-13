"""单路振动的可选局域网入口，不把摘要放进四通道 NL01 事件库。"""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.concurrency import run_in_threadpool

from . import storage

router = APIRouter()


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    boot: str = Field(pattern=r"^[0-9a-f]{8}$")
    rows: list[list[int]] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def check_rows(self):
        previous = None
        for row in self.rows:
            if len(row) != 5:
                raise ValueError("invalid width")
            seq, age_ms, mean, peak, full = row
            if not (
                0 <= seq < 2**32
                and 0 <= age_ms <= 7200000
                and 0 <= mean <= peak <= 4095
                and 0 <= full <= 20000
            ):
                raise ValueError("range error")
            if previous is not None and seq != previous + 1:
                raise ValueError("nonconsecutive sequence")
            previous = seq
        return self


def _db():
    storage.ensure_dirs()
    db = sqlite3.connect(os.path.join(storage.DATA_DIR, "gpio4.db"), timeout=5)
    db.execute("""CREATE TABLE IF NOT EXISTS samples (
          boot TEXT NOT NULL, seq INTEGER NOT NULL, time_ms INTEGER NOT NULL,
          mean INTEGER NOT NULL, peak INTEGER NOT NULL, clipped INTEGER NOT NULL,
          PRIMARY KEY (boot,seq))""")
    db.execute("CREATE INDEX IF NOT EXISTS sample_time ON samples(time_ms DESC)")
    return db


def _store(batch: Batch):
    now = time.time_ns() // 1000000
    with closing(_db()) as db, db:
        for seq, age, mean, peak, clipped in batch.rows:
            previous = db.execute(
                "SELECT mean,peak,clipped FROM samples WHERE boot=? AND seq=?", (batch.boot, seq)
            ).fetchone()
            if previous and previous != (mean, peak, clipped):
                raise HTTPException(409, "summary conflict")
            db.execute(
                "INSERT OR IGNORE INTO samples VALUES (?,?,?,?,?,?)",
                (batch.boot, seq, now - age, mean, peak, clipped),
            )


@router.post("/api/gpio4/ingest")
async def ingest(request: Request):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 4096:
            raise HTTPException(413, "batch too large")
        raw.extend(chunk)
    try:
        batch = Batch.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(422, "invalid single-channel summary") from None
    await run_in_threadpool(_store, batch)
    return {"ok": True}


@router.get("/api/gpio4")
def latest(limit: int = Query(120, ge=1, le=3600)):
    with closing(_db()) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM samples ORDER BY time_ms DESC LIMIT ?", (limit,))
        return {"rows": [dict(r) for r in rows]}


@router.get("/gpio4")
def dashboard():
    return FileResponse(Path(__file__).with_name("static") / "gpio4.html")
