#!/usr/bin/env python3
"""Cross-tool installer and exporter for AI-DLC Agent Skills."""

from __future__ import annotations

import argparse
import hashlib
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


def _load_claude_settings(
    path: Path, purpose: str = "installing hooks", check_permissions: bool = False
) -> dict[str, Any] | None:
    """Parse `settings.json`; None if absent. Raises ValueError if unusable (nothing is written).

    `check_permissions` also validates `permissions` (object) and `permissions.deny` (list),
    which the project deny rules merge into.
    """
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON ({exc}); fix it before {purpose}.")
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} must contain a JSON object; fix it before {purpose}.")
    hooks = loaded.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        raise ValueError(f"{path}: 'hooks' must be an object; fix it before {purpose}.")
    for event, groups in (hooks or {}).items():
        if groups is not None and not isinstance(groups, list):
            raise ValueError(
                f"{path}: 'hooks.{event}' must be a list; fix it before {purpose}."
            )
    if check_permissions:
        perms = loaded.get("permissions")
        if perms is not None and not isinstance(perms, dict):
            raise ValueError(f"{path}: 'permissions' must be an object; fix it before {purpose}.")
        deny = (perms or {}).get("deny")
        if deny is not None and not isinstance(deny, list):
            raise ValueError(f"{path}: 'permissions.deny' must be a list; fix it before {purpose}.")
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


# ---------------------------------------------------------------------------
# Project-aware Claude Code install (per-project tuning, `--skills`, deny rules)
# ---------------------------------------------------------------------------
# Only project-scope claude-code installs with a project dir read `<project>/.aidlc/tuning.json`.
# Without tuning, `--skills` or a manifest from an earlier tuned install, the plain install
# path below runs unchanged (BR-1).
MANIFEST_FILE = "aidlc-managed.json"
MANIFEST_VERSION = 1
SKILLS_SOURCES = ("cli", "tuning", "all")
SETTINGS_PURPOSE = "installing AI-DLC project settings"
SYNCED_HEADING = "## Active Tuning Profile (Synced from `config/config.json`)"
TUNED_HEADING = (
    "## Active Tuning Profile (Synced from `config/config.json` + `<project>/.aidlc/tuning.json`)"
)
_DENY_COMPONENT = {"Agent(": "agents", "Skill(": "skills"}
SELF_INSTALL_NOTE = (
    "note: project tuning is not applied to the AI-DLC home itself; tune it with tune.py (global)"
)
COMPONENT_DIRS = ("skills", "agents", "rules")


def _deny_component(entry: str) -> str | None:
    for prefix, comp in _DENY_COMPONENT.items():
        if entry.startswith(prefix):
            return comp
    return None


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _load_manifest(base: Path) -> dict[str, Any] | None:
    """Read `<base>/aidlc-managed.json`; None if absent. ValueError if malformed (nothing written)."""
    path = base / MANIFEST_FILE
    if not _present(path):
        return None
    if not path.is_file():
        raise ValueError(f"{path} is not a regular file; fix or delete it before installing.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"{path} could not be read ({exc}); fix or delete it before installing.")
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON ({exc}); fix or delete it before installing.")
    problems: list[str] = []
    if not isinstance(data, dict):
        problems.append("must contain a JSON object")
    else:
        for key in ("components", "skills", "agents", "deny"):
            if key in data and not _is_str_list(data[key]):
                problems.append(f"'{key}' must be a list of strings")
        components = data.get("components") if _is_str_list(data.get("components")) else []
        unknown = set(components) - set(INSTALL_COMPONENTS)
        if unknown:
            problems.append(f"unknown component(s): {', '.join(sorted(unknown))}")
        if data.get("skills_source", "all") not in SKILLS_SOURCES:
            problems.append(f"'skills_source' must be one of: {', '.join(SKILLS_SOURCES)}")
        if data.get("method", "copy") not in ("copy", "symlink"):
            problems.append("'method' must be copy or symlink")
    if problems:
        raise ValueError(f"{path}: {'; '.join(problems)}; fix or delete it before installing.")
    return data


def merge_claude_deny(
    settings: dict[str, Any], remove: list[str], desired: list[str]
) -> tuple[dict[str, Any], list[str]]:
    """Return (settings with managed deny entries replaced, entries actually added).

    Removes one occurrence of each previously managed entry in `remove`, then appends each
    `desired` entry not already present (a matching user-written entry stays the user's and
    is not reported as added). Other keys and user entries are untouched; `permissions` /
    `permissions.deny` are dropped only when this call emptied them.
    """
    out = dict(settings)
    had_perms = isinstance(out.get("permissions"), dict)
    perms = dict(out["permissions"]) if had_perms else {}
    original = perms.get("deny")
    deny = list(original or [])
    for entry in remove:
        if entry in deny:
            deny.remove(entry)
    added = [entry for entry in desired if entry not in deny]
    deny.extend(added)
    if deny:
        perms["deny"] = deny
    elif original:
        perms.pop("deny", None)
    if perms:
        out["permissions"] = perms
    elif had_perms and settings["permissions"]:
        out.pop("permissions", None)
    return out, added


def _render_project_tuning_section(tuning: dict[str, Any]) -> str:
    """`## Project Tuning` section appended to the project rule when tuning is present."""
    from _tuning import describe_tuning, overridden_fields

    lines = [
        "## Project Tuning",
        "",
        f"{describe_tuning(tuning)}.",
        "",
        "Source: `<project>/.aidlc/tuning.json`. These overrides replace the global settings above "
        "for this project only; locked verification settings stay global.",
        "",
        "Overridden fields:",
        "",
    ]
    fields = overridden_fields(tuning)
    for section in sorted(fields):
        names = ", ".join(f"`{name}`" for name in sorted(fields[section]))
        lines.append(f"- `{section}`: {names}" if names else f"- `{section}`: _(empty)_")
    if not fields:
        lines.append("- _(none)_")
    return "\n".join(lines) + "\n"


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
    except ValueError:
        return False
    return True


def _present(path: Path) -> bool:
    """Anything (even a broken symlink) at `path`; ValueError (TuningError) if it cannot be checked."""
    from _tuning import path_present

    return path_present(path)


def _guard(path: Path, base: Path, follow: bool) -> None:
    """NFR-2: raise ValueError unless `path` stays inside the resolved `base`.

    `follow=True` (file writes) resolves `path` itself, so a symlinked file pointing outside is
    refused; `follow=False` (directory installs and removals, which unlink a symlink instead of
    following it) only resolves the parent.
    """
    target = path if follow else path.parent
    if not _within(target, base):
        raise ValueError(
            f"refusing to write or remove {path}: {target} is a symlink (or path) outside {base}."
        )


def _check_project_base(project: Path, base: Path) -> None:
    """No `--target-dir`: `<project>/.claude` must be a real directory inside the project."""
    if base.is_symlink() or not _within(base, project.resolve()):
        raise ValueError(
            f"refusing to install into {base}: it is a symlink or resolves outside {project}. "
            "Use a real .claude directory (or an explicit --target-dir)."
        )


def _check_component_dirs(base: Path) -> None:
    """`<base>/skills|agents|rules` must not be symlinks resolving outside the resolved `base`."""
    for name in COMPONENT_DIRS:
        path = base / name
        if path.is_symlink() and not _within(path, base):
            raise ValueError(f"refusing to install: {path} is a symlink outside {base}.")


def _trusted_deny(repo_root: Path) -> set[str]:
    """Manifest deny entries we may remove: exactly `Agent(<repo agent>)` / `Skill(<repo skill>)`."""
    agents = {p.stem for p in (repo_root / "agents").glob("*.md")}
    return {f"Agent({a})" for a in agents} | {f"Skill({p.name})" for p in _iter_skills(repo_root)}


def _copy_ignore(src: Path) -> Any:
    """The ignore filter `_install_dir_entry` uses when it copies `src`."""
    if (src / "plugin.json").is_file():
        return shutil.ignore_patterns(*PLUGIN_IGNORED_ENTRIES, "*.pyc")
    return shutil.ignore_patterns("__pycache__", "*.pyc")


def _tree_hashes(root: Path, ignore: Any) -> dict[str, str]:
    """Relative path -> sha256 of every file under `root` (not following directory symlinks)."""
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        ignored = ignore(dirpath, dirnames + filenames)
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        for name in filenames:
            if name in ignored:
                continue
            path = Path(dirpath) / name
            out[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _skill_drift(src: Path, dst: Path, method: str) -> str | None:
    """Why the installed skill `dst` differs from what installing `src` would produce, or None."""
    if not _present(dst):
        return "missing"
    if method == "symlink":
        if not dst.is_symlink():
            return "not a symlink"
        return None if dst.resolve() == src.resolve() else "wrong symlink target"
    if dst.is_symlink() or not dst.is_dir():
        return "not a copied directory"
    ignore = _copy_ignore(src)
    return None if _tree_hashes(dst, ignore) == _tree_hashes(src, ignore) else "changed"


class _ProjectPlan:
    """Everything a project-aware install will write or remove, computed before any write."""

    def __init__(self, base: Path, project: Path, comps: frozenset[str], method: str) -> None:
        self.base = base
        self.project = project
        self.comps = comps
        self.method = method
        self.skill_dirs: list[Path] = []  # repo skill dirs to install
        self.files: dict[Path, str] = {}  # agents + rule
        self.prune: list[Path] = []
        self.settings_path = base / "settings.json"
        self.settings_old: dict[str, Any] | None = None
        self.settings_new: dict[str, Any] | None = None  # None = settings.json untouched
        self.manifest: dict[str, Any] = {}
        self.manifest_old: dict[str, Any] | None = None

    def rel(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.project))
        except ValueError:
            return str(path)


def _plan_project_install(
    repo_root: Path,
    project: Path,
    base: Path,
    comps: frozenset[str],
    method: str,
    skills: list[str] | None,
    home: Path | None,
    hook_command: str | None,
    check_project_base: bool = True,
) -> _ProjectPlan:
    """Validate everything and compute the project install; raises ValueError, writes nothing.

    `check_project_base` (no `--target-dir`) refuses a `<project>/.claude` that is a symlink or
    resolves outside the project. Every write/removal destination must stay inside `base`.
    """
    from _tuning import effective_skills, load_effective  # TuningError is a ValueError
    from tune import render_agent_document, render_gates_rule

    if check_project_base:
        _check_project_base(project, base)
    base, project = base.resolve(), project.resolve()
    _check_component_dirs(base)
    plan = _ProjectPlan(base, project, comps, method)
    repo_skills = {p.name: p for p in _iter_skills(repo_root)}
    repo_agent_names = {p.stem for p in (repo_root / "agents").glob("*.md")}

    if skills is not None:
        unknown = sorted(set(skills) - set(repo_skills))
        if unknown:
            raise ValueError(f"unknown --skills skill(s): {', '.join(unknown)}.")
        if "skills" not in comps:
            raise ValueError("--skills needs the 'skills' component (see --only).")

    cfg = json.loads((repo_root / "config" / "config.json").read_text(encoding="utf-8"))
    cfg_eff, tuning = load_effective(project, cfg, repo_root)
    plan.manifest_old = _load_manifest(base)
    old = plan.manifest_old or {}

    if skills is not None:
        selected, source = sorted(set(skills)), "cli"
    elif "skills" not in comps and old:
        selected, source = list(old.get("skills") or []), old.get("skills_source", "all")
    else:
        selected = effective_skills(tuning, set(repo_skills))
        source = "tuning" if tuning is not None and isinstance(tuning.get("skills"), list) else "all"

    enabled: list[str] = []
    disabled: list[str] = []
    missing: list[str] = []
    for name, spec in cfg_eff["agents"].items():
        agent_file = repo_root / "agents" / f"{name}.md"
        existing = agent_file.read_text(encoding="utf-8") if agent_file.is_file() else None
        fm, body = parse_frontmatter(render_agent_document(name, spec, cfg_eff, existing_text=existing))
        if fm.get("mainAgent") is False and fm.get("subagent") is False:
            disabled.append(name)
            continue
        enabled.append(name)
        if source == "cli":
            missing.extend(
                f"'{s}' bound to enabled agent '{name}'" for s in spec.get("skills") or [] if s not in selected
            )
        if "agents" in comps:
            if tuning is not None:
                body = body.replace(SYNCED_HEADING, TUNED_HEADING)
            plan.files[base / "agents" / agent_file.name] = render_claude_agent(agent_file, fm, body, home)
    if missing:
        raise ValueError(
            "--skills omits " + "; ".join(missing) + " (add the skill, or disable the agent for this project)."
        )

    if "rules" in comps:
        agents_rule = (repo_root / "rules" / "AGENTS.md").read_text(encoding="utf-8")
        _, gates_body = parse_frontmatter(render_gates_rule(cfg_eff))
        rule = f"{agents_rule.rstrip()}\n\n---\n\n{gates_body.lstrip()}"
        if tuning is not None:
            rule = f"{rule.rstrip()}\n\n{_render_project_tuning_section(tuning)}"
        if home is not None:
            rule = f"{rule.rstrip()}\n\n---\n\n{render_home_note(home)}"
        plan.files[base / "rules" / "aidlc.md"] = rule

    desired: list[str] = []
    if "agents" in comps:
        for name in sorted(n for n in disabled if n in repo_agent_names):
            desired.append(f"Agent({name})")
            plan.prune.append(base / "agents" / f"{name}.md")
    if "skills" in comps:
        plan.skill_dirs = [repo_skills[n] for n in selected]
        for name in sorted(set(repo_skills) - set(selected)):
            desired.append(f"Skill({name})")
            plan.prune.append(base / "skills" / name)
    plan.prune = [p for p in plan.prune if _present(p)]

    trusted = _trusted_deny(repo_root)  # a tampered manifest never removes user-written rules
    old_managed = [d for d in old.get("deny") or [] if d in trusted]
    remove = [d for d in old_managed if _deny_component(d) in comps]
    kept = [d for d in old_managed if _deny_component(d) not in comps]
    added: list[str] = []
    if remove or desired or "hooks" in comps:
        plan.settings_old = _load_claude_settings(plan.settings_path, SETTINGS_PURPOSE, check_permissions=True)
        plan.settings_new, added = merge_claude_deny(plan.settings_old or {}, remove, desired)
        if "hooks" in comps:
            plan.settings_new = merge_claude_hooks(plan.settings_new, hook_command)

    plan.manifest = {
        "version": MANIFEST_VERSION,
        "components": sorted(set(old.get("components") or []) | comps),
        "method": method,
        "skills_source": source,
        "skills": selected,
        "agents": sorted(enabled),
        "deny": sorted(set(kept) | set(added)),
    }
    _check_plan_destinations(plan)
    return plan


def _check_plan_destinations(plan: _ProjectPlan) -> None:
    """NFR-2: every write/removal destination of `plan` stays inside `plan.base`."""
    for src in plan.skill_dirs:
        _guard(plan.base / "skills" / src.name, plan.base, follow=False)
    for path in plan.prune:
        _guard(path, plan.base, follow=False)
    for path in plan.files:
        _guard(path, plan.base, follow=True)
    if _settings_changed(plan):
        _guard(plan.settings_path, plan.base, follow=True)
    _guard(plan.base / MANIFEST_FILE, plan.base, follow=True)


def _check_plain_destinations(
    project: Path,
    base: Path,
    check_project_base: bool,
    comps: frozenset[str],
    skill_names: list[str],
    agent_names: list[str],
) -> None:
    """BR-1/FR-1/FR-2: validate the plain project install/uninstall up front (writes nothing).

    `check_project_base` (no `--target-dir`) refuses a symlinked/outside `<project>/.claude`;
    `<base>/skills|agents|rules` must not escape the resolved base; every destination of the
    selected components (skill entries unlinked, not followed; files followed) must stay inside.
    """
    if check_project_base:
        _check_project_base(project, base)
    root = base.resolve()
    _check_component_dirs(root)
    if "skills" in comps:
        for name in skill_names:
            _guard(base / "skills" / name, root, follow=False)
    if "agents" in comps:
        for name in agent_names:
            _guard(base / "agents" / name, root, follow=True)
    if "rules" in comps:
        _guard(base / "rules" / "aidlc.md", root, follow=True)
    if "hooks" in comps:
        _guard(base / "settings.json", root, follow=True)


def _manifest_text(manifest: dict[str, Any]) -> str:
    return json.dumps(manifest, indent=2) + "\n"


def _settings_changed(plan: _ProjectPlan) -> bool:
    return plan.settings_new is not None and plan.settings_new != (plan.settings_old or {})


def _plan_drift(plan: _ProjectPlan) -> list[str]:
    """Project-relative paths whose content differs from what `plan` would install."""
    drift: list[str] = []
    for path, text in plan.files.items():
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            drift.append(plan.rel(path))
    for src in plan.skill_dirs:
        dst = plan.base / "skills" / src.name
        reason = _skill_drift(src, dst, plan.method)
        if reason:
            drift.append(f"{plan.rel(dst)} ({reason})")
    drift.extend(f"{plan.rel(p)} (not selected)" for p in plan.prune)
    if _settings_changed(plan):
        drift.append(plan.rel(plan.settings_path))
    manifest_path = plan.base / MANIFEST_FILE
    if not manifest_path.is_file() or manifest_path.read_text(encoding="utf-8") != _manifest_text(plan.manifest):
        drift.append(plan.rel(manifest_path))
    return drift


def _apply_plan(plan: _ProjectPlan, dry_run: bool, force: bool) -> list[str]:
    """Write `plan`; containment is re-checked right before each write/removal (TOCTOU, NFR-2)."""
    logs: list[str] = []
    base = plan.base
    for src in plan.skill_dirs:
        dst = base / "skills" / src.name
        _guard(dst, base, follow=False)
        logs.append(_install_dir_entry(src, dst, plan.method, dry_run, force))
    for path in plan.prune:
        _guard(path, base, follow=False)
        res = _remove_path(path, dry_run)
        if res:
            logs.append(res)
    for path, text in plan.files.items():
        if dry_run:
            logs.append(f"[dry-run] write {path}")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        _guard(path, base, follow=True)
        path.write_text(text, encoding="utf-8")
        logs.append(f"wrote: {path}")
    if _settings_changed(plan):
        if dry_run:
            logs.append(f"[dry-run] update {plan.settings_path}")
        elif not plan.settings_new:
            _guard(plan.settings_path, base, follow=True)
            plan.settings_path.unlink()
            logs.append(f"removed empty: {plan.settings_path}")
        else:
            plan.settings_path.parent.mkdir(parents=True, exist_ok=True)
            _guard(plan.settings_path, base, follow=True)
            plan.settings_path.write_text(json.dumps(plan.settings_new, indent=2) + "\n", encoding="utf-8")
            logs.append(f"updated (permissions.deny / hooks): {plan.settings_path}")
    elif plan.settings_new is not None:
        logs.append(f"settings already up to date: {plan.settings_path}")
    manifest_path = plan.base / MANIFEST_FILE
    if dry_run:
        logs.append(f"[dry-run] write {manifest_path}")
    else:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        _guard(manifest_path, base, follow=True)
        manifest_path.write_text(_manifest_text(plan.manifest), encoding="utf-8")
        logs.append(f"wrote: {manifest_path}")
    return logs


def _uninstall_manifest(
    repo_root: Path, base: Path, comps: frozenset[str], dry_run: bool, project: Path | None
) -> Any:
    """Validate now (nothing written) and return a callable that drops the managed deny
    entries of `comps` and updates/removes the manifest; None when there is no manifest.

    Only trusted entries (`_trusted_deny`) are removed. `project` (no `--target-dir`) also
    refuses a symlinked/outside `<project>/.claude`; settings and manifest must stay in `base`.
    """
    if not _present(base / MANIFEST_FILE):
        return None
    if project is not None:
        _check_project_base(project, base)
    manifest = _load_manifest(base)
    if manifest is None:
        return None
    root = base.resolve()
    settings_path = base / "settings.json"
    manifest_path = base / MANIFEST_FILE
    trusted = [d for d in manifest.get("deny") or [] if d in _trusted_deny(repo_root)]
    remove = [d for d in trusted if _deny_component(d) in comps]
    if remove:
        _guard(settings_path, root, follow=True)
        _load_claude_settings(settings_path, SETTINGS_PURPOSE, check_permissions=True)
    _guard(manifest_path, root, follow=True)

    def run() -> list[str]:
        logs: list[str] = []
        settings_old = (
            _load_claude_settings(settings_path, SETTINGS_PURPOSE, check_permissions=True) if remove else None
        )
        if settings_old is not None:
            new, _ = merge_claude_deny(settings_old, remove, [])
            if new != settings_old:
                _guard(settings_path, root, follow=True)
                if dry_run:
                    logs.append(f"[dry-run] remove managed permissions.deny entries in {settings_path}")
                elif not new:
                    settings_path.unlink()
                    logs.append(f"removed empty: {settings_path}")
                else:
                    settings_path.write_text(json.dumps(new, indent=2) + "\n", encoding="utf-8")
                    logs.append(f"removed managed permissions.deny entries: {settings_path}")
        remaining = sorted(set(manifest.get("components") or []) - comps)
        _guard(manifest_path, root, follow=True)
        if dry_run:
            logs.append(f"[dry-run] {'update' if remaining else 'remove'} {manifest_path}")
        elif remaining:
            updated = {
                **manifest,
                "components": remaining,
                "deny": sorted(d for d in trusted if d not in remove),
            }
            manifest_path.write_text(_manifest_text(updated), encoding="utf-8")
            logs.append(f"updated: {manifest_path}")
        else:
            manifest_path.unlink()
            logs.append(f"removed: {manifest_path}")
        return logs

    return run


def sync_project_install(
    repo_root: Path, project: Path, check: bool = False, dry_run: bool = False
) -> tuple[bool, list[str]]:
    """Re-run the project's Claude Code install from `<project>/.claude/aidlc-managed.json`.

    Uses the recorded components, method and (when they came from `--skills`) skill
    selection. Returns `(in_sync, changed)`: `changed` lists project-relative paths that
    differ (skill trees are compared by content, symlink installs by target). `check`/`dry_run`
    write nothing; otherwise drifted installs are rewritten. The AI-DLC home itself returns
    `(True, [SELF_INSTALL_NOTE])`. Raises ValueError for invalid tuning, manifest or settings,
    or a symlinked/outside `<project>/.claude`.
    """
    project = project.resolve()
    base = project / ".claude"
    if is_self_install(repo_root, project, "project", None):
        return True, [SELF_INSTALL_NOTE]
    _check_project_base(project, base)
    manifest = _load_manifest(base)
    if manifest is None:
        return True, [
            f"no AI-DLC project install manifest at {base / MANIFEST_FILE}; "
            f"run install.py claude-code --project {project}"
        ]
    comps = frozenset(manifest.get("components") or DEFAULT_COMPONENTS)
    skills = list(manifest.get("skills") or []) if manifest.get("skills_source") == "cli" else None
    plan = _plan_project_install(
        repo_root, project, base, comps, manifest.get("method", "copy"), skills,
        repo_root, claude_hook_command(repo_root, project, "project", None),
    )
    drift = _plan_drift(plan)
    if check or dry_run or not drift:
        return not drift, drift
    _apply_plan(plan, dry_run=False, force=True)
    return False, drift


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
    skills: list[str] | None = None,
) -> list[str]:
    """Export to Claude Code.

    Components: `skills`, `agents`, `rules` (default) and opt-in `hooks`, which merges
    the gate_guard SessionStart/PreToolUse hooks into `<base>/settings.json`.

    Project scope with a project dir is project-aware: `<project>/.aidlc/tuning.json`
    (merged over `config/config.json`) drives agents, the rule and the skill allow-list;
    `skills` (`--skills`) overrides the allow-list. Hidden AI-DLC agents/skills are pruned
    and denied in `<base>/settings.json`, tracked by `<base>/aidlc-managed.json`. Without
    tuning, `skills` or that manifest the output is unchanged. A self-install (the AI-DLC home
    itself) ignores project tuning and the manifest, prints a note when tuning exists and
    rejects `skills`.

    The plain project path (project dir, no tuning/manifest) refuses a destination outside
    `<base>`: up front with no writes, and again right before each write/removal, so a mid-run
    refusal (an earlier write re-pointing a later path outside) can leave skills already
    written inside the project.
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
    project_aware = scope == "project" and project is not None
    if skills is not None and not project_aware:
        raise ValueError("--skills applies only to project-scope installs (--project <dir>).")
    if skills is not None and uninstall:
        raise ValueError("--skills cannot be combined with --uninstall.")
    self_install = is_self_install(repo_root, project, scope, target_dir)
    self_note: str | None = None
    if project_aware and not uninstall:
        from _tuning import TuningError, tuning_present

        if self_install:
            # BR-2: the AI-DLC home is tuned with global tune.py; install it exactly as before.
            if skills is not None:
                raise ValueError(
                    "--skills does not apply to the AI-DLC home itself; tune it with tune.py (global)."
                )
            try:
                tuned = tuning_present(project)
            except TuningError:
                tuned = True  # ignored anyway; still tell the user it is not applied
            self_note = SELF_INSTALL_NOTE if tuned else None
        # Present (even a directory or broken symlink) means tuned: load_tuning then fails loudly.
        # An uncheckable tuning.json or manifest raises (BR-6: never a silently untuned install).
        elif skills is not None or tuning_present(project) or _present(base / MANIFEST_FILE):
            plan = _plan_project_install(
                repo_root, project, base, comps, method, skills, repo_root,
                claude_hook_command(repo_root, project, scope, target_dir),
                check_project_base=target_dir is None,
            )
            return _apply_plan(plan, dry_run, force)

    settings_path = base / "settings.json"
    skills_dirs = _iter_skills(repo_root)
    agents = _iter_enabled_agents(repo_root)
    rule_dst = base / "rules" / "aidlc.md"
    if project_aware:
        # Containment first (install and uninstall): a static escape is refused before any write.
        _check_plain_destinations(
            project, base, target_dir is None, comps,
            [s.name for s in skills_dirs], [f.name for f, _, _ in agents],
        )
    # H1: an earlier write (e.g. replacing `skills/<name>`) can re-point a later destination
    # outside, so every plain project write/removal is re-checked against the base resolved now.
    root = base.resolve() if project_aware else None

    def reguard(path: Path, follow: bool) -> None:
        if root is not None:
            _guard(path, root, follow=follow)

    if "hooks" in comps:
        # Fail before writing anything else, so a bad settings.json never leaves a partial install.
        _load_claude_settings(settings_path)
    logs: list[str] = []

    if uninstall:
        # Managed deny entries/manifest from a project-aware install (validated before removing).
        manifest_cleanup = None if self_install else _uninstall_manifest(
            repo_root, base, comps, dry_run, project if project_aware and target_dir is None else None
        )
        if "skills" in comps:
            for s in skills_dirs:
                reguard(base / "skills" / s.name, follow=False)
                res = _remove_path(base / "skills" / s.name, dry_run)
                if res:
                    logs.append(res)
        if "agents" in comps:
            for agent_file, _, _ in agents:
                reguard(base / "agents" / agent_file.name, follow=True)
                res = _remove_path(base / "agents" / agent_file.name, dry_run)
                if res:
                    logs.append(res)
        if "rules" in comps:
            reguard(rule_dst, follow=True)
            res = _remove_path(rule_dst, dry_run)
            if res:
                logs.append(res)
        if manifest_cleanup is not None:
            logs.extend(manifest_cleanup())
        if "hooks" in comps:
            reguard(settings_path, follow=True)
            res = _write_claude_settings(settings_path, None, dry_run)
            if res:
                logs.append(res)
        return logs or [f"nothing to uninstall in {base}"]

    if "skills" in comps:
        for s in skills_dirs:
            reguard(base / "skills" / s.name, follow=False)
            logs.append(_install_dir_entry(s, base / "skills" / s.name, method, dry_run, force))

    home = None if self_install else repo_root
    if "agents" in comps:
        for name, content in render_claude_agents(repo_root, home).items():
            dst = base / "agents" / name
            if dry_run:
                logs.append(f"[dry-run] write {dst}")
            else:
                reguard(dst, follow=True)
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
            reguard(rule_dst, follow=True)
            rule_dst.parent.mkdir(parents=True, exist_ok=True)
            rule_dst.write_text(combined_rule, encoding="utf-8")
            logs.append(f"wrote: {rule_dst}")

    if "hooks" in comps:
        reguard(settings_path, follow=True)
        res = _write_claude_settings(
            settings_path, claude_hook_command(repo_root, project, scope, target_dir), dry_run
        )
        logs.append(res or f"gate_guard hooks already up to date: {settings_path}")

    if self_note is not None:
        logs.insert(0, self_note)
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
        "--skills",
        help=(
            "claude-code project installs only: comma-separated AI-DLC skills to install. "
            "Overrides the project's tuning allow-list; every skill bound to an enabled agent "
            "must be listed. Unselected AI-DLC skills are removed and denied for the project."
        ),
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
    skills: list[str] | None = None
    if args.skills is not None:
        if args.target != "claude-code":
            print("Error: --skills is only supported for the claude-code target.", file=sys.stderr)
            return 1
        skills = [s.strip() for s in args.skills.split(",") if s.strip()]
        if not skills:
            print("Error: --skills needs at least one skill name.", file=sys.stderr)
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
        extra: dict[str, Any] = {"skills": skills} if skills is not None else {}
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
                **extra,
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
