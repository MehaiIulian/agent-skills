# UI/UX Specification — <feature / flow name>

- **Related specs**: `.aidlc/inception/requirements.md` (`BR-*`, `FR-*`, `NFR-*`), `.aidlc/inception/design.md`
- **Owner**: `designer` (synced with `architect` and `developer`)
- **Theme support**: <light | dark | light + dark + high-contrast>
- **Target viewports**: `320px`, `375px`, `640px`, `768px`, `1024px`, `1280px`, `1440px+`
- **Prototype / mockup paths**: <e.g. `prototypes/<slug>/index.html` or `N/A`>

## 1. Goals, Personas & Key Journeys

| Persona | Goal | Primary Device | Related `BR-*` / `FR-*` |
| :--- | :--- | :--- | :--- |
| <persona> | <job to be done> | mobile / desktop | `BR-1`, `FR-1` |

## 2. User Flows

```mermaid
flowchart TD
    Entry["Entry point"] --> Step1["Primary screen"]
    Step1 -->|valid| Success["Confirmation state"]
    Step1 -->|invalid| Err["Inline validation error"]
    Step1 -->|no data| Empty["Empty state with CTA"]
```

## 3. Screen & Component Inventory

| Screen / Region | Route or Modal | Purpose | Key Landmarks / Elements | Low-Fi Wireframe Ref |
| :--- | :--- | :--- | :--- | :--- |
| <screen> | `<route>` | <what user accomplishes> | `<header>`, `<main>`, `<aside>` | §3.1 |

### 3.1 Wireframes (Mobile-First)

```text
Mobile (320px-639px)                 Desktop (1024px+)
+--------------------------+         +--------------------------------------+
| Header                   |         | Header                               |
+--------------------------+         +--------------------------------------+
| Primary content          |         | Main content          | Side panel   |
+--------------------------+         +--------------------------------------+
```

## 4. Design System & Tokens

| Token | Primitive / Light Value | Dark Value | Usage |
| :--- | :--- | :--- | :--- |
| `--bg-canvas` | `#ffffff` | `#0f172a` | Page background |
| `--text-primary` | `#0f172a` | `#f8fafc` | Primary body text (contrast >= 4.5:1) |
| `--action-primary` | `#2563eb` | `#3b82f6` | Primary buttons and links |
| `--focus-ring` | `#3b82f6` | `#60a5fa` | Keyboard `:focus-visible` indicator |
| `--space-4` | `1rem` | `1rem` | Default mobile container gutter |

## 5. Responsive Breakpoint & Reflow Matrix

| Region | `320px–639px` (Mobile) | `640px–1023px` (Tablet) | `1024px–1440px+` (Desktop) | Container Query / Overflow Rule |
| :--- | :--- | :--- | :--- | :--- |
| <nav / grid / table / modal> | <stacked / drawer> | <2-col / rail> | <full sidebar / 3-col> | <e.g. `@container card (min-width: 28rem)`, no horizontal scroll> |

## 6. Interactive States Matrix

| Component / View | `default` | `hover` | `focus-visible` | `active` | `disabled` | `loading` | `empty` | `error` |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| <component> | <spec> | <spec> | <2px ring> | <pressed> | <muted, aria-disabled> | <skeleton / spinner> | <copy + CTA> | <inline alert + recovery> |

## 7. Component Contract for `developer`

| Component | Owned By (`designer` / `developer`) | Props / Inputs | Events / Outputs | Exposed CSS / Token Hooks | `data-testid` Hooks |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `<ComponentName>` | `designer` (presentational) | `<typed props>` | `<callbacks>` | `--bg-surface`, `--radius-md` | `<id>` |

## 8. Open UX Decisions & Conservative Assumptions

| ID | Question / Assumption | Chosen Default (Headless-Safe) | Needs Human Confirmation? |
| :--- | :--- | :--- | :--- |
| `UX-1` | <e.g. mobile nav pattern> | <e.g. collapsible drawer> | yes / no |
