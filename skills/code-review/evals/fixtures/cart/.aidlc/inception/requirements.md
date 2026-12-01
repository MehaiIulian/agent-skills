# Requirements: Shopping cart

- **BR-1**: Item quantity must be between 1 and 99 inclusive.
- **FR-1**: Adding an item
  - Given an empty cart
  - When `add_item("sku-1", 2)` is called
  - Then the cart contains sku-1 with quantity 2
- **FR-2**: Rejecting invalid quantity (refs BR-1)
  - Given any cart
  - When `add_item` is called with quantity 0 or 100
  - Then it raises `ValueError` and the cart is unchanged
