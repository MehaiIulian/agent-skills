---
name: agent-tuning
description: >-
  Manually inspect, configure, and synchronize AI-DLC governance modes,
  adaptive depth defaults, orchestration limits, specialist agent models, tools,
  bound skills, and custom instructions, globally or for a single project
  (per-project tuning in <project>/.aidlc/tuning.json). Use when the user asks to
  tune, enable, disable, customize, or create AI-DLC agents or gate behavior,
  or to limit agents and skills for one project.
license: MIT
metadata:
  phase: all
  category: configuration
  version: "1.0.0"
---

# Manual Agent & AI-DLC Workflow Tuning

`config/config.json` is the single source of truth for AI-DLC behavior. Editing it through `scripts/tune.py` deterministically updates `agents/*.md` frontmatter + managed tuning blocks (`<!-- AIDLC:TUNING:START/END -->`) and `rules/gates.md` while preserving all hand-written agent prose.

## Step 1: Inspect Current Settings

```bash
python3 scripts/tune.py show
```

Review active governance mode, gate approvers, subagent nesting/concurrency caps, and each agent's `enabled` state, `model`, `tools`, `skills`, and `custom_instructions`.

## Step 2: Tune Governance & Orchestration

- **Switch human verification gate mode** (`strict`, `balanced`, or `autonomous`):
  ```bash
  python3 scripts/tune.py set-mode strict
  ```
- **Adjust orchestration protocol or subagent caps**:
  ```bash
  python3 scripts/tune.py set-orchestration \
    --protocol hybrid \
    --dynamic-subagents true \
    --max-depth 3 \
    --max-parallel 4 \
    --default-model inherit \
    --max-review-rounds 3
  ```

## Step 3: Tune Existing Specialist Agents

Modify model tiers, skills, tools, execution policy, spawn limits, or persistent tuning instructions:

```bash
python3 scripts/tune.py tune-agent developer \
  --model pro \
  --add-skill security-audit \
  --instruction "Always run typechecks alongside pytest before NEEDS_REVIEW."
```

Common tuning actions:
- Enable/disable an agent: `--enable` or `--disable` (disabling sets `mainAgent: false` and `subagent: false`).
- Toggle primary vs subagent visibility: `--main-agent true|false`, `--subagent true|false`.
- Clear or replace custom instructions: `--clear-instructions --instruction "..."`.
- Update execution policy: `--exec-policy off|auto|eager|sandbox`.

> **Guardrail**: `tune.py` validates every tool against the canonical tool set so misspelled tool names cannot hang subagents.

## Step 4: Create a New Persistent Specialist Agent

To promote a recurring role into a permanent specialist:

```bash
python3 scripts/tune.py create-agent perf-auditor \
  --description "Benchmarks hot paths and profiles memory/latency regressions." \
  --phase construction \
  --model pro \
  --skills code-review,systematic-debugging \
  --tools read_file,run_command,manage_task,send_message
```

## Step 5: Sync Check, Validate, or Reset

- Preview changes without writing: `python3 scripts/tune.py apply --dry-run`
- Verify zero drift between JSON config and Markdown files: `python3 scripts/tune.py apply --check`
- Validate the entire plugin after manual edits: `python3 scripts/validate.py`
- Restore factory defaults (`config/defaults.json`): `python3 scripts/tune.py reset` — this also deletes `agents/<name>.md` of agents created with `create-agent`, unless you pass `--keep-custom-agents`.

## Step 6: Tune a Single Project (`--project`)

When the user asks to change agents, skills, or orchestration limits for **one project only**, add `--project <dir>` instead of editing the global config. Overrides are stored sparsely in `<dir>/.aidlc/tuning.json`; untouched fields keep following `config/config.json`, and global files are never written.

```bash
python3 scripts/tune.py show --project <dir>                                   # effective config, overrides marked *
python3 scripts/tune.py tune-agent operator --project <dir> --disable
python3 scripts/tune.py tune-agent developer --project <dir> --model pro --add-skill security-audit
python3 scripts/tune.py set-orchestration --project <dir> --max-parallel 2
python3 scripts/tune.py set-skills --project <dir> --skills <a,b,c>            # or --all to clear the allow-list
python3 scripts/install.py claude-code --project <dir>                        # install from the effective config
python3 scripts/tune.py apply --project <dir> --check                         # exit 1 on drift
python3 scripts/tune.py tune-agent developer --project <dir> --reset           # drop one agent's overrides
python3 scripts/tune.py reset --project <dir> --yes                           # drop all project overrides
```

Rules:
- **Volume vs tuning**: gate mode, default depth and security-audit scope belong to `state.py volume`; `set-mode --project` is refused. Tuning `max_parallel_subagents` wins over the volume level, which wins over global.
- **Locked (global-only)**: `--require-verifier`, `--require-security`, `--fast-track-self-author`, `require_traceability_for_operation`; `orchestrator`/`verifier` stay enabled; `researcher`/`verifier`/`security` never gain `edit_file`/`write_file`. `create-agent`, `--exec-policy`, `--main-agent`, `--subagent`, `--description` are global-only. Never try to work around a lock.
- **Lists replace**: a set tools/skills/instructions list or allow-list replaces the global list whole. With an allow-list, every skill bound to an enabled agent must be listed (add an agent's skills before re-enabling it).
- **Never hand-edit `tuning.json` without validating**: run `tune.py show --project <dir>` afterwards; it exits 1 and lists the errors for an invalid file (`install.py` and `state.py init` refuse it too).
- **Installer effects** (Claude Code project installs only): unselected AI-DLC agents/skills are removed from `<dir>/.claude/` and denied in `<dir>/.claude/settings.json` (`Agent(<n>)`, `Skill(<n>)`, tracked in `.claude/aidlc-managed.json`) so user-scope copies are hidden in that project. Project tuning is ignored when installing into the AI-DLC home itself.
- **Sync**: `tune.py ... --project` re-syncs only installs tracked by `.claude/aidlc-managed.json`. An untuned install (no `tuning.json`, no `--skills`) records none, so after tuning it `tune.py` prints "... not tracked by an install manifest; re-run `python3 <repo>/scripts/install.py claude-code --project <dir>` ..." and `apply --project <dir> --check` exits 1; re-run `install.py` once and later changes re-sync. A failed sync after `reset --project --yes` reports that the tuning was removed.
- An active run keeps its recorded snapshot; `state.py status` and the hook report later changes as applying to the next run.
