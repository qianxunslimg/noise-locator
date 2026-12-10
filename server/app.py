"""FastAPI application exposing the NL01 ingest, analysis, waveform and calibration API."""

from __future__ import annotations

import os

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import storage
from .analyzer import analyze_event, extract_waveform_window
from .protocol import decode_event
from .simulator import generate_event, SCENARIOS

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

app = FastAPI(title="noise-locator DSP API", version="1.0.0")

# ensure data directories exist on import
storage.ensure_dirs()

_static_available = os.path.isdir(STATIC_DIR)
if _static_available:
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index():
    if _static_available:
        return FileResponse(os.path.join(STATIC_DIR, "index.html"))
    return JSONResponse(
        {"service": "noise-locator DSP API", "docs": "/docs", "health": "ok"}
    )


@app.get("/health")
def health():
    return {"status": "ok"}


# --------------------------------------------------------------------------
# events
# --------------------------------------------------------------------------
@app.post("/api/events/ingest")
async def ingest_event(request: Request):
    raw = await request.body()
    try:
        event = decode_event(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"invalid NL01 payload: {exc}")

    calibration = storage.load_calibration()
    analysis = analyze_event(event, calibration)
    result = storage.save_event(event, analysis)
    return result


def _flatten_for_ui(record: dict, analysis: dict | None, duration_ms: float | None = None) -> dict:
    """Augment an event record/analysis with flat summary fields for the Web UI."""
    out = dict(record)
    if analysis:
        dec = analysis.get("decision") or {}
        piezo = analysis.get("piezo") or {}
        mic = analysis.get("mic") or {}
        out.update(
            {
                "verdict": dec.get("classification") or record.get("classification"),
                "verdict_label": dec.get("label"),
                "confidence": dec.get("confidence", record.get("confidence")),
                "reason": dec.get("reason"),
                "piezo_energy_ratio_db": piezo.get("energy_ratio_db"),
                "piezo_dt_ms": piezo.get("dt_ms"),
                "mic_dt_ms": mic.get("dt_ms"),
                "piezo_ceiling_peak": (piezo.get("ceiling") or {}).get("max_abs"),
                "piezo_floor_peak": (piezo.get("floor") or {}).get("max_abs"),
                "mic_top_peak": (mic.get("top") or {}).get("max_abs"),
                "mic_bottom_peak": (mic.get("bottom") or {}).get("max_abs"),
                "onset_ms": analysis.get("onset_ms", record.get("onset_ms")),
            }
        )
    if duration_ms is not None:
        out["duration_ms"] = float(duration_ms)
    return out


@app.get("/api/events")
def list_events(limit: int = Query(50, ge=1, le=500)):
    rows = storage.list_events(limit)
    enriched = [
        _flatten_for_ui(r, storage.load_analysis(r["id"]))
        for r in rows
    ]
    return {"events": enriched}


def _get_event_with_analysis(event_id: str) -> dict:
    record = storage.get_event_record(event_id)
    if record is None:
        raise HTTPException(status_code=404, detail="event not found")
    analysis = storage.load_analysis(event_id)
    raw = storage.load_event_bytes(event_id)
    if analysis is None or raw is None:
        raise HTTPException(status_code=404, detail="event data missing")
    event = decode_event(raw)
    return {"record": record, "analysis": analysis, "event": event}


@app.get("/api/events/{event_id}")
def get_event(event_id: str):
    data = _get_event_with_analysis(event_id)
    analysis = data["analysis"]
    event = data["event"]
    onset_ms = analysis.get("onset_ms", event.header.pre_trigger_ms)
    dur_ms = (
        event.header.mic_samples / max(1, event.header.mic_sample_rate) * 1000.0
        if event.header.mic_samples > 0
        else event.header.piezo_samples / max(1, event.header.piezo_sample_rate) * 1000.0
    )

    overview = extract_waveform_window(
        event, -20.0, 80.0, max_points=1200, onset_ms=onset_ms
    )
    zoom = extract_waveform_window(
        event, -10.0, 10.0, max_points=1200, onset_ms=onset_ms
    )

    flat = _flatten_for_ui(data["record"], analysis, duration_ms=dur_ms)
    return {
        **analysis,
        **flat,
        "id": event_id,
        "created_at": data["record"]["created_at"],
        "waveforms": {"overview": overview, "onset_zoom": zoom},
    }


@app.get("/api/events/{event_id}/waveform")
def get_waveform(
    event_id: str,
    start_ms: float = Query(..., description="window start relative to onset (ms)"),
    end_ms: float = Query(..., description="window end relative to onset (ms)"),
    max_points: int = Query(1200, ge=16, le=20000),
):
    data = _get_event_with_analysis(event_id)
    event = data["event"]
    onset_ms = data["analysis"].get("onset_ms", event.header.pre_trigger_ms)
    try:
        return extract_waveform_window(
            event, start_ms, end_ms, max_points=max_points, onset_ms=onset_ms
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/events/{event_id}/audio.wav")
def get_audio(event_id: str):
    audio = storage.load_audio_bytes(event_id)
    if audio is None:
        raise HTTPException(status_code=404, detail="audio not found")
    return Response(
        content=audio,
        media_type="audio/wav",
        headers={"Content-Disposition": f'inline; filename="{event_id}.wav"'},
    )


@app.delete("/api/events/{event_id}")
def delete_event(event_id: str):
    if not storage.delete_event(event_id):
        raise HTTPException(status_code=404, detail="event not found")
    return {"deleted": event_id}


# --------------------------------------------------------------------------
# calibration
# --------------------------------------------------------------------------
@app.get("/api/calibration")
def get_calibration():
    return storage.load_calibration()


@app.post("/api/calibration")
async def set_calibration(request: Request):
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="body must be JSON")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")
    return storage.save_calibration(payload)


# --------------------------------------------------------------------------
# simulation
# --------------------------------------------------------------------------
@app.post("/api/simulate")
async def simulate(request: Request):
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="body must be JSON")
    scenario = payload.get("scenario") if isinstance(payload, dict) else None
    if scenario not in SCENARIOS:
        raise HTTPException(
            status_code=400,
            detail=f"scenario must be one of {list(SCENARIOS)}",
        )
    timestamp_ms = int(payload.get("timestamp_ms", 0))
    event = generate_event(scenario, timestamp_ms=timestamp_ms)
    calibration = storage.load_calibration()
    analysis = analyze_event(event, calibration)
    result = storage.save_event(event, analysis)
    result["scenario"] = scenario
    return result
