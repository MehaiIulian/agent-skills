# Component Handoff — `designer` → `developer`

- **Unit ID / Branch / SHA**: `<unit-id>` / `unit/<id>-<slug>` / `<sha>`
- **Alignment Line**: `<branch> (<sha>) | <unit-id> | <BR/FR IDs> | <1-line summary> | <docs & app-context alignment>`
- **Owned Files Changed**: `<comma-separated paths>`
- **Related Spec**: `.aidlc/inception/ui-spec.md`

## 1. Props & Events Contract

| Component | Import Path | Props (name: type, default) | Events / Callbacks | Async States Handled |
| :--- | :--- | :--- | :--- | :--- |
| `<ComponentName>` | `<path>` | `<props>` | `<callbacks>` | `loading`, `empty`, `error`, `ready` |

## 2. Exposed CSS / Design Token Hooks

- Tokens added or consumed: `--bg-surface`, `--text-primary`, `--space-4`, `--focus-ring`
- Theme selectors supported: `prefers-color-scheme: dark`, `[data-theme="dark"]`
- Reduced-motion rule: `<verified / N/A>`

## 3. Responsive Breakpoints Verified

| Viewport | Layout Verified | Overflow Check |
| :--- | :--- | :--- |
| `320px` | single column stack | no horizontal scroll |
| `375px` | mobile spacing / touch targets | no horizontal scroll |
| `768px` | tablet grid / rail | no horizontal scroll |
| `1280px` | desktop grid | readable measure |
| `1440px` | wide container cap | centered, balanced |

## 4. `data-testid` & Accessibility Hooks

| Element | `data-testid` | Role / Label / Keyboard Behavior |
| :--- | :--- | :--- |
| `<control>` | `<id>` | `<e.g. button, aria-label, Enter/Space>` |

## 5. Integration Notes for `developer`

- Wire data fetching, validation, and `BR-*` enforcement in the container/parent unit — keep leaf views pure.
- Verification run: `<exact build / lint / test commands and pass/fail counts>`.
- Self-check notes (`ui-visual-a11y-review`): `<clean / open MEDIUM or LOW notes>`.
