# Design System & Responsive Specification Reference

Companion reference for [../SKILL.md](../SKILL.md).

## 1. Two-Tier Design Token Taxonomy

Separate **primitive** values (raw palette/scale) from **semantic** tokens (intent/role) so themes and brand updates never require editing individual screens.

### CSS Custom Properties Example

```css
:root {
  /* Primitive layer */
  --color-slate-950: #0f172a;
  --color-slate-700: #334155;
  --color-slate-100: #f1f5f9;
  --color-blue-600: #2563eb;
  --color-blue-500: #3b82f6;
  --color-red-600: #dc2626;
  --space-1: 0.25rem; /* 4px */
  --space-2: 0.5rem;  /* 8px */
  --space-4: 1rem;    /* 16px */
  --space-6: 1.5rem;  /* 24px */
  --radius-sm: 0.375rem;
  --radius-md: 0.75rem;
  --duration-fast: 150ms;
  --ease-standard: cubic-bezier(0.2, 0, 0, 1);

  /* Semantic layer (light theme default) */
  --bg-canvas: #ffffff;
  --bg-surface: var(--color-slate-100);
  --text-primary: var(--color-slate-950);
  --text-secondary: var(--color-slate-700);
  --action-primary: var(--color-blue-600);
  --action-danger: var(--color-red-600);
  --focus-ring: var(--color-blue-500);
}

@media (prefers-color-scheme: dark) {
  :root {
    --bg-canvas: var(--color-slate-950);
    --bg-surface: #1e293b;
    --text-primary: #f8fafc;
    --text-secondary: #cbd5e1;
  }
}

[data-theme="dark"] {
  --bg-canvas: var(--color-slate-950);
  --bg-surface: #1e293b;
  --text-primary: #f8fafc;
  --text-secondary: #cbd5e1;
}
```

### W3C DTCG JSON Structure

When exporting tokens for multi-platform pipelines, use `$value` and `$type`:

```json
{
  "color": {
    "text": {
      "primary": { "$value": "#0f172a", "$type": "color", "$description": "Default body text on light canvas" }
    }
  },
  "spacing": {
    "md": { "$value": "1rem", "$type": "dimension" }
  }
}
```

## 2. Token Categories Checklist

| Category | Required Roles | Notes |
| :--- | :--- | :--- |
| Color | canvas, surface, elevated surface, primary/secondary/muted text, border, primary/secondary/danger/success/warning actions, focus ring | Check light AND dark contrast (`>= 4.5:1` body text, `>= 3:1` large text / UI icons / borders) |
| Typography | font families, fluid display/heading/body/caption sizes, weights, line heights, letter spacing | Use `rem` + `clamp()` so browser zoom works |
| Spacing | 4px/8px base scale (`--space-1`..`--space-12`), section gutters, component internal padding | Avoid arbitrary one-off pixel values |
| Radius & Elevation | sm/md/lg/full radius; flat/low/medium/overlay shadows + z-index layers | Keep overlay/modal/toast z-index scale explicit |
| Motion | fast (`120-180ms`), normal (`200-300ms`), easing curves | Always pair with `@media (prefers-reduced-motion: reduce)` |

## 3. Mobile-First Responsive Breakpoint Ladder

Design for the narrowest viewport first, then progressively enhance layout density with `min-width` queries.

| Tier | Width | Typical Device | Navigation Pattern | Layout Expectation |
| :--- | :--- | :--- | :--- | :--- |
| Small mobile | `320px` | Compact phones / zoom reflow | Drawer or bottom bar | Single column, full-width primary actions, zero horizontal scroll |
| Standard mobile | `375px–639px` | Phones | Drawer or bottom bar | Single column, comfortable `16px` horizontal padding |
| Tablet | `640px–767px` / `768px` | Tablets (portrait) | Collapsible rail or drawer | 2-column grids where content fits, side-by-side form pairs |
| Laptop | `1024px` | Tablets (landscape) / small laptops | Persistent top bar or slim sidebar | 2–3 column grids, max readable prose `60–75ch` |
| Desktop | `1280px–1440px+` | Standard & wide monitors | Full sidebar + header | Centered max-width container (`1200–1440px`), balanced whitespace |

### Container & Fluidity Guidelines

- **Fluid type**: `font-size: clamp(1.5rem, 1.1rem + 1.5vw, 2.25rem);`
- **Container queries**: use `@container` for reusable cards, widgets, and summary tiles placed in both sidebars and main grids.
- **Touch targets**: target `>= 44x44px` on touch controls; never drop below `24x24px` (with spacing) for compact icon actions.
- **Safe areas**: reserve `env(safe-area-inset-bottom)` / `env(safe-area-inset-top)` on sticky headers, bottom bars, and drawers.
- **Viewport height**: prefer `min-height: 100dvh` over fixed `100vh` so mobile browser chrome does not clip content.
- **Motion**: wrap non-essential transitions so `prefers-reduced-motion: reduce` disables parallax, bounces, and long slides.

## 4. Low-Fidelity Wireframe Notation

Use compact ASCII wireframes in `.aidlc/inception/ui-spec.md` when visual images are unavailable or in headless runs:

```text
Mobile (320px-639px)                 Desktop (1024px+)
+--------------------------+         +-----------------------------------------------+
| [=] Brand         (Cart) |         | Brand     Nav1  Nav2  Nav3       [Search] (2) |
+--------------------------+         +------------------------+----------------------+
| Title                    |         | Main Form / Content    | Sticky Order Summary |
| [ Input field          ] |         | [ Input ] [ Input ]    | - Item A      $24.00 |
| [ Input field          ] |         | [ Input field        ] | - Shipping     $5.00 |
| Summary (collapsed)  [v] |         |                        | Total         $29.00 |
| [   Primary Action     ] |         | [  Primary Action  ]   | [   Complete Order ] |
+--------------------------+         +------------------------+----------------------+
```

Always annotate:
- Landmark elements (`<header>`, `<nav>`, `<main>`, `<aside>`, `<footer>`).
- Which elements move, collapse, or hide across breakpoints.
- Exact `data-testid` or region names shared with `developer`.
