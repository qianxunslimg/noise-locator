"""标定契约：空的间距覆盖值表示沿用采集包头，增益必须是有限正数。"""

import math

DEFAULT_CALIBRATION = {
    "piezo_ceiling_gain": 1.0,
    "piezo_floor_gain": 1.0,
    "mic_top_gain": 1.0,
    "mic_bottom_gain": 1.0,
    "mic_spacing_mm": None,
    "piezo_spacing_mm": None,
}


def validate_calibration(update: dict, current: dict | None = None) -> dict:
    if not isinstance(update, dict):
        raise ValueError("calibration must be an object")
    unknown = set(update) - DEFAULT_CALIBRATION.keys()
    if unknown:
        raise ValueError("unknown calibration fields: " + ", ".join(sorted(unknown)))
    result = {**DEFAULT_CALIBRATION, **(current or {})}
    for key, value in update.items():
        if key.endswith("_spacing_mm") and value is None:
            result[key] = None
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{key} must be a number")
        try:
            finite = math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError(f"{key} must be finite")
        if key.endswith("_gain"):
            if not 0.01 <= value <= 100:
                raise ValueError(f"{key} must be between 0.01 and 100")
            result[key] = float(value)
        else:
            if value != int(value) or not 1 <= value <= 65535:
                raise ValueError(f"{key} must be an integer between 1 and 65535, or null")
            result[key] = int(value)
    return result
