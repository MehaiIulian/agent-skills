# Harness Adapters (`ui-ux-design`)

Adapts `ui-ux-design` for **Google Antigravity**, **Claude Code**, and **Headless Cloud VMs** while keeping `SKILL.md`, `references/design-system-and-responsive.md`, and `assets/ui-spec-template.md` harness-neutral.

## 1. Installed Skill Locations (`<skill>`)

| Scope / Harness | Skill Directory |
| :--- | :--- |
| Repository checkout | `skills/ui-ux-design` |
| Google Antigravity (project) | `<project>/.agents/plugins/agent-skills/skills/ui-ux-design` |
| Google Antigravity (user) | `~/.gemini/config/plugins/agent-skills/skills/ui-ux-design` |
| Claude Code (project) | `<project>/.claude/skills/ui-ux-design` |
| Claude Code (user) | `~/.claude/skills/ui-ux-design` |

## 2. Canonical Tool Mapping

| Design Action | Google Antigravity | Claude Code |
| :--- | :--- | :--- |
| Read requirements, existing CSS/tokens, components | `read_file` | `Read`, `Glob`, `Grep` |
| Write `.aidlc/inception/ui-spec.md` & prototypes | `write_file` / `edit_file` | `Write` / `Edit` |
| Run token check / static server / build preview | `run_command` | `Bash` |
| Clarify UX preferences & trade-offs with user | `ask_question` | `AskUserQuestion` |
| Coordinate UX spec & component contracts with `architect` / `developer` | `send_message` (direct peer) | Return Handoff Envelope as final response for parent relay |
| Spawn focused helper (e.g. token inventory) | `define_subagent` / `invoke_subagent` | `Agent` (main session only) |

## 3. Harness Workflows

### Google Antigravity
- **Interactive HTML Prototypes**: Save self-contained `.html` prototype previews under the agreed prototype directory (or as a standalone artifact when presenting a visual preview) using inline CSS tokens so stakeholders can click through key states without a build step.
- **Visual Mockups**: When image generation is enabled in the environment, `generate_image` may be used for layout/concept mockups (omit surrounding device frames unless requested).
- **Live Viewport Preview**: Invoke the built-in `browser` subagent to preview local prototype servers or HTML pages across mobile (`375px`), tablet (`768px`), and desktop (`1280px` / `1440px`).
- **Direct Peer Sync**: Share `.aidlc/inception/ui-spec.md` pointers and Component Contracts directly with `architect` and `developer` via `send_message` (or Swarm `@mention` inside a user-invoked `/swarm`).

### Claude Code
- **Spec & Static Mockups**: Author `.aidlc/inception/ui-spec.md` (with Mermaid user flows + ASCII wireframes) and optional standalone HTML/CSS/SVG mockups using `Write` / `Edit`.
- **Orchestrator Relay**: Claude Code subagents cannot spawn child agents or message peers directly; return a `READY` Handoff Envelope in your final response so the main session (`orchestrator`) passes `.aidlc/inception/ui-spec.md` to `architect` and `developer`.
- **User Alignment**: Use `AskUserQuestion` for ambiguous UX choices (navigation model, dark-mode priority, mobile drawer vs bottom bar).

### Headless Cloud VM Mode (`--headless` / `github_pr`)
- Interactive desktop browsers and `/dev/tty` prompts are unavailable in headless cloud runs (`state.py init ... --headless`).
- Produce **self-contained Markdown specifications** (`.aidlc/inception/ui-spec.md` with Mermaid flows + ASCII wireframes) and commit any static `.html`/CSS prototype files on the feature branch so reviewers can inspect them in the Pull Request.
- Never block waiting for interactive browser sign-in or live UX approvals; record explicit **conservative UX assumptions** and open questions in the `Open UX Decisions` table of `.aidlc/inception/ui-spec.md`.
- Deliver on a feature branch with GitHub PR review as the human gate (`human_gate: "github_pr"`).
