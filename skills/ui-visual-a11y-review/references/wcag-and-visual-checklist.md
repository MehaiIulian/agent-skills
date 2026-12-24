# WCAG 2.2 AA & Visual Responsive Checklist

Companion reference for [../SKILL.md](../SKILL.md).

## 1. WCAG 2.2 AA Accessibility Checklist

### Perceivable
- [ ] **Text contrast (SC 1.4.3)**: `>= 4.5:1` normal text, `>= 3:1` large text (`>= 24px` regular or `>= 18.66px` bold) in light and dark themes.
- [ ] **Non-text contrast (SC 1.4.11)**: `>= 3:1` for input borders, icons conveying state, toggles, and focus indicators.
- [ ] **Reflow (SC 1.4.10)**: content and controls remain usable with no horizontal scrolling at `320px` CSS width (except genuinely 2D data tables inside an `overflow-x: auto` container).
- [ ] **Non-text content (SC 1.1.1)**: informative images have concise `alt` text; decorative SVGs/images use `alt=""` or `aria-hidden="true"`.
- [ ] **Use of color (SC 1.4.1)**: error, warning, and success states pair color with icon or text copy.
- [ ] **Text resize (SC 1.4.4)**: uses `rem`/`em`/`clamp()` instead of fixed clipping containers (`height` + `overflow: hidden` on text blocks).

### Operable
- [ ] **Keyboard accessible (SC 2.1.1)**: every interactive control works via keyboard (`Tab`, `Enter`, `Space`, `Escape`, arrow keys where patterned).
- [ ] **No keyboard trap (SC 2.1.2)**: focus can exit every dialog, drawer, and menu.
- [ ] **Focus visible (SC 2.4.7) & not obscured (SC 2.4.11)**: `:focus-visible` indicator clearly visible and not hidden behind sticky headers/footers (`scroll-margin-top`).
- [ ] **Target size (SC 2.5.8)**: clickable controls are `>= 24x24px` minimum (`>= 44x44px` recommended on mobile/touch).
- [ ] **Reduced motion (SC 2.3.3 / best practice)**: non-essential animation respects `@media (prefers-reduced-motion: reduce)`.

### Understandable
- [ ] **Language (SC 3.1.1)**: `<html lang="...">` set accurately.
- [ ] **Labels & instructions (SC 3.3.2)**: every input has a visible `<label>` (never placeholder-only).
- [ ] **Error identification (SC 3.3.1)**: invalid inputs link to clear inline messages via `aria-invalid="true"` and `aria-describedby`.
- [ ] **Consistent navigation (SC 3.2.3)**: repeated nav items appear in the same relative order.

### Robust
- [ ] **Name, role, value (SC 4.1.2)**: native elements used where possible; custom widgets follow WAI-ARIA authoring patterns (`role`, `aria-expanded`, `aria-controls`).
- [ ] **Status messages (SC 4.1.3)**: async completion, loading, and validation summaries announce through `role="status"` / `role="alert"` or `aria-live`.

## 2. Visual & Responsive Polish Checklist

- [ ] **Viewport sweep**: checked `320px`, `375px`, `768px`, `1280px`, and `1440px` (or explicitly documented which were static-only).
- [ ] **No fixed-width mobile overflow**: no hard `width` / `min-width > 320px` breaking small viewports; grid uses `minmax(0, 1fr)`; flex children use `min-width: 0`.
- [ ] **Viewport height & safe area**: uses `100dvh` (not rigid `100vh`) and accounts for `env(safe-area-inset-*)` on sticky mobile chrome.
- [ ] **Token consistency**: colors, spacing, typography, radii, and shadows reference design tokens instead of ad-hoc values.
- [ ] **Visual hierarchy**: clear distinction between primary CTA, secondary actions, headings, and body copy; readable line measure (`60–75ch`).
- [ ] **All 8 states**: `default`, `hover`, `focus-visible`, `active`, `disabled`, `loading`, `empty`, and `error` present where applicable.
- [ ] **Long strings & media**: long unbroken words/titles wrap or truncate cleanly without overlapping icons; images declare `aspect-ratio` to prevent layout shift.
- [ ] **Dark mode parity**: surface layering, borders, disabled states, and shadows stay legible in dark mode.
