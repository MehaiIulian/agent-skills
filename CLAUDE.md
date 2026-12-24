# CLAUDE.md — Working on `agent-skills` with Claude Code

This repository is the **AI-DLC (AI-Driven Development Life Cycle)** plugin: 7 specialist agents (`agents/`), 20 portable skills (`skills/`), governance gates (`rules/`, `config/`), and stdlib-only Python CLIs (`scripts/`, `workflows/`). It is built to ease AI-assisted development work and runs on two harnesses (Claude Code and Antigravity). This file holds the core main-session governance sections (§0, §4, §5); the Claude-Code-specific working rules (§1–§3, §6–§8) live in [harnesses/claude-code/CLAUDE.md](harnesses/claude-code/CLAUDE.md) and are imported at the end. Neither file changes the flow: the flow is defined by the files below, and they always win over this file.

## 0. Sources of truth (read before acting, never contradict)

| What | File |
| :--- | :--- |
| Core operating principles | [rules/AGENTS.md](rules/AGENTS.md) |
| Active gates, depth triage, subagent caps, context rotation | [rules/gates.md](rules/gates.md) (generated) |
| Lifecycle runbook (Triage → Inception → Construction → Operation, rollback) | [skills/workflow/SKILL.md](skills/workflow/SKILL.md), [phases-and-gates.md](skills/workflow/references/phases-and-gates.md) |
| Role boundaries | `agents/<role>.md` (installed for Claude Code as `.claude/agents/<role>.md`) |
| Handoff Envelope + status transitions | [handoff-protocol.md](skills/subagent-orchestration/references/handoff-protocol.md) |
| All tunables | [config/config.json](config/config.json) (schema: `config/config.schema.json`, factory: `config/defaults.json`) |

**Check the project's volume first** (`python3 scripts/state.py volume --project <dir>`, or the AI-DLC Home path from another project): `0` off means no lifecycle (`state.py init` refuses); `1`–`4` set the mode and default depth of that project's new runs (applied by `init`). The level's subagent cap and security-audit scope are instructions I follow, not enforced by `state.py` or the hook. An active run keeps the settings recorded at its `init`. I change a project's volume only when the user asks; turning it off, lowering it, or going below the global mode needs `--yes`, and every change is kept in `profile.json` `history`.

Active profile today: mode `balanced`, depth `auto`, protocol `hybrid`, max parallel subagents `4`, max review rounds `3`, verifier required for code, security required for sensitive changes, traceability required, interactive sign-off required, fast-track conductor authoring enabled. Re-check with `python3 scripts/tune.py show` — do not trust this line if config changed.

**Do not change the flow.** No edits to gate policy, modes, agent roles, skill procedures, or `state.py` enforcement unless the user explicitly asks for that specific change.

## 4. Gates and approvals — never forged

- `--approved-by human` only after the user explicitly approves (via `AskUserQuestion` or a direct message), quoting their answer in the audit decision.
- **Interactive sign-off needs a real TTY** (`state.py signoff` reads `/dev/tty` with a random challenge). I cannot and must not complete it. I give the user the exact command to run **in their own terminal**:
  ```bash
  python3 scripts/state.py signoff --project <dir> --gate <inception_to_construction|construction_to_operation|operation_to_completed|rollback_review>
  ```
  then I run `state.py advance ... --approved-by human` after they confirm it succeeded.
- `--approved-by verifier` only with an independent verifier `APPROVED` envelope (+ security `APPROVED` when sensitive) and the persisted verification report; all units `approved`; `state.py trace --write --strict` clean.
- **Rollback safeguard** (review rounds > 3, `CRITICAL` contradiction, integration conflict, `BLOCKED` operation): run `state.py rollback ...`, stop in **every** mode, show the user all changed files/diffs and `.aidlc/rollbacks/<id>.md`, ask with `AskUserQuestion`, unlock only with `ack-rollback --approved-by human`.

## 5. Git rules ([git-pr-workflow](skills/git-pr-workflow/SKILL.md))

- Never commit to `main`. Branch by depth: fast-track → one `<type>/<slug>` task branch; standard/deep → task branch + `unit/<id>-<slug>` per unit, cut after prior units are integrated.
- Conventional Commits, matching history: `<type>(<scope>): <imperative summary>`. Generated files go in the same commit as the config change that produced them.
- Before staging: `git status` + `git diff`, scan for secrets / absolute user paths / stray `.aidlc/` runtime files.
- I commit only when the user asks. Never `git push`, `git tag`, `reset --hard`, `push --force`, `clean -fd`, `branch -D` without explicit authorization. Reverts are non-destructive (`git revert --no-edit` via `state.py rollback --git-revert`).
- Integration: record the task-branch SHA before merging each unit, verify the developer's **Alignment Line** against `.aidlc/inception/` and file ownership.

## Claude Code working rules (§1–§3, §6–§8)

@harnesses/claude-code/CLAUDE.md
