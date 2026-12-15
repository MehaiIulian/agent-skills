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

from _volume import volume_levels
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
    VALID_ANTIGRAVITY_TOOLS,
    VALID_ANTIGRAVITY_TOOLS_SET,
    VALID_EXEC_POLICIES,
    VALID_EXEC_POLICIES_SET,
    VALID_MODELS,
    VALID_MODELS_SET,
    discover_skills,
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


def apply_config(
    repo_root: Path,
    cfg_path: Path | None = None,
    dry_run: bool = False,
    check: bool = False,
    adapters: bool = True,
) -> tuple[bool, list[str]]:
    """Render core `agents/*.md` and `rules/gates.md`, then the adapters' generated artifacts.

    Every adapter artifact is computed and path-checked before anything is written (N12), so a
    refused path or a failing adapter raises ValueError with nothing written. `adapters=False`
    is the core-only check `validate.py` runs before any adapter is imported (BR-13).
    """
    cfg_file = cfg_path or (repo_root / "config" / "config.json")
    cfg = load_json(cfg_file)
    changed: list[str] = []
    planned = plan_adapter_artifacts(repo_root, cfg) if adapters else []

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
    gates_rendered = _render.render_gates_rule(cfg)
    if gates_existing != gates_rendered:
        rel = str(gates_file.relative_to(repo_root))
        changed.append(rel)
        if not dry_run and not check:
            gates_file.parent.mkdir(parents=True, exist_ok=True)
            gates_file.write_text(gates_rendered, encoding="utf-8")

    for harness, full, wanted in planned:
        changed.append(full.relative_to(repo_root.resolve()).as_posix())
        if not dry_run and not check:
            _write_artifact(full, wanted)

    return len(changed) == 0, changed


def _write_artifact(full: Path, wanted: str | None) -> None:
    if wanted is None:
        full.unlink()
        return
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(wanted, encoding="utf-8")


# Harness trees a repo copy may not carry: tune never creates them (the committed Antigravity
# `harnesses/antigravity/agents/` is not optional, so a missing file there is drift, FR-14).
_OPTIONAL_ARTIFACT_ROOTS = (".claude",)


def _adapter_call(repo_root: Path, harness: str, attr: str, *args: Any) -> Any:
    """`attr(*args)` of the harness adapter; any adapter failure raises ValueError naming it."""
    try:
        return _harness.call_adapter(_harness.load_adapter(repo_root, harness), attr, *args)
    except Exception as exc:  # noqa: BLE001 - any adapter failure fails closed, never a traceback
        raise ValueError(f"harnesses/{harness}/adapter.py: {type(exc).__name__}: {exc}") from exc


def _check_settings_artifact(repo_root: Path, full: Path, wanted: str | None) -> None:
    """The tracked `.claude/settings.json` an adapter generates must pass the core allow-list (BR-14)."""
    rel = full.relative_to(repo_root.resolve()).as_posix()
    if rel != ".claude/settings.json":
        return
    try:
        data = json.loads(wanted or "")
    except ValueError as exc:
        raise ValueError(f"{rel}: generated content is not valid JSON: {exc}") from None
    command = _gate_guard_command(repo_root, repo_root, "project", None)
    problems = _check_claude_settings(data, rel, command, (), tracked=True)
    if problems:
        raise ValueError("; ".join(f"{f}: {m}" for f, m in problems))


def _adapter_artifacts(
    repo_root: Path, cfg: dict[str, Any], harnesses: tuple[str, ...] | None = None,
    overlays: dict[str, Any] | None = None,
) -> list[tuple[str, Path, str | None]]:
    """Every adapter `generated_artifacts` entry, path- and content-checked by core (N12, BR-14).

    `overlays` replaces a harness overlay on disk with the one about to be written (already
    validated against `cfg`). Any adapter failure or refused path raises ValueError.
    """
    out: list[tuple[str, Path, str | None]] = []
    names = list(cfg["agents"])
    for harness in harnesses or _harness.HARNESSES:
        overlay = (overlays or {}).get(harness)
        if overlay is None:
            overlay = _harness.load_overlay(repo_root, harness, cfg=cfg)
        artifacts = _adapter_call(repo_root, harness, "generated_artifacts", repo_root, cfg, overlay)
        try:
            items = sorted(artifacts.items(), key=lambda item: str(item[0]))
            checked = [
                (_check_artifact_path(repo_root, harness, Path(rel), names, kind="generated", value=wanted), wanted)
                for rel, wanted in items
            ]
        except Exception as exc:  # noqa: BLE001 - a malformed result fails closed, never a traceback
            raise ValueError(f"harnesses/{harness}/adapter.py: {type(exc).__name__}: {exc}") from exc
        for full, wanted in checked:
            _check_settings_artifact(repo_root, full, wanted)
            out.append((harness, full, wanted))
    return out


def plan_adapter_artifacts(
    repo_root: Path, cfg: dict[str, Any], harnesses: tuple[str, ...] | None = None,
    overlays: dict[str, Any] | None = None,
) -> list[tuple[str, Path, str | None]]:
    """The adapters' committed `generated_artifacts` that differ from disk (FR-14, N12).

    Each path is checked by core (kind `generated`, configured agent names, no symlinks, inside the
    repo; `.claude/settings.json` must be a `str` passing the tracked settings allow-list) before
    anything is compared or written. Any adapter failure or refused path raises ValueError.
    """
    planned: list[tuple[str, Path, str | None]] = []
    root = repo_root.resolve()
    for harness, full, wanted in _adapter_artifacts(repo_root, cfg, harnesses, overlays):
        existing = full.read_text(encoding="utf-8") if full.is_file() else None
        if existing == wanted:
            continue
        optional = full.relative_to(root).parts[0] in _OPTIONAL_ARTIFACT_ROOTS
        if existing is None and optional and not full.parent.is_dir():
            continue  # a harness tree the repo does not carry (e.g. no .claude/) is never created
        planned.append((harness, full, wanted))
    return planned


def stray_generated_agent_files(repo_root: Path, cfg: dict[str, Any]) -> list[str]:
    """Entries of a committed generated-agent directory (`harnesses/<h>/agents/`) whose stem is not a
    configured agent (security M3): a symlink install would ship them. Repo-relative, sorted."""
    names = set(cfg["agents"])
    out: list[str] = []
    for harness in _harness.HARNESSES:
        for pattern in _harness.ARTIFACT_PATTERNS[harness]["generated"]:
            if not (pattern.startswith("harnesses/") and pattern.endswith("/{agent}.md")):
                continue
            rel_dir = pattern[: -len("/{agent}.md")]
            directory = repo_root / rel_dir
            if directory.is_symlink() or not directory.is_dir():
                continue
            out += [f"{rel_dir}/{entry.name}" for entry in directory.iterdir()
                    if not (entry.name.endswith(".md") and entry.name[:-3] in names)]
    return sorted(out)


class RollbackIncomplete(ValueError):
    """A global write failed and some files could not be restored (security N1)."""


def _rel_path(repo_root: Path, path: Path) -> str:
    for root in (repo_root, repo_root.resolve()):
        with contextlib.suppress(ValueError):
            return path.relative_to(root).as_posix()
    return str(path)


def _snapshot(path: Path) -> tuple[bytes, int] | None:
    """(bytes, mode) of a regular file, None if absent; ValueError for anything else."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("not a regular file (symlink or special file)")
    return path.read_bytes(), stat.S_IMODE(st.st_mode)


def _preflight(
    repo_root: Path, targets: set[Path], removals: tuple[Path, ...]
) -> tuple[dict[Path, tuple[bytes, int] | None], list[Path]]:
    """Snapshot every target before anything is written; refuse what tune could not write and
    restore safely (security N1, N2): a symlink or special file, a read-only file (removals only
    need their directory), or a missing, symlinked or read-only nearest directory. Returns the
    snapshots and the directories a write would create, deepest first (removed on rollback)."""
    saved: dict[Path, tuple[bytes, int] | None] = {}
    created: set[Path] = set()
    for path in sorted(targets, key=str):
        rel = _rel_path(repo_root, path)
        try:
            saved[path] = _snapshot(path)
        except ValueError as exc:
            raise ValueError(f"refused to write {rel}: {exc}") from None
        if saved[path] is not None and path not in removals and not os.access(path, os.W_OK):
            raise ValueError(f"refused to write {rel}: the file is not writable")
        parent = path.parent
        while not os.path.lexists(parent):
            created.add(parent)
            parent = parent.parent
        if parent.is_symlink() or not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
            raise ValueError(f"refused to write {rel}: {_rel_path(repo_root, parent)} is not a writable directory")
    return saved, sorted(created, key=lambda d: len(d.parts), reverse=True)


def _restore(repo_root: Path, saved: dict[Path, tuple[bytes, int] | None], created: list[Path]) -> list[str]:
    """Put every snapshot back (temp file + os.replace, original mode), remove the files and
    directories the failed write created; return what could not be restored (security N1)."""
    failed: list[str] = []
    for path, state in saved.items():
        try:
            if state is None:
                if os.path.lexists(path):
                    path.unlink()
            elif _current(path) != state:
                _replace_bytes(path, state[0], state[1])
        except OSError:
            failed.append(_rel_path(repo_root, path))
    for directory in created:
        try:
            if os.path.lexists(directory):
                directory.rmdir()
        except OSError:
            failed.append(_rel_path(repo_root, directory))
    return failed


def _current(path: Path) -> tuple[bytes, int] | None:
    try:
        return _snapshot(path)
    except (ValueError, OSError):
        return None


def _commit_global(
    repo_root: Path, cfg: dict[str, Any], *, cfg_text: str | None = None,
    overlay_write: tuple[Path, str] | None = None, removals: tuple[Path, ...] = (),
    source: Path | None = None,
) -> list[str]:
    """Save a global change only after every write it implies is planned and checked (FR-7, N12).

    The adapters' artifacts are planned against `cfg` (the config about to be saved) and the
    overlay about to be written, so a refused path, a refused `.claude/settings.json` or an
    adapter error raises ValueError before config.json, the overlay, agents/, rules/gates.md or
    any artifact is touched; so does a target tune could not write or restore (`_preflight`).
    Should a write fail after that, every touched file is restored, or RollbackIncomplete names
    the ones that were not. Plain `apply` passes no `cfg_text` (config.json is only read, from
    `source` when `--config` names another file).
    """
    overlays = None
    if overlay_write is not None:
        overlays = {_RUNTIME_HARNESS: _harness._freeze(json.loads(overlay_write[1]))}
    artifacts = _adapter_artifacts(repo_root, cfg, overlays=overlays)
    cfg_path = repo_root / "config" / "config.json"
    targets = {cfg_path, repo_root / "rules" / "gates.md", *removals}
    targets |= {repo_root / "agents" / f"{name}.md" for name in cfg["agents"]}
    targets |= {full for _, full, _ in artifacts}
    if overlay_write is not None:
        targets.add(overlay_write[0])
    if cfg_text is None:
        targets.discard(cfg_path)  # never written: plain apply, or an --exec-policy-only tune
    saved, created = _preflight(repo_root, targets, removals)
    try:
        if cfg_text is not None:
            _atomic_write(cfg_path, cfg_text)
        if overlay_write is not None:
            _atomic_write(*overlay_write)
        for path in removals:
            path.unlink()
        _, changed = apply_config(repo_root, cfg_path=source)
    except Exception as exc:  # noqa: BLE001 - restore, then fail closed without a traceback
        failed = _restore(repo_root, saved, created)
        if failed:
            raise RollbackIncomplete(
                f"{exc}; rollback incomplete: {', '.join(failed)} could not be restored, "
                "restore them by hand (e.g. from version control)") from exc
        raise ValueError(f"{exc} (every change was rolled back)") from exc
    return changed


def _json_text(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2) + "\n"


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
    try:
        changed = _commit_global(repo_root, cfg, cfg_text=_json_text(cfg))
    except Exception as exc:  # noqa: BLE001 - FR-7: exit 1, nothing written, no traceback
        return _commit_error(exc, f"Error: governance mode not changed, nothing written: {exc}")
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
    try:
        changed = _commit_global(repo_root, cfg, cfg_text=_json_text(cfg))
    except Exception as exc:  # noqa: BLE001 - FR-7: exit 1, nothing written, no traceback
        return _commit_error(exc, f"Error: orchestration settings not changed, nothing written: {exc}")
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
    warning: str | None = None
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

    # An --exec-policy-only change leaves config.json untouched (FR-8).
    cfg_text = _json_text(cfg) if cfg != original else None
    try:
        changed = _commit_global(repo_root, cfg, cfg_text=cfg_text, overlay_write=overlay_write)
    except Exception as exc:  # noqa: BLE001 - FR-7: exit 1, nothing written, no traceback
        return _commit_error(exc, f"Error: agent '{args.name}' not tuned, nothing changed: {exc}")
    if warning:
        print(f"Warning: {warning}", file=sys.stderr)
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
        "tools": tools,
        "skills": skills,
        "can_spawn_subagents": args.can_spawn,
        "max_subagents": args.max_subagents,
        "custom_instructions": [],
    }
    error, warning = _harness.check_exec_policy(name, args.exec_policy)  # D10 / BR-11, as tune-agent
    if error:
        return _err(f"Error: agent '{name}' not created: {error}")
    entry = _runtime_entry(args.exec_policy)
    try:
        overlay_write = _prepare_ag_runtime(repo_root, cfg, lambda cur: {**cur, name: entry})
        changed = _commit_global(repo_root, cfg, cfg_text=_json_text(cfg), overlay_write=overlay_write)
    except Exception as exc:  # noqa: BLE001 - FR-7: exit 1, nothing written, no traceback
        return _commit_error(exc, f"Error: agent '{name}' not created, nothing changed: {exc}")
    if warning:
        print(f"Warning: {warning}", file=sys.stderr)
    print(f"Created agent '{name}' and synced {len(changed)} file(s).")
    return 0


# ---------------------------------------------------------------------------
# Antigravity runtime overlay (N-BR7): every configured agent has an
# `agent_runtime.agents.<name>` entry in harnesses/antigravity/overlay.json.
# ---------------------------------------------------------------------------
_RUNTIME_HARNESS = "antigravity"


def _runtime_entry(exec_policy: str) -> dict[str, Any]:
    """The Antigravity overlay runtime entry a new agent gets (D4; today's values, OC-1)."""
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
    """Write `text` to `path` via a same-directory temp file and os.replace, keeping the file mode
    (a new file gets the umask default, never mkstemp's 0600)."""
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    _replace_bytes(path, text.encode("utf-8"), mode)


def _replace_bytes(path: Path, data: bytes, mode: int) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def cmd_apply(repo_root: Path, args: argparse.Namespace) -> int:
    if args.project is not None:
        return _apply_project(repo_root, args)
    cfg_path = Path(args.config).resolve() if args.config else None
    try:
        if args.check or args.dry_run:  # read-only
            in_sync, changed = apply_config(
                repo_root, cfg_path=cfg_path, dry_run=args.dry_run, check=args.check
            )
        else:  # pre-checked and rolled back like every other global write (security N2)
            cfg = load_json(cfg_path or repo_root / "config" / "config.json")
            changed = _commit_global(repo_root, cfg, source=cfg_path)
    except Exception as exc:  # noqa: BLE001 - FR-7: exit 1, nothing written, no traceback
        return _commit_error(exc, f"Error: {exc}. Nothing was written.")
    stray = stray_generated_agent_files(repo_root, load_json(cfg_path or repo_root / "config" / "config.json"))
    if args.check:
        changed += stray
        in_sync = in_sync and not stray
        if not in_sync:
            print(
                "Out of sync with config/config.json: " + ", ".join(changed),
                file=sys.stderr,
            )
            return 1
        print("All agents and rules/gates.md are in sync.")
        return 0
    if stray:
        print("Warning: not a configured agent, left in place (remove it): " + ", ".join(stray), file=sys.stderr)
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


def _core_custom_file(repo_root: Path, name: str) -> list[Path]:
    """agents/<name>.md for reset if it is a regular file directly in agents/; ValueError (reset
    refused before any write, security N2) for a symlink, a special file or a symlinked agents/."""
    rel = f"agents/{name}.md"
    agent_file = _safe_agent_file(repo_root, name)
    if agent_file is not None:
        return [agent_file]
    agents_dir = repo_root / "agents"
    candidate = agents_dir / f"{name}.md"
    if agents_dir.is_symlink():
        raise ValueError(f"refused to remove {rel}: the agents directory is a symlink")
    if candidate.exists() or candidate.is_symlink():
        raise ValueError(f"refused to remove {rel}: not a regular file directly inside agents/ "
                         "(symlink or special file)")
    return []


def _adapter_custom_files(repo_root: Path, name: str) -> list[Path]:
    """Each adapter's `custom_agent_files` for a removed custom agent, all checked before reset writes.

    Every path must pass `_harness.check_artifact_path(kind="custom_agent")` and be a regular file
    (or absent); any refusal or adapter error raises ValueError, so reset changes nothing.
    """
    root = repo_root.resolve()
    out: list[Path] = []
    for harness in _harness.HARNESSES:
        paths = _adapter_call(repo_root, harness, "custom_agent_files", repo_root, name)
        try:
            candidates = [Path(path) for path in paths]
        except TypeError as exc:
            raise ValueError(f"harnesses/{harness}/adapter.py: custom_agent_files: {exc}") from None
        for candidate in candidates:
            try:
                full = _check_artifact_path(repo_root, harness, candidate, {name}, kind="custom_agent")
            except ValueError as exc:
                raise ValueError(f"refused to remove {exc}") from None  # exc starts with the path
            rel = full.relative_to(root).as_posix()
            try:
                mode = full.lstat().st_mode
            except FileNotFoundError:
                continue  # absent (also when its harness tree is absent): nothing to remove
            if not stat.S_ISREG(mode):
                raise ValueError(f"refused to remove {rel}: not a regular file")
            out.append(full)
    return out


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
    warnings: list[str] = []
    new_cfg = defaults
    if args.keep_custom_agents:
        kept = [n for n in custom_names if KEBAB_CASE_RE.match(n)]
        for name in custom_names:
            if name not in kept:
                warnings.append(f"Warning: not keeping custom agent {name!r}: name is not lowercase kebab-case.")
        new_cfg = dict(defaults)
        new_cfg["agents"] = {**defaults["agents"], **{n: current_agents[n] for n in kept}}

    def _runtime(cur: dict[str, Any]) -> dict[str, Any]:
        restored = dict(default_runtime)
        for n in kept:
            entry = cur.get(n)
            if not isinstance(entry, dict):
                warnings.append(f"Warning: kept custom agent {n!r} had no {_RUNTIME_HARNESS} overlay agent_runtime "
                                "entry; restored it with commandExecutionPolicy 'sandbox'.")
                entry = _runtime_entry("sandbox")
            restored[n] = entry
        return restored

    removals: list[Path] = []
    try:
        default_runtime = _default_runtime_agents(repo_root)
        overlay_write = _prepare_ag_runtime(repo_root, new_cfg, _runtime)
        if not args.keep_custom_agents:
            for name in custom_names:
                if not KEBAB_CASE_RE.match(name):
                    warnings.append(f"Warning: skipped custom agent {name!r}: name is not lowercase kebab-case.")
                    continue
                # agents/<name>.md (core source) plus every adapter's generated custom-agent files.
                removals += _core_custom_file(repo_root, name)
                removals += _adapter_custom_files(repo_root, name)
        cfg_text = _json_text(new_cfg) if args.keep_custom_agents else defaults_path.read_text(encoding="utf-8")
        changed = _commit_global(repo_root, new_cfg, cfg_text=cfg_text, overlay_write=overlay_write,
                                 removals=tuple(removals))
    except Exception as exc:  # noqa: BLE001 - FR-7: exit 1, nothing written or deleted, no traceback
        return _commit_error(exc, f"Error: reset refused, nothing changed: {exc}")

    root = repo_root.resolve()
    for path in removals:
        print(f"Removed custom agent file {path.resolve().relative_to(root).as_posix()} (not in defaults).")
    if args.keep_custom_agents:
        known_skills = discover_skills(repo_root)
        for name in kept:
            print(f"Kept custom agent '{name}' (config entry carried over).")
            spec = current_agents[name]
            skills = spec.get("skills", []) if isinstance(spec, dict) else []
            for skill in skills if isinstance(skills, list) else []:
                if skill not in known_skills:
                    warnings.append(f"Warning: kept custom agent {name!r} references skill {skill!r}, "
                                    "which no longer exists under skills/.")
        summary = f"Reset config to defaults (kept {len(kept)} custom agent(s))."
    else:
        summary = "Reset config to defaults."
    if stray:
        warnings.append("Warning: agent files not registered in config were left untouched: "
                        + ", ".join(f"agents/{n}" for n in stray))
    for warning in warnings:
        print(warning, file=sys.stderr)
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


def _commit_error(exc: Exception, message: str) -> int:
    """`message` (it says nothing changed) unless the rollback was incomplete (security N1)."""
    return _err(f"Error: {exc}" if isinstance(exc, RollbackIncomplete) else message)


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
