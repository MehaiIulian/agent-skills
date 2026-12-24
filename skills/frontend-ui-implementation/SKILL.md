---
name: frontend-ui-implementation
description: >-
  Build frontend UI components, semantic HTML markup, CSS architecture (CSS
  custom properties, Grid, Flexbox, container queries, Tailwind, CSS Modules),
  mobile-first responsive layouts, design token wiring, light and dark themes,
  and interactive UI prototypes in code with typed component contracts. Use when
  implementing frontend components, styling, responsive CSS layouts, design
  tokens in code, interactive UI states, or dark/light themes.
license: MIT
metadata:
  phase: construction
  category: construction
  version: "1.0.0"
---

# Frontend UI Implementation

Turn `.aidlc/inception/ui-spec.md` into clean, accessible, mobile-first frontend markup, styling, tokens, and presentational components without colliding with `developer` units.

- Responsive CSS patterns & Designer ↔ Developer contract: [references/responsive-and-dev-handoff.md](references/responsive-and-dev-handoff.md)
- Harness guidance (Antigravity, Claude Code, Headless VM): [references/harness-adapters.md](references/harness-adapters.md)
- Component handoff template: [assets/component-handoff-template.md](assets/component-handoff-template.md)

## Hard rules

- **Disjoint unit ownership & branch hygiene**: edit only the CSS, token, layout, template, presentational component, and UI-test files assigned to your unit on `unit/<id>-<slug>`. Never touch `developer`'s domain logic, backend routes, database schemas, or API handlers.
- **No leaked business logic**: presentational components render props and emit events; keep calculations, authorization, pricing, and validation rules (`BR-*`) in `developer`'s domain modules.
- **Mobile-first responsive**: write base styles for `320px` and layer `min-width` / `@container` enhancements upward; guarantee zero horizontal overflow at `320px` and fluid spacing across `375px`–`1440px+`.
- **Semantic HTML & keyboard operability from line 1**: use native `<button>`, `<a>`, `<label>`, `<fieldset>`, and landmarks — never clickable `<div>`/`<span>` controls or `outline: none` without `:focus-visible`.
- **Clean verification**: never silence lint, type, build, or component test errors; never skip tests to force green.

## 1. Sync with `ui-spec.md` & `developer` contract

1. Read `.aidlc/inception/ui-spec.md` (if absent, confirm the minimal UI scope first using `skills/ui-ux-design/SKILL.md`).
2. Confirm the project's existing styling stack (vanilla CSS, CSS Modules, Tailwind, Sass, component library) and reuse existing primitives before adding new rules.
3. Align with `developer` on typed `props`, callback signatures, async view-state unions (`loading | empty | error | ready`), CSS token hooks, and `data-testid` attributes ([references/responsive-and-dev-handoff.md](references/responsive-and-dev-handoff.md)).

## 2. Wire design tokens & theme primitives

1. Implement or update primitive and semantic tokens (CSS custom properties, Tailwind theme config, or token JSON outputs) matching the spec.
2. Provide light and dark theme values (`prefers-color-scheme: dark` and explicit `[data-theme="dark"]` when specified) using semantic roles rather than raw hex values inside components.
3. Guard all decorative animations/transitions with `@media (prefers-reduced-motion: reduce)`.

## 3. Build semantic markup & responsive layout

1. Structure each view with proper landmarks (`<header>`, `<nav>`, `<main>`, `<aside>`, `<footer>`), one `<h1>` per page, logical heading order, and associated `<label htmlFor="...">` elements.
2. Build layouts mobile-first using CSS Grid (`minmax(0, 1fr)` to prevent track blowouts), Flexbox (`min-width: 0` on shrinking items), fluid `clamp()` scales, `min-height: 100dvh`, safe-area insets, and `@container` queries for reusable cards/panels.
3. Keep touch targets `>= 44x44px` on primary mobile controls (never below `24x24px`).

## 4. Implement all interactive & async states

1. Render every state defined in the spec: `default`, `hover`, `focus-visible`, `active`, `disabled`, `loading`, `empty`, and `error`.
2. Ensure focus rings remain clearly visible against both light and dark surfaces (`:focus-visible`), dialogs restore focus on close, and inline validation errors connect via `aria-describedby` and `aria-invalid`.
3. Write or update focused UI/component tests covering state rendering, responsive classes/slots, and keyboard interactions matching the project's existing test framework.

## 5. Run checks & pre-handoff self-audit

1. Run the repository's existing build, type-check, style/CSS lint, and UI test commands and record exact pass/fail counts.
2. Run a self-check using `skills/ui-visual-a11y-review/SKILL.md` across `320px`, `375px`, `768px`, `1280px`, and `1440px` (or note headless verification limits explicitly in the handoff).
3. Inspect `git status` and `git diff` to verify only unit-owned files changed.

## 6. Handoff to `developer` & `verifier`

1. Fill [assets/component-handoff-template.md](assets/component-handoff-template.md) so `developer` can wire real state/API data with zero guesswork.
2. Commit unit changes on `unit/<id>-<slug>` following `skills/git-pr-workflow/SKILL.md` and `skills/commit-message/SKILL.md`, and emit the Alignment Line.
3. Return `NEEDS_REVIEW` (`skills/subagent-orchestration/references/handoff-protocol.md`) to `verifier` (and `developer` when downstream units consume your components). Never self-approve.

**Boundaries / hand-offs**: UX flows, wireframes & token planning → `skills/ui-ux-design/SKILL.md`; accessibility & visual inspection → `skills/ui-visual-a11y-review/SKILL.md`; domain logic & behavioral unit implementation → `skills/tdd-implementation/SKILL.md`; branches & PRs → `skills/git-pr-workflow/SKILL.md`; commit text → `skills/commit-message/SKILL.md`.
