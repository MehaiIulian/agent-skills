"""Implicit billing business rules extracted from legacy production code."""

from __future__ import annotations

GRACE_PERIOD_DAYS = 14
VOLUME_DISCOUNT_SEAT_THRESHOLD = 50
VOLUME_DISCOUNT_RATE = 0.10


def compute_invoice_total(unit_price: float, seats: int, tax_rate: float) -> float:
    if seats <= 0:
        raise ValueError("seats must be positive")
    subtotal = unit_price * seats
    if seats > VOLUME_DISCOUNT_SEAT_THRESHOLD:
        subtotal *= 1.0 - VOLUME_DISCOUNT_RATE
    return round(subtotal * (1.0 + tax_rate), 2)


def transition_invoice_status(current: str, action: str, days_overdue: int = 0) -> str:
    if current == "finalized":
        raise ValueError("finalized invoices are immutable")
    if action == "finalize" and current == "draft":
        return "finalized"
    if action == "suspend" and days_overdue > GRACE_PERIOD_DAYS:
        return "suspended"
    raise ValueError(f"unsupported transition: {current} -> {action}")
