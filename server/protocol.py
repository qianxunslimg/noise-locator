"""NL01 shared binary protocol: 48-byte little-endian header plus interleaved samples.

Header layout::

    <4sHHQIIIIIHHB7s>

    magic           4s  b'NL01'
    version         H   1
    flags           H   bit0=mic_valid, bit1=piezo_valid, bit2=simulated, bit3=alignment_estimated
    timestamp_ms    Q
    mic_sample_rate I   default 48000
    mic_samples     I   stereo frames
    piezo_sample_rate I default 20000
    piezo_samples   I   dual frames
    pre_trigger_ms  I
    mic_spacing_mm  H   default 800
    piezo_spacing_mm H  default 2800
    trigger_source  B   1=piezo_ceiling,2=piezo_floor,3=mic_top,4=mic_bottom,5=manual
    reserved        7s  zero padding

Followed by ``mic_samples * 2`` int16 interleaved ``[top, bottom]`` then
``piezo_samples * 2`` int16 interleaved ``[ceiling, floor]``.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field, fields

import numpy as np

MAGIC = b"NL01"
VERSION = 1

# flags bits
FLAG_MIC_VALID = 0x01
FLAG_PIEZO_VALID = 0x02
FLAG_SIMULATED = 0x04
FLAG_ALIGNMENT_ESTIMATED = 0x08

# trigger sources
TRIGGER_PIEZO_CEILING = 1
TRIGGER_PIEZO_FLOOR = 2
TRIGGER_MIC_TOP = 3
TRIGGER_MIC_BOTTOM = 4
TRIGGER_MANUAL = 5

DEFAULT_MIC_SAMPLE_RATE = 48000
DEFAULT_PIEZO_SAMPLE_RATE = 20000
DEFAULT_MIC_SPACING_MM = 800
DEFAULT_PIEZO_SPACING_MM = 2800

_HEADER_STRUCT = struct.Struct("<4sHHQIIIIIHHB7s")
HEADER_SIZE = _HEADER_STRUCT.size

# Per-sample byte widths.
_I16 = 2

_MAX_SANE_SAMPLE_RATE = 384000


@dataclass
class NL01Header:
    """All header fields, mirrors the on-wire struct exactly."""

    timestamp_ms: int = 0
    flags: int = FLAG_MIC_VALID | FLAG_PIEZO_VALID
    mic_sample_rate: int = DEFAULT_MIC_SAMPLE_RATE
    mic_samples: int = 0
    piezo_sample_rate: int = DEFAULT_PIEZO_SAMPLE_RATE
    piezo_samples: int = 0
    pre_trigger_ms: int = 0
    mic_spacing_mm: int = DEFAULT_MIC_SPACING_MM
    piezo_spacing_mm: int = DEFAULT_PIEZO_SPACING_MM
    trigger_source: int = TRIGGER_MANUAL

    # constants
    magic: bytes = field(default=MAGIC, repr=False)
    version: int = field(default=VERSION, repr=False)
    reserved: bytes = field(default=b"\x00" * 7, repr=False)

    # -- flag helpers -----------------------------------------------------
    @property
    def mic_valid(self) -> bool:
        return bool(self.flags & FLAG_MIC_VALID)

    @property
    def piezo_valid(self) -> bool:
        return bool(self.flags & FLAG_PIEZO_VALID)

    @property
    def simulated(self) -> bool:
        return bool(self.flags & FLAG_SIMULATED)


@dataclass
class NL01Event:
    """A complete NL01 event: header + two dual-channel sample blocks."""

    header: NL01Header
    # shape (mic_samples, 2), columns [top, bottom]
    mic_data: np.ndarray = field(default_factory=lambda: np.empty((0, 2), dtype=np.int16))
    # shape (piezo_samples, 2), columns [ceiling, floor]
    piezo_data: np.ndarray = field(default_factory=lambda: np.empty((0, 2), dtype=np.int16))

    @property
    def mic_top(self) -> np.ndarray:
        return self.mic_data[:, 0].astype(np.float64)

    @property
    def mic_bottom(self) -> np.ndarray:
        return self.mic_data[:, 1].astype(np.float64)

    @property
    def piezo_ceiling(self) -> np.ndarray:
        return self.piezo_data[:, 0].astype(np.float64)

    @property
    def piezo_floor(self) -> np.ndarray:
        return self.piezo_data[:, 1].astype(np.float64)

    def encode(self) -> bytes:
        return encode_event(self)


def _as_i16_samples(data, n_channels: int, name: str) -> np.ndarray:
    """Normalise arbitrary input into a ``(N, n_channels)`` int16 array."""
    arr = np.asarray(data, dtype=np.int16)
    if arr.size == 0:
        return np.empty((0, n_channels), dtype=np.int16)
    if arr.ndim == 1:
        if arr.shape[0] % n_channels != 0:
            raise ValueError(
                f"{name}: flat sample count {arr.shape[0]} is not a multiple of {n_channels}"
            )
        arr = arr.reshape(-1, n_channels)
    elif arr.ndim == 2:
        if arr.shape[1] != n_channels:
            raise ValueError(f"{name}: expected {n_channels} channels, got {arr.shape[1]}")
    else:
        raise ValueError(f"{name}: expected 1D or 2D array")
    return arr.astype(np.int16)


def _validate_header(header: NL01Header) -> None:
    if header.magic != MAGIC:
        raise ValueError(f"invalid magic: {header.magic!r}")
    if header.version != VERSION:
        raise ValueError(f"unsupported version: {header.version}")
    if not 0 <= header.timestamp_ms <= 2**63 - 1:
        raise ValueError("timestamp_ms must fit a non-negative signed 64-bit integer")
    if header.reserved != b"\x00" * 7:
        raise ValueError("reserved bytes must be zero")
    if not 1 <= header.mic_sample_rate <= _MAX_SANE_SAMPLE_RATE:
        raise ValueError(f"mic_sample_rate out of range: {header.mic_sample_rate}")
    if not 1 <= header.piezo_sample_rate <= _MAX_SANE_SAMPLE_RATE:
        raise ValueError(f"piezo_sample_rate out of range: {header.piezo_sample_rate}")
    if header.mic_samples < 0:
        raise ValueError("mic_samples must be >= 0")
    if header.piezo_samples < 0:
        raise ValueError("piezo_samples must be >= 0")
    if header.mic_spacing_mm <= 0 or header.piezo_spacing_mm <= 0:
        raise ValueError("spacing values must be positive")
    if not 1 <= header.trigger_source <= 5:
        raise ValueError(f"invalid trigger_source: {header.trigger_source}")


def encode_event(event: NL01Event) -> bytes:
    """Serialize an NL01Event into its exact on-wire byte representation."""
    header = event.header
    _validate_header(header)

    mic = _as_i16_samples(event.mic_data, 2, "mic_data")
    piezo = _as_i16_samples(event.piezo_data, 2, "piezo_data")

    header.mic_samples = mic.shape[0]
    header.piezo_samples = piezo.shape[0]

    if header.mic_samples and not header.mic_valid:
        header.flags |= FLAG_MIC_VALID
    if header.piezo_samples and not header.piezo_valid:
        header.flags |= FLAG_PIEZO_VALID

    packed = _HEADER_STRUCT.pack(
        header.magic,
        header.version,
        header.flags,
        header.timestamp_ms,
        header.mic_sample_rate,
        header.mic_samples,
        header.piezo_sample_rate,
        header.piezo_samples,
        header.pre_trigger_ms,
        header.mic_spacing_mm,
        header.piezo_spacing_mm,
        header.trigger_source,
        header.reserved,
    )

    body = b"".join(
        (
            mic.astype("<i2", copy=False).tobytes(order="C"),
            piezo.astype("<i2", copy=False).tobytes(order="C"),
        )
    )
    return packed + body


def decode_event(raw_bytes: bytes) -> NL01Event:
    """Parse raw NL01 bytes with strict validation. Raises ValueError on any violation."""
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        raise ValueError("raw_bytes must be bytes-like")
    raw = bytes(raw_bytes)
    if len(raw) < HEADER_SIZE:
        raise ValueError(f"packet too short: {len(raw)} bytes (< {HEADER_SIZE})")

    (
        magic,
        version,
        flags,
        timestamp_ms,
        mic_sr,
        mic_n,
        piezo_sr,
        piezo_n,
        pre_trigger_ms,
        mic_spacing,
        piezo_spacing,
        trigger_source,
        reserved,
    ) = _HEADER_STRUCT.unpack_from(raw, 0)

    header = NL01Header(
        timestamp_ms=timestamp_ms,
        flags=flags,
        mic_sample_rate=mic_sr,
        mic_samples=mic_n,
        piezo_sample_rate=piezo_sr,
        piezo_samples=piezo_n,
        pre_trigger_ms=pre_trigger_ms,
        mic_spacing_mm=mic_spacing,
        piezo_spacing_mm=piezo_spacing,
        trigger_source=trigger_source,
        magic=magic,
        version=version,
        reserved=reserved,
    )
    _validate_header(header)

    expected = HEADER_SIZE + (mic_n * 2 + piezo_n * 2) * _I16
    if len(raw) != expected:
        raise ValueError(
            f"packet length {len(raw)} != expected {expected} "
            f"(mic_samples={mic_n}, piezo_samples={piezo_n})"
        )

    offset = HEADER_SIZE
    mic_bytes = mic_n * 2 * _I16
    piezo_bytes = piezo_n * 2 * _I16
    mic = np.frombuffer(raw, dtype="<i2", count=mic_n * 2, offset=offset).reshape(-1, 2)
    offset += mic_bytes
    piezo = np.frombuffer(raw, dtype="<i2", count=piezo_n * 2, offset=offset).reshape(-1, 2)

    return NL01Event(header=header, mic_data=mic, piezo_data=piezo)
