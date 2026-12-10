#!/usr/bin/env python3
"""Cross-tool installer and exporter for AI-DLC Agent Skills."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _frontmatter import (
    CODEX_END_MARKER,
    CODEX_START_MARKER,
    dump_frontmatter,
    parse_frontmatter,
    remove_managed_block,
    replace_managed_block,
)

PLUGIN_NAME = "agent-skills"
# Claude Code-only files (".claude", "CLAUDE.md") never ship inside the Antigravity plugin copy.
PLUGIN_IGNORED_ENTRIES = {".git", "__pycache__", ".aidlc", "tests", ".pytest_cache", ".claude", "CLAUDE.md"}

# ---------------------------------------------------------------------------
# Per-harness tool & model handling
# ---------------------------------------------------------------------------
# Agents and skills use canonical tool names
# (`read_file`, `invoke_subagent`, `send_message`, ...). Each exported harness
# gets (a) a translated tool allowlist where the harness supports one, and
# (b) a "Harness Tool Mapping" section appended to the exported agent body so
# the prose stays actionable. An empty list means the harness has no native
# equivalent; the note explains how the flow is carried out instead.
HARNESS_LABELS: dict[str, str] = {
    "claude-code": "Claude Code",
    "cursor": "Cursor",
    "codex": "Codex",
}

HARNESS_TOOL_MAPS: dict[str, dict[str, tuple[list[str], str]]] = {
    "claude-code": {
        "read_file": (["Read", "Glob", "Grep"], ""),
        "edit_file": (["Edit"], ""),
        "write_file": (["Write"], ""),
        "run_command": (["Bash"], ""),
        "manage_task": (["Bash"], "background or long-running commands"),
        "search_web": (["WebSearch"], ""),
        "ask_question": (["AskUserQuestion"], ""),
        "define_subagent": (
            ["Agent"],
            "main session only: general-purpose agent with a bespoke role prompt. As a subagent you "
            "cannot spawn: return `READY`/`BLOCKED` asking the parent to spawn the helper",
        ),
        "invoke_subagent": (
            ["Agent"],
            "main session only: installed role as `subagent_type`. As a subagent you cannot spawn: "
            "return `READY`/`BLOCKED` asking the parent to spawn it",
        ),
        "send_message": (
            [],
            "return the Handoff Envelope as your final response; the parent session relays it "
            "(subagents cannot message peers directly)",
        ),
        "manage_subagents": ([], "the parent session stops stalled agents"),
        "run_workflow": ([], "not available; the parent runs the same phases with `Agent` calls"),
        "schedule": ([], "not available inside a subagent"),
    },
    "cursor": {
        "read_file": (["file read / codebase search"], ""),
        "edit_file": (["file edit"], ""),
        "write_file": (["file create"], ""),
        "run_command": (["terminal"], ""),
        "manage_task": (["terminal"], ""),
        "search_web": (["web search"], ""),
        "ask_question": (["ask the user in chat"], ""),
        "define_subagent": ([], "delegate to a Cursor subagent if available, else run the role inline"),
        "invoke_subagent": ([], "delegate to a Cursor subagent if available, else run the role inline"),
        "send_message": ([], "write the Handoff Envelope in your response"),
        "manage_subagents": ([], "not available"),
        "run_workflow": ([], "not available; run the phases sequentially"),
        "schedule": ([], "not available"),
    },
    "codex": {
        "read_file": (["shell (cat, rg)"], ""),
        "edit_file": (["apply_patch"], ""),
        "write_file": (["apply_patch"], ""),
        "run_command": (["shell"], ""),
        "manage_task": (["shell"], ""),
        "search_web": (["web_search (if enabled)"], ""),
        "ask_question": (["ask the user in chat"], ""),
        "define_subagent": ([], "not available; play the role inline, one role at a time"),
        "invoke_subagent": ([], "not available; play the role inline, one role at a time"),
        "send_message": ([], "write the Handoff Envelope in your response"),
        "manage_subagents": ([], "not available"),
        "run_workflow": ([], "not available; run the phases sequentially"),
        "schedule": ([], "not available"),
    },
}

# Backwards-compatible alias: the Claude Code tool allowlist translation.
CLAUDE_TOOL_MAP: dict[str, list[str]] = {
    tool: names for tool, (names, _) in HARNESS_TOOL_MAPS["claude-code"].items() if names
}

# Antigravity model tiers -> Claude Code agent `model` values.
CLAUDE_MODEL_MAP: dict[str, str] = {
    "inherit": "inherit",
    "flash_lite": "haiku",
    "flash": "haiku",
    "pro": "opus",
}

CLAUDE_HOOK_MARKER = "scripts/hooks/gate_guard.py"
CLAUDE_HOOK_FILE_MATCHER = "Edit|Write|MultiEdit|NotebookEdit"
INSTALL_COMPONENTS = ("skills", "agents", "rules", "hooks")
DEFAULT_COMPONENTS = frozenset({"skills", "agents", "rules"})


def is_self_install(
    repo_root: Path, project: Path | None, scope: str, target_dir: Path | None
) -> bool:
    """True for a project-scope install into this repository itself (no explicit target dir)."""
    return (
        scope == "project"
        and target_dir is None
        and project is not None
        and project.resolve() == repo_root.resolve()
    )


def render_home_note(repo_root: Path) -> str:
    """Section telling agents where AI-DLC lives when it is used from another project."""
    root = repo_root.resolve()
    return (
        "## AI-DLC Home\n\n"
        f"AI-DLC is installed from `{root}`. Paths in AI-DLC rules, roles and skills such as "
        "`scripts/state.py`, `config/config.json`, `rules/gates.md`, `skills/<name>/SKILL.md`, "
        "`agents/<role>.md` and `workflows/pipeline.py` are relative to that directory, not to the "
        "project you are working in. Run the CLIs by absolute path and point `--project` at the "
        f"current project, e.g. `python3 {root}/scripts/state.py volume --project <current project>`.\n\n"
        "Check the project's volume before starting AI-DLC work: level 0 means AI-DLC is off for "
        "that project; levels 1-4 set its gate mode, default depth and subagent caps.\n"
    )


def render_harness_tool_notes(harness: str, tools: list[Any]) -> str:
    """Render a Markdown section mapping an agent's Antigravity tools to `harness`."""
    tool_map = HARNESS_TOOL_MAPS[harness]
    label = HARNESS_LABELS[harness]
    lines = [
        f"## Harness Tool Mapping ({label})",
        "",
        f"This role uses canonical flow tool names. In {label} use:",
        "",
        "| Flow tool | Use in " + label + " | Notes |",
        "| :--- | :--- | :--- |",
    ]
    for tool in tools:
        names, note = tool_map.get(str(tool), ([], "no mapping; ask the parent session"))
        target = ", ".join(f"`{n}`" for n in names) if names else "_none_"
        lines.append(f"| `{tool}` | {target} | {note} |")
    return "\n".join(lines) + "\n"


def _copy_filtered_tree(src: Path, dst: Path) -> None:
    if dst.is_symlink() or dst.is_file():
        dst.unlink()
    elif dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(
        src,
        dst,
        ignore=shutil.ignore_patterns(*PLUGIN_IGNORED_ENTRIES, "*.pyc"),
    )


def _install_dir_entry(
    src: Path, dst: Path, method: str, dry_run: bool, force: bool
) -> str:
    if dry_run:
        return f"[dry-run] {method} {src} -> {dst}"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() or dst.exists():
        if not force:
            # Always safe to replace an existing install of our own directory
            if dst.is_symlink() or dst.is_file():
                dst.unlink()
            else:
                shutil.rmtree(dst)
        else:
            if dst.is_symlink() or dst.is_file():
                dst.unlink()
            else:
                shutil.rmtree(dst)
    if method == "symlink":
        os.symlink(src, dst)
    else:
        if (src / "plugin.json").is_file():
            _copy_filtered_tree(src, dst)
        else:
            shutil.copytree(
                src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
            )
    return f"{method}: {dst}"


def _remove_path(path: Path, dry_run: bool) -> str | None:
    if not (path.exists() or path.is_symlink()):
        return None
    if dry_run:
        return f"[dry-run] remove {path}"
    if path.is_symlink() or path.is_file():
        path.unlink()
    else:
        shutil.rmtree(path)
    return f"removed: {path}"


def _iter_skills(repo_root: Path) -> list[Path]:
    skills_dir = repo_root / "skills"
    if not skills_dir.is_dir():
        return []
    return sorted(
        p for p in skills_dir.iterdir() if p.is_dir() and (p / "SKILL.md").is_file()
    )


def _iter_enabled_agents(repo_root: Path) -> list[tuple[Path, dict[str, Any], str]]:
    agents_dir = repo_root / "agents"
    if not agents_dir.is_dir():
        return []
    out: list[tuple[Path, dict[str, Any], str]] = []
    for agent_file in sorted(agents_dir.glob("*.md")):
        fm, body = parse_frontmatter(agent_file.read_text(encoding="utf-8"))
        if not fm:
            continue
        if fm.get("mainAgent") is False and fm.get("subagent") is False:
            continue
        out.append((agent_file, fm, body))
    return out


def install_antigravity(
    repo_root: Path,
    scope: str,
    project: Path | None,
    target_dir: Path | None,
    method: str,
    dry_run: bool,
    uninstall: bool,
    force: bool,
    components: frozenset[str] | None = None,
) -> list[str]:
    if target_dir is not None:
        base = target_dir
    elif scope == "user":
        base = Path.home() / ".gemini" / "config" / "plugins"
    else:
        if project is None:
            raise ValueError("--project is required for project scope.")
        base = project / ".agents" / "plugins"

    plugin_dst = base / PLUGIN_NAME
    if uninstall:
        res = _remove_path(plugin_dst, dry_run)
        return [res] if res else [f"not installed: {plugin_dst}"]

    msg = _install_dir_entry(repo_root, plugin_dst, method, dry_run, force)
    return [
        msg,
        f"Antigravity link: [AI-DLC Agent Skills](customization://{PLUGIN_NAME})",
    ]


def _translate_claude_tools(tools: list[Any]) -> list[str]:
    mapped: list[str] = []
    for t in tools:
        for ct in CLAUDE_TOOL_MAP.get(str(t), []):
            if ct not in mapped:
                mapped.append(ct)
    return sorted(mapped)


def render_claude_agent(
    agent_file: Path, fm: dict[str, Any], body: str, home: Path | None = None
) -> str:
    """Translate one `agents/<name>.md` into a Claude Code agent definition.

    `home` (the repo root) appends an AI-DLC Home section for installs used outside this repo.
    """
    claude_fm: dict[str, Any] = {
        "name": fm.get("name", agent_file.stem),
        "description": fm.get("description", ""),
        "tools": _translate_claude_tools(fm.get("tools", [])),
    }
    model = CLAUDE_MODEL_MAP.get(str(fm.get("model", "inherit")), "inherit")
    if model != "inherit":
        claude_fm["model"] = model
    notes = render_harness_tool_notes("claude-code", list(fm.get("tools", [])))
    home_note = f"\n{render_home_note(home)}" if home is not None else ""
    return f"{dump_frontmatter(claude_fm)}\n{body.strip()}\n\n{notes}{home_note}"


def render_claude_agents(repo_root: Path, home: Path | None = None) -> dict[str, str]:
    """Rendered Claude Code agent files keyed by file name, for enabled agents only."""
    return {
        agent_file.name: render_claude_agent(agent_file, fm, body, home)
        for agent_file, fm, body in _iter_enabled_agents(repo_root)
    }


def _claude_hook_entries(command: str) -> dict[str, list[dict[str, Any]]]:
    hook = {"type": "command", "command": command, "timeout": 10}
    return {
        "SessionStart": [{"hooks": [dict(hook)]}],
        "PreToolUse": [{"matcher": CLAUDE_HOOK_FILE_MATCHER, "hooks": [dict(hook)]}],
    }


def _strip_aidlc_hooks(hooks: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            cleaned[event] = groups
            continue
        kept_groups = []
        for group in groups:
            if not isinstance(group, dict):
                kept_groups.append(group)
                continue
            original = group.get("hooks")
            if not isinstance(original, list):
                kept_groups.append(group)
                continue
            inner = [
                h
                for h in original
                if not (isinstance(h, dict) and CLAUDE_HOOK_MARKER in str(h.get("command", "")))
            ]
            # Drop a group only when we emptied it; keep groups the user left empty.
            if inner or not original:
                kept_groups.append({**group, "hooks": inner})
        if kept_groups:
            cleaned[event] = kept_groups
    return cleaned


def merge_claude_hooks(settings: dict[str, Any], command: str | None) -> dict[str, Any]:
    """Return `settings` with AI-DLC gate_guard hooks replaced (or removed when command is None).

    Hooks that do not invoke `gate_guard.py` are preserved untouched.
    """
    out = dict(settings)
    hooks = _strip_aidlc_hooks(dict(out.get("hooks", {}) or {}))
    if command is not None:
        for event, groups in _claude_hook_entries(command).items():
            hooks[event] = list(hooks.get(event) or []) + groups
    if hooks:
        out["hooks"] = hooks
    else:
        out.pop("hooks", None)
    return out


def claude_hook_command(
    repo_root: Path,
    project: Path | None,
    scope: str = "project",
    target_dir: Path | None = None,
) -> str:
    """Hook command for Claude Code settings.

    Uses `$CLAUDE_PROJECT_DIR` only for a project-scope install into this repository itself
    (no `--target-dir`), so the committed settings stay portable. Every other install
    (user scope, other projects, explicit target dirs) gets the absolute script path, which
    resolves in any project.
    """
    if is_self_install(repo_root, project, scope, target_dir):
        return f'python3 "$CLAUDE_PROJECT_DIR"/{CLAUDE_HOOK_MARKER}'
    command = f'python3 "{(repo_root / CLAUDE_HOOK_MARKER).resolve()}"'
    # The user-level copy stays silent in projects that already run their own gate_guard.
    return f"{command} --user-scope" if scope == "user" else command


def _load_claude_settings(path: Path) -> dict[str, Any] | None:
    """Parse `settings.json`; None if absent. Raises ValueError if unusable (nothing is written)."""
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON ({exc}); fix it before installing hooks.")
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} must contain a JSON object; fix it before installing hooks.")
    hooks = loaded.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        raise ValueError(f"{path}: 'hooks' must be an object; fix it before installing hooks.")
    for event, groups in (hooks or {}).items():
        if groups is not None and not isinstance(groups, list):
            raise ValueError(
                f"{path}: 'hooks.{event}' must be a list; fix it before installing hooks."
            )
    return loaded


def _write_claude_settings(path: Path, command: str | None, dry_run: bool) -> str | None:
    loaded = _load_claude_settings(path)
    if loaded is None and command is None:
        return None
    existing: dict[str, Any] = loaded or {}
    updated = merge_claude_hooks(existing, command)
    if updated == existing:
        return None
    if dry_run:
        return f"[dry-run] {'install' if command else 'remove'} gate_guard hooks in {path}"
    if not updated and command is None:
        path.unlink()
        return f"removed empty: {path}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
    return f"{'installed' if command else 'removed'} gate_guard hooks: {path}"


def install_claude_code(
    repo_root: Path,
    scope: str,
    project: Path | None,
    target_dir: Path | None,
    method: str,
    dry_run: bool,
    uninstall: bool,
    force: bool,
    components: frozenset[str] | None = None,
) -> list[str]:
    """Export to Claude Code.

    Components: `skills`, `agents`, `rules` (default) and opt-in `hooks`, which merges
    the gate_guard SessionStart/PreToolUse hooks into `<base>/settings.json`.
    """
    if target_dir is not None:
        base = target_dir
    elif scope == "user":
        base = Path.home() / ".claude"
    else:
        if project is None:
            raise ValueError("--project is required for project scope.")
        base = project / ".claude"

    comps = DEFAULT_COMPONENTS if components is None else components
    settings_path = base / "settings.json"
    if "hooks" in comps:
        # Fail before writing anything else, so a bad settings.json never leaves a partial install.
        _load_claude_settings(settings_path)
    logs: list[str] = []
    skills = _iter_skills(repo_root)
    agents = _iter_enabled_agents(repo_root)
    rule_dst = base / "rules" / "aidlc.md"

    if uninstall:
        if "skills" in comps:
            for s in skills:
                res = _remove_path(base / "skills" / s.name, dry_run)
                if res:
                    logs.append(res)
        if "agents" in comps:
            for agent_file, _, _ in agents:
                res = _remove_path(base / "agents" / agent_file.name, dry_run)
                if res:
                    logs.append(res)
        if "rules" in comps:
            res = _remove_path(rule_dst, dry_run)
            if res:
                logs.append(res)
        if "hooks" in comps:
            res = _write_claude_settings(settings_path, None, dry_run)
            if res:
                logs.append(res)
        return logs or [f"nothing to uninstall in {base}"]

    if "skills" in comps:
        for s in skills:
            logs.append(_install_dir_entry(s, base / "skills" / s.name, method, dry_run, force))

    home = None if is_self_install(repo_root, project, scope, target_dir) else repo_root
    if "agents" in comps:
        for name, content in render_claude_agents(repo_root, home).items():
            dst = base / "agents" / name
            if dry_run:
                logs.append(f"[dry-run] write {dst}")
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(content, encoding="utf-8")
                logs.append(f"wrote: {dst}")

    if "rules" in comps:
        agents_rule = (repo_root / "rules" / "AGENTS.md").read_text(encoding="utf-8")
        _, gates_body = parse_frontmatter(
            (repo_root / "rules" / "gates.md").read_text(encoding="utf-8")
        )
        combined_rule = f"{agents_rule.rstrip()}\n\n---\n\n{gates_body.lstrip()}"
        if home is not None:
            combined_rule = f"{combined_rule.rstrip()}\n\n---\n\n{render_home_note(home)}"
        if dry_run:
            logs.append(f"[dry-run] write {rule_dst}")
        else:
            rule_dst.parent.mkdir(parents=True, exist_ok=True)
            rule_dst.write_text(combined_rule, encoding="utf-8")
            logs.append(f"wrote: {rule_dst}")

    if "hooks" in comps:
        res = _write_claude_settings(
            settings_path, claude_hook_command(repo_root, project, scope, target_dir), dry_run
        )
        logs.append(res or f"gate_guard hooks already up to date: {settings_path}")

    return logs


def install_cursor(
    repo_root: Path,
    scope: str,
    project: Path | None,
    target_dir: Path | None,
    method: str,
    dry_run: bool,
    uninstall: bool,
    force: bool,
    components: frozenset[str] | None = None,
) -> list[str]:
    if target_dir is not None:
        base = target_dir
    elif project is not None:
        base = project / ".cursor"
    else:
        raise ValueError("Cursor installation requires --project or --target-dir.")

    logs: list[str] = []
    skills = _iter_skills(repo_root)
    agents = _iter_enabled_agents(repo_root)
    core_mdc = base / "rules" / "core.mdc"
    gates_mdc = base / "rules" / "gates.mdc"

    if uninstall:
        for s in skills:
            res = _remove_path(base / "skills" / s.name, dry_run)
            if res:
                logs.append(res)
        for agent_file, _, _ in agents:
            res = _remove_path(base / "agents" / agent_file.name, dry_run)
            if res:
                logs.append(res)
        for p in (core_mdc, gates_mdc):
            res = _remove_path(p, dry_run)
            if res:
                logs.append(res)
        return logs or [f"nothing to uninstall in {base}"]

    for s in skills:
        logs.append(_install_dir_entry(s, base / "skills" / s.name, method, dry_run, force))

    cursor_home = None if is_self_install(repo_root, project, "project", target_dir) else repo_root
    core_body = (repo_root / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    if cursor_home is not None:
        core_body = f"{core_body.rstrip()}\n\n{render_home_note(cursor_home)}"
    core_content = (
        f"{dump_frontmatter({'description': 'AI-DLC Agent Skills core guidelines', 'alwaysApply': True})}\n"
        f"{core_body.lstrip()}"
    )
    gates_fm, gates_body = parse_frontmatter(
        (repo_root / "rules" / "gates.md").read_text(encoding="utf-8")
    )
    gates_content = (
        f"{dump_frontmatter({'description': (gates_fm or {}).get('description', 'AI-DLC governance gates'), 'alwaysApply': False})}\n"
        f"{gates_body.lstrip()}"
    )
    for dst, text in ((core_mdc, core_content), (gates_mdc, gates_content)):
        if dry_run:
            logs.append(f"[dry-run] write {dst}")
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(text, encoding="utf-8")
            logs.append(f"wrote: {dst}")

    for agent_file, fm, body in agents:
        cursor_fm = {
            "name": fm.get("name", agent_file.stem),
            "description": fm.get("description", ""),
        }
        dst = base / "agents" / agent_file.name
        notes = render_harness_tool_notes("cursor", list(fm.get("tools", [])))
        home_note = f"\n{render_home_note(cursor_home)}" if cursor_home is not None else ""
        content = f"{dump_frontmatter(cursor_fm)}\n{body.strip()}\n\n{notes}{home_note}"
        if dry_run:
            logs.append(f"[dry-run] write {dst}")
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")
            logs.append(f"wrote: {dst}")

    return logs


def install_codex(
    repo_root: Path,
    scope: str,
    project: Path | None,
    target_dir: Path | None,
    method: str,
    dry_run: bool,
    uninstall: bool,
    force: bool,
    components: frozenset[str] | None = None,
) -> list[str]:
    if target_dir is not None:
        base = target_dir
    elif scope == "user":
        base = Path.home() / ".codex"
    else:
        if project is None:
            raise ValueError("--project is required for project scope.")
        base = project / ".codex"

    logs: list[str] = []
    skills = _iter_skills(repo_root)
    agents_md = base / "AGENTS.md"

    if uninstall:
        for s in skills:
            res = _remove_path(base / "skills" / s.name, dry_run)
            if res:
                logs.append(res)
        if agents_md.is_file():
            old = agents_md.read_text(encoding="utf-8")
            cleaned = remove_managed_block(old, CODEX_START_MARKER, CODEX_END_MARKER)
            if cleaned != old:
                if dry_run:
                    logs.append(f"[dry-run] strip managed block in {agents_md}")
                elif cleaned.strip():
                    agents_md.write_text(cleaned, encoding="utf-8")
                    logs.append(f"updated (removed AIDLC block): {agents_md}")
                else:
                    agents_md.unlink()
                    logs.append(f"removed empty: {agents_md}")
        return logs or [f"nothing to uninstall in {base}"]

    for s in skills:
        logs.append(_install_dir_entry(s, base / "skills" / s.name, method, dry_run, force))

    core_rules = (repo_root / "rules" / "AGENTS.md").read_text(encoding="utf-8").strip()
    _, gates_body = parse_frontmatter(
        (repo_root / "rules" / "gates.md").read_text(encoding="utf-8")
    )
    all_tools = sorted({str(t) for _, fm, _ in _iter_enabled_agents(repo_root) for t in fm.get("tools", [])})
    codex_notes = render_harness_tool_notes("codex", all_tools).strip()
    managed_inner = f"{core_rules}\n\n{gates_body.strip()}\n\n{codex_notes}"
    if not is_self_install(repo_root, project, scope, target_dir):
        managed_inner = f"{managed_inner}\n\n{render_home_note(repo_root).strip()}"
    existing = agents_md.read_text(encoding="utf-8") if agents_md.is_file() else ""
    updated = replace_managed_block(
        existing, CODEX_START_MARKER, CODEX_END_MARKER, managed_inner
    )
    if dry_run:
        logs.append(f"[dry-run] upsert managed block in {agents_md}")
    else:
        agents_md.parent.mkdir(parents=True, exist_ok=True)
        agents_md.write_text(updated, encoding="utf-8")
        logs.append(f"updated: {agents_md}")

    return logs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Install or export AI-DLC Agent Skills across coding agent platforms."
    )
    parser.add_argument(
        "target",
        choices=["antigravity", "claude-code", "cursor", "codex", "all"],
    )
    parser.add_argument(
        "--scope",
        choices=["user", "project"],
        default=None,
        help="Install scope. Default: 'project' when --project is given, otherwise 'user'.",
    )
    parser.add_argument("--project", help="Target project directory (for project scope / cursor).")
    parser.add_argument(
        "--target-dir",
        help="Explicit destination root override (primarily for isolated installs/tests).",
    )
    parser.add_argument("--method", choices=["symlink", "copy"], default="copy")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument(
        "--only",
        help=(
            "claude-code only: comma-separated components to install/uninstall "
            f"({', '.join(INSTALL_COMPONENTS)}). Default: skills,agents,rules."
        ),
    )
    parser.add_argument(
        "--with-hooks",
        action="store_true",
        help="claude-code only: also merge the gate_guard hooks into <base>/settings.json.",
    )
    parser.add_argument(
        "--repo-root",
        default=str(SCRIPT_DIR.parent),
        help="Path to the agent-skills repository root.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    project = Path(args.project).resolve() if args.project else None
    # Passing --project means "install into that project" unless --scope user is explicit,
    # so a project-targeted install can never silently land in the user's home config.
    if args.scope is None:
        args.scope = "project" if project is not None else "user"
    target_dir = Path(args.target_dir).resolve() if args.target_dir else None

    targets = (
        ["antigravity", "claude-code", "cursor", "codex"]
        if args.target == "all"
        else [args.target]
    )
    if args.target == "all" and target_dir is not None:
        print("Error: --target-dir cannot be combined with 'all'.", file=sys.stderr)
        return 1

    components: frozenset[str] | None = None
    if args.only:
        requested = {c.strip() for c in args.only.split(",") if c.strip()}
        unknown = requested - set(INSTALL_COMPONENTS)
        if unknown:
            print(f"Error: unknown --only component(s): {', '.join(sorted(unknown))}.", file=sys.stderr)
            return 1
        components = frozenset(requested)
    if args.with_hooks:
        components = (components or DEFAULT_COMPONENTS) | {"hooks"}
    if components is not None and args.target != "claude-code":
        print("Error: --only/--with-hooks are only supported for the claude-code target.", file=sys.stderr)
        return 1

    dispatch = {
        "antigravity": install_antigravity,
        "claude-code": install_claude_code,
        "cursor": install_cursor,
        "codex": install_codex,
    }

    for t in targets:
        if t == "cursor" and project is None and target_dir is None:
            print(
                "Error: cursor target requires --project PATH (or --target-dir PATH).",
                file=sys.stderr,
            )
            return 1
        try:
            logs = dispatch[t](
                repo_root=repo_root,
                scope=args.scope,
                project=project,
                target_dir=target_dir,
                method=args.method,
                dry_run=args.dry_run,
                uninstall=args.uninstall,
                force=args.force,
                components=components,
            )
        except ValueError as exc:
            print(f"Error ({t}): {exc}", file=sys.stderr)
            return 1
        print(f"[{t}]")
        for line in logs:
            print(f"  {line}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
