from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Coupon:
    code: str
    amount_off_cents: int
    expires_on: date


def apply_coupons(subtotal_cents: int, coupons: list[Coupon], today: date) -> int:
    """Return discounted total in cents.

    Existing rules:
    - At most one coupon may be applied per order.
    - Expired coupons (expires_on < today) are rejected.
    - Final total cannot drop below zero.
    """
    if len(coupons) > 1:
        raise ValueError("Only one coupon is allowed per order")
    if not coupons:
        return subtotal_cents
    coupon = coupons[0]
    if coupon.expires_on < today:
        raise ValueError(f"Coupon {coupon.code} is expired")
    return max(0, subtotal_cents - coupon.amount_off_cents)
