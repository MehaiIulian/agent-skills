# Requirements: Loyalty points

- **BR-1**: Customers earn 1 point per whole euro of a paid order; refunded orders reverse the points.
- **BR-2**: A points balance can never go below zero.
- **BR-3**: Points expire 12 months after they were earned.
- **FR-1**: Earn points on payment (refs BR-1)
  - Given a customer pays an order of 42.70 EUR
  - When the `OrderPaid` event is consumed
  - Then the customer's balance increases by 42 points exactly once (idempotent per order id)
- **FR-2**: Redeem points at checkout (refs BR-2)
  - Given a balance of 100 points
  - When the customer redeems 150 points
  - Then the request is rejected with `InsufficientPoints`
- **NFR-1**: Balance reads p95 < 50 ms.
- **NFR-2**: The checkout service (separate deployable) must keep working if the loyalty service is down.

Context: orders and payments live in an existing `checkout` service (PostgreSQL). Events are published on a Kafka topic `orders.v1`.
