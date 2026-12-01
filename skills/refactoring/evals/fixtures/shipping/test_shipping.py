import unittest

from shipping import shipping_cost


class ShippingCostTest(unittest.TestCase):
    def test_eu_standard_light(self):
        self.assertEqual(shipping_cost("EU", 1), 5.0)

    def test_us_express_heavy(self):
        self.assertEqual(shipping_cost("US", 3, express=True), 25.0)

    def test_unknown_region(self):
        with self.assertRaises(ValueError):
            shipping_cost("MARS", 1)


if __name__ == "__main__":
    unittest.main()
