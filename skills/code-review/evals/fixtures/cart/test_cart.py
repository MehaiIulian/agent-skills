import unittest

from cart import Cart


class CartTest(unittest.TestCase):
    def test_fr_1_add_item(self):
        cart = Cart()
        cart.add_item("sku-1", 2)
        self.assertEqual(cart.items, {"sku-1": 2})


if __name__ == "__main__":
    unittest.main()
