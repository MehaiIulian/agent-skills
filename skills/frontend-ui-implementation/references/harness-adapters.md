# Harness Adapters (`frontend-ui-implementation`)

Adapts `frontend-ui-implementation` for **Google Antigravity**, **Claude Code**, and **Headless Cloud VMs** while keeping `SKILL.md`, `references/responsive-and-dev-handoff.md`, and `assets/component-handoff-template.md` harness-neutral.

## 1. Installed Skill Locations (`<skill>`)

| Scope / Harness | Skill Directory |
| :--- | :--- |
| Repository checkout | `skills/frontend-ui-implementation` |
| Google Antigravity (project) | `<project>/.agents/plugins/agent-skills/skills/frontend-ui-implementation` |
| Google Antigravity (user) | `~/.gemini/config/plugins/agent-skills/skills/frontend-ui-implementation` |
| Claude Code (project) | `<project>/.claude/skills/frontend-ui-implementation` |
| Claude Code (user) | `~/.claude/skills/frontend-ui-implementation` |

## 2. Canonical Tool Mapping

| Implementation Action | Google Antigravity | Claude Code |
| :--- | :--- | :--- |
| Inspect existing components, CSS, tokens, types | `read_file` | `Read`, `Glob`, `Grep` |
| Create/update CSS, tokens, markup, UI components | `write_file` / `edit_file` | `Write` / `Edit` |
| Run build, lint, type-check, UI tests | `run_command` / `manage_task` | `Bash` |
| Coordinate prop/event contracts with `developer` | `send_message` / Swarm `@mention` | Return Handoff Envelope for `orchestrator` relay |
| Spawn scoped helper (within unit ownership) | `define_subagent` / `invoke_subagent` | `Agent` (main session only) |
| Live viewport check | Built-in `browser` subagent | CLI checks (`Bash`: build, lint, Playwright/axe when installed) |

## 3. Harness Workflows

### Google Antigravity
- **Parallel UI + Logic Units**: Run on a disjoint `unit/<id>-<slug>` branch (`share` workspace for parallel waves alongside `developer`); never modify `.aidlc/state.json` on a `share` branch.
- **Direct Peer Sync**: Message `developer` via `send_message` (or Swarm `@mention` inside a user-invoked `/swarm`) with your Component Handoff Contract and `data-testid` hooks.
- **Live Browser Check**: After starting a local preview server (or opening a self-contained `.html` preview), delegate visual viewport checks (`320px`, `375px`, `768px`, `1280px`, `1440px`) to the built-in `browser` subagent before requesting `verifier` review.

### Claude Code
- **Isolated Worktree Authoring**: The main session (`orchestrator`) spawns `designer` via `Agent` (`subagent_type: "designer"`) on a disjoint worktree when running alongside `developer`.
- **Relay Handoff**: Return the filled `assets/component-handoff-template.md` and Alignment Line in your final response so `orchestrator` relays the contract to `developer` and `verifier`.
- **Verification**: Run project build, style/type checks, and component tests via `Bash` (plus headless Playwright/axe if present in the repo).

### Headless Cloud VM Mode (`--headless` / `github_pr`)
- Deliver committed UI/CSS/token/component changes and passing build/lint/test counts on `unit/<id>-<slug>` merged into the feature branch (never push or merge directly to `main`).
- Do not wait on desktop interactive browser sign-in; run automated build, CSS/HTML lint, component tests, and headless viewport scripts if available.
- Note any viewports that still merit human visual inspection in the Pull Request summary (`human_gate: "github_pr"`).
