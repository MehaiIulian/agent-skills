---
name: ui-visual-a11y-review
description: >-
  Audit frontend UI for WCAG 2.2 AA accessibility and visual responsive polish:
  color contrast ratios, keyboard navigation and focus order, ARIA roles and
  landmarks, screen-reader semantics, touch targets, reduced motion, viewport
  reflow and overflow checks across mobile, tablet, and desktop, and visual
  fidelity against mockups or UI specs. Use when auditing frontend UI for WCAG
  accessibility issues, checking color contrast or keyboard focus, inspecting
  responsive layout overflow across viewports, or performing a visual polish
  review.
license: MIT
metadata:
  phase: construction
  category: verification
  version: "1.0.0"
---

# UI Visual & Accessibility Review

Audit frontend markup, styles, responsive behavior, and visual fidelity against `.aidlc/inception/ui-spec.md` and WCAG 2.2 AA.

- WCAG 2.2 AA & visual polish checklist: [references/wcag-and-visual-checklist.md](references/wcag-and-visual-checklist.md)
- Harness guidance (Antigravity, Claude Code, Headless VM): [references/harness-adapters.md](references/harness-adapters.md)
- Report template: [assets/ui-review-report-template.md](assets/ui-review-report-template.md)

## Hard rules

- **Read-only during a review pass**: never edit another author's files, auto-fix CSS/HTML, or mutate git state during a review. Report exact remediation steps instead.
- **Evidence-backed findings**: cite exact `file:line`, affected viewport width (e.g. `320px`, `768px`, `1440px`), and WCAG 2.2 AA criterion (or visual spec rule) for every finding.
- **Supplements — never replaces — `verifier`**: this review focuses on UX, responsive reflow, visual fidelity, and accessibility; it never substitutes for the independent `verifier` `APPROVED` gate on `construction_to_operation` or for `security` audits.
- **No self-approval**: when inspecting your own UI unit before handoff, label the pass as a self-check and still send `NEEDS_REVIEW` to `verifier`.

## 1. Static markup, semantics & ARIA audit

1. Verify landmark structure (`<header>`, `<nav>`, `<main>`, `<aside>`, `<footer>`), `<html lang>`, single `<h1>`, and non-skipping heading hierarchy.
2. Flag clickable `<div>`/`<span>` controls lacking native semantics, form inputs without associated `<label>`/`aria-labelledby`, images missing meaningful `alt` (or `alt=""` when decorative), and redundant or invalid ARIA roles/attributes.
3. Check error messages, helper copy, and async status updates for `aria-describedby`, `aria-invalid`, and `aria-live` / `role="status"` / `role="alert"`.

## 2. Contrast, focus, keyboard & motion audit

1. Check foreground/background pairs across light and dark themes: `>= 4.5:1` for normal text, `>= 3:1` for large text (`>= 18pt` or `14pt` bold), non-text UI controls, and focus indicators.
2. Verify logical `Tab` order, zero keyboard traps, visible `:focus-visible` outlines (flag `outline: none` / `0` without a compliant replacement), modal focus trapping + focus return on `Escape`, and non-obscured focus (WCAG 2.2 SC 2.4.11).
3. Check touch/pointer target sizing (`>= 24x24px` WCAG 2.2 SC 2.5.8 minimum, `>= 44x44px` recommended on mobile) and `@media (prefers-reduced-motion: reduce)` handling.

## 3. Multi-viewport responsive reflow & overflow check

1. Inspect behavior across `320px`, `375px`, `768px`, `1280px`, and `1440px` (static CSS/HTML analysis plus live browser or headless viewport checks per [references/harness-adapters.md](references/harness-adapters.md)).
2. Flag fixed pixel widths wider than `320px`, missing `minmax(0, 1fr)` / `min-width: 0` on overflowing flex/grid tracks, fixed `height: 100vh` clipping on mobile browsers, horizontal scrollbars (WCAG 2.2 SC 1.4.10 Reflow), clipped sticky headers/drawers, and cramped mobile padding.

## 4. Visual hierarchy, token consistency & state completeness

1. Compare typography scale, spacing rhythm, borders, elevation, and color roles against `.aidlc/inception/ui-spec.md` and project design tokens (flag stray hardcoded colors or arbitrary spacing).
2. Confirm all 8 required states exist where applicable (`default`, `hover`, `focus-visible`, `active`, `disabled`, `loading`, `empty`, `error`), plus truncation/wrapping for long strings and image aspect-ratio stability.

## 5. Severity-ranked report & handoff envelope

1. Fill [assets/ui-review-report-template.md](assets/ui-review-report-template.md), ranking findings:
   - `CRITICAL`: unusable/inaccessible flow, keyboard trap, severe overflow blocking controls on `320px`, missing accessible names on primary actions.
   - `HIGH`: WCAG 2.2 AA contrast/focus/label failure, broken responsive layout, missing required `error`/`empty`/`loading` state.
   - `MEDIUM`: visual misalignment with tokens/spec, undersized secondary target (`24px–43px`), missing reduced-motion rule.
   - `LOW`: minor polish, spacing rhythm tweak, optional enhancement.
2. Any unresolved `CRITICAL`/`HIGH` finding → send `CHANGES_REQUESTED` via Handoff Envelope (`skills/subagent-orchestration/references/handoff-protocol.md`) to the unit author (`developer` or `designer`). Otherwise return `APPROVED` (noting any `MEDIUM`/`LOW` follow-ups) to `orchestrator` alongside the `verifier` gate.

**Boundaries / hand-offs**: UX flows & spec creation → `skills/ui-ux-design/SKILL.md`; fixing UI/CSS/component issues → `skills/frontend-ui-implementation/SKILL.md`; general functional/spec diff evaluation → `skills/code-review/SKILL.md`; XSS/auth/input-sanitization assessment → `skills/security-audit/SKILL.md`.
