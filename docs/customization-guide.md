# Customization & Tuning Guide

## 1. Tuning Recipes (`scripts/tune.py`)

All tuning changes live in [config/config.json](../config/config.json) and propagate cleanly via `scripts/tune.py apply`:

- **Switch gate strictness**:
  ```bash
  python3 scripts/tune.py set-mode strict       # Human approval at every phase boundary
  python3 scripts/tune.py set-mode balanced     # Default: human Inception + Operation gates, verifier Construction gate
  python3 scripts/tune.py set-mode autonomous   # Verifier + auto gates; pauses only on blockers
  ```
- **Control dynamic subagent creation & concurrency**:
  ```bash
  python3 scripts/tune.py set-orchestration \
    --dynamic-subagents true \
    --max-depth 2 \
    --max-parallel 4 \
    --default-model flash
  ```
- **Adjust an agent's model, skills, tools, or persistent instructions**:
  ```bash
  python3 scripts/tune.py tune-agent architect --model pro --add-skill security-audit
  python3 scripts/tune.py tune-agent researcher --model flash_lite
  python3 scripts/tune.py tune-agent developer --instruction "Prefer table-driven unit tests."
  ```
- **Disable an agent without deleting it**:
  ```bash
  python3 scripts/tune.py tune-agent security --disable
  ```
  Disabling writes `mainAgent: false` and `subagent: false` into `agents/security.md` while keeping your config and prose intact. Re-enable later with `--enable`.

## 2. Per-Project Volume

Each project can set its own AI-DLC intensity with `python3 scripts/state.py volume --project <dir> <0-4>` (0 off, 1 light, 2 balanced, 3 strict, 4 max). The level lives in `<dir>/.aidlc/profile.json`; what each level means is defined centrally in `config/config.json` under `volume.levels` (fields: `enabled`, `mode`, `default_depth`, `max_parallel_subagents`, `always_security_audit`). Edit a level there and run `python3 scripts/tune.py apply` to refresh the table in `rules/gates.md`; `scripts/validate.py` checks the section. Projects without a profile follow the global settings.

Only the mode and default depth (applied by `state.py init`) and the level-0 `init` block are enforced; the level's `max_parallel_subagents` and `always_security_audit` are instructions to the agents, not enforced by `state.py` or the hook. `state.py init` records the level's settings in the run's state, so lowering the volume mid-run changes only the next run. A level lower than the project's current level, one that turns AI-DLC off, or one less strict than the global `governance.mode` needs `--yes` (raising it does not); every change is kept in the profile's `history` (last 50 entries). Agents change a project's volume only when the user asks.

The hook reads a project's state and volume from the same root. Starting at the session's working directory it stops at the nearest directory that holds `.aidlc/state.json` or `.aidlc/profile.json` (so a monorepo package's run wins over the repository's). The walk is bounded by `$CLAUDE_PROJECT_DIR` when the working directory is inside it (no marker below: `$CLAUDE_PROJECT_DIR` itself), otherwise by the nearest directory containing `.git` (no marker: that directory; no `.git`: the working directory alone). A working directory outside `$CLAUDE_PROJECT_DIR` is resolved on its own, and a payload without one uses `$CLAUDE_PROJECT_DIR`. The walk never climbs into `$HOME` or above, but a session whose project or working directory is `$HOME` itself uses `$HOME/.aidlc`. Antigravity `workspacePaths` follow as given; when there are several roots, the volume and active-session messages name the root they come from. A `.aidlc/` above the resolved root never applies. The user-scope hook's duplicate check reads the settings Claude Code loaded: `$CLAUDE_PROJECT_DIR/.claude/settings*.json` when set, else the resolved root's.

## 3. The Lifecycle Hook (`hooks.json`)

[hooks.json](../hooks.json) defines `gate-guard`, **enabled by default for Antigravity**. Antigravity runs plugin hook commands from the plugin root, so the command stays the relative `python3 ./scripts/hooks/gate_guard.py`. Once installed, it runs in every Antigravity project, but it stays silent (`{}`) on `SessionStart`, `PreInvocation` and `PreToolUse` in any project with no `.aidlc/` (neither `.aidlc/state.json` nor `.aidlc/profile.json`). At volume `0` with no active run it only shows the one-line `[AI-DLC volume 0/4 (off) ...]` notice on `SessionStart`. With several workspace roots, the root holding the AI-DLC state decides (its volume is the one read). Where AI-DLC is present:
- **`SessionStart`**: Injects the active `.aidlc/state.json` summary (phase, mode, depth, active units, volume, pending rollback review), or the project's volume when no run is active.
- **`PreInvocation`**: Injects the context-rotation reminder (record a Context-Pointer Handoff via `scripts/state.py record-handoff`) once `initialNumSteps` reaches `orchestration.max_steps_before_handoff` or the estimated transcript size reaches `orchestration.context_rotation_threshold_pct` of `orchestration.context_window_token_budget`. It fires only for an active (not completed) run, at any volume including `0`, or for a profile at level 1-4 with no run yet or only a completed one; with no active run it stays silent at volume `0` or without a profile.
- **`PreToolUse` (`write_file|edit_file`)**: Asks for confirmation (`{"decision": "ask"}`) before editing files outside `.aidlc/` while a rollback review is pending, during Inception when the mode's `inception_to_construction` gate is not `auto`, and (except documentation) during Operation.

To turn it off, change `"enabled": true` to `"enabled": false` inside [hooks.json](../hooks.json) and run `python3 scripts/validate.py`.

### Claude Code

The same script handles Claude Code hook payloads and replies in Claude Code's format (`additionalContext` on SessionStart, `permissionDecision: "ask"` on PreToolUse). Claude Code has no `PreInvocation` event, so context rotation is not hooked there. Install it with the Claude exporter, which merges the hooks into `settings.json` and keeps any other hooks or settings:

```bash
python3 scripts/install.py claude-code --scope project --project /path/to/repo --only hooks
python3 scripts/install.py claude-code --scope project --project /path/to/repo --only hooks --uninstall
```

Hooks are opt-in, so a plain `--uninstall` leaves them in place; remove them with `--only hooks --uninstall` (or add `--with-hooks` to a full uninstall). User-scope and other-project installs write the absolute path of `gate_guard.py`; only a project-scope install into this repository uses `$CLAUDE_PROJECT_DIR`.

This repository ships the hooks enabled for Claude Code in [.claude/settings.json](../.claude/settings.json). Claude Code stays opt-in everywhere else (`--with-hooks` or `--only hooks`); the Antigravity hook in `hooks.json` is enabled by default.

## 4. Adding New Skills and Binding Them

1. Copy [skills/skill-authoring/assets/SKILL-template.md](../skills/skill-authoring/assets/SKILL-template.md) into `skills/<new-skill>/SKILL.md`.
2. Ensure YAML frontmatter `name` matches `<new-skill>` (lowercase kebab-case, 1–64 chars) and `description` explains both what it does and when to load it.
3. Bind it to any specialist agent:
   ```bash
   python3 scripts/tune.py tune-agent developer --add-skill <new-skill>
   ```
4. Validate: `python3 scripts/validate.py`.

## 5. Syncing to Other Tools (`scripts/install.py`)

Re-run `scripts/install.py` after customizing agents or adding skills when using `--method copy`:

```bash
python3 scripts/install.py claude-code --scope user
python3 scripts/install.py cursor --project /path/to/repo
python3 scripts/install.py codex --scope user
```

Use `--uninstall` with the same target/scope flags to cleanly remove installed files or Codex's managed `AGENTS.md` block.
