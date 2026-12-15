"""Claude Code harness adapter (design §3.2, unit U4).

Loaded by core `_harness.load_adapter` (by file path; core `scripts/` is already importable).
Everything Claude-specific that `scripts/install.py` and `scripts/tune.py` did inline lives here:
agent rendering, the project-aware install (tuning, `--skills`, deny rules, manifest), hook
merging, `sync_project` and the committed generated artifacts (`.claude/settings.json`,
`.claude/agents/*.md`). Core passes the validated (frozen) overlay and the core config in; this
module never opens overlay files, never reads root frontmatter model/tools and never looks at
another harness. Agent specs come from `_harness.effective_agent`, the hook command from
`_install_lib.gate_guard_command`, the tool-notes tail from `_render.render_harness_tool_notes`
and the home note from `_install_lib.render_home_note`.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
from pathlib import Path
from typing import Any, Iterable, Mapping

import _harness
import _install_lib
import _render
from _frontmatter import (
    TUNING_END_MARKER,
    TUNING_START_MARKER,
    dump_frontmatter,
    parse_frontmatter,
    replace_managed_block,
)
from _install_lib import (
    GATE_GUARD_MARKER,
    PLUGIN_IGNORED_ENTRIES,
    _check_component_dirs,
    _check_plain_destinations,
    _check_project_base,
    _guard,
    _install_dir_entry,
    _iter_skills,
    _present,
    _remove_path,
    _trusted_deny,
    gate_guard_command,
    is_self_install,
    render_home_note,
    skill_copy_ignore,
)

NAME = "claude-code"
LABEL = "Claude Code"
CLI_FEATURES: frozenset[str] = frozenset({"components", "skills"})

# D7: Claude agents keep the "Execution Policy" tuning line from a frozen constant (Phase 2 may drop it).
EXECUTION_POLICY = "sandbox"
RUNTIME_LINES: tuple[str, ...] = (_render.execution_policy_line(EXECUTION_POLICY),)

INSTALL_COMPONENTS = ("skills", "agents", "rules", "hooks")
DEFAULT_COMPONENTS = frozenset({"skills", "agents", "rules"})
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
SETTINGS_ARTIFACT = Path(".claude/settings.json")
AGENTS_ARTIFACT_DIR = Path(".claude/agents")


# ---------------------------------------------------------------------------
# Rendering (agents, hooks)
# ---------------------------------------------------------------------------
def _tool_map(overlay: Mapping[str, Any]) -> Mapping[str, Any]:
    return overlay["tools"]["map"]


def _label(overlay: Mapping[str, Any]) -> str:
    return str(overlay["tools"].get("label") or LABEL)


def translate_tools(tools: Iterable[Any], overlay: Mapping[str, Any]) -> list[str]:
    """Canonical tools -> sorted unique native Claude Code tools (via the overlay `tools.map`)."""
    tool_map = _tool_map(overlay)
    mapped: list[str] = []
    for tool in tools:
        entry = tool_map.get(str(tool))
        for native in (entry.get("native") or ()) if entry is not None else ():
            if native not in mapped:
                mapped.append(str(native))
    return sorted(mapped)


def is_enabled(spec: Mapping[str, Any]) -> bool:
    """Same rule as today: disabled when the rendered mainAgent and subagent are both false."""
    return bool(spec.get("enabled")) and bool(spec.get("mainAgent") or spec.get("subagent"))


def render_agent(
    repo_root: Path,
    name: str,
    spec: Mapping[str, Any],
    cfg: Mapping[str, Any],
    overlay: Mapping[str, Any],
    home: Path | None = None,
    tuned_fields: Iterable[str] = frozenset(),
    tuned: bool = False,
) -> str:
    """One Claude Code agent file from core config + core prose (`agents/<name>.md` body only).

    `home` (the repo root) appends the AI-DLC Home section for installs used outside this repo;
    `tuned` switches the tuning heading for project-tuned installs.
    """
    eff = _harness.effective_agent(name, spec, overlay, tuned_fields)
    agent_file = Path(repo_root) / "agents" / f"{name}.md"
    existing = agent_file.read_text(encoding="utf-8") if agent_file.is_file() else None
    _, body = parse_frontmatter(_render.render_core_agent_document(name, eff, cfg, existing_text=existing))
    inner = _render.render_tuning_block(
        name, eff, cfg, runtime_lines=RUNTIME_LINES, overlay_instructions=eff["overlay_instructions"]
    )
    body = replace_managed_block(body, TUNING_START_MARKER, TUNING_END_MARKER, inner)
    if tuned:
        body = body.replace(SYNCED_HEADING, TUNED_HEADING)
    fm: dict[str, Any] = {
        "name": name,
        "description": eff["description"],
        "tools": translate_tools(eff["tools"], overlay),
    }
    if eff["native_model"] != "inherit":
        fm["model"] = eff["native_model"]
    notes = _render.render_harness_tool_notes(_label(overlay), _tool_map(overlay), eff["tools"])
    home_note = f"\n{render_home_note(home)}" if home is not None else ""
    return f"{dump_frontmatter(fm)}\n{body.strip()}\n\n{notes}{home_note}"


def render_agents(
    repo_root: Path, cfg: Mapping[str, Any], overlay: Mapping[str, Any], home: Path | None = None
) -> dict[str, str]:
    """Rendered agent files keyed by file name, enabled agents only, in file-name order."""
    agents = cfg["agents"]
    return {
        f"{name}.md": render_agent(repo_root, name, agents[name], cfg, overlay, home)
        for name in sorted(agents, key=lambda n: f"{n}.md")
        if is_enabled(agents[name])
    }


def hook_entries(command: str, overlay: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """gate_guard hook groups from the overlay `hooks` (events, matcher, timeout) + the core command."""
    hooks = overlay["hooks"]
    out: dict[str, list[dict[str, Any]]] = {}
    for entry in hooks["events"]:
        hook = {"type": "command", "command": command, "timeout": int(hooks["timeout"])}
        group: dict[str, Any] = {}
        if entry.get("matcher") is not None:
            group["matcher"] = str(entry["matcher"])
        group["hooks"] = [hook]
        out[str(entry["event"])] = [group]
    return out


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
                if not (isinstance(h, dict) and GATE_GUARD_MARKER in str(h.get("command", "")))
            ]
            # Drop a group only when we emptied it; keep groups the user left empty.
            if inner or not original:
                kept_groups.append({**group, "hooks": inner})
        if kept_groups:
            cleaned[event] = kept_groups
    return cleaned


def merge_hooks(settings: dict[str, Any], command: str | None, overlay: Mapping[str, Any]) -> dict[str, Any]:
    """`settings` with AI-DLC gate_guard hooks replaced (or removed when command is None)."""
    out = dict(settings)
    hooks = _strip_aidlc_hooks(dict(out.get("hooks", {}) or {}))
    if command is not None:
        for event, groups in hook_entries(command, overlay).items():
            hooks[event] = list(hooks.get(event) or []) + groups
    if hooks:
        out["hooks"] = hooks
    else:
        out.pop("hooks", None)
    return out


def _load_settings(
    path: Path, purpose: str = "installing hooks", check_permissions: bool = False
) -> dict[str, Any] | None:
    """Parse `settings.json`; None if absent. Raises ValueError if unusable (nothing is written)."""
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
            raise ValueError(f"{path}: 'hooks.{event}' must be a list; fix it before {purpose}.")
    if check_permissions:
        perms = loaded.get("permissions")
        if perms is not None and not isinstance(perms, dict):
            raise ValueError(f"{path}: 'permissions' must be an object; fix it before {purpose}.")
        deny = (perms or {}).get("deny")
        if deny is not None and not isinstance(deny, list):
            raise ValueError(f"{path}: 'permissions.deny' must be a list; fix it before {purpose}.")
    return loaded


def _write_settings(path: Path, command: str | None, dry_run: bool, overlay: Mapping[str, Any]) -> str | None:
    loaded = _load_settings(path)
    if loaded is None and command is None:
        return None
    existing: dict[str, Any] = loaded or {}
    updated = merge_hooks(existing, command, overlay)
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
# Project-aware install (per-project tuning, `--skills`, deny rules, manifest)
# ---------------------------------------------------------------------------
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


def merge_deny(
    settings: dict[str, Any], remove: list[str], desired: list[str]
) -> tuple[dict[str, Any], list[str]]:
    """(settings with managed deny entries replaced, entries actually added); user entries untouched."""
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


def _copy_ignore(src: Path) -> Any:
    """The ignore filter `_install_dir_entry` uses when it copies `src`."""
    if (src / "plugin.json").is_file():
        return shutil.ignore_patterns(*PLUGIN_IGNORED_ENTRIES, "*.pyc")
    return skill_copy_ignore  # F-1 / F-4: a source `.git` entry or git directory is no drift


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
    cfg: Mapping[str, Any],
    overlay: Mapping[str, Any],
    check_project_base: bool = True,
) -> _ProjectPlan:
    """Validate everything and compute the project install; raises ValueError, writes nothing."""
    from _tuning import effective_skills, load_effective, overridden_fields  # TuningError is a ValueError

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

    cfg_eff, tuning = load_effective(project, _harness.thaw(cfg), repo_root)
    tuned_sections = overridden_fields(tuning)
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
        if not is_enabled(spec):
            disabled.append(name)
            continue
        enabled.append(name)
        if source == "cli":
            missing.extend(
                f"'{s}' bound to enabled agent '{name}'" for s in spec.get("skills") or [] if s not in selected
            )
        if "agents" in comps:
            plan.files[base / "agents" / f"{name}.md"] = render_agent(
                repo_root, name, spec, cfg_eff, overlay, home,
                tuned_fields=tuned_sections.get(f"agents.{name}", set()), tuned=tuning is not None,
            )
    if missing:
        raise ValueError(
            "--skills omits " + "; ".join(missing) + " (add the skill, or disable the agent for this project)."
        )

    if "rules" in comps:
        agents_rule = (repo_root / "rules" / "AGENTS.md").read_text(encoding="utf-8")
        _, gates_body = parse_frontmatter(_render.render_gates_rule(cfg_eff))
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
        plan.settings_old = _load_settings(plan.settings_path, SETTINGS_PURPOSE, check_permissions=True)
        plan.settings_new, added = merge_deny(plan.settings_old or {}, remove, desired)
        if "hooks" in comps:
            plan.settings_new = merge_hooks(plan.settings_new, hook_command, overlay)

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
    # D17a: no write/removal target may be, contain or lie inside the source repo or a git dir.
    _install_lib.check_claude_targets(
        [(base / "skills" / src.name, False) for src in plan.skill_dirs]
        + [(path, False) for path in plan.prune] + [(path, True) for path in plan.files]
        + [(plan.settings_path, True), (base / MANIFEST_FILE, True)],
        repo_root, layout_sources=_iter_skills(repo_root),
    )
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
    """Validate now (nothing written) and return a callable that drops the managed deny entries
    of `comps` and updates/removes the manifest; None when there is no manifest."""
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
        _load_settings(settings_path, SETTINGS_PURPOSE, check_permissions=True)
    _guard(manifest_path, root, follow=True)

    def run() -> list[str]:
        logs: list[str] = []
        settings_old = (
            _load_settings(settings_path, SETTINGS_PURPOSE, check_permissions=True) if remove else None
        )
        if settings_old is not None:
            new, _ = merge_deny(settings_old, remove, [])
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


def _core_cfg(repo_root: Path) -> dict[str, Any]:
    return json.loads((Path(repo_root) / "config" / "config.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Adapter contract (design §3.2)
# ---------------------------------------------------------------------------
def sync_project(
    repo_root: Path,
    project: Path,
    check: bool = False,
    dry_run: bool = False,
    overlay: Mapping[str, Any] | None = None,
    cfg: Mapping[str, Any] | None = None,
) -> tuple[bool, list[str]]:
    """Re-run the project's install from `<project>/.claude/aidlc-managed.json` (FR-15).

    Returns `(in_sync, changed)`; `check`/`dry_run` write nothing. The AI-DLC home itself returns
    `(True, [SELF_INSTALL_NOTE])`. Raises ValueError for invalid tuning, manifest or settings.
    """
    if overlay is None:
        raise ValueError("sync_project needs the core-validated Claude Code overlay.")
    project = project.resolve()
    base = project / ".claude"
    if is_self_install(repo_root, project, "project", None):
        return True, [SELF_INSTALL_NOTE]
    _check_project_base(project, base)
    _install_lib.check_claude_destination(  # D17
        base, repo_root, project=project, layout_sources=_iter_skills(repo_root),
    )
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
        repo_root, gate_guard_command(repo_root, project, "project", None),
        cfg if cfg is not None else _core_cfg(repo_root), overlay,
    )
    drift = _plan_drift(plan)
    if check or dry_run or not drift:
        return not drift, drift
    _apply_plan(plan, dry_run=False, force=True)
    return False, drift


def project_install_hint(repo_root: Path, project: Path) -> str:
    """The command that installs AI-DLC into `project` for Claude Code."""
    return shlex.join(["python3", str(Path(repo_root) / "scripts" / "install.py"), "claude-code",
                       "--project", str(project)])


def install(req: "_harness.InstallRequest") -> list[str]:
    """Export to Claude Code (same behaviour and log lines as today's `install_claude_code`)."""
    repo_root, scope, project, target_dir = Path(req.repo_root), req.scope, req.project, req.target_dir
    method, dry_run, uninstall, force = req.method, req.dry_run, req.uninstall, req.force
    skills = list(req.skills) if req.skills is not None else None
    overlay, cfg = req.overlay, req.cfg
    if target_dir is not None:
        base = target_dir
    elif scope == "user":
        base = Path.home() / ".claude"
    else:
        if project is None:
            raise ValueError("--project is required for project scope.")
        base = project / ".claude"
    # D17: refuse a base at a repository, a git directory or the source repo before any write
    # (a symlinked/outside `<project>/.claude` keeps its own message: that check runs first).
    project_base = project if target_dir is None and scope != "user" else None
    if project_base is not None:
        _check_project_base(project_base, base)
    skills_dirs = _iter_skills(repo_root)
    # D17a: the user `~/.claude` (never --target-dir) may be a dotfiles repo or contain the source.
    _install_lib.check_claude_destination(
        base, repo_root, project=project_base, user_scope=scope == "user" and target_dir is None,
        layout_sources=skills_dirs,
    )

    comps = DEFAULT_COMPONENTS if req.components is None else frozenset(req.components)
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
        elif skills is not None or tuning_present(project) or _present(base / MANIFEST_FILE):
            plan = _plan_project_install(
                repo_root, project, base, comps, method, skills, repo_root,
                gate_guard_command(repo_root, project, scope, target_dir), cfg, overlay,
                check_project_base=target_dir is None,
            )
            return _apply_plan(plan, dry_run, force)

    settings_path = base / "settings.json"
    home = None if self_install else repo_root
    agent_files = render_agents(repo_root, cfg, overlay, home)
    rule_dst = base / "rules" / "aidlc.md"
    # D17a: every write/removal target is checked before anything is written (all modes).
    targets = [(settings_path, True), (base / MANIFEST_FILE, True)]
    if "skills" in comps:
        targets += [(base / "skills" / s.name, False) for s in skills_dirs]
    if "agents" in comps:
        targets += [(base / "agents" / name, True) for name in agent_files]
    if "rules" in comps:
        targets.append((rule_dst, True))
    _install_lib.check_claude_targets(
        targets, repo_root, layout_sources=skills_dirs, self_install=self_install,
    )
    if project_aware:
        # Containment first (install and uninstall): a static escape is refused before any write.
        _check_plain_destinations(
            project, base, target_dir is None, comps, [s.name for s in skills_dirs], list(agent_files),
        )
    # H1: every plain project write/removal is re-checked against the base resolved now.
    root = base.resolve() if project_aware else None

    def reguard(path: Path, follow: bool) -> None:
        if root is not None:
            _guard(path, root, follow=follow)

    if "hooks" in comps:
        # Fail before writing anything else, so a bad settings.json never leaves a partial install.
        _load_settings(settings_path)
    logs: list[str] = []

    if uninstall:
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
            for name in agent_files:
                reguard(base / "agents" / name, follow=True)
                res = _remove_path(base / "agents" / name, dry_run)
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
            res = _write_settings(settings_path, None, dry_run, overlay)
            if res:
                logs.append(res)
        return logs or [f"nothing to uninstall in {base}"]

    if "skills" in comps:
        for s in skills_dirs:
            reguard(base / "skills" / s.name, follow=False)
            logs.append(_install_dir_entry(s, base / "skills" / s.name, method, dry_run, force))

    if "agents" in comps:
        for name, content in agent_files.items():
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
        _, gates_body = parse_frontmatter((repo_root / "rules" / "gates.md").read_text(encoding="utf-8"))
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
        res = _write_settings(
            settings_path, gate_guard_command(repo_root, project, scope, target_dir), dry_run, overlay
        )
        logs.append(res or f"gate_guard hooks already up to date: {settings_path}")

    if self_note is not None:
        logs.insert(0, self_note)
    return logs


def generated_artifacts(
    repo_root: Path, cfg: Mapping[str, Any], overlay: Mapping[str, Any]
) -> dict[Path, str | None]:
    """Committed files derived from config (FR-14, N12), repo-relative.

    `.claude/settings.json` always (a `str`: the tracked hook wiring with the `$CLAUDE_PROJECT_DIR`
    command); `.claude/agents/<n>.md` for every configured agent only if `.claude/agents/` exists
    (None = a disabled agent's file must not exist).
    """
    repo_root = Path(repo_root)
    command = gate_guard_command(repo_root, repo_root, "project", None)
    out: dict[Path, str | None] = {
        SETTINGS_ARTIFACT: json.dumps({"hooks": hook_entries(command, overlay)}, indent=2) + "\n",
    }
    if (repo_root / AGENTS_ARTIFACT_DIR).is_dir():
        for name, spec in cfg["agents"].items():
            out[AGENTS_ARTIFACT_DIR / f"{name}.md"] = (
                render_agent(repo_root, name, spec, cfg, overlay) if is_enabled(spec) else None
            )
    return out


def custom_agent_files(repo_root: Path, name: str) -> list[Path]:
    """Files `tune.py reset` may delete for custom agent `name` (core checks kind `custom_agent`)."""
    return [AGENTS_ARTIFACT_DIR / f"{name}.md"]


def validate(repo_root: Path, cfg: Mapping[str, Any], overlay: Mapping[str, Any], report: Any) -> None:
    """Nothing Claude-specific beyond the core checks (hook floor, tools, allow-lists are core)."""
    return None
