"""DSP localization engine.

Pipeline:

1. Per-channel DC-offset removal (median) + calibration gain.
2. Piezo (structure-borne) analysis: peak-to-peak / max-abs / RMS, energy ratio,
   and onset-time detection for the ceiling/floor time difference.
3. Mic (acoustic) analysis: band-pass 150-4000 Hz, GCC-PHAT with parabolic
   sub-sample interpolation constrained to the physical max lag, yielding a
   top/bottom time difference, elevation angle and confidence.
4. Fusion into a UPSTAIRS / DOWNSTAIRS / SAME_FLOOR / UNCERTAIN decision.
5. Waveform window extraction for the web UI (min/max envelope decimation).
"""

from __future__ import annotations

import math
from typing import Optional

import numpy as np
from scipy.signal import butter, sosfiltfilt

from .protocol import NL01Event, FLAG_ALIGNMENT_ESTIMATED
from .calibration import DEFAULT_CALIBRATION, validate_calibration

SPEED_OF_SOUND = 343.0  # m/s (air)
SPEED_OF_CONCRETE = 3500.0  # m/s (structure-borne)

_EPS = 1e-12

# classification labels
UPSTAIRS = "UPSTAIRS"
DOWNSTAIRS = "DOWNSTAIRS"
SAME_FLOOR = "SAME_FLOOR"
UNCERTAIN = "UNCERTAIN"

_CLASS_LABELS = {
    UPSTAIRS: "楼上",
    DOWNSTAIRS: "楼下",
    SAME_FLOOR: "同层/隔壁",
    UNCERTAIN: "不确定",
}

ANALYSIS_VERSION = "2.0"


# --------------------------------------------------------------------------
# low-level DSP helpers
# --------------------------------------------------------------------------
def remove_dc(x: np.ndarray) -> np.ndarray:
    """Subtract the per-channel DC offset estimated as the median."""
    return x.astype(np.float64) - np.median(x)


def _bandpass_sos(low: float, high: float, fs: int):
    nyq = 0.5 * fs
    return butter(4, [low / nyq, high / nyq], btype="bandpass", output="sos")


def bandpass_150_4000(x: np.ndarray, fs: int) -> np.ndarray:
    """Zero-phase 4th-order Butterworth band-pass 150-4000 Hz."""
    x = x.astype(np.float64)
    sos = _bandpass_sos(150.0, 4000.0, fs)
    return sosfiltfilt(sos, x)


def robust_noise_stats(x: np.ndarray, n_pre: int) -> tuple[float, float]:
    """Return (baseline, sigma) estimated from the pre-trigger noise window."""
    noise = x[: max(1, n_pre)]
    baseline = float(np.median(noise))
    mad = float(np.median(np.abs(noise - baseline)))
    sigma = 1.4826 * mad
    if sigma <= 0:
        # fall back to std when the window is degenerate
        sigma = float(np.std(noise))
    if sigma <= 0:
        sigma = 1.0
    return baseline, sigma


def detect_onset(x: np.ndarray, n_pre: int, k: float = 6.0, lookback: int = 0) -> Optional[int]:
    """从预触发位置向前 lookback 个样本搜索超过 k*sigma 的起跳候选。"""
    start = max(0, n_pre - lookback)
    baseline, sigma = robust_noise_stats(x, max(1, start))
    threshold = k * sigma
    if start >= len(x):
        return None
    dev = np.abs(x[start:] - baseline)
    hits = dev > threshold
    if not hits.any():
        return None
    return start + int(np.argmax(hits))


def gcc_phat(
    x: np.ndarray,
    y: np.ndarray,
    fs: Optional[int] = None,
    low_hz: float = 150.0,
    high_hz: float = 4000.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Generalized cross-correlation with phase transform (linear correlation).

    Returns ``(cc, lags)`` where ``lags[k]`` is the sample lag of ``cc[k]``:
    positive lag means ``x`` leads ``y``.

    When ``fs`` is given, the cross-spectrum is band-limited to
    ``[low_hz, high_hz]`` before PHAT whitening so that out-of-band noise is not
    amplified to unit magnitude.
    """
    x = x.astype(np.float64)
    y = y.astype(np.float64)
    n = len(x) + len(y) - 1
    nfft = 1 << (n - 1).bit_length()
    X = np.fft.rfft(x, nfft)
    Y = np.fft.rfft(y, nfft)
    G = X * np.conj(Y)
    if fs is not None:
        freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
        G = np.where((freqs >= low_hz) & (freqs <= high_hz), G, 0.0)
    G /= np.abs(G) + _EPS  # PHAT whitening
    cc = np.fft.irfft(G, nfft)
    cc = np.fft.fftshift(cc)
    lags = nfft // 2 - np.arange(nfft)  # positive = x leads y
    return cc, lags


def parabolic_interp(cc: np.ndarray, peak_idx: int) -> float:
    """Sub-sample refinement of a correlation peak using parabolic interpolation."""
    if peak_idx <= 0 or peak_idx >= len(cc) - 1:
        return 0.0
    a = cc[peak_idx - 1]
    b = cc[peak_idx]
    c = cc[peak_idx + 1]
    denom = a - 2.0 * b + c
    if abs(denom) < _EPS:
        return 0.0
    delta = 0.5 * (a - c) / denom
    return float(np.clip(delta, -1.0, 1.0))


def peak_to_sidelobe(cc: np.ndarray, peak_idx: int, guard: int = 5) -> float:
    """Ratio of the peak magnitude to the largest sidelobe outside a guard band."""
    lo = max(0, peak_idx - guard)
    hi = min(len(cc), peak_idx + guard + 1)
    sidelobe = max(
        float(np.max(np.abs(cc[:lo]))) if lo > 0 else 0.0,
        float(np.max(np.abs(cc[hi:]))) if hi < len(cc) else 0.0,
    )
    peak = abs(float(cc[peak_idx]))
    if sidelobe <= _EPS:
        return float("inf") if peak > 0 else 0.0
    return peak / sidelobe


# --------------------------------------------------------------------------
# per-modality analysis
# --------------------------------------------------------------------------
def analyze_piezo(ceiling: np.ndarray, floor: np.ndarray, fs: int, pre_trigger_ms: int) -> dict:
    """Analyse the two structure-borne (piezo) channels."""
    n_pre = int(round(pre_trigger_ms / 1000.0 * fs))

    def _stats(x):
        x = remove_dc(x)
        p2p = float(np.max(x) - np.min(x))
        max_abs = float(np.max(np.abs(x)))
        rms = float(np.sqrt(np.mean(x ** 2)))
        baseline, sigma = robust_noise_stats(x, n_pre)
        snr_db = 20.0 * math.log10(max_abs / sigma + _EPS) if max_abs > 0 else -60.0
        # 触发阈值通常晚于首达波；向前搜索 10ms，噪声基线避开这段窗口。
        onset = detect_onset(x, n_pre, lookback=min(n_pre // 2, int(fs * 0.01)))
        onset_ms = onset / fs * 1000.0 if onset is not None else None
        return {
            "peak_to_peak": p2p,
            "max_abs": max_abs,
            "rms": rms,
            "snr_db": snr_db,
            "onset_ms": onset_ms,
        }

    c = _stats(ceiling)
    f = _stats(floor)

    rms_c = c["rms"]
    rms_f = f["rms"]
    energy_ratio_db = 10.0 * math.log10((rms_c ** 2 + _EPS) / (rms_f ** 2 + _EPS))

    dt_ms = None
    if c["onset_ms"] is not None and f["onset_ms"] is not None:
        dt_ms = f["onset_ms"] - c["onset_ms"]  # positive => ceiling arrived first => upstairs

    active = bool(dt_ms is not None and c["snr_db"] >= 15.0 and f["snr_db"] >= 15.0)

    return {
        "ceiling": c,
        "floor": f,
        "energy_ratio_db": energy_ratio_db,
        "dt_ms": dt_ms,
        "active": active,
    }


def analyze_mic(top: np.ndarray, bottom: np.ndarray, fs: int, spacing_mm: int) -> dict:
    """Analyse the two acoustic (mic) channels with GCC-PHAT."""
    top_bp = bandpass_150_4000(remove_dc(top), fs)
    bot_bp = bandpass_150_4000(remove_dc(bottom), fs)

    rms_top = float(np.sqrt(np.mean(top_bp ** 2)))
    rms_bottom = float(np.sqrt(np.mean(bot_bp ** 2)))
    peak_top = float(np.max(np.abs(top_bp)))
    peak_bottom = float(np.max(np.abs(bot_bp)))

    spacing_m = spacing_mm / 1000.0
    max_lag_samples = int(round(spacing_m / SPEED_OF_SOUND * fs))

    cc, lags = gcc_phat(top_bp, bot_bp, fs=fs)

    # constrain search to the physically-possible lag window
    valid = (lags >= -max_lag_samples) & (lags <= max_lag_samples)
    if not valid.any():
        valid = np.ones_like(lags, dtype=bool)
    masked = np.where(valid, np.abs(cc), -np.inf)
    peak_idx = int(np.argmax(masked))

    delta = parabolic_interp(cc, peak_idx)
    # lags 随数组下标递减，插值的下标偏移需要取反。
    lag = float(np.clip(float(lags[peak_idx]) - delta, -max_lag_samples, max_lag_samples))
    dt_s = lag / fs
    dt_ms = dt_s * 1000.0

    sin_el = dt_s * SPEED_OF_SOUND / spacing_m
    elevation_deg = float(math.degrees(math.asin(max(-1.0, min(1.0, sin_el)))))

    psr = peak_to_sidelobe(cc, peak_idx)
    if math.isinf(psr):
        gcc_confidence = 100.0
    else:
        gcc_confidence = float(np.clip(100.0 * (1.0 - 1.0 / max(psr, _EPS)), 0.0, 100.0))

    active = bool(gcc_confidence >= 30.0 and (rms_top + rms_bottom) > 0)

    return {
        "top": {"rms": rms_top, "peak": peak_top},
        "bottom": {"rms": rms_bottom, "peak": peak_bottom},
        "dt_ms": dt_ms,
        "elevation_deg": elevation_deg,
        "gcc_confidence": gcc_confidence,
        "psr": psr if math.isfinite(psr) else None,
        "active": active,
    }


# --------------------------------------------------------------------------
# fusion
# --------------------------------------------------------------------------
def fuse(piezo: dict, mic: dict, piezo_spacing_mm: int, mic_spacing_mm: int) -> dict:
    """Combine piezo + mic evidence into a single decision."""
    # lateralization ratio in [-1, 1] (+1 = upstairs)
    piezo_max_dt_ms = (piezo_spacing_mm / 1000.0) / SPEED_OF_CONCRETE * 1000.0
    mic_max_dt_ms = (mic_spacing_mm / 1000.0) / SPEED_OF_SOUND * 1000.0

    p_dt = piezo["dt_ms"]
    m_dt = mic["dt_ms"]

    p_lat = np.clip(p_dt / piezo_max_dt_ms, -1.0, 1.0) if p_dt is not None else 0.0
    m_lat = np.clip(m_dt / mic_max_dt_ms, -1.0, 1.0) if m_dt is not None else 0.0

    p_active = bool(piezo["active"] and p_dt is not None)
    m_active = bool(mic["active"] and m_dt is not None)

    P_DT_DEADBAND = 0.10  # ms
    M_DT_DEADBAND = 0.05  # ms

    def _sign(dt, deadband):
        if dt is None:
            return None
        if dt > deadband:
            return 1
        if dt < -deadband:
            return -1
        return 0

    p_sign = _sign(p_dt, P_DT_DEADBAND) if p_active else None
    m_sign = _sign(m_dt, M_DT_DEADBAND) if m_active else None

    w_p = 1.0 if p_active else 0.0
    w_m = (mic["gcc_confidence"] / 100.0) if m_active else 0.0

    lat = {"piezo": float(p_lat), "mic": float(m_lat)}

    if w_p + w_m <= 0.0:
        return {
            "classification": UNCERTAIN,
            "label": _CLASS_LABELS[UNCERTAIN],
            "confidence": 20.0,
            "reason": "未检测到有效信号（压电与麦克风均低于阈值）",
            "lat": lat,
        }

    score = (w_p * p_lat + w_m * m_lat) / (w_p + w_m)

    agree = p_sign is not None and m_sign is not None and p_sign == m_sign

    # 相反方向是矛盾证据，不能通过加权抵消变成「同层」。
    if p_active and m_active and p_sign != m_sign:
        return {
            "classification": UNCERTAIN,
            "label": _CLASS_LABELS[UNCERTAIN],
            "confidence": 30.0,
            "reason": "压电与麦克风方向判断不一致，请检查安装、混响或多个声源",
            "lat": lat,
        }

    LAT_STRONG = 0.30
    LAT_WEAK = 0.12

    if abs(score) >= LAT_STRONG:
        cls = UPSTAIRS if score > 0 else DOWNSTAIRS
    elif abs(score) < LAT_WEAK and (p_active or m_active):
        cls = SAME_FLOOR
    elif agree and abs(score) >= LAT_WEAK:
        cls = UPSTAIRS if score > 0 else DOWNSTAIRS
    else:
        cls = UNCERTAIN

    # confidence (0-100)
    if cls == UNCERTAIN:
        conf = 40.0
    else:
        conf = 55.0
        if p_active:
            conf += min(20.0, max(0.0, (piezo["ceiling"]["snr_db"] + piezo["floor"]["snr_db"]) / 4.0))
        if m_active:
            conf += mic["gcc_confidence"] * 0.35
        if agree:
            conf += 10.0
        conf = min(conf, 99.0)
        if cls == SAME_FLOOR:
            conf = min(conf, 92.0)

    reason = _build_reason(cls, p_active, m_active, p_sign, m_sign, agree, p_dt, m_dt)

    return {
        "classification": cls,
        "label": _CLASS_LABELS[cls],
        "confidence": round(conf, 1),
        "reason": reason,
        "lat": lat,
    }


def _build_reason(cls, p_active, m_active, p_sign, m_sign, agree, p_dt, m_dt) -> str:
    if cls == UNCERTAIN:
        if p_active and m_active and not agree:
            return "压电与麦克风方向判断不一致，无法确定方向"
        if not p_active and not m_active:
            return "信号较弱，无法可靠定位"
        return "到达时间差处于模糊区间，无法确定方向"
    if cls == SAME_FLOOR:
        return "有效传感器的上下到达时间接近，提示同层方向；不能确定具体房间"
    side = "楼上" if cls == UPSTAIRS else "楼下"
    if p_active and m_active and agree:
        return f"压电与麦克风方向一致，判定为{side}噪声"
    if p_active:
        return f"结构振动到达时间差明显，判定为{side}撞击"
    return f"声学到达时间差与相关性判断为{side}声源"


# --------------------------------------------------------------------------
# top-level analysis
# --------------------------------------------------------------------------
def analyze_event(event: NL01Event, calibration: Optional[dict] = None) -> dict:
    """Run the full pipeline and return a JSON-serialisable analysis dict."""
    cal = validate_calibration(calibration or {})

    header = event.header
    # 协议能解码不代表采样足以完成滤波和定位；在 DSP 前验证分析契约。
    for name, data, fs in (("mic", event.mic_data, header.mic_sample_rate),
                           ("piezo", event.piezo_data, header.piezo_sample_rate)):
        if data.ndim != 2 or data.shape[1] != 2 or len(data) < 32:
            raise ValueError(f"{name} requires at least 32 dual-channel samples")
        if len(data) / fs > 10:
            raise ValueError(f"{name} duration must not exceed 10 seconds")
        if header.pre_trigger_ms < 0 or header.pre_trigger_ms * fs / 1000 >= len(data):
            raise ValueError(f"pre_trigger_ms exceeds {name} recording")
    if header.mic_sample_rate <= 8000:
        raise ValueError("mic_sample_rate must exceed 8000 Hz for the 150-4000 Hz filter")
    mic_spacing = cal["mic_spacing_mm"] or header.mic_spacing_mm
    piezo_spacing = cal["piezo_spacing_mm"] or header.piezo_spacing_mm

    piezo_c = remove_dc(event.piezo_ceiling) * float(cal.get("piezo_ceiling_gain", 1.0))
    piezo_f = remove_dc(event.piezo_floor) * float(cal.get("piezo_floor_gain", 1.0))
    mic_t = event.mic_top * float(cal.get("mic_top_gain", 1.0))
    mic_b = event.mic_bottom * float(cal.get("mic_bottom_gain", 1.0))

    piezo = analyze_piezo(
        piezo_c, piezo_f, header.piezo_sample_rate, header.pre_trigger_ms
    )
    mic = analyze_mic(mic_t, mic_b, header.mic_sample_rate, mic_spacing)

    decision = fuse(piezo, mic, piezo_spacing, mic_spacing)

    # reference onset (ms from buffer start)
    onset_ms = header.pre_trigger_ms
    candidates = [v for v in (piezo["ceiling"]["onset_ms"], piezo["floor"]["onset_ms"]) if v is not None]
    if candidates:
        onset_ms = float(min(candidates))
    elif mic["dt_ms"] is not None and mic["active"]:
        onset_ms = float(header.pre_trigger_ms)

    return {
        "analysis_version": ANALYSIS_VERSION,
        "confidence_kind": "heuristic_score",
        "calibration": cal,
        "timestamp_ms": header.timestamp_ms,
        "sample_rates": {
            "mic": header.mic_sample_rate,
            "piezo": header.piezo_sample_rate,
        },
        "spacing_mm": {
            "mic": mic_spacing,
            "piezo": piezo_spacing,
        },
        "pre_trigger_ms": header.pre_trigger_ms,
        "flags": {"simulated": header.simulated,
                  "alignment_estimated": bool(header.flags & FLAG_ALIGNMENT_ESTIMATED)},
        "piezo": piezo,
        "mic": mic,
        "decision": decision,
        "onset_ms": onset_ms,
    }


# --------------------------------------------------------------------------
# waveform window extraction
# --------------------------------------------------------------------------
def _minmax_decimate(t: np.ndarray, x: np.ndarray, max_points: int) -> tuple[np.ndarray, np.ndarray]:
    """Decimate via min/max envelope so peaks are preserved (2 points per bin)."""
    n = len(x)
    if n <= max_points:
        return t, x
    n_bins = max(1, max_points // 2)
    edges = np.linspace(0, n, n_bins + 1).astype(int)
    t_out = []
    x_out = []
    for i in range(n_bins):
        s = x[edges[i] : edges[i + 1]]
        if len(s) == 0:
            continue
        i_min = int(np.argmin(s))
        i_max = int(np.argmax(s))
        for j in sorted((i_min, i_max)):
            t_out.append(t[edges[i] + j])
            x_out.append(s[j])
    if not t_out:
        return t, x
    return np.asarray(t_out), np.asarray(x_out)


def _minmax_decimate_pair(
    t: np.ndarray, x1: np.ndarray, x2: np.ndarray, max_points: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """保留两通道极值的真实下标，共用这些下标取值，最多每桶四个点。"""
    n = len(t)
    if n <= max_points:
        return t, x1, x2
    if max_points < 4:
        raise ValueError("max_points must be at least 4")
    n_bins = max(1, max_points // 4)
    edges = np.linspace(0, n, n_bins + 1).astype(int)
    t_out = []
    x1_out = []
    x2_out = []
    for i in range(n_bins):
        a, b = int(edges[i]), int(edges[i + 1])
        if b <= a:
            continue
        s1 = x1[a:b]
        s2 = x2[a:b]
        indices = sorted({a + int(np.argmin(s1)), a + int(np.argmax(s1)),
                          a + int(np.argmin(s2)), a + int(np.argmax(s2))})
        for index in indices:
            t_out.append(float(t[index]))
            x1_out.append(float(x1[index]))
            x2_out.append(float(x2[index]))
    if not t_out:
        return t, x1, x2
    return np.asarray(t_out), np.asarray(x1_out), np.asarray(x2_out)


def extract_waveform_window(
    event: NL01Event,
    start_ms: float,
    end_ms: float,
    max_points: int = 1200,
    onset_ms: Optional[float] = None,
) -> dict:
    """Return an aligned time axis + the 4 channels over ``[start_ms, end_ms]``.

    ``t_ms`` is relative to ``onset_ms`` (onset = 0). When ``onset_ms`` is None it
    defaults to the packet trigger point (``pre_trigger_ms``).
    """
    header = event.header
    if onset_ms is None:
        onset_ms = float(header.pre_trigger_ms)

    if not all(math.isfinite(v) for v in (start_ms, end_ms, onset_ms)):
        raise ValueError("waveform times must be finite")
    if max_points < 4:
        raise ValueError("max_points must be at least 4")
    if start_ms >= end_ms:
        raise ValueError("start_ms must be < end_ms")

    def _slice(data: np.ndarray, fs: int) -> tuple[np.ndarray, np.ndarray]:
        # 先按记录时长截断，再转样本索引，避免极大但有限的查询值溢出。
        duration_ms = len(data) / fs * 1000.0
        a = int(round(min(duration_ms, max(0.0, onset_ms + start_ms)) / 1000.0 * fs))
        b = int(round(min(duration_ms, max(0.0, onset_ms + end_ms)) / 1000.0 * fs))
        a = min(len(data), max(0, a))
        b = min(len(data), max(0, b))
        idx = np.arange(a, b)
        t = (idx / fs * 1000.0) - onset_ms
        return t, data[a:b]

    t_mic, mic_top = _slice(event.mic_data[:, 0].astype(np.float64), header.mic_sample_rate)
    _, mic_bottom = _slice(event.mic_data[:, 1].astype(np.float64), header.mic_sample_rate)
    t_piezo, piezo_c = _slice(event.piezo_data[:, 0].astype(np.float64), header.piezo_sample_rate)
    _, piezo_f = _slice(event.piezo_data[:, 1].astype(np.float64), header.piezo_sample_rate)

    decimated = len(t_mic) > max_points or len(t_piezo) > max_points
    t_mic, mic_top, mic_bottom = _minmax_decimate_pair(t_mic, mic_top, mic_bottom, max_points)
    t_piezo, piezo_c, piezo_f = _minmax_decimate_pair(t_piezo, piezo_c, piezo_f, max_points)

    t_mic_list = t_mic.tolist()
    t_piezo_list = t_piezo.tolist()
    mic_top_list = mic_top.tolist()
    mic_bottom_list = mic_bottom.tolist()
    piezo_c_list = piezo_c.tolist()
    piezo_f_list = piezo_f.tolist()

    return {
        "start_ms": float(start_ms),
        "end_ms": float(end_ms),
        "onset_ms": float(onset_ms),
        "decimated": decimated,
        "t_mic_ms": t_mic_list,
        "t_piezo_ms": t_piezo_list,
        "mic_top": mic_top_list,
        "mic_bottom": mic_bottom_list,
        "piezo_ceiling": piezo_c_list,
        "piezo_floor": piezo_f_list,
        "piezo": {
            "t_ms": t_piezo_list,
            "ceiling": piezo_c_list,
            "floor": piezo_f_list,
        },
        "mic": {
            "t_ms": t_mic_list,
            "top": mic_top_list,
            "bottom": mic_bottom_list,
        },
    }
