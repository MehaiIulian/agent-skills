import unittest

from rules import compute_invoice_total


class TestLegacyBillingSmoke(unittest.TestCase):
    def test_volume_discount_applies_above_fifty_seats(self) -> None:
        self.assertEqual(compute_invoice_total(10.0, 60, 0.0), 540.0)


if __name__ == "__main__":
    unittest.main()
