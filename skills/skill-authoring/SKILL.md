---
name: skill-authoring
description: >-
  Create, structure, bind, and validate new Agent Skills (SKILL.md) conforming
  to both Google Antigravity and the open agentskills.io specification. Use when
  adding new development skills to the repository or updating existing ones.
license: MIT
metadata:
  phase: all
  category: meta
  version: "1.0.0"
---

# Authoring Portable Agent Skills

Skills in this repository follow both **Google Antigravity** plugin discovery and the open **`agentskills.io`** specification so one `SKILL.md` works across Antigravity, Claude Code, Cursor, and Codex.

## Step 1: Choose Name & Directory Layout

Every skill MUST sit **one level deep** at `skills/<skill-name>/SKILL.md`:

```text
skills/<skill-name>/
├── SKILL.md          # Required: YAML frontmatter + concise runbook
├── evals/
│   ├── evals.json    # Required: behavioral eval cases (CI fails without it, Step 4)
│   └── fixtures/     # Optional: per-case workspaces copied in for output evals
├── references/       # Optional: detailed checklists/specs read on demand
├── assets/           # Optional: templates or starter files
└── scripts/          # Optional: executable helpers (chmod 0755)
```

Naming rules:
- Lowercase letters, numbers, and single hyphens only (`^[a-z0-9]+(-[a-z0-9]+)*$`), 1–64 chars.
- Frontmatter `name` MUST exactly match the parent directory `<skill-name>`.

## Step 2: Draft `SKILL.md` Using Progressive Disclosure

Start from [assets/SKILL-template.md](assets/SKILL-template.md):
1. **`description` (<= 1024 chars)**: Write in third person stating **what** it does AND **when** an agent should load it. This is the only metadata loaded into context until activated.
2. **Concise Actionable Body**: Focus on non-obvious procedures, inputs/outputs, verification commands, and handoff contracts—omit generic coding advice the model already knows.
3. **Offload Bulk**: Move long checklists or templates into `references/` or `assets/` and link them via relative Markdown paths (for example `[checklist](references/checklist.md)` or [template](assets/SKILL-template.md)).

## Step 3: Bind to Specialist Agents (Optional)

Bind the new skill to one or more agents in `config/config.json`:

```bash
python3 scripts/tune.py tune-agent developer --add-skill <skill-name>
```

## Step 4: Write Behavioral Evals (`evals/evals.json`)

Every skill MUST ship `evals/evals.json`; `scripts/validate.py` and `scripts/evals.py validate` fail without it. Model it on [requirements-discovery evals](../requirements-discovery/evals/evals.json). Schema enforced by `scripts/evals.py`:

- Root: `{"skill": "<skill-name>", "version": 1, "cases": [...]}` — `skill` equals the folder name, `version` is the integer `1`.
- Each case has a unique kebab-case `id`, a `kind`, and a non-empty `prompt`; keys beyond those listed below are rejected.
- `kind: "trigger"` adds only boolean `should_trigger`. Minimum **2** `true` (prompts that should load this skill) and **2** `false` (near-miss prompts owned by other skills).
- `kind: "output"` adds `assertions` and optional `fixtures` (path relative to `evals/`, e.g. `fixtures/<case-dir>`, that must exist; it is copied in as the agent's workspace). Minimum **2** output cases, each with **≥ 2** assertions of which **≥ 1** is not `rubric`.
- Assertion types (required keys): `output_contains` / `output_not_contains` (`value`, optional `ignore_case`), `output_matches` (`pattern`, a regex), `file_exists` (`path`), `file_contains` (`path`, `value`, optional `ignore_case`), `command_succeeds` (`command` as a list of strings, optional `timeout`), `rubric` (`criteria`).

Check with `python3 scripts/evals.py validate --skill <skill-name>`; optionally `python3 scripts/evals.py run --skill <skill-name> --mode dry-run` (offline, no API key) or `--mode lexical` to sanity-check trigger routing against the other skills' descriptions.

## Step 5: Validate & Sync Cross-Tool Targets

1. Run static validation (checks frontmatter, relative links, config sync, evals, and rules):
   `python3 scripts/validate.py` and `python3 scripts/evals.py validate`
2. Adding or removing a skill changes the skill count asserted in `tests/test_governance_hardening.py` (`data["skills"]`) and the catalog counts in `README.md` / `docs/architecture.md`; update them in the same change and run `python3 -m unittest discover -s tests`.
3. If already installed to other tools in `copy` mode, re-run `python3 scripts/install.py <target>` to push the new skill.
