# Responsive CSS Patterns & Designer ↔ Developer Handoff

Companion reference for [../SKILL.md](../SKILL.md).

## 1. Mobile-First Responsive Patterns

### Layout & Overflow Safety

```css
/* Base: 320px mobile-first */
.card-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--space-4);
  padding-inline: max(var(--space-4), env(safe-area-inset-left));
}

@media (min-width: 640px) {
  .card-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (min-width: 1024px) {
  .card-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: var(--space-6);
  }
}

/* Container-aware reusable card */
.card-slot {
  container-type: inline-size;
}

.product-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  min-width: 0;
}

@container (min-width: 28rem) {
  .product-card {
    flex-direction: row;
    align-items: center;
  }
}
```

### Guardrails

- Prefer `minmax(0, 1fr)` over bare `1fr` so long unbroken tokens or tables do not blow out grid width on `320px` screens.
- Add `min-width: 0` on flex children containing truncated titles or URLs, and wrap wide data tables in `overflow-x: auto` with an accessible label.
- Use `min-height: 100dvh` (with `100vh` fallback only when older browsers matter) instead of fixed `height: 100vh`.
- Reserve `env(safe-area-inset-top)` / `env(safe-area-inset-bottom)` for fixed headers, sticky footers, and mobile drawers.
- Keep decorative animations wrapped:
  ```css
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
      animation-duration: 0.01ms !important;
      transition-duration: 0.01ms !important;
      scroll-behavior: auto !important;
    }
  }
  ```

## 2. Adapting to the Existing Stack

| Stack Detected | Follow Project Convention |
| :--- | :--- |
| Vanilla CSS / PostCSS | `:root` semantic custom properties, BEM or existing class naming, `min-width` queries |
| CSS Modules | Co-located `*.module.css` importing shared tokens from the theme sheet |
| Tailwind CSS | Extend tokens in `tailwind.config.*` / `@theme`; mobile-first unprefixed → `sm:`/`md:`/`lg:`/`xl:`; avoid arbitrary values when a token exists |
| Component frameworks (React, Vue, Svelte) | Typed presentational props/slots, controlled state passed from parent container, zero direct fetch/store mutations in leaf UI |

## 3. Designer ↔ Developer Split & Contract Matrix

Keep file ownership strictly disjoint across parallel or sequential units.

| Responsibility | `designer` Unit | `developer` Unit |
| :--- | :--- | :--- |
| Design tokens & theme sheets | Owns (`styles/tokens.css`, Tailwind theme) | Consumes |
| Semantic markup, layout, CSS, responsive rules | Owns (presentational components / templates) | Consumes |
| Interactive UI states (`loading`/`empty`/`error` views) | Owns visual rendering driven by props | Drives state values & async transitions |
| Domain logic, pricing, auth, `BR-*` invariants | Never implements | Owns + unit/integration tests |
| API clients, caching, global state stores | Never implements | Owns |
| Shared types / view-model props contract | Agreed before coding (or `depends_on` contract unit) | Implements producer & container wiring |
| `data-testid` & ARIA hooks | Exposes & documents in handoff | Reuses in E2E/integration tests |

### Recommended Unit Ordering

1. **Contract / Tokens unit** (optional Wave 1): shared view-model types (`src/types/...`) and design tokens (`styles/tokens.css`).
2. **Parallel Wave 2** (disjoint files): `designer` builds presentational UI/CSS components with fixture/storybook states while `developer` builds domain logic, API handlers, and state hooks.
3. **Wave 3 Integration** (`depends_on` Wave 2): `developer` wires real data/handlers into `designer`'s components and runs full integration tests; `designer` runs `ui-visual-a11y-review` across viewports; `verifier` gates `construction_to_operation`.
