"""Shopping cart (unit U1)."""


class Cart:
    def __init__(self):
        self.items = {}

    def add_item(self, sku, qty):
        self.items[sku] = self.items.get(sku, 0) + qty
        if qty < 1:
            raise ValueError("quantity must be at least 1")
        return self.items[sku]

    def total_quantity(self):
        return sum(self.items.values())
