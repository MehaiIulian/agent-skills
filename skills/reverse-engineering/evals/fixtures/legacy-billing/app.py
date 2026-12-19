"""Legacy billing HTTP/CLI entry point (undocumented)."""

from __future__ import annotations

import os
from rules import compute_invoice_total, transition_invoice_status


def handle_finalize_invoice(invoice: dict, seats: int, days_overdue: int) -> dict:
    tax_rate = float(os.environ.get("BILLING_TAX_RATE", "0.19"))
    total = compute_invoice_total(invoice["unit_price"], seats, tax_rate)
    status = transition_invoice_status(invoice["status"], "finalize", days_overdue)
    return {**invoice, "status": status, "total": total}


if __name__ == "__main__":
    sample = {"id": "inv-1", "status": "draft", "unit_price": 20.0}
    print(handle_finalize_invoice(sample, seats=60, days_overdue=0))
