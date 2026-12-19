# Harness Adapters (Google Antigravity and Claude Code)

This file adapts `reverse-engineering` for **Google Antigravity** and **Claude Code** while keeping `SKILL.md`, `references/brownfield-checklist.md`, `assets/reverse-engineering-template.md`, and `scripts/inventory.py` harness-neutral.

## 1. Install Locations & Script Path

`scripts/inventory.py` is stdlib-only Python 3 and strictly read-only, so it works from every install location (copy or symlink):

| Scope / Harness | Skill Directory | Inventory Script Path |
| :--- | :--- | :--- |
| Repository root | `skills/reverse-engineering/` | `skills/reverse-engineering/scripts/inventory.py` |
| Antigravity (project) | `.agents/plugins/agent-skills/skills/reverse-engineering/` | `.agents/plugins/agent-skills/skills/reverse-engineering/scripts/inventory.py` |
| Antigravity (user) | `~/.gemini/config/plugins/agent-skills/skills/reverse-engineering/` | `~/.gemini/config/plugins/agent-skills/skills/reverse-engineering/scripts/inventory.py` |
| Claude Code (project) | `.claude/skills/reverse-engineering/` | `.claude/skills/reverse-engineering/scripts/inventory.py` |
| Claude Code (user) | `~/.claude/skills/reverse-engineering/` | `~/.claude/skills/reverse-engineering/scripts/inventory.py` |

## 2. Tool Mapping

| Reverse-Engineering Action | Canonical / Antigravity | Claude Code |
| :--- | :--- | :--- |
| Read source, configs, schemas | `read_file` | `Read`, `Glob`, `Grep` |
| Run read-only `scripts/inventory.py` | `run_command` | `Bash` |
| Write `.aidlc/inception/reverse-engineering-report.md` | `write_file` / `edit_file` | `Write` / `Edit` |
| Spawn read-only explorers or bespoke mappers | `invoke_subagent` / `define_subagent` | `Agent` (main session only) |
| Peer handoff to `architect` / `orchestrator` | `send_message` | Return Handoff Envelope as final response |
| Clarify stale docs or ambiguous rules with user | `ask_question` | `AskUserQuestion` |

## 3. Role Execution Split & Isolation

### Google Antigravity
- **`researcher`** (`commandExecutionPolicy: "sandbox"`, `inheritMcp: false`, `inheritCustomizations: true`): Strict read-only, shell-less explorer. Uses `read_file` only (no `scripts/inventory.py` execution, no writes), redacts secrets, and sends a compact Handoff Envelope via `send_message`.
- **`architect`**: Design-only Inception owner (`write_file`/`edit_file` restricted to `.aidlc/inception/` and `.aidlc/handoffs/`). Can spawn `researcher` via `invoke_subagent` (or bespoke read-only domain-mappers via `define_subagent` with `enable_write_tools: false`) and persists `.aidlc/inception/reverse-engineering-report.md`.
- **`orchestrator`**: Shell-capable conductor. Runs `python3 <skill>/scripts/inventory.py --project <dir>` (with `--json` when summarizing for subagents) and passes its redacted inventory summary into `researcher`/`architect`.

### Claude Code
- **Main session (`orchestrator`)**: Runs `python3 <skill>/scripts/inventory.py --project <dir>` via `Bash` and coordinates `researcher` and `architect` via `Agent` calls (Claude Code subagents cannot spawn child subagents or message peers directly).
- **`researcher` / `architect` subagents**: Follow the same read-only / `.aidlc/inception/`-only boundaries and return Handoff Envelopes in their final response for the main session to relay and persist.

## 4. Headless Cloud VM Usage (No Local `/dev/tty`)

When onboarding a brownfield repo from a headless VM (mobile/tablet/CI without a local controlling terminal):

```bash
python3 <home>/scripts/state.py init \
  --project <target-repo> \
  --title "Reverse engineer legacy service" \
  --intent "Reconstruct as-is architecture, schemas, and BR-* rules" \
  --headless \
  --depth deep
```

- Run `scripts/inventory.py` and complete `.aidlc/inception/reverse-engineering-report.md`.
- Pause in chat to present extracted `BR-*` rules, unknowns, and characterization-test seams before planning or modifying code.
- Deliver any follow-up refactoring or migration changes on a feature branch with a Pull Request as the human gate (`human_gate: "github_pr"`).
