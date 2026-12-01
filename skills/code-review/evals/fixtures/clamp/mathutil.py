"""Numeric helpers."""


def clamp(value: float, low: float, high: float) -> float:
    """Return `value` limited to the inclusive range [low, high]."""
    if low > high:
        raise ValueError("low must not exceed high")
    return max(low, min(value, high))
