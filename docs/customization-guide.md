# Customization & Tuning Guide

## 1. Tuning Recipes (`scripts/tune.py`)

All tuning changes live in [config/config.json](../config/config.json) and propagate via `scripts/tune.py` to the generated files `agents/*.md` (frontmatter + `<!-- AIDLC:TUNING:START/END -->` block) and [rules/gates.md](../rules/gates.md). Never hand-edit the generated parts; `python3 scripts/tune.py apply --check` reports drift.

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
  Other flags (`--protocol`, `--max-review-rounds`, `--require-verifier`, `--require-security`, `--workspace-isolation`, context-rotation limits) are listed by `python3 scripts/tune.py set-orchestration --help`.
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
- **Inspect or reset**: `python3 scripts/tune.py show` prints the active profile; `python3 scripts/tune.py reset` restores [config/defaults.json](../config/defaults.json) and re-applies it.
  - Custom agents (from `create-agent`, i.e. in the current config but not in defaults) lose their config entry, and reset deletes their `agents/<name>.md`, printing one `Removed custom agent file agents/<name>.md (not in defaults).` line per file.
  - `python3 scripts/tune.py reset --keep-custom-agents` keeps custom agents registered (and their files), while built-in agents and all governance/orchestration settings are still reset.
  - Files in `agents/` that were never registered in config are left in place and listed in a warning.

Model tiers (`inherit`, `flash_lite`, `flash`, `pro`) are Antigravity's. In Claude Code, [CLAUDE.md](../CLAUDE.md) maps them when it spawns a role.

## 2. Enabling the Optional Lifecycle Hook (`hooks.json`)

[hooks.json](../hooks.json) defines `gate-guard` (disabled by default), which runs [scripts/hooks/gate_guard.py](../scripts/hooks/gate_guard.py) on three Antigravity events:
- **`SessionStart`**: Injects the active `.aidlc/state.json` summary (title, phase, mode, depth, active units) into new conversations, plus a warning when a rollback review is pending or the audit trail fails verification.
- **`PreInvocation`**: Context-rotation guard: when the step count reaches `max_steps_before_handoff` or the transcript reaches `context_rotation_threshold_pct` of the token budget, it injects a reminder to write a Context-Pointer Handoff and continue in a fresh subagent.
- **`PreToolUse` (`write_file|edit_file`)**: Prompts confirmation (`{"decision": "ask"}`) before editing files outside `.aidlc/` while a rollback review is pending, during Inception when the `inception_to_construction` gate is not `auto` (`strict` and `balanced`), and, during Operation, for anything that is not documentation.

To enable it, change `"enabled": false` to `"enabled": true` inside [hooks.json](../hooks.json) and run `python3 scripts/validate.py`.

The hook uses Antigravity's hook format and is not active in Claude Code; there, the main session enforces the same rules itself (see [CLAUDE.md](../CLAUDE.md)).

## 3. Adding New Skills and Binding Them

1. Copy [skills/skill-authoring/assets/SKILL-template.md](../skills/skill-authoring/assets/SKILL-template.md) into `skills/<new-skill>/SKILL.md`.
2. Ensure YAML frontmatter `name` matches `<new-skill>` (lowercase kebab-case, 1–64 chars) and `description` (≤ 1024 chars) explains both what it does and when to load it.
3. Add behavioral evals in `skills/<new-skill>/evals/evals.json` (required): `skill`, `version: 1`, and `cases` with at least 2 positive and 2 negative trigger cases and 2 output cases (each with ≥ 2 assertions, ≥ 1 not `rubric`). The full schema is in [skill-authoring Step 4](../skills/skill-authoring/SKILL.md); use any existing skill's file as a model. `scripts/validate.py` and `scripts/evals.py validate` report a skill without valid evals as an error.
4. Optionally bind it to a specialist agent, so the agent's tuning block tells it to read the skill:
   ```bash
   python3 scripts/tune.py tune-agent developer --add-skill <new-skill>
   ```
   Binding is not required: `outcome-intake` and `skill-authoring` are bound to no agent and are invoked on request.
5. Validate: `python3 scripts/validate.py` and `python3 scripts/evals.py validate`. In this repository, also update the skill count in `tests/test_governance_hardening.py` and the catalog counts in `README.md` / `docs/architecture.md`, then run `python3 -m unittest discover -s tests`.

## 4. Syncing to Other Tools (`scripts/install.py`)

Re-run `scripts/install.py` after customizing agents or adding skills when using `--method copy` (the default):

```bash
python3 scripts/install.py claude-code --scope user
python3 scripts/install.py cursor --project /path/to/repo
python3 scripts/install.py codex --scope user
```

Add `--dry-run` to preview. Use `--uninstall` with the same target/scope flags to cleanly remove installed files or Codex's managed `AGENTS.md` block. Inside this repository, Claude Code needs no install: it reads [CLAUDE.md](../CLAUDE.md) and the files in place.
