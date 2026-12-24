# ProductCard UI Spec (Fixture)

- Displays product image (16:9 ratio), title (may be long), price, stock badge, and "Add to bag" action.
- Mobile (`320px`–`639px`): vertical stack; full-width button (`min-height: 44px`).
- Wide container (`>= 28rem` inline size): horizontal layout with image on the left and details on the right.
- Must handle `default`, `hover`, `focus-visible`, `active`, `disabled` (out of stock), `loading` (skeleton), `empty`, and `error` states.
- Must reuse tokens from `styles/tokens.css` and respect reduced-motion preferences.
