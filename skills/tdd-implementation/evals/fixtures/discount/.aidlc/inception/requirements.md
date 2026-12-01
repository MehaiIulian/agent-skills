# Requirements: Order discounts

## Business Rules
- **BR-1**: A discount can never make an order total negative.

## Functional Requirements
- **FR-1**: Percentage discount (refs BR-1)
  - Given an order subtotal of 200.00 and a discount of 10 percent
  - When `apply_discount(subtotal, percent)` is called
  - Then it returns 180.00
- **FR-2**: Invalid percentage is rejected
  - Given a discount percent below 0 or above 100
  - When `apply_discount` is called
  - Then it raises `ValueError`

## Non-Functional Requirements
- **NFR-1**: Results are rounded to 2 decimal places.
