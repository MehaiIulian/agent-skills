#!/usr/bin/env python3
"""Central AI-DLC manual tuning CLI for governance, orchestration, and agents."""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import os
import shlex
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _volume import effective_settings, volume_levels
import _tuning
import _harness
import _render
import _install_lib

# Core guards are bound here, before any adapter can be loaded (BR-13a, N12).
_check_artifact_path = _harness.check_artifact_path
_check_claude_settings = _harness.check_claude_settings
_gate_guard_command = _install_lib.gate_guard_command
_is_self_install = _install_lib.is_self_install
from _frontmatter import (
    KEBAB_CASE_RE,
    RESERVED_AGENT_NAMES,
    TUNING_END_MARKER,
    TUNING_START_MARKER,
    VALID_ANTIGRAVITY_TOOLS,
    VALID_ANTIGRAVITY_TOOLS_SET,
    VALID_EXEC_POLICIES,
    VALID_EXEC_POLICIES_SET,
    VALID_MODELS,
    VALID_MODELS_SET,
    discover_skills,
    dump_frontmatter,
    parse_frontmatter,
    replace_managed_block,
)


def parse_bool_flag(raw: str) -> bool:
    val = raw.strip().lower()
    if val in ("true", "1", "yes", "on"):
        return True
    if val in ("false", "0", "no", "off"):
        return False
    raise argparse.ArgumentTypeError(f"Expected true/false boolean, got {raw!r}")


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def render_tuning_block(
    name: str, spec: dict[str, Any], cfg: dict[str, Any]
) -> str:
    gov = cfg["governance"]
    orch = cfg["orchestration"]
    mode = gov["mode"]
    status = "ENABLED" if spec["enabled"] else "DISABLED (mainAgent=false, subagent=false)"
    can_spawn = (
        spec["can_spawn_subagents"]
        and orch["allow_dynamic_subagents"]
        and spec["max_subagents"] > 0
        and any(t in spec["tools"] for t in ("define_subagent", "invoke_subagent"))
    )
    spawn_line = (
        f"Allowed (max {spec['max_subagents']} child subagents per turn/phase; "
        f"global nesting cap {orch['max_nesting_depth']}; "
        f"default child model `{orch['default_dynamic_subagent_model']}`)"
        if can_spawn
        else "Disabled (delegate upward or pass findings via `send_message`)"
    )

    lines = [
        "## Active Tuning Profile (Synced from `config/config.json`)",
        "",
        f"- **Agent**: `{name}`",
        f"- **Status**: {status}",
        f"- **Phase**: `{spec['phase']}`",
        f"- **Governance Mode**: `{mode}` (default depth: `{gov['default_depth']}`)",
        f"- **Orchestration Protocol**: `{orch['protocol']}`",
        f"- **Model Tier**: `{spec['model']}`",
        f"- **Execution Policy**: `{spec['commandExecutionPolicy']}`",
        f"- **Dynamic Subagent Spawning**: {spawn_line}",
        (
            f"- **Context Rotation Policy**: Rotate to a fresh subagent at "
            f"`{orch.get('context_rotation_threshold_pct', 50)}%` context "
            f"(or `>= {orch.get('max_steps_before_handoff', 25)}` tool steps); "
            f"fresh subagent per unit=`{'yes' if orch.get('fresh_subagent_per_unit', True) else 'no'}`; "
            f"distill handoffs to `<= {orch.get('handoff_max_tokens', 1500)}` tokens of context pointers "
            f"(recommend `/compact` on the primary chat thread)."
        ),
        "- **Bound Skills** (read `<repo>/skills/<skill>/SKILL.md` before executing):",
    ]
    if spec["skills"]:
        for skill in spec["skills"]:
            lines.append(f"  - `skills/{skill}/SKILL.md`")
    else:
        lines.append("  - _(none bound; load skills on demand as needed)_")

    lines.append("- **Custom Tuning Instructions**:")
    custom = spec.get("custom_instructions") or []
    if custom:
        for idx, item in enumerate(custom, 1):
            lines.append(f"  {idx}. {item}")
    else:
        lines.append("  - _(none)_")

    return "\n".join(lines)


def render_agent_document(
    name: str,
    spec: dict[str, Any],
    cfg: dict[str, Any],
    existing_text: str | None = None,
) -> str:
    fm: dict[str, Any] = {
        "name": name,
        "description": spec["description"],
        "model": spec["model"],
        "mainAgent": bool(spec["mainAgent"]) if spec["enabled"] else False,
        "subagent": bool(spec["subagent"]) if spec["enabled"] else False,
        "commandExecutionPolicy": spec["commandExecutionPolicy"],
        "tools": list(spec["tools"]),
        "skills": [f"skills/{s}" for s in spec["skills"]],
        "inheritMcp": bool(spec["inheritMcp"]),
        "inheritCustomizations": bool(spec["inheritCustomizations"]),
    }
    fm_text = dump_frontmatter(fm)
    tuning_inner = render_tuning_block(name, spec, cfg)

    if existing_text is None:
        body = (
            f"# {name}\n\n"
            f"## Mission\n\n"
            f"{spec['description']}\n\n"
            f"## Operating Protocol\n\n"
            f"1. Read and follow the `SKILL.md` runbook for each bound skill before acting.\n"
            f"2. Follow the active AI-DLC governance gates in `rules/gates.md`.\n"
            f"3. Exchange work via the Inter-Agent Handoff Envelope (`skills/subagent-orchestration/references/handoff-protocol.md`) using `send_message` or Swarm `@mentions`.\n"
        )
    else:
        _, body = parse_frontmatter(existing_text)

    updated_body = replace_managed_block(
        body, TUNING_START_MARKER, TUNING_END_MARKER, tuning_inner
    )
    if not updated_body.endswith("\n"):
        updated_body += "\n"
    return f"{fm_text}\n{updated_body.lstrip()}"


def render_gates_rule(cfg: dict[str, Any]) -> str:
    gov = cfg["governance"]
    orch = cfg["orchestration"]
    active_mode = gov["mode"]
    mode_cfg = gov["modes"][active_mode]
    gates = mode_cfg["gates"]

    fm = dump_frontmatter(
        {
            "trigger": "model_decision",
            "description": (
                "Active AI-DLC governance gates, adaptive depth triage criteria, "
                "and dynamic subagent orchestration limits. Apply whenever running an "
                "AI-DLC workflow, transitioning phases, or spawning subagents."
            ),
        }
    )

    lines = [
        "# AI-DLC Governance Gates & Orchestration Limits",
        "",
        "> Auto-synced from `config/config.json` by `python3 scripts/tune.py apply`. Do not hand-edit.",
        "",
        "## Active Governance Profile",
        "",
        f"- **Active Mode**: `{active_mode}` — {mode_cfg['description']}",
        f"- **Default Depth**: `{gov['default_depth']}`",
        f"- **Fast-Track Skips Inception**: `{'yes' if mode_cfg['allow_fast_track_skip_inception'] else 'no'}`",
        f"- **Orchestration Protocol**: `{orch['protocol']}`",
        "",
        "## Phase Gate Matrix",
        "",
        "| Transition | Required Approver (Active: `" + active_mode + "`) | Strict | Balanced | Autonomous |",
        "| :--- | :--- | :--- | :--- | :--- |",
        (
            f"| `inception -> construction` | **`{gates['inception_to_construction']}`** | "
            f"`{gov['modes']['strict']['gates']['inception_to_construction']}` | "
            f"`{gov['modes']['balanced']['gates']['inception_to_construction']}` | "
            f"`{gov['modes']['autonomous']['gates']['inception_to_construction']}` |"
        ),
        (
            f"| `construction -> operation` | **`{gates['construction_to_operation']}`** | "
            f"`{gov['modes']['strict']['gates']['construction_to_operation']}` | "
            f"`{gov['modes']['balanced']['gates']['construction_to_operation']}` | "
            f"`{gov['modes']['autonomous']['gates']['construction_to_operation']}` |"
        ),
        (
            f"| `operation -> completed` | **`{gates['operation_to_completed']}`** | "
            f"`{gov['modes']['strict']['gates']['operation_to_completed']}` | "
            f"`{gov['modes']['balanced']['gates']['operation_to_completed']}` | "
            f"`{gov['modes']['autonomous']['gates']['operation_to_completed']}` |"
        ),
        "",
        "Use `python3 scripts/state.py advance --project <dir> --to <phase> --approved-by <human|verifier|auto>` to enforce these gates.",
        "",
        "## Adaptive Depth Triage",
        "",
    ]

    for depth_name in ("fast-track", "standard", "deep"):
        d = gov["adaptive_depth"][depth_name]
        phases = " -> ".join(d["phases"])
        lines.append(f"- **`{depth_name}`** (`{phases}`): {d['criteria']}")

    levels = volume_levels(cfg)
    if levels:
        lines.extend(
            [
                "",
                "## Per-Project Volume",
                "",
                "A project can turn AI-DLC up or down with `python3 scripts/state.py volume --project <dir> <0-4>` "
                "(stored in `<dir>/.aidlc/profile.json`). Its level overrides the settings above for that project's "
                "new runs; projects without a profile use the settings above. An active run keeps its mode and gates.",
                "",
                "| Level | Name | Mode | Default Depth | Max Parallel Subagents | Security Audit |",
                "| :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for lvl in sorted(levels):
            spec = levels[lvl]
            if not spec.get("enabled", True):
                lines.append(f"| `{lvl}` | `{spec.get('name', '')}` | off | — | — | — |")
                continue
            eff = effective_settings(spec, cfg)
            lines.append(
                f"| `{lvl}` | `{spec.get('name', '')}` | `{eff['mode']}` | `{eff['default_depth']}` | "
                f"`{eff['max_parallel_subagents']}` | "
                f"{'every change' if eff['always_security_audit'] else 'sensitive changes'} |"
            )

    lines.extend(
        [
            "",
            "## Interactive Approvals, Audit Trail & Concurrency",
            "",
            f"- **Require Interactive Human Sign-Off (`/dev/tty`)**: `{'yes' if gov.get('approvals', {}).get('require_signoff', True) else 'no'}`",
            f"- **Sign-Off TTL**: `{gov.get('approvals', {}).get('signoff_ttl_minutes', 60)}` minutes (invalidated early if state changes)",
            f"- **Sign-Off Cryptographic Signing**: `{gov.get('approvals', {}).get('signing', 'none')}`",
            "- **Audit Trail**: Hash-chained append-only `.aidlc/audit/audit.jsonl` verified via `python3 scripts/state.py audit --project <dir> --verify`",
            f"- **State Lock Timeout**: `{orch.get('state_lock_timeout_seconds', 30)}s` exclusive cross-process lock on `.aidlc/.state.lock` with atomic writes",
            f"- **Require Requirements-to-Tests Traceability**: `{'yes' if orch.get('require_traceability_for_operation', True) else 'no'}` (`python3 scripts/state.py trace --project <dir> --write`)",
            "",
            "## Dynamic Subagent & Verification Guardrails",
            "",
            f"- **Dynamic Subagent Creation (`define_subagent`)**: `{'enabled' if orch['allow_dynamic_subagents'] else 'disabled'}`",
            f"- **Max Nesting Depth**: `{orch['max_nesting_depth']}` (hard platform limit is 10)",
            f"- **Max Parallel Subagents**: `{orch['max_parallel_subagents']}`",
            f"- **Default Dynamic Subagent Model**: `{orch['default_dynamic_subagent_model']}`",
            f"- **Require Verifier For Code Changes**: `{'yes' if orch['require_verifier_for_code_changes'] else 'no'}`",
            f"- **Require Security Audit For Sensitive Changes**: `{'yes' if orch['require_security_audit_for_sensitive_changes'] else 'no'}`",
            (
                f"- **Fast-Track Conductor Authoring**: `{'enabled' if orch.get('fast_track_conductor_may_author', False) else 'disabled'}` "
                "(on `fast-track` depth only, `orchestrator` may author the change itself instead of spawning `developer`; "
                "it must still register the unit, run the tests, and obtain an independent `verifier` `APPROVED` — "
                "never for `standard`/`deep` work or security-sensitive files)"
            ),
            f"- **Max Review Rounds**: `{orch['max_review_rounds']}` (escalate to human if unresolved)",
            f"- **Parallel Author Workspace Mode**: `{orch['workspace_isolation_for_parallel_authors']}`",
            "",
            "## Context Rotation & Fresh-Subagent Hygiene (Anti-Context-Rot)",
            "",
            f"- **Context Rotation Threshold**: `{orch.get('context_rotation_threshold_pct', 50)}%` of effective window (`~{orch.get('context_window_token_budget', 200000)}` token budget) or `>= {orch.get('max_steps_before_handoff', 25)}` tool steps",
            f"- **Fresh Subagent Per Unit & Review**: `{'enabled' if orch.get('fresh_subagent_per_unit', True) else 'disabled'}` (never recycle an older subagent across units `U1 -> U2`)",
            f"- **Distilled Handoff Budget**: `<= {orch.get('handoff_max_tokens', 1500)}` tokens using **context pointers** only (file paths, commits, `.aidlc/state.json`, next step — never copy raw tool logs into the new subagent)",
            "- **Primary Chat Thread**: Delegate heavy exploration/implementation to fresh subagents and recommend `/compact` when the main thread approaches the threshold.",
            "",
        ]
    )
    return f"{fm}\n" + "\n".join(lines)


def apply_config(
    repo_root: Path,
    cfg_path: Path | None = None,
    dry_run: bool = False,
    check: bool = False,
) -> tuple[bool, list[str]]:
    cfg_file = cfg_path or (repo_root / "config" / "config.json")
    cfg = load_json(cfg_file)
    changed: list[str] = []

    agents_dir = repo_root / "agents"
    for name, spec in cfg["agents"].items():
        agent_file = agents_dir / f"{name}.md"
        existing = agent_file.read_text(encoding="utf-8") if agent_file.is_file() else None
        rendered = _render.render_core_agent_document(name, spec, cfg, existing_text=existing)  # ADR-007
        if existing != rendered:
            rel = str(agent_file.relative_to(repo_root))
            changed.append(rel)
            if not dry_run and not check:
                agent_file.parent.mkdir(parents=True, exist_ok=True)
                agent_file.write_text(rendered, encoding="utf-8")

    gates_file = repo_root / "rules" / "gates.md"
    gates_existing = gates_file.read_text(encoding="utf-8") if gates_file.is_file() else None
    gates_rendered = render_gates_rule(cfg)
    if gates_existing != gates_rendered:
        rel = str(gates_file.relative_to(repo_root))
        changed.append(rel)
        if not dry_run and not check:
            gates_file.parent.mkdir(parents=True, exist_ok=True)
            gates_file.write_text(gates_rendered, encoding="utf-8")

    changed.extend(_sync_adapter_artifacts(repo_root, cfg, write=not (dry_run or check)))

    return len(changed) == 0, changed


def _write_artifact(repo_root: Path, harness: str, full: Path, wanted: str | None) -> None:
    if wanted is None:
        full.unlink()
        return
    if full.relative_to(repo_root.resolve()).as_posix() == ".claude/settings.json":
        command = _gate_guard_command(repo_root, repo_root, "project", None)
        problems = _check_claude_settings(json.loads(wanted), ".claude/settings.json", command, (), tracked=True)
        if problems:
            raise ValueError("; ".join(f"{f}: {m}" for f, m in problems))
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(wanted, encoding="utf-8")


def _sync_adapter_artifacts(repo_root: Path, cfg: dict[str, Any], write: bool) -> list[str]:
    """Keep every adapter's committed `generated_artifacts` in sync (FR-14, N12).

    Each path is checked by core (kind `generated`, configured agent names, no symlinks, inside the
    repo; `.claude/settings.json` must be a `str`) before it is compared, written or deleted.
    """
    changed: list[str] = []
    names = list(cfg["agents"])
    for harness in _harness.HARNESSES:
        overlay = _harness.load_overlay(repo_root, harness, cfg=cfg)
        module = _harness.load_adapter(repo_root, harness)
        artifacts = _harness.call_adapter(module, "generated_artifacts", repo_root, cfg, overlay)
        for rel, wanted in sorted(artifacts.items(), key=lambda item: str(item[0])):
            full = _check_artifact_path(repo_root, harness, Path(rel), names, kind="generated", value=wanted)
            existing = full.read_text(encoding="utf-8") if full.is_file() else None
            if existing == wanted:
                continue
            if existing is None and not full.parent.is_dir():
                continue  # a harness directory the repo does not carry (e.g. no .claude/) is never created
            changed.append(full.relative_to(repo_root.resolve()).as_posix())
            if write:
                _write_artifact(repo_root, harness, full, wanted)
    return changed


def _claude_adapter(repo_root: Path) -> tuple[Any, Any, dict[str, Any]]:
    """The Claude Code adapter (project install sync is Claude-specific) and its validated overlay."""
    cfg = load_json(repo_root / "config" / "config.json")
    overlay = _harness.load_overlay(repo_root, "claude-code", cfg=cfg)
    return _harness.load_adapter(repo_root, "claude-code"), overlay, cfg


def _show_lines(
    cfg: dict[str, Any], source: str, marks: dict[str, set[str]] | None = None,
    runtime: dict[str, Any] | None = None,
) -> list[str]:
    """Lines printed by `show`. `marks` (from `_tuning.overridden_fields`) adds a `*` to
    each overridden field; without marks the output is the global `show` output. `runtime` is
    the Antigravity overlay `agent_runtime.agents` (D4): the shown policy comes from there."""
    marks = marks or {}
    runtime = runtime or {}

    def star(section: str, key: str) -> str:
        return "*" if key in marks.get(section, set()) else ""

    def o(key: str) -> str:
        return star("orchestration", key)

    gov = cfg["governance"]
    orch = cfg["orchestration"]
    mode = gov["mode"]
    gates = gov["modes"][mode]["gates"]

    lines = [
        f"AI-DLC Configuration ({source})",
        "=" * 72,
        f"Governance Mode : {mode} (default depth: {gov['default_depth']})",
        "Gate Approvers  : "
        f"inception->construction={gates['inception_to_construction']}, "
        f"construction->operation={gates['construction_to_operation']}, "
        f"operation->completed={gates['operation_to_completed']}",
        f"Orchestration   : protocol={orch['protocol']}{o('protocol')}, "
        f"dynamic_subagents={orch['allow_dynamic_subagents']}{o('allow_dynamic_subagents')}, "
        f"max_depth={orch['max_nesting_depth']}{o('max_nesting_depth')}, "
        f"max_parallel={orch['max_parallel_subagents']}{o('max_parallel_subagents')}, "
        f"default_child_model={orch['default_dynamic_subagent_model']}{o('default_dynamic_subagent_model')}",
        f"Verification    : require_verifier={orch['require_verifier_for_code_changes']}, "
        f"require_security={orch['require_security_audit_for_sensitive_changes']}, "
        f"max_review_rounds={orch['max_review_rounds']}{o('max_review_rounds')}, "
        f"author_workspace={orch['workspace_isolation_for_parallel_authors']}"
        f"{o('workspace_isolation_for_parallel_authors')}, "
        f"fast_track_conductor_may_author={orch.get('fast_track_conductor_may_author', False)}",
        f"Context Guard   : rotate_at={orch.get('context_rotation_threshold_pct', 50)}%"
        f"{o('context_rotation_threshold_pct')}, "
        f"max_steps={orch.get('max_steps_before_handoff', 25)}{o('max_steps_before_handoff')}, "
        f"fresh_per_unit={orch.get('fresh_subagent_per_unit', True)}{o('fresh_subagent_per_unit')}, "
        f"handoff_max_tokens={orch.get('handoff_max_tokens', 1500)}",
    ]
    levels = volume_levels(cfg)
    if levels:
        lines.append(
            "Volume levels   : "
            + ", ".join(f"{lvl}={levels[lvl].get('name', '')}" for lvl in sorted(levels))
            + " (per project: state.py volume --project <dir> <level>)"
        )
    lines.extend(["", "Agents:", "-" * 72])
    for name, spec in cfg["agents"].items():

        def a(key: str) -> str:
            return star(f"agents.{name}", key)

        status = "ON" if spec["enabled"] else "OFF"
        roles = []
        if spec["mainAgent"]:
            roles.append("main")
        if spec["subagent"]:
            roles.append("sub")
        role_str = "/".join(roles) or "none"
        lines.append(
            f"- {name} [{status}{a('enabled')}] phase={spec['phase']} model={spec['model']}{a('model')} "
            f"roles={role_str} policy={_runtime_policy(runtime, name)} "
            f"spawn={spec['can_spawn_subagents']}{a('can_spawn_subagents')}"
            f"({spec['max_subagents']}{a('max_subagents')})"
        )
        lines.append(f"    {'tools' + a('tools'):<6}: {', '.join(spec['tools']) or '(none)'}")
        lines.append(f"    {'skills' + a('skills'):<6}: {', '.join(spec['skills']) or '(none)'}")
        notes = spec.get("custom_instructions") or []
        if notes or a("custom_instructions"):
            lines.append(f"    {'notes' + a('custom_instructions'):<6}: {len(notes)} custom instruction(s)")
            for idx, inst in enumerate(notes, 1):
                lines.append(f"      {idx}. {inst}")
    return lines


def _runtime_policy(runtime: dict[str, Any], name: str) -> str:
    entry = runtime.get(name)
    value = entry.get("commandExecutionPolicy") if isinstance(entry, dict) else None
    return value if isinstance(value, str) else "(unset)"


def _show_runtime(repo_root: Path) -> dict[str, Any]:
    """`agent_runtime.agents` of the Antigravity overlay, for `show` (OverlayError if unreadable)."""
    rel = f"harnesses/{_RUNTIME_HARNESS}/overlay.json"
    return _runtime_agents(_read_overlay_json(_harness.harness_dir(repo_root, _RUNTIME_HARNESS) / "overlay.json", rel))


def cmd_show(repo_root: Path, args: argparse.Namespace) -> int:
    cfg_path = repo_root / "config" / "config.json"
    cfg = load_json(cfg_path)
    try:
        runtime = _show_runtime(repo_root)
    except _harness.OverlayError as exc:
        return _err(f"Error: {exc}")
    if getattr(args, "project", None) is not None:
        return _show_project(repo_root, cfg, args, runtime)
    for line in _show_lines(cfg, str(cfg_path), runtime=runtime):
        print(line)
    return 0


def cmd_set_mode(repo_root: Path, args: argparse.Namespace) -> int:
    if args.project is not None:
        print(
            "Error: the governance mode is not tuned per project. Set the project's volume instead: "
            f"python3 {repo_root / 'scripts' / 'state.py'} volume --project <dir> <0-4> "
            "(or run set-mode without --project to change the global mode).",
            file=sys.stderr,
        )
        return 1
    cfg_path = repo_root / "config" / "config.json"
    cfg = load_json(cfg_path)
    cfg["governance"]["mode"] = args.mode
    if args.depth:
        cfg["governance"]["default_depth"] = args.depth
    save_json(cfg_path, cfg)
    _, changed = apply_config(repo_root)
    print(f"Set governance mode to '{args.mode}'. Synced {len(changed)} file(s).")
    return 0


# (flag dest, config key, inclusive range or None), in the order the CLI applies them.
ORCHESTRATION_FLAGS: tuple[tuple[str, str, tuple[int, int] | None], ...] = (
    ("protocol", "protocol", None),
    ("dynamic_subagents", "allow_dynamic_subagents", None),
    ("max_depth", "max_nesting_depth", (1, 5)),
    ("max_parallel", "max_parallel_subagents", (1, 12)),
    ("default_model", "default_dynamic_subagent_model", None),
    ("require_verifier", "require_verifier_for_code_changes", None),
    ("require_security", "require_security_audit_for_sensitive_changes", None),
    ("max_review_rounds", "max_review_rounds", (1, 10)),
    ("workspace_isolation", "workspace_isolation_for_parallel_authors", None),
    ("context_threshold_pct", "context_rotation_threshold_pct", (20, 90)),
    ("max_steps_handoff", "max_steps_before_handoff", (5, 100)),
    ("fresh_per_unit", "fresh_subagent_per_unit", None),
    ("fast_track_self_author", "fast_track_conductor_may_author", None),
)


def _flag(dest: str) -> str:
    return "--" + dest.replace("_", "-")


def _orchestration_updates(args: argparse.Namespace) -> tuple[dict[str, Any], str | None]:
    """Config updates requested by `set-orchestration` flags, or the first range error."""
    updates: dict[str, Any] = {}
    for dest, key, bounds in ORCHESTRATION_FLAGS:
        value = getattr(args, dest)
        if value is None:
            continue
        if bounds is not None and not bounds[0] <= value <= bounds[1]:
            return {}, f"Error: {_flag(dest)} must be between {bounds[0]} and {bounds[1]}."
        updates[key] = value
    return updates, None


def cmd_set_orchestration(repo_root: Path, args: argparse.Namespace) -> int:
    if args.project is not None:
        return _set_orchestration_project(repo_root, args)
    cfg_path = repo_root / "config" / "config.json"
    cfg = load_json(cfg_path)
    updates, error = _orchestration_updates(args)
    if error:
        print(error, file=sys.stderr)
        return 1
    cfg["orchestration"].update(updates)

    save_json(cfg_path, cfg)
    _, changed = apply_config(repo_root)
    print(f"Updated orchestration settings. Synced {len(changed)} file(s).")
    return 0


def _apply_agent_flags(
    spec: dict[str, Any], args: argparse.Namespace, known_skills: set[str], repo_root: Path
) -> str | None:
    """Apply `tune-agent` flags to `spec` in place; return the first error message, if any."""
    if args.model is not None:
        spec["model"] = args.model
    if args.main_agent is not None:
        spec["mainAgent"] = args.main_agent
    if args.subagent is not None:
        spec["subagent"] = args.subagent
    if args.enable:
        spec["enabled"] = True
    if args.disable:
        spec["enabled"] = False
    if args.can_spawn is not None:
        spec["can_spawn_subagents"] = args.can_spawn
    if args.max_subagents is not None:
        if not 0 <= args.max_subagents <= 12:
            return "Error: --max-subagents must be between 0 and 12."
        spec["max_subagents"] = args.max_subagents
    if args.description is not None:
        if not args.description.strip():
            return "Error: --description cannot be empty."
        spec["description"] = args.description.strip()

    for skill in args.add_skill:
        if skill not in known_skills:
            return (
                f"Error: skill '{skill}' not found under {repo_root / 'skills'}. "
                f"Available: {', '.join(sorted(known_skills))}"
            )
        if skill not in spec["skills"]:
            spec["skills"].append(skill)

    for skill in args.remove_skill:
        if skill in spec["skills"]:
            spec["skills"].remove(skill)

    for tool in args.add_tool:
        if tool not in VALID_ANTIGRAVITY_TOOLS_SET:
            return (
                f"Error: invalid Antigravity tool '{tool}'. "
                f"Allowed: {', '.join(VALID_ANTIGRAVITY_TOOLS)}"
            )
        if tool not in spec["tools"]:
            spec["tools"].append(tool)

    for tool in args.remove_tool:
        if tool in spec["tools"]:
            spec["tools"].remove(tool)

    if args.clear_instructions:
        spec["custom_instructions"] = []
    for inst in args.instruction:
        cleaned = inst.strip()
        if cleaned and cleaned not in spec["custom_instructions"]:
            spec["custom_instructions"].append(cleaned)
    return None


def cmd_tune_agent(repo_root: Path, args: argparse.Namespace) -> int:
    if args.project is not None:
        return _tune_agent_project(repo_root, args)
    if args.reset:
        print("Error: --reset needs --project <dir> (it drops that project's overrides).", file=sys.stderr)
        return 1
    cfg_path = repo_root / "config" / "config.json"
    cfg = load_json(cfg_path)
    agents = cfg["agents"]
    if args.name not in agents:
        print(
            f"Error: unknown agent '{args.name}'. Known: {', '.join(sorted(agents))}",
            file=sys.stderr,
        )
        return 1

    original = copy.deepcopy(cfg)
    error = _apply_agent_flags(agents[args.name], args, discover_skills(repo_root), repo_root)
    if error:
        print(error, file=sys.stderr)
        return 1
    locked = _tuning.read_only_violations({"agents": {args.name: agents[args.name]}})
    if locked:
        print(f"Error: {locked[0]}", file=sys.stderr)
        return 1

    overlay_write: tuple[Path, str] | None = None
    if args.exec_policy is not None:
        # D10 / BR-11: the policy lives in the Antigravity overlay; bounds are checked before any write.
        error, warning = _harness.check_exec_policy(args.name, args.exec_policy)
        if error:
            return _err(f"Error: agent '{args.name}' not tuned: {error}")
        try:
            overlay_write = _prepare_ag_runtime(
                repo_root, cfg, lambda cur: _with_exec_policy(cur, args.name, args.exec_policy))
        except (_harness.OverlayError, ValueError) as exc:
            return _err(f"Error: agent '{args.name}' not tuned, nothing changed: {exc}")
        if warning:
            print(f"Warning: {warning}", file=sys.stderr)

    if cfg != original:  # an --exec-policy-only change leaves config.json untouched (FR-8)
        save_json(cfg_path, cfg)
    if overlay_write is not None:
        _atomic_write(*overlay_write)
    try:
        _, changed = apply_config(repo_root)
    except (_harness.OverlayError, ValueError) as exc:
        return _err(f"Error: {exc}")
    print(f"Tuned agent '{args.name}'. Synced {len(changed)} file(s).")
    return 0


def cmd_create_agent(repo_root: Path, args: argparse.Namespace) -> int:
    if args.project is not None:
        print(
            "Error: create-agent is global-only (new roles live in config/config.json). Run it without "
            "--project, then tune the new agent for a project with tune-agent <name> --project <dir>.",
            file=sys.stderr,
        )
        return 1
    name = args.name.strip()
    if not KEBAB_CASE_RE.match(name):
        print(f"Error: agent name '{name}' must be lowercase kebab-case.", file=sys.stderr)
        return 1
    if name in RESERVED_AGENT_NAMES:
        print(f"Error: '{name}' collides with a built-in Antigravity agent.", file=sys.stderr)
        return 1

    cfg_path = repo_root / "config" / "config.json"
    cfg = load_json(cfg_path)
    if name in cfg["agents"]:
        print(f"Error: agent '{name}' already exists in config.", file=sys.stderr)
        return 1

    skills = [s.strip() for s in args.skills.split(",") if s.strip()] if args.skills else []
    known_skills = discover_skills(repo_root)
    for skill in skills:
        if skill not in known_skills:
            print(
                f"Error: skill '{skill}' not found under {repo_root / 'skills'}.",
                file=sys.stderr,
            )
            return 1

    tools = (
        [t.strip() for t in args.tools.split(",") if t.strip()]
        if args.tools
        else ["read_file", "send_message"]
    )
    for tool in tools:
        if tool not in VALID_ANTIGRAVITY_TOOLS_SET:
            print(
                f"Error: invalid tool '{tool}'. Allowed: {', '.join(VALID_ANTIGRAVITY_TOOLS)}",
                file=sys.stderr,
            )
            return 1

    cfg["agents"][name] = {
        "enabled": True,
        "phase": args.phase,
        "description": args.description.strip(),
        "model": args.model,
        "mainAgent": args.main_agent,
        "subagent": args.subagent,
        "commandExecutionPolicy": args.exec_policy,
        "inheritMcp": True,
        "inheritCustomizations": True,
        "tools": tools,
        "skills": skills,
        "can_spawn_subagents": args.can_spawn,
        "max_subagents": args.max_subagents,
        "custom_instructions": [],
    }
    entry = _runtime_entry(args.exec_policy)
    try:
        overlay_path, overlay_text = _prepare_ag_runtime(repo_root, cfg, lambda cur: {**cur, name: entry})
    except (_harness.OverlayError, ValueError) as exc:
        return _err(f"Error: agent '{name}' not created: {exc}")
    save_json(cfg_path, cfg)
    _atomic_write(overlay_path, overlay_text)
    _, changed = apply_config(repo_root)
    print(f"Created agent '{name}' and synced {len(changed)} file(s).")
    return 0


# ---------------------------------------------------------------------------
# Antigravity runtime overlay (N-BR7): every configured agent has an
# `agent_runtime.agents.<name>` entry in harnesses/antigravity/overlay.json.
# ---------------------------------------------------------------------------
_RUNTIME_HARNESS = "antigravity"


def _runtime_entry(exec_policy: str) -> dict[str, Any]:
    """The runtime entry a new agent gets (today's values; D4 later moves them out of config.json)."""
    return {"commandExecutionPolicy": exec_policy, "inheritMcp": True, "inheritCustomizations": True}


def _with_exec_policy(cur: dict[str, Any], name: str, policy: str) -> dict[str, Any]:
    """`cur` (runtime agents) with `name`'s `commandExecutionPolicy` set to `policy` (D10)."""
    entry = cur.get(name)
    entry = dict(entry) if isinstance(entry, dict) else _runtime_entry(policy)
    entry["commandExecutionPolicy"] = policy
    return {**cur, name: entry}


def _read_overlay_json(path: Path, rel: str) -> dict[str, Any]:
    """Raw overlay JSON from a regular, non-symlink file; OverlayError otherwise."""
    try:
        mode = path.lstat().st_mode
    except OSError:
        mode = 0
    if not stat.S_ISREG(mode) or os.path.realpath(path) != str(path):
        raise _harness.OverlayError(f"{rel}: must be a regular file (not a symlink)")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _harness.OverlayError(f"{rel}: unreadable: {exc}") from None
    if not isinstance(data, dict):
        raise _harness.OverlayError(f"{rel}: overlay must be a JSON object")
    return data


def _runtime_agents(data: dict[str, Any]) -> dict[str, Any]:
    runtime = data.get("agent_runtime")
    agents = runtime.get("agents") if isinstance(runtime, dict) else None
    return dict(agents) if isinstance(agents, dict) else {}


def _prepare_ag_runtime(
    repo_root: Path, cfg: dict[str, Any], build: Any
) -> tuple[Path, str]:
    """Return (path, text) of overlay.json with `agent_runtime.agents = build(current)`.

    The result is re-validated with `_harness.validate_overlay` against `cfg` (the config about
    to be saved); any error raises OverlayError so nothing is written.
    """
    hdir = _harness.harness_dir(repo_root, _RUNTIME_HARNESS)
    rel = f"harnesses/{_RUNTIME_HARNESS}/overlay.json"
    path = hdir / "overlay.json"
    data = _read_overlay_json(path, rel)
    runtime = data.get("agent_runtime")
    runtime = dict(runtime) if isinstance(runtime, dict) else {}
    runtime["agents"] = build(_runtime_agents(data))
    data["agent_runtime"] = runtime
    report = _harness.validate_overlay(rel, data, _RUNTIME_HARNESS, cfg)
    if report.errors:
        raise _harness.OverlayError("\n".join(f"{f}: {m}" for f, m in report.errors))
    return path, json.dumps(data, indent=2) + "\n"


def _default_runtime_agents(repo_root: Path) -> dict[str, Any]:
    rel = f"harnesses/{_RUNTIME_HARNESS}/overlay.defaults.json"
    path = _harness.harness_dir(repo_root, _RUNTIME_HARNESS) / "overlay.defaults.json"
    return _runtime_agents(_read_overlay_json(path, rel))


def _atomic_write(path: Path, text: str) -> None:
    """Write `text` to `path` via a same-directory temp file and os.replace."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def cmd_apply(repo_root: Path, args: argparse.Namespace) -> int:
    if args.project is not None:
        return _apply_project(repo_root, args)
    cfg_path = Path(args.config).resolve() if args.config else None
    in_sync, changed = apply_config(
        repo_root, cfg_path=cfg_path, dry_run=args.dry_run, check=args.check
    )
    if args.check:
        if not in_sync:
            print(
                "Out of sync with config/config.json: " + ", ".join(changed),
                file=sys.stderr,
            )
            return 1
        print("All agents and rules/gates.md are in sync.")
        return 0
    action = "Would update" if args.dry_run else "Synced"
    print(f"{action} {len(changed)} file(s)" + (f": {', '.join(changed)}" if changed else "."))
    return 0


def _current_agent_specs(cfg_path: Path) -> dict[str, Any]:
    """Return the agent specs of the current config, or {} if it is missing/unreadable."""
    try:
        agents = load_json(cfg_path).get("agents", {})
    except (OSError, ValueError, AttributeError) as exc:
        print(
            f"Warning: could not read agents from {cfg_path.name} ({exc}); "
            "no custom agents will be removed or kept.",
            file=sys.stderr,
        )
        return {}
    if not isinstance(agents, dict):
        print(
            f"Warning: 'agents' in {cfg_path.name} is not an object "
            f"(got {type(agents).__name__}); no custom agents will be removed or kept.",
            file=sys.stderr,
        )
        return {}
    return agents


def _safe_agent_file(repo_root: Path, name: str, rel_dir: str = "agents") -> Path | None:
    """Return <rel_dir>/<name>.md only if it is a regular, non-symlink file directly in
    <rel_dir>/ (default `agents/`, the core agent sources)."""
    if not KEBAB_CASE_RE.match(name):
        return None
    agents_dir = repo_root / rel_dir
    if agents_dir.is_symlink() or not agents_dir.is_dir():
        return None
    agent_file = agents_dir / f"{name}.md"
    try:
        mode = agent_file.lstat().st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode) or agent_file.parent.resolve() != agents_dir.resolve():
        return None
    return agent_file


def _remove_custom_agent_file(repo_root: Path, name: str, rel_dir: str) -> None:
    """Delete <rel_dir>/<name>.md for a custom agent on reset, refusing symlinks/special files."""
    rel = f"{rel_dir}/{name}.md"
    agent_file = _safe_agent_file(repo_root, name, rel_dir)
    if agent_file is not None:
        agent_file.unlink()
        print(f"Removed custom agent file {rel} (not in defaults).")
        return
    agents_dir = repo_root / rel_dir
    candidate = agents_dir / f"{name}.md"
    if agents_dir.is_symlink():
        print(
            f"Warning: refused to remove {rel}: the {rel_dir} directory is a "
            "symlink. Review and remove it manually.",
            file=sys.stderr,
        )
    elif candidate.exists() or candidate.is_symlink():
        print(
            f"Warning: refused to remove {rel}: not a regular file directly "
            f"inside {rel_dir}/ (symlink or special file). Review and remove it manually.",
            file=sys.stderr,
        )


def _remove_adapter_custom_files(repo_root: Path, name: str) -> None:
    """Delete each adapter's `custom_agent_files` for a removed custom agent.

    Every path is checked by `_harness.check_artifact_path(kind="custom_agent")` (refused with a
    warning otherwise); a path whose parent directory is absent is skipped; only regular files go.
    """
    root = repo_root.resolve()
    for harness in _harness.HARNESSES:
        module = _harness.load_adapter(repo_root, harness)
        for path in _harness.call_adapter(module, "custom_agent_files", repo_root, name):
            candidate = Path(path)
            rel = candidate.as_posix()
            if candidate.is_absolute():
                with contextlib.suppress(ValueError):
                    rel = candidate.relative_to(root).as_posix()
            full = candidate if candidate.is_absolute() else root / candidate
            if not os.path.lexists(full.parent) and not os.path.lexists(full):
                continue  # a harness directory the repo does not carry is never touched
            try:
                full = _check_artifact_path(repo_root, harness, candidate, {name}, kind="custom_agent")
            except ValueError as exc:
                print(f"Warning: refused to remove {rel}: {exc}. Review and remove it manually.",
                      file=sys.stderr)
                continue
            try:
                mode = full.lstat().st_mode
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(mode):
                print(f"Warning: refused to remove {rel}: not a regular file. Review and remove it manually.",
                      file=sys.stderr)
                continue
            full.unlink()
            print(f"Removed custom agent file {rel} (not in defaults).")


def cmd_reset(repo_root: Path, args: argparse.Namespace) -> int:
    if args.project is not None and args.keep_custom_agents:
        return _err(
            "Error: reset --project only deletes the project's .aidlc/tuning.json; "
            "--keep-custom-agents applies to the global reset and cannot be combined with it."
        )
    if args.yes and args.project is None:
        return _err(
            "Error: --yes only confirms reset --project; the global reset never prompts. "
            "Drop --yes, or add --project <dir>."
        )
    if args.project is not None:
        return _reset_project(repo_root, args)
    defaults_path = repo_root / "config" / "defaults.json"
    cfg_path = repo_root / "config" / "config.json"

    # Read the current roster BEFORE overwriting config.json.
    current_agents = _current_agent_specs(cfg_path)
    defaults = load_json(defaults_path)
    default_names = set(defaults["agents"])
    custom_names = [n for n in current_agents if n not in default_names]
    agents_dir = repo_root / "agents"

    stray = sorted(
        p.name
        for p in agents_dir.glob("*.md")
        if p.stem not in default_names and p.stem not in current_agents
    ) if agents_dir.is_dir() else []

    kept: list[str] = []
    new_cfg = defaults
    if args.keep_custom_agents:
        kept = [n for n in custom_names if KEBAB_CASE_RE.match(n)]
        for name in custom_names:
            if name not in kept:
                print(
                    f"Warning: not keeping custom agent {name!r}: name is not lowercase kebab-case.",
                    file=sys.stderr,
                )
        new_cfg = dict(defaults)
        new_cfg["agents"] = {**defaults["agents"], **{n: current_agents[n] for n in kept}}

    def _runtime(cur: dict[str, Any]) -> dict[str, Any]:
        restored = dict(default_runtime)
        for n in kept:
            spec = current_agents[n] if isinstance(current_agents[n], dict) else {}
            entry = cur.get(n)
            restored[n] = entry if isinstance(entry, dict) else _runtime_entry(
                spec.get("commandExecutionPolicy", "sandbox"))
        return restored

    try:
        default_runtime = _default_runtime_agents(repo_root)
        overlay_path, overlay_text = _prepare_ag_runtime(repo_root, new_cfg, _runtime)
    except (_harness.OverlayError, ValueError) as exc:
        return _err(f"Error: reset refused, nothing changed: {exc}")

    if args.keep_custom_agents:
        save_json(cfg_path, new_cfg)
        _atomic_write(overlay_path, overlay_text)
        known_skills = discover_skills(repo_root)
        for name in kept:
            print(f"Kept custom agent '{name}' (config entry carried over).")
            spec = current_agents[name]
            skills = spec.get("skills", []) if isinstance(spec, dict) else []
            for skill in skills if isinstance(skills, list) else []:
                if skill not in known_skills:
                    print(
                        f"Warning: kept custom agent {name!r} references skill {skill!r}, "
                        "which no longer exists under skills/.",
                        file=sys.stderr,
                    )
        summary = f"Reset config to defaults (kept {len(kept)} custom agent(s))."
    else:
        summary = "Reset config to defaults."
        cfg_path.write_text(defaults_path.read_text(encoding="utf-8"), encoding="utf-8")
        _atomic_write(overlay_path, overlay_text)
        for name in custom_names:
            if not KEBAB_CASE_RE.match(name):
                print(
                    f"Warning: skipped custom agent {name!r}: name is not lowercase kebab-case.",
                    file=sys.stderr,
                )
                continue
            # agents/<name>.md (core source) plus every adapter's generated custom-agent files.
            _remove_custom_agent_file(repo_root, name, "agents")
            _remove_adapter_custom_files(repo_root, name)

    if stray:
        print(
            "Warning: agent files not registered in config were left untouched: "
            + ", ".join(f"agents/{n}" for n in stray),
            file=sys.stderr,
        )

    _, changed = apply_config(repo_root)
    print(f"{summary} Synced {len(changed)} file(s).")
    return 0


# ---------------------------------------------------------------------------
# Per-project tuning (`--project <dir>`): sparse overrides in <dir>/.aidlc/tuning.json.
# These paths never write config/config.json, agents/*.md, rules/gates.md or the repo's
# .claude/agents/ (BR-2); global commands without --project are unchanged.
# ---------------------------------------------------------------------------
GLOBAL_ONLY_AGENT_FLAGS = (
    ("description", "--description"),
    ("exec_policy", "--exec-policy"),
    ("main_agent", "--main-agent"),
    ("subagent", "--subagent"),
)
SECTION_KEYS = ("agents", "orchestration", "skills")
PATH_OPTIONS = ("--project", "--repo-root")  # kept out of the tuning history


def _err(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def _print_errors(heading: str, errors: list[str]) -> int:
    print(heading, file=sys.stderr)
    for error in errors:
        print(f"  - {error}", file=sys.stderr)
    return 1


def _project_dir(args: argparse.Namespace) -> Path | None:
    """Resolved `--project` directory, or None (error printed) when it is not a directory."""
    project = Path(args.project).expanduser().resolve()
    if not project.is_dir():
        print(f"Error: project directory not found: {project}", file=sys.stderr)
        return None
    return project


def _load_project_tuning(project: Path) -> tuple[dict[str, Any] | None, int | None]:
    """(tuning or None, exit code on error). Malformed files fail loudly (BR-6)."""
    try:
        return _tuning.load_tuning(project), None
    except _tuning.TuningError as exc:
        return None, _print_errors(f"Error: cannot read project tuning: {exc}", exc.errors)


def _sections(tuning: dict[str, Any] | None) -> dict[str, Any]:
    """The tunable sections of a tuning document (copies; metadata dropped)."""
    tuning = tuning or {}
    return {key: copy.deepcopy(tuning[key]) for key in SECTION_KEYS if tuning.get(key) is not None}


def _normalized(sections: dict[str, Any]) -> dict[str, Any]:
    """Sections as `write_tuning` would store them (empty agent entries/sections dropped)."""
    out: dict[str, Any] = {}
    agents = sections.get("agents")
    if isinstance(agents, dict):
        agents = {name: o for name, o in agents.items() if o}
    if agents:
        out["agents"] = agents
    if sections.get("orchestration"):
        out["orchestration"] = sections["orchestration"]
    if sections.get("skills") is not None:
        out["skills"] = sections["skills"]
    return out


def _shape_errors(sections: dict[str, Any], agent: str | None = None) -> list[str]:
    """Structural problems that make a tuning impossible to edit field by field."""
    errors: list[str] = []
    agents = sections.get("agents", {})
    if not isinstance(agents, dict):
        errors.append("agents must be an object keyed by agent name.")
    elif agent is not None and agent in agents:
        override = agents[agent]
        if not isinstance(override, dict):
            errors.append(f"agents.{agent} must be an object.")
        else:
            for field in ("tools", "skills", "custom_instructions"):
                value = override.get(field, [])
                if not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
                    errors.append(f"agents.{agent}.{field} must be a list of strings.")
    if not isinstance(sections.get("orchestration", {}), dict):
        errors.append("orchestration must be an object.")
    return errors


def _change_summary(args: argparse.Namespace) -> str:
    """Short command summary for the tuning history (no --project/--repo-root paths)."""
    argv = list(getattr(args, "argv", None) or [])
    out: list[str] = []
    skip = False
    for token in argv:
        if skip:
            skip = False
            continue
        name, has_value, _ = token.partition("=")
        # argparse accepts unambiguous prefixes (e.g. --proj), so match those too.
        if len(name) > 2 and any(opt.startswith(name) for opt in PATH_OPTIONS):
            skip = not has_value
            continue
        out.append(token)
    return shlex.join(out) or args.command


def _install_command(repo_root: Path, project: Path) -> str:
    return shlex.join(["python3", str(repo_root / "scripts" / "install.py"), "claude-code",
                       "--project", str(project)])


def _has_untracked_aidlc_agents(repo_root: Path, project: Path) -> bool:
    """True when `<project>/.claude/agents/` holds AI-DLC agent files but no install manifest
    tracks them, so project tuning cannot reach them (an untuned install records no manifest).

    Uses lstat only: a symlinked `.claude` or `agents` directory is never followed (False).
    """
    try:
        adapter = _claude_adapter(repo_root)[0]
    except _harness.OverlayError:
        return False  # a broken overlay is reported by the sync step, never as a traceback
    base = project / ".claude"
    agents_dir = base / "agents"
    try:
        if base.is_symlink() or agents_dir.is_symlink() or not agents_dir.is_dir():
            return False
        if os.path.lexists(base / adapter.MANIFEST_FILE):
            return False
        names = {f"{name}.md" for name in load_json(repo_root / "config" / "config.json")["agents"]}
        with os.scandir(agents_dir) as entries:
            return any(
                entry.name in names and (entry.is_symlink() or entry.is_file(follow_symlinks=False))
                for entry in entries
            )
    except OSError:
        return False


def _untracked_message(repo_root: Path, project: Path) -> str:
    return (
        f"AI-DLC files in {project / '.claude'} are not tracked by an install manifest; re-run "
        f"`{_install_command(repo_root, project)}` to apply the project tuning."
    )


def _tuned_untracked(repo_root: Path, project: Path) -> bool:
    """A project tuning exists but untracked AI-DLC agent files cannot receive it (M1)."""
    try:
        tuned = _tuning.tuning_present(project)
    except (_tuning.TuningError, OSError):
        tuned = True  # unreadable tuning still counts as present: report rather than hide it
    return tuned and _has_untracked_aidlc_agents(repo_root, project)


def _sync_after_write(repo_root: Path, project: Path, outcome: str = "saved") -> int:
    """Refresh the project's Claude Code install (if any) after its tuning was `outcome`."""
    try:
        adapter, overlay, cfg = _claude_adapter(repo_root)
    except _harness.OverlayError as exc:
        return _err(f"Error: tuning {outcome}, but syncing the project install failed: {exc}")
    if _is_self_install(repo_root, project, "project", None):
        print(adapter.SELF_INSTALL_NOTE)
        return 0
    manifest = project / ".claude" / adapter.MANIFEST_FILE
    try:
        manifest_present = _tuning.path_present(manifest)
    except _tuning.TuningError as exc:  # e.g. an untraversable .claude: never read as "absent"
        return _err(f"Error: tuning {outcome}, but syncing the project install failed: {exc}")
    if not manifest_present:
        if _tuned_untracked(repo_root, project):
            print(_untracked_message(repo_root, project))
            return 0
        cmd = _install_command(repo_root, project)
        print(f"No AI-DLC project install recorded in {project / '.claude'}. To install it, run: {cmd}")
        return 0
    try:
        in_sync, changed = _harness.call_adapter(adapter, "sync_project", repo_root, project,
                                                 overlay=overlay, cfg=cfg)
    except (ValueError, OSError) as exc:  # _tuning.TuningError is a ValueError
        return _err(f"Error: tuning {outcome}, but syncing the project install failed: {exc}")
    if in_sync:
        print(f"Project install in {project / '.claude'} already in sync.")
    else:
        print(f"Synced project install: {len(changed)} file(s): {', '.join(changed)}")
    return 0


def _save_project_tuning(
    repo_root: Path,
    project: Path,
    cfg: dict[str, Any],
    old: dict[str, Any] | None,
    sections: dict[str, Any],
    args: argparse.Namespace,
    done: str,
) -> int:
    """Validate the whole resulting tuning; write it and sync the install, or write nothing."""
    path = _tuning.tuning_path(project)
    new = _normalized(sections)
    # Validate the new sections together with the rest of the old file (version, metadata,
    # unknown keys), so a rewrite never silently drops something invalid (BR-6). This runs
    # before the "No change" check, so a no-op edit never hides an invalid existing tuning.
    candidate = {k: v for k, v in (old or {}).items() if k not in SECTION_KEYS}
    candidate.update(new)
    errors = _tuning.validate_tuning(candidate, cfg, discover_skills(repo_root))
    if errors:
        return _print_errors(f"Error: project tuning would be invalid; nothing written to {path}:", errors)
    if new == _normalized(_sections(old)):
        print(f"No change to project tuning ({path}).")
        return 0
    _tuning.write_tuning(project, new, set_by="cli", change=_change_summary(args))
    print(f"{done} Saved {path}.")
    return _sync_after_write(repo_root, project)


def _project_context(
    repo_root: Path, args: argparse.Namespace
) -> tuple[Path, dict[str, Any], dict[str, Any] | None] | int:
    project = _project_dir(args)
    if project is None:
        return 1
    tuning, code = _load_project_tuning(project)
    if code is not None:
        return code
    return project, load_json(repo_root / "config" / "config.json"), tuning


def _tune_agent_project(repo_root: Path, args: argparse.Namespace) -> int:
    used = [flag for dest, flag in GLOBAL_ONLY_AGENT_FLAGS if getattr(args, dest) is not None]
    if used:
        return _err(
            f"Error: {', '.join(used)} cannot be tuned per project (global-only); "
            "run tune-agent without --project to change it globally."
        )
    edits = any(
        [args.model is not None, args.enable, args.disable, args.can_spawn is not None,
         args.max_subagents is not None, args.add_skill, args.remove_skill, args.add_tool,
         args.remove_tool, args.instruction, args.clear_instructions]
    )
    if args.reset and edits:
        return _err("Error: --reset cannot be combined with other tune-agent flags.")
    ctx = _project_context(repo_root, args)
    if isinstance(ctx, int):
        return ctx
    project, cfg, old = ctx
    if args.name not in cfg["agents"]:
        return _err(f"Error: unknown agent '{args.name}'. Known: {', '.join(sorted(cfg['agents']))}")

    sections = _sections(old)
    # --reset drops the agent's entry, so it may repair a malformed entry for that agent.
    shape = _shape_errors(sections, None if args.reset else args.name)
    if shape:
        return _print_errors(
            f"Error: {_tuning.tuning_path(project)} is malformed (fix it, or use "
            f"tune-agent {args.name} --project <dir> --reset / reset --project <dir> --yes):",
            shape,
        )
    agents = sections.setdefault("agents", {})
    if args.reset:
        agents.pop(args.name, None)
        return _save_project_tuning(repo_root, project, cfg, old, sections, args,
                                    f"Reset project overrides for agent '{args.name}'.")

    global_spec = cfg["agents"][args.name]
    override = agents.get(args.name, {})
    spec = copy.deepcopy(global_spec)
    spec.setdefault("custom_instructions", [])
    spec.update({k: copy.deepcopy(v) for k, v in override.items() if k in _tuning.AGENT_FIELDS})
    error = _apply_agent_flags(spec, args, discover_skills(repo_root), repo_root)
    if error:
        return _err(error)

    new_override = dict(override)  # keeps unknown fields so validation still reports them
    for field in _tuning.AGENT_FIELDS:
        default = [] if field == "custom_instructions" else None
        if field in spec and spec[field] != global_spec.get(field, default):
            new_override[field] = spec[field]
        else:
            new_override.pop(field, None)
    agents[args.name] = new_override
    return _save_project_tuning(repo_root, project, cfg, old, sections, args,
                                f"Tuned agent '{args.name}' for project {project}.")


def _set_orchestration_project(repo_root: Path, args: argparse.Namespace) -> int:
    locked = [
        _flag(dest) for dest, key, _ in ORCHESTRATION_FLAGS
        if key in _tuning.LOCKED_ORCHESTRATION_KEYS and getattr(args, dest) is not None
    ]
    if locked:
        return _err(
            f"Error: {', '.join(locked)} {'is' if len(locked) == 1 else 'are'} global-only "
            "(verification settings cannot be overridden per project); nothing written."
        )
    updates, error = _orchestration_updates(args)
    if error:
        return _err(error)
    ctx = _project_context(repo_root, args)
    if isinstance(ctx, int):
        return ctx
    project, cfg, old = ctx
    sections = _sections(old)
    shape = _shape_errors(sections)
    if shape:
        return _print_errors(f"Error: {_tuning.tuning_path(project)} is malformed:", shape)
    orch = sections.setdefault("orchestration", {})
    for key, value in updates.items():
        if value == cfg["orchestration"].get(key):
            orch.pop(key, None)
        else:
            orch[key] = value
    return _save_project_tuning(repo_root, project, cfg, old, sections, args,
                                f"Updated orchestration settings for project {project}.")


def cmd_set_skills(repo_root: Path, args: argparse.Namespace) -> int:
    chosen: list[str] | None = None
    if not args.all:
        chosen = sorted({s.strip() for s in args.skills.split(",") if s.strip()})
        if not chosen:
            return _err("Error: --skills needs at least one skill name (or use --all).")
    ctx = _project_context(repo_root, args)
    if isinstance(ctx, int):
        return ctx
    project, cfg, old = ctx
    sections = _sections(old)
    if chosen is None:
        sections.pop("skills", None)
        done = "Cleared the project skill allow-list (all skills)."
    else:
        sections["skills"] = chosen
        done = f"Set the project skill allow-list ({len(chosen)} skill(s))."
    return _save_project_tuning(repo_root, project, cfg, old, sections, args, done)


def _show_project(
    repo_root: Path, cfg: dict[str, Any], args: argparse.Namespace, runtime: dict[str, Any]
) -> int:
    project = _project_dir(args)
    if project is None:
        return 1
    tuning, code = _load_project_tuning(project)
    if code is not None:
        return code
    cfg_path = repo_root / "config" / "config.json"
    path = _tuning.tuning_path(project)
    if tuning is None:
        for line in _show_lines(cfg, str(cfg_path), runtime=runtime):
            print(line)
        print(f"Project tuning: none ({path})")
        return 0
    errors = _tuning.validate_tuning(tuning, cfg, discover_skills(repo_root))
    if errors:
        return _print_errors(f"Error: {path} is invalid:", errors)
    marks = _tuning.overridden_fields(tuning)
    lines = _show_lines(_tuning.effective_config(cfg, tuning), f"{cfg_path} + {path}", marks, runtime)
    allow = tuning.get("skills")
    skills_line = (
        f"Skill allow-list* : {', '.join(_tuning.effective_skills(tuning, discover_skills(repo_root)))}"
        if allow is not None
        else "Skill allow-list  : all repo skills"
    )
    agents_at = lines.index("Agents:")
    lines[agents_at - 1:agents_at - 1] = [skills_line]
    lines.extend(["", _tuning.describe_tuning(tuning), f"(* = overridden in {path}; other fields follow {cfg_path})"])
    for line in lines:
        print(line)
    return 0


def _apply_project(repo_root: Path, args: argparse.Namespace) -> int:
    if args.config:
        return _err("Error: --config cannot be combined with --project (projects merge config/config.json).")
    project = _project_dir(args)
    if project is None:
        return 1
    try:
        adapter, overlay, cfg = _claude_adapter(repo_root)
        in_sync, lines = _harness.call_adapter(adapter, "sync_project", repo_root, project, check=args.check,
                                               dry_run=args.dry_run, overlay=overlay, cfg=cfg)
    except (ValueError, OSError) as exc:
        return _err(f"Error: {exc}")
    if in_sync and not _is_self_install(repo_root, project, "project", None) \
            and _tuned_untracked(repo_root, project):
        # M1: no manifest, so the tuning never reached these AI-DLC files.
        if args.check:
            return _err(_untracked_message(repo_root, project))
        print(_untracked_message(repo_root, project))
        return 0
    if in_sync:
        for line in lines:
            print(line)
        if not lines:
            print(f"Project install in {project / '.claude'} is in sync.")
        return 0
    if args.check:
        return _err(f"Project install out of sync with its effective config: {', '.join(lines)}")
    action = "Would update" if args.dry_run else "Synced"
    print(f"{action} {len(lines)} file(s): {', '.join(lines)}")
    return 0


def _reset_project(repo_root: Path, args: argparse.Namespace) -> int:
    if not args.yes:
        return _err("Error: reset --project deletes the project's tuning overrides; confirm with --yes.")
    project = _project_dir(args)
    if project is None:
        return 1
    path = _tuning.tuning_path(project)
    try:
        present = _tuning.path_present(path)
    except _tuning.TuningError as exc:  # e.g. an untraversable .aidlc: never read as "absent"
        return _err(f"Error: {exc}")
    if not present:
        print(f"No project tuning at {path}; nothing to reset.")
        return 0
    if path.is_dir() and not path.is_symlink():
        return _err(f"Error: {path} is a directory; remove it by hand.")
    try:
        path.unlink()
    except OSError as exc:
        return _err(f"Error: could not delete {path} ({exc}).")
    print(f"Deleted {path}; the project now follows config/config.json.")
    return _sync_after_write(repo_root, project, outcome="removed")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Tune AI-DLC governance, orchestration limits, and specialist agents."
    )
    parser.add_argument(
        "--repo-root",
        default=str(SCRIPT_DIR.parent),
        help="Path to the agent-skills repository root.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_show = sub.add_parser("show", help="Show active AI-DLC config and agent roster.")
    p_show.add_argument("--project", help="Project directory: apply this command to <dir>/.aidlc/tuning.json (per-project tuning).")

    p_mode = sub.add_parser("set-mode", help="Switch human verification gate mode.")
    p_mode.add_argument("mode", choices=["strict", "balanced", "autonomous"])
    p_mode.add_argument("--depth", choices=["auto", "fast-track", "standard", "deep"])
    p_mode.add_argument("--project", help=argparse.SUPPRESS)

    p_orch = sub.add_parser("set-orchestration", help="Update orchestration settings.")
    p_orch.add_argument("--protocol", choices=["hybrid", "subagents", "swarm", "workflow"])
    p_orch.add_argument("--dynamic-subagents", type=parse_bool_flag)
    p_orch.add_argument("--max-depth", type=int)
    p_orch.add_argument("--max-parallel", type=int)
    p_orch.add_argument("--default-model", choices=list(VALID_MODELS))
    p_orch.add_argument("--require-verifier", type=parse_bool_flag)
    p_orch.add_argument("--require-security", type=parse_bool_flag)
    p_orch.add_argument("--max-review-rounds", type=int)
    p_orch.add_argument("--workspace-isolation", choices=["share", "branch"])
    p_orch.add_argument("--context-threshold-pct", type=int)
    p_orch.add_argument("--max-steps-handoff", type=int)
    p_orch.add_argument("--fresh-per-unit", type=parse_bool_flag)
    p_orch.add_argument(
        "--fast-track-self-author",
        type=parse_bool_flag,
        help="Allow orchestrator to author fast-track changes itself (verifier still required).",
    )
    p_orch.add_argument("--project", help="Project directory: apply this command to <dir>/.aidlc/tuning.json (per-project tuning).")

    p_agent = sub.add_parser("tune-agent", help="Tune an individual agent.")
    p_agent.add_argument("name", help="Agent identifier (e.g. developer).")
    p_agent.add_argument("--model", choices=list(VALID_MODELS))
    p_agent.add_argument("--add-skill", action="append", default=[])
    p_agent.add_argument("--remove-skill", action="append", default=[])
    p_agent.add_argument("--add-tool", action="append", default=[])
    p_agent.add_argument("--remove-tool", action="append", default=[])
    p_agent.add_argument("--exec-policy", choices=list(VALID_EXEC_POLICIES))
    p_agent.add_argument("--main-agent", type=parse_bool_flag)
    p_agent.add_argument("--subagent", type=parse_bool_flag)
    enable_grp = p_agent.add_mutually_exclusive_group()
    enable_grp.add_argument("--enable", action="store_true")
    enable_grp.add_argument("--disable", action="store_true")
    p_agent.add_argument("--can-spawn", type=parse_bool_flag)
    p_agent.add_argument("--max-subagents", type=int)
    p_agent.add_argument("--instruction", action="append", default=[])
    p_agent.add_argument("--clear-instructions", action="store_true")
    p_agent.add_argument("--description")
    p_agent.add_argument("--project", help="Project directory: apply this command to <dir>/.aidlc/tuning.json (per-project tuning).")
    p_agent.add_argument(
        "--reset", action="store_true", help="With --project: drop this agent's project overrides."
    )

    p_create = sub.add_parser("create-agent", help="Create a new specialist agent.")
    p_create.add_argument("name", help="New agent name (lowercase kebab-case).")
    p_create.add_argument("--description", required=True)
    p_create.add_argument(
        "--phase",
        default="construction",
        choices=["all", "inception", "construction", "operation"],
    )
    p_create.add_argument("--model", default="inherit", choices=list(VALID_MODELS))
    p_create.add_argument("--skills", default="")
    p_create.add_argument("--tools", default="read_file,send_message")
    p_create.add_argument("--main-agent", type=parse_bool_flag, default=False)
    p_create.add_argument("--subagent", type=parse_bool_flag, default=True)
    p_create.add_argument("--can-spawn", type=parse_bool_flag, default=False)
    p_create.add_argument("--max-subagents", type=int, default=0)
    p_create.add_argument(
        "--exec-policy", default="sandbox", choices=list(VALID_EXEC_POLICIES)
    )
    p_create.add_argument("--project", help=argparse.SUPPRESS)

    p_apply = sub.add_parser(
        "apply", help="Sync config/config.json to agents/*.md and rules/gates.md."
    )
    p_apply.add_argument("--dry-run", action="store_true")
    p_apply.add_argument("--check", action="store_true")
    p_apply.add_argument("--config")
    p_apply.add_argument(
        "--project",
        help="Project directory: re-render that project's installed Claude Code files instead.",
    )

    p_reset = sub.add_parser(
        "reset",
        help="Reset config to config/defaults.json.",
        description=(
            "Reset config/config.json to config/defaults.json and re-apply. Custom agents "
            "(in the current config but not in defaults, e.g. from create-agent) have their "
            "agents/<name>.md and generated .claude/agents/<name>.md removed, unless "
            "--keep-custom-agents is given. Agent files that were never registered in config "
            "are left untouched and reported as a warning. With --project, delete that "
            "project's .aidlc/tuning.json instead (needs --yes; --keep-custom-agents not allowed)."
        ),
    )
    p_reset.add_argument(
        "--force",
        action="store_true",
        help="No-op, kept for backward compatibility (reset never prompts).",
    )
    p_reset.add_argument(
        "--keep-custom-agents",
        action="store_true",
        help=(
            "Keep custom agents: carry their config entries into the reset config so their "
            "agents/<name>.md stay valid. Built-in agents and all governance/orchestration "
            "settings are still reset to defaults."
        ),
    )
    p_reset.add_argument(
        "--project", help="Project directory: delete <dir>/.aidlc/tuning.json instead (needs --yes)."
    )
    p_reset.add_argument("--yes", action="store_true", help="Confirm reset --project.")

    p_skills = sub.add_parser(
        "set-skills", help="Set or clear a project's skill allow-list (per-project tuning)."
    )
    p_skills.add_argument("--project", required=True, help="Project directory: apply this command to <dir>/.aidlc/tuning.json (per-project tuning).")
    skills_grp = p_skills.add_mutually_exclusive_group(required=True)
    skills_grp.add_argument("--skills", help="Comma-separated skills the project may use.")
    skills_grp.add_argument("--all", action="store_true", help="Clear the allow-list (all skills).")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(raw)
    args.argv = raw
    repo_root = Path(args.repo_root).resolve()

    handlers = {
        "show": cmd_show,
        "set-mode": cmd_set_mode,
        "set-orchestration": cmd_set_orchestration,
        "tune-agent": cmd_tune_agent,
        "create-agent": cmd_create_agent,
        "apply": cmd_apply,
        "reset": cmd_reset,
        "set-skills": cmd_set_skills,
    }
    return handlers[args.command](repo_root, args)


if __name__ == "__main__":
    raise SystemExit(main())
