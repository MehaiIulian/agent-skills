# Harness Adapters (`commit-message`)

The `commit-message` skill is harness-neutral and runs identically across **Google Antigravity**, **Claude Code**, and headless cloud VMs.

## Installed Skill Locations (`<skill>`)

| Environment | `<skill>` Path |
| :--- | :--- |
| Repository checkout | `skills/commit-message` |
| Google Antigravity (user install) | `~/.gemini/config/plugins/agent-skills/skills/commit-message` |
| Google Antigravity (project install) | `<project>/.agents/plugins/agent-skills/skills/commit-message` |
| Claude Code (user install) | `~/.claude/skills/commit-message` |
| Claude Code (project install) | `<project>/.claude/skills/commit-message` |

Run the bundled CLI with:

```bash
python3 <skill>/scripts/commit_msg.py template
python3 <skill>/scripts/commit_msg.py inspect --project <project> --staged
python3 <skill>/scripts/commit_msg.py render --type feat --scope api --subject "..." --why "..." --what "..." --how "..." --impact "..."
python3 <skill>/scripts/commit_msg.py check <draft-file> --strict
```

## Canonical Tool Mapping

| Canonical Tool | Google Antigravity | Claude Code |
| :--- | :--- | :--- |
| `read_file` | `read_file` | `Read` / `Glob` / `Grep` |
| `run_command` | `run_command` | `Bash` |
| `write_file` | `write_file` | `Write` |
| `define_subagent` / `invoke_subagent` | `define_subagent` / `invoke_subagent` | `Agent` (bespoke prompt) |
| `ask_question` | `ask_question` | `AskUserQuestion` |
| `send_message` | `send_message` | Returned Handoff Envelope |

## Specialist Role Usage

- **`developer` (Construction)**: Runs `commit_msg.py inspect --staged` + `render`/`check` when creating atomic per-unit commits on `unit/<id>-<slug>` branches, pairing the commit with the unit's Alignment Line.
- **`operator` (Operation)**: Uses `commit-message` for documentation, changelog, and release-readiness commits after checking `git status` and `git diff`.
- **`orchestrator` (All phases)**: Uses `commit-message` for fast-track commits (when `fast_track_conductor_may_author` applies) and verifies that integrated commits answer **Why**, **What**, **How**, and **Impact**.

## Dedicated `commit-scribe` Dynamic Subagent Blueprint

When delegating commit drafting without giving the helper write access to the repo, spawn `commit-scribe`:

- **Google Antigravity (`define_subagent`)**:
  - `enable_write_tools`: `false`
  - `enable_subagent_tools`: `false`
  - `Workspace`: `"inherit"`
  - Note: Treat the subagent as read-only (`inheritMcp: false` mindset); it inspects the supplied diff/test summary, validates the message text via `commit_msg.py check` (or returns it to the parent to run), and never commits or pushes.
- **Claude Code (`Agent`)**:
  - Spawn a read-only general-purpose `Agent` with the `commit-scribe` prompt from `skills/subagent-orchestration/references/dynamic-subagent-templates.md`, returning the drafted and verified commit message in its final response.

## Headless Cloud VM Mode (`--headless` / `github_pr`)

When working inside a headless VM without a local `/dev/tty` (`state.py init ... --headless`):
- Never commit or push directly to `main` or `master`.
- Author human-readable `Why / What / How / Impact` commits on a feature branch (`<type>/<slug>` or `unit/<id>-<slug>`).
- Leave the branch ready for GitHub Pull Request review (`human_gate: "github_pr"`).
