---
name: ui-ux-design
description: >-
  Design user flows, wireframes, mockups, clickable prototypes, design systems,
  design tokens (color, typography, spacing, elevation, motion, light and dark
  themes), interactive states, and mobile-first responsive breakpoint
  specifications (320px to 1440px+). Use when designing screens, user journeys,
  wireframes, design tokens, mockups, clickable prototypes, or responsive UI
  specifications before frontend coding begins.
license: MIT
metadata:
  phase: inception
  category: inception
  version: "1.0.0"
---

# UI/UX Design

Produce clear, responsive, build-ready UI/UX specifications and prototypes before frontend implementation starts.

- Token taxonomy, responsive ladder, wireframing: [references/design-system-and-responsive.md](references/design-system-and-responsive.md)
- Harness guidance (Antigravity, Claude Code, Headless VM): [references/harness-adapters.md](references/harness-adapters.md)
- Spec template (`.aidlc/inception/ui-spec.md`): [assets/ui-spec-template.md](assets/ui-spec-template.md)

## Hard rules

- **Align with `BR-*` rules**: trace every user flow and screen constraint to `.aidlc/inception/requirements.md`; never invent business logic or drop edge cases defined by `architect`.
- **Mobile-first responsive required**: every screen and layout must specify behavior starting at `320px` and reflowing up through `1440px+` with no horizontal overflow.
- **All 8 interactive states**: every interactive control or async view must define `default`, `hover`, `focus-visible`, `active`, `disabled`, `loading`, `empty`, and `error` (or explicitly mark a state N/A with rationale).
- **Inception boundary**: write specifications only under `.aidlc/inception/ui-spec.md` and draft prototypes only under agreed prototype paths; never modify production source code during Inception.

## 1. User flows & information architecture

1. List target personas, primary jobs-to-be-done, and entry points from `.aidlc/inception/requirements.md`.
2. Map each happy path, validation branch, empty path, and error recovery path using a Mermaid flowchart or numbered step list.
3. Group screens into a clear navigation hierarchy (top-level nav, nested views, modals/drawers, back/cancel behavior) and confirm each flow satisfies every applicable `BR-*` / `FR-*`.

## 2. Wireframes, mockups & prototypes

1. Produce low-fidelity ASCII or Mermaid layout wireframes for every new or modified screen, showing content priority and landmarks (`header`, `nav`, `main`, `aside`, `footer`).
2. Highlight primary call-to-action placement, form grouping, truncation rules for long text, and mobile-vs-desktop navigation shifts (e.g. bottom bar / drawer → horizontal nav / sidebar).
3. When a clickable prototype or visual mockup helps validate the interaction, author a self-contained static HTML/CSS preview (or visual artifact per [references/harness-adapters.md](references/harness-adapters.md)) using realistic placeholder copy — never real customer data.

## 3. Design system & tokens

1. Reuse existing project tokens and component primitives first; define new tokens only where gaps exist.
2. Specify two-tier tokens (primitive values mapped to semantic roles) across color, typography, spacing, border radius, elevation, z-index layers, and motion durations/easing (playbook: [references/design-system-and-responsive.md](references/design-system-and-responsive.md)).
3. Cover light and dark themes (plus high-contrast considerations) using semantic roles so contrast ratios stay compliant across modes (`>= 4.5:1` normal text, `>= 3:1` large text and UI controls).

## 4. Mobile-first responsive & container strategy

1. Define layout rules at each breakpoint (`320px`, `375px`, `640px`, `768px`, `1024px`, `1280px`, `1440px+`): grid columns, stack-to-row transitions, gutter/padding scale, and hidden/collapsed elements.
2. Prefer fluid typography and spacing (`clamp()`) and component-level `@container` rules where cards or panels appear in multiple slot widths.
3. Enforce touch target sizing (`>= 44x44px` recommended, `>= 24x24px` minimum), safe-area insets for notched devices, and `prefers-reduced-motion` fallbacks for transitions/animations.

## 5. Interactive states & edge cases

1. Fill the Interactive States Matrix in [assets/ui-spec-template.md](assets/ui-spec-template.md) for every interactive element and data-backed view: `default`, `hover`, `focus-visible`, `active`, `disabled`, `loading`, `empty`, and `error`.
2. Specify skeleton/spinner rules, optimistic vs confirmed updates, inline validation timing, long-word wrapping, internationalization expansion (+30–40% copy length), and keyboard interaction order (`Tab`, `Enter`, `Space`, `Escape`, arrow keys).

## 6. Handoff to `architect` & `developer`

1. Write `.aidlc/inception/ui-spec.md` using [assets/ui-spec-template.md](assets/ui-spec-template.md), listing every unresolved UX assumption explicitly.
2. Include a **Component Contract** table (`component`, `props`, `events`, `view states`, `data-testid`, `token hooks`) so `architect` can split disjoint UI units (`designer`) and logic/API units (`developer`) cleanly.
3. Return a `READY` Handoff Envelope (`skills/subagent-orchestration/references/handoff-protocol.md`) pointing to `.aidlc/inception/ui-spec.md` and any prototype files.

**Boundaries / hand-offs**: implementing UI code, CSS, or tokens → `skills/frontend-ui-implementation/SKILL.md`; accessibility & visual polish audit → `skills/ui-visual-a11y-review/SKILL.md`; business-rule elicitation & acceptance criteria → `skills/requirements-discovery/SKILL.md`; domain models & system boundaries → `skills/architecture-ddd/SKILL.md`.
