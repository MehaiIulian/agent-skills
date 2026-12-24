# Harness Adapters (`ui-visual-a11y-review`)

Adapts `ui-visual-a11y-review` for **Google Antigravity**, **Claude Code**, and **Headless Cloud VMs** while keeping `SKILL.md`, `references/wcag-and-visual-checklist.md`, and `assets/ui-review-report-template.md` harness-neutral.

## 1. Installed Skill Locations (`<skill>`)

| Scope / Harness | Skill Directory |
| :--- | :--- |
| Repository checkout | `skills/ui-visual-a11y-review` |
| Google Antigravity (project) | `<project>/.agents/plugins/agent-skills/skills/ui-visual-a11y-review` |
| Google Antigravity (user) | `~/.gemini/config/plugins/agent-skills/skills/ui-visual-a11y-review` |
| Claude Code (project) | `<project>/.claude/skills/ui-visual-a11y-review` |
| Claude Code (user) | `~/.claude/skills/ui-visual-a11y-review` |

## 2. Canonical Tool Mapping

| Review Action | Google Antigravity | Claude Code |
| :--- | :--- | :--- |
| Read markup, CSS, tokens, UI specs | `read_file` | `Read`, `Glob`, `Grep` |
| Run read-only lint / a11y / viewport checks | `run_command` | `Bash` |
| Live multi-viewport visual inspection | Built-in `browser` subagent | CLI tools only (e.g. headless Playwright / axe-core / stylelint if installed) |
| Send `APPROVED` / `CHANGES_REQUESTED` findings | `send_message` / Swarm `@mention` | Return Handoff Envelope as final response for `orchestrator` relay |

## 3. Harness Workflows

### Google Antigravity
- Start or point to a local preview server / self-contained `.html` preview, then delegate visual inspection across `320px`, `375px`, `768px`, `1280px`, and `1440px` to the built-in `browser` subagent (checking horizontal overflow, truncation, focus rings, and theme contrast).
- Combine visual findings with static `read_file` inspection of HTML/CSS/TSX/ARIA and any read-only CLI checks (`run_command`, never `--fix` or snapshot updates).
- Send `CHANGES_REQUESTED` directly to the unit author (`developer` or `designer`) via `send_message`, or `APPROVED` (with the filled report) to `orchestrator` alongside `verifier`.

### Claude Code
- Perform thorough static markup, ARIA, contrast, focus-style, and CSS breakpoint inspection using `Read` and `Grep`.
- Run read-only automated accessibility or lint tools via `Bash` when already installed in the repo (e.g. `eslint`, `stylelint`, `pa11y`, `axe`, or headless Playwright scripts). Never install global packages or pass `--fix`.
- Return the filled report and severity-ranked findings in your final response so `orchestrator` relays them to `developer` / `designer` and `verifier`.

### Headless Cloud VM Mode (`--headless` / `github_pr`)
- Interactive desktop browser inspection is unavailable in headless cloud runs (`state.py init ... --headless`).
- Rely on static HTML/CSS/ARIA analysis plus any repo-installed headless checks (Playwright/Chromium, axe-core, stylelint, build/type-check).
- Clearly list in the report which viewports were verified programmatically vs. static-only, and flag any subjective visual checks for human review in the GitHub Pull Request (`human_gate: "github_pr"`).
