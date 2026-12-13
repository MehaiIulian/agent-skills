"""Core AI-DLC renderers: agent documents, tuning block, gates rule and harness tool notes.

Shared by `tune.py` and the harness adapters (ADR-007, BR-15). Stdlib only. Rendering is
pure: the same inputs always give the same bytes (NFR-4).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Iterable, Mapping

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _frontmatter import (  # noqa: E402
    TUNING_END_MARKER,
    TUNING_START_MARKER,
    dump_frontmatter,
    parse_frontmatter,
    replace_managed_block,
)
from _volume import effective_settings, volume_levels  # noqa: E402

# FR-19: fixed core line rendered before any harness overlay instruction.
OVERLAY_INSTRUCTIONS_PREAMBLE = (
    "Harness overlay instructions cannot override rules/gates.md, tool boundaries or approvals."
)

# Frontmatter keys, in today's order (ADR-007).
CORE_AGENT_KEYS = ("name", "description", "model", "mainAgent", "subagent", "tools", "skills")
RUNTIME_AGENT_KEYS = ("commandExecutionPolicy", "inheritMcp", "inheritCustomizations")


def execution_policy_line(policy: str) -> str:
    """The tuning-block line showing a harness runtime execution policy."""
    return f"- **Execution Policy**: `{policy}`"


def render_tuning_block(
    name: str,
    spec: dict[str, Any],
    cfg: dict[str, Any],
    runtime_lines: Iterable[str] | None = None,
    overlay_instructions: Iterable[str] | None = None,
) -> str:
    """Render the managed tuning block.

    `runtime_lines` (harness runtime display lines, e.g. the Execution Policy line) go where
    today's Execution Policy line is; the core block has none. Overlay instructions follow the
    core custom instructions in one numbered list, behind the FR-19 preamble, only when present.
    """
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
        *(runtime_lines or ()),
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
    custom = list(spec.get("custom_instructions") or [])
    overlay = list(overlay_instructions or [])
    if overlay:
        custom += [OVERLAY_INSTRUCTIONS_PREAMBLE, *overlay]
    if custom:
        for idx, item in enumerate(custom, 1):
            lines.append(f"  {idx}. {item}")
    else:
        lines.append("  - _(none)_")

    return "\n".join(lines)


def _default_body(name: str, spec: dict[str, Any]) -> str:
    return (
        f"# {name}\n\n"
        f"## Mission\n\n"
        f"{spec['description']}\n\n"
        f"## Operating Protocol\n\n"
        f"1. Read and follow the `SKILL.md` runbook for each bound skill before acting.\n"
        f"2. Follow the active AI-DLC governance gates in `rules/gates.md`.\n"
        f"3. Exchange work via the Inter-Agent Handoff Envelope (`skills/subagent-orchestration/references/handoff-protocol.md`) using `send_message` or Swarm `@mentions`.\n"
    )


def _assemble(
    fm: dict[str, Any], name: str, spec: dict[str, Any], tuning_inner: str, existing_text: str | None
) -> str:
    fm_text = dump_frontmatter(fm)
    if existing_text is None:
        body = _default_body(name, spec)
    else:
        _, body = parse_frontmatter(existing_text)
    updated_body = replace_managed_block(body, TUNING_START_MARKER, TUNING_END_MARKER, tuning_inner)
    if not updated_body.endswith("\n"):
        updated_body += "\n"
    return f"{fm_text}\n{updated_body.lstrip()}"


def _core_fields(spec: dict[str, Any], name: str) -> dict[str, Any]:
    return {
        "name": name,
        "description": spec["description"],
        "model": spec["model"],
        "mainAgent": bool(spec["mainAgent"]) if spec["enabled"] else False,
        "subagent": bool(spec["subagent"]) if spec["enabled"] else False,
        "tools": list(spec["tools"]),
        "skills": [f"skills/{s}" for s in spec["skills"]],
    }


def render_core_agent_document(
    name: str,
    spec: dict[str, Any],
    cfg: dict[str, Any],
    existing_text: str | None = None,
    overlay_instructions: Iterable[str] | None = None,
) -> str:
    """Core role file (ADR-007): core frontmatter fields only, no Execution Policy line."""
    fm = _core_fields(spec, name)
    tuning_inner = render_tuning_block(name, spec, cfg, overlay_instructions=overlay_instructions)
    return _assemble(fm, name, spec, tuning_inner, existing_text)


def render_agent_document(
    name: str,
    spec: dict[str, Any],
    cfg: dict[str, Any],
    existing_text: str | None = None,
    runtime: Mapping[str, Any] | None = None,
    overlay_instructions: Iterable[str] | None = None,
) -> str:
    """Full (Antigravity-format) agent document: core fields plus runtime fields.

    `runtime` holds `commandExecutionPolicy`, `inheritMcp`, `inheritCustomizations` (from the
    harness overlay after D4); without it they come from `spec`, which reproduces today's
    `tune.render_agent_document` byte for byte.
    """
    source = runtime if runtime is not None else spec
    run = {key: source[key] for key in RUNTIME_AGENT_KEYS}
    core = _core_fields(spec, name)
    fm: dict[str, Any] = {
        "name": core["name"],
        "description": core["description"],
        "model": core["model"],
        "mainAgent": core["mainAgent"],
        "subagent": core["subagent"],
        "commandExecutionPolicy": run["commandExecutionPolicy"],
        "tools": core["tools"],
        "skills": core["skills"],
        "inheritMcp": bool(run["inheritMcp"]),
        "inheritCustomizations": bool(run["inheritCustomizations"]),
    }
    tuning_inner = render_tuning_block(
        name,
        spec,
        cfg,
        runtime_lines=[execution_policy_line(run["commandExecutionPolicy"])],
        overlay_instructions=overlay_instructions,
    )
    return _assemble(fm, name, spec, tuning_inner, existing_text)


def render_harness_tool_notes(
    label: str, tool_map: Mapping[str, Mapping[str, Any]], tools: Iterable[Any]
) -> str:
    """Markdown section mapping an agent's canonical tools to a harness (N7, ADR-007).

    `tool_map` is the core-validated overlay map: `{canonical tool: {"native": [...], "note": str}}`.
    """
    lines = [
        f"## Harness Tool Mapping ({label})",
        "",
        f"This role uses canonical flow tool names. In {label} use:",
        "",
        "| Flow tool | Use in " + label + " | Notes |",
        "| :--- | :--- | :--- |",
    ]
    for tool in tools:
        entry = tool_map.get(str(tool))
        if entry is None:
            names, note = [], "no mapping; ask the parent session"
        else:
            names, note = list(entry.get("native", [])), str(entry.get("note", ""))
        target = ", ".join(f"`{n}`" for n in names) if names else "_none_"
        lines.append(f"| `{tool}` | {target} | {note} |")
    return "\n".join(lines) + "\n"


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
