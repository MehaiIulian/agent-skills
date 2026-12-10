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

The hook reads a project's state and volume from the same root: `$CLAUDE_PROJECT_DIR` if set, else the nearest directory at or above the session's working directory that contains `.git` (the walk never reaches `$HOME` or above; without a `.git` the working directory itself), then Antigravity `workspacePaths` as given. A `.aidlc/` above that project root never applies.

## 3. Per-Project Tuning

Volume sets how strict AI-DLC is in a project; tuning sets which agents, skills and orchestration limits it uses there. Per-project tuning lives in `<dir>/.aidlc/tuning.json` and is written only through `scripts/tune.py ... --project <dir>`; it never changes `config/config.json`, `agents/*.md`, `rules/gates.md` or this repository's `.claude/agents/`. The file is sparse (`agents`, `orchestration`, `skills`, plus `set_by`, `updated_at` and a `history` of the last 50 changes): fields you do not set keep following the global config.

```bash
python3 scripts/tune.py show --project /path/to/project                          # effective config, overrides marked *
python3 scripts/tune.py tune-agent operator --project /path/to/project --disable
python3 scripts/tune.py tune-agent developer --project /path/to/project --model pro --add-skill security-audit
python3 scripts/tune.py tune-agent developer --project /path/to/project --reset    # drop developer's overrides
python3 scripts/tune.py set-orchestration --project /path/to/project --max-parallel 2
python3 scripts/tune.py set-skills --project /path/to/project --all               # or --skills a,b,c
python3 scripts/tune.py apply --project /path/to/project --check                  # exit 1 if the installed files drifted
python3 scripts/tune.py reset --project /path/to/project --yes                    # delete tuning.json
```

Per agent you can override `enabled`, `model`, `tools`, `skills`, `custom_instructions`, `can_spawn_subagents` and `max_subagents`; the agent must already exist globally (`create-agent` stays global). In `orchestration` you can override `protocol`, `allow_dynamic_subagents`, `max_nesting_depth`, `max_parallel_subagents`, `default_dynamic_subagent_model`, `max_review_rounds`, `workspace_isolation_for_parallel_authors`, `context_rotation_threshold_pct`, `max_steps_before_handoff` and `fresh_subagent_per_unit`, with the same ranges as the global command. `skills` is the project's skill allow-list (absent means all skills); every skill bound to an enabled agent must be in it. A list you set replaces the global list whole, so a skill later added to an agent globally does not reach a project that pinned that agent's skills.

Locked settings cannot be overridden per project: `require_verifier_for_code_changes`, `require_security_audit_for_sensitive_changes`, `require_traceability_for_operation`, `fast_track_conductor_may_author`, disabling `orchestrator` or `verifier`, and `edit_file`/`write_file` on `researcher`, `verifier` or `security`. `tune.py` validates the whole resulting file before writing and, on any error, lists every problem, exits 1 and writes nothing. If you edit `tuning.json` by hand, run `python3 scripts/tune.py show --project <dir>`: it exits 1 and lists the errors when the file is invalid, and `install.py`, `tune.py apply --project` and `state.py init` refuse it the same way. For `max_parallel_subagents` the tuning value wins over the volume level, which wins over the global setting.

`python3 scripts/install.py claude-code --project <dir>` installs the project's agents, rule and skills from the effective config: disabled agents are not written, `.claude/rules/aidlc.md` gains a `## Project Tuning` section, and only allow-listed skills are copied (`--skills a,b,c` overrides the allow-list for that install). AI-DLC agents and skills that are not selected are removed from `<dir>/.claude/` and added to `<dir>/.claude/settings.json` `permissions.deny` as `Agent(<name>)` / `Skill(<name>)`, because Claude Code prefers a user-scope `~/.claude/skills/<name>` over the project's copy and a deny rule is the only way to hide it in one project. The installer records what it manages in `<dir>/.claude/aidlc-managed.json`; reinstalls and `--uninstall` remove only those entries and keep your own deny rules. Once that manifest exists, every `tune.py ... --project` write re-syncs the install; if that sync fails after `reset --project --yes`, the error says the tuning was removed. An untuned install (no `tuning.json`, no `--skills`) records no manifest and stays exactly as before, so after you tune such a project `tune.py` cannot re-sync it: it prints "AI-DLC files in `<dir>/.claude` are not tracked by an install manifest; re-run `python3 <repo>/scripts/install.py claude-code --project <dir>` to apply the project tuning.", and `tune.py apply --project <dir> --check` exits 1 while a `tuning.json` exists. Re-running `install.py` with the tuning in place records the manifest, and later changes re-sync automatically. A `--skills` selection is kept by these re-syncs (`"skills_source": "cli"` in the manifest) until the next plain `install.py claude-code --project <dir>`, which goes back to the tuning allow-list.

Only Claude Code project installs read project tuning; user-scope installs and the other harnesses use the global config. Installing into the AI-DLC home itself ignores its own `tuning.json` and prints a note. `state.py init` records a tuning snapshot (digest, summary, effective subagent cap) in the run's state; when the file changes afterwards, `state.py status` and the SessionStart hook say the change applies to the next run.

## 4. Enabling the Optional Lifecycle Hook (`hooks.json`)

[hooks.json](../hooks.json) defines `gate-guard` (disabled by default):
- **`SessionStart`**: Injects active `.aidlc/state.json` summary (phase, mode, depth, active units) into new conversations.
- **`PreToolUse` (`write_file|edit_file`)**: In `strict` mode while `phase == "inception"`, prompts confirmation (`{"decision": "ask"}`) before editing files outside `.aidlc/`.

To enable it, change `"enabled": false` to `"enabled": true` inside [hooks.json](../hooks.json) and run `python3 scripts/validate.py`.

### Claude Code

The same script handles Claude Code hook payloads and replies in Claude Code's format (`additionalContext` on SessionStart, `permissionDecision: "ask"` on PreToolUse). Claude Code has no `PreInvocation` event, so context rotation is not hooked there. Install it with the Claude exporter, which merges the hooks into `settings.json` and keeps any other hooks or settings:

```bash
python3 scripts/install.py claude-code --scope project --project /path/to/repo --only hooks
python3 scripts/install.py claude-code --scope project --project /path/to/repo --only hooks --uninstall
```

Hooks are opt-in, so a plain `--uninstall` leaves them in place; remove them with `--only hooks --uninstall` (or add `--with-hooks` to a full uninstall). User-scope and other-project installs write the absolute path of `gate_guard.py`; only a project-scope install into this repository uses `$CLAUDE_PROJECT_DIR`.

This repository ships the hooks enabled for Claude Code in [.claude/settings.json](../.claude/settings.json). The Antigravity hook in `hooks.json` stays disabled by default.

## 5. Adding New Skills and Binding Them

1. Copy [skills/skill-authoring/assets/SKILL-template.md](../skills/skill-authoring/assets/SKILL-template.md) into `skills/<new-skill>/SKILL.md`.
2. Ensure YAML frontmatter `name` matches `<new-skill>` (lowercase kebab-case, 1–64 chars) and `description` explains both what it does and when to load it.
3. Bind it to any specialist agent:
   ```bash
   python3 scripts/tune.py tune-agent developer --add-skill <new-skill>
   ```
4. Validate: `python3 scripts/validate.py`.

## 6. Syncing to Other Tools (`scripts/install.py`)

Re-run `scripts/install.py` after customizing agents or adding skills when using `--method copy`:

```bash
python3 scripts/install.py claude-code --scope user
python3 scripts/install.py cursor --project /path/to/repo
python3 scripts/install.py codex --scope user
```

Use `--uninstall` with the same target/scope flags to cleanly remove installed files or Codex's managed `AGENTS.md` block.
