"""Antigravity harness adapter (ADR-002, ADR-007; design §3.2, §3.5).

Composes the Antigravity plugin dir from the harness-owned `plugin.json`, `hooks.json` and
generated `agents/` plus the core pass-through entries, and renders the Antigravity agent files
from core config and the core-validated overlay (`agent_runtime`, D4). Destination safety
(step 0, BR-12) is core: every install, uninstall and dry-run goes through
`_install_lib.prepare_plugin_dir` / `remove_plugin_dir`. Loaded by core by file path;
stdlib and core modules only.

Copy mode ships from `harnesses/antigravity/agents/` exactly `<n>.md` for every configured agent
(git-tracked or not: uncommitted tune-generated agents must ship); any other entry there is not
shipped and is reported as a `skipped ...` log line. Symlink mode links the `agents` dir as a whole:
today's symlink install is a live view of the repo (new or re-tuned agents appear without a
reinstall), and per-file links would freeze the agent set at install time. The residual (an extra
file in that dir is visible through the link) is the accepted live-tree risk of design §5 item 13.
"""

import json
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any, Mapping

import _harness
import _install_lib
import _render

NAME = "antigravity"
LABEL = "Antigravity"
CLI_FEATURES: frozenset[str] = frozenset()

_HARNESS_REL = Path("harnesses") / NAME
_AGENTS_REL = _HARNESS_REL / "agents"
_HARNESS_ENTRIES = ("agents", "hooks.json", "plugin.json")
_MANIFEST = "plugin.json"
_AGENT_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")
_BRAND_PREFIXES = ("antigravity", "gemini", "claude", "cursor")


# ---------------------------------------------------------------------------
# Plugin layout (design §3.5)
# ---------------------------------------------------------------------------
def plugin_layout(repo_root: Path) -> list[tuple[str, Path]]:
    """`(destination name, source path)` pairs, sorted by destination.

    Harness-owned `plugin.json`, `hooks.json` and `agents` from `harnesses/antigravity/`, plus
    every core pass-through entry (git-tracked top-level names minus the core exclusions).
    """
    root = Path(repo_root).resolve()
    hdir = root / _HARNESS_REL
    layout = {name: hdir / name for name in _HARNESS_ENTRIES}
    for name in _install_lib.pass_through_entries(root):
        if name not in layout:
            layout[name] = root / name
    return sorted(layout.items())


def _plugin_base(req: Any) -> Path:
    if req.target_dir is not None:
        return Path(req.target_dir)
    if req.scope == "user":
        return Path.home() / ".gemini" / "config" / "plugins"
    if req.project is None:
        raise ValueError("--project is required for project scope.")
    return Path(req.project) / ".agents" / "plugins"


def _compose_order(layout: list[tuple[str, Path]]) -> list[tuple[str, Path]]:
    """`plugin.json` first, so an interrupted install stays reusable under D14."""
    return sorted(layout, key=lambda item: (item[0] != _MANIFEST, item[0]))


def install(req: Any) -> list[str]:
    """Install, uninstall or dry-run the composed plugin; returns today's log lines."""
    repo = Path(req.repo_root).resolve()
    dst = _plugin_base(req) / _install_lib.PLUGIN_NAME
    _check_agents_dir(repo)
    layout = plugin_layout(repo)
    sources = [src for _, src in layout]
    if req.uninstall:
        res = _install_lib.remove_plugin_dir(dst, repo, sources, req.dry_run)
        return [res] if res else [f"not installed: {dst}"]
    link = f"Antigravity link: [AI-DLC Agent Skills](customization://{_install_lib.PLUGIN_NAME})"
    if req.method not in ("copy", "symlink"):
        raise ValueError(f"unknown install method {req.method!r} (allowed: copy, symlink).")
    if req.dry_run:
        _install_lib.prepare_plugin_dir(dst, repo, sources, True)
        return [f"[dry-run] {req.method} {req.repo_root} -> {dst}", link]
    for name, src in layout:
        try:
            os.lstat(src)
        except FileNotFoundError as exc:
            raise ValueError(f"refusing to install: plugin source {src} is missing.") from exc
        except OSError as exc:
            raise ValueError(f"refusing to install: plugin source {src} could not be checked ({exc}).") from exc
    tracked = _install_lib.tracked_files(repo)
    shipped: list[Path] = []
    skipped: list[Path] = []
    if req.method == "copy":
        agents_dir = dict(layout)["agents"]
        shipped, skipped = _select_agent_files(repo, agents_dir, req.cfg)
        manifests = [src for name, src in layout if name in _HARNESS_ENTRIES and name != "agents"]
        passing = [src for name, src in layout if name not in _HARNESS_ENTRIES]
        _install_lib.check_source_symlinks(repo, manifests + shipped, None)
        _install_lib.check_source_symlinks(repo, passing, tracked)
    _install_lib.prepare_plugin_dir(dst, repo, sources, False)
    for name, src in _compose_order(layout):
        if req.method == "symlink":
            os.symlink(src, dst / name)
        elif name == "agents":
            _copy_agent_files(src, shipped, dst / name, repo)
        else:
            entry_tracked = None if name in _HARNESS_ENTRIES else tracked
            _install_lib.copy_plugin_entry(src, dst / name, repo, entry_tracked)
    notes = [f"skipped {path}: not a configured agent file (not shipped)" for path in skipped]
    return [f"{req.method}: {dst}", link, *notes]


def _check_agents_dir(repo: Path) -> None:
    """ValueError (before any write, in every method, dry-run and uninstall) when a component of
    `harnesses/antigravity/agents` is a symlink, unreadable, or exists as a non-directory.

    The same rule as core `check_artifact_path` applies to the generated agent files (U5 F-9).
    A missing agents dir is left to the install-time "source is missing" check.
    """
    current = repo
    for part in _AGENTS_REL.parts:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ValueError(f"refusing to install: {current} could not be checked ({exc}).") from exc
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"refusing to install: {current} is a symlink (harness dirs must be real directories).")
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"refusing to install: {current} is not a directory.")


def _check_real_dir_in_repo(directory: Path, base: Path, base_real: Path, verb: str) -> None:
    """Fail closed (ValueError) unless `directory` is a real directory inside `base_real`."""
    dir_real = _real(directory)
    try:
        st_dir = os.lstat(directory)
    except FileNotFoundError as exc:
        raise ValueError(f"refusing to {verb} {directory}: not a directory inside {base}.") from exc
    except OSError as exc:
        raise ValueError(f"refusing to {verb} {directory}: it could not be checked ({exc}).") from exc
    if stat.S_ISLNK(st_dir.st_mode) or not stat.S_ISDIR(st_dir.st_mode) or not dir_real.is_relative_to(base_real):
        raise ValueError(f"refusing to {verb} {directory}: not a directory inside {base}.")


def _lstat_regular_in_repo(path: Path, base: Path, base_real: Path, verb: str) -> None:
    """Fail closed (ValueError) unless `path` is a real regular file with real dir ancestors in `base`."""
    if path.is_relative_to(base):
        cur = base
        for part in path.relative_to(base).parts[:-1]:
            cur = cur / part
            try:
                st_dir = os.lstat(cur)
            except OSError as exc:
                raise ValueError(f"refusing to {verb} {path}: {cur} could not be checked ({exc}).") from exc
            if stat.S_ISLNK(st_dir.st_mode):
                raise ValueError(
                    f"refusing to {verb} {path}: {cur} is a symlink (harness dirs must be real directories)."
                )
            if not stat.S_ISDIR(st_dir.st_mode):
                raise ValueError(f"refusing to {verb} {path}: {cur} is not a directory.")
    try:
        st = os.lstat(path)
    except FileNotFoundError as exc:
        raise ValueError(f"refusing to install: agent file {path} is missing.") from exc
    except OSError as exc:
        raise ValueError(f"refusing to {verb} {path}: it could not be checked ({exc}).") from exc
    if stat.S_ISLNK(st.st_mode):
        if not _real(path).is_relative_to(base_real):
            raise ValueError(f"refusing to {verb} {path}: it is a symlink resolving outside {base}.")
        raise ValueError(f"refusing to {verb} {path}: it is a symlink (agent files must be generated regular files).")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"refusing to {verb} {path}: not a regular file.")
    if not _real(path).is_relative_to(base_real):
        raise ValueError(f"refusing to {verb} {path}: it resolves outside {base}.")


def _select_agent_files(repo: Path, agents_dir: Path, cfg: Mapping[str, Any]) -> tuple[list[Path], list[Path]]:
    """`(files to ship, entries skipped)` of the harness agents dir: `<n>.md` per configured agent.

    ValueError (before any write) when cfg names no agents or an invalid name, when the agents dir
    or a configured agent file resolves outside the repo, when an agent file is missing, unreadable,
    a symlink (even in-repo: tune.py writes regular files, so a link could only smuggle in another
    file such as an ignored `.env.local`) or not a regular file, or when the agents dir cannot be
    listed.
    """
    agents = cfg.get("agents") if isinstance(cfg, Mapping) else None
    if not isinstance(agents, Mapping) or not agents:
        raise ValueError("refusing to install: the config names no agents.")
    repo_real = _real(repo)
    wanted: dict[str, Path] = {}
    for name in agents:
        if not isinstance(name, str) or not _AGENT_NAME.fullmatch(name):
            raise ValueError(f"refusing to install: {name!r} is not a valid agent name.")
        wanted[f"{name}.md"] = agents_dir / f"{name}.md"
    _check_real_dir_in_repo(agents_dir, repo, repo_real, "copy")
    for path in wanted.values():
        _lstat_regular_in_repo(path, repo, repo_real, "copy")
    try:
        entries = sorted(os.listdir(agents_dir))
    except OSError as exc:
        raise ValueError(f"refusing to copy {agents_dir}: it could not be listed ({exc}).") from exc
    skipped = [agents_dir / entry for entry in entries if entry not in wanted]
    return [wanted[key] for key in sorted(wanted)], skipped


def _real(path: Path) -> Path:
    """`path.resolve()` that fails closed (symlink loop / unreadable) with ValueError."""
    try:
        return Path(path).resolve(strict=True)
    except FileNotFoundError:
        try:
            return Path(path).resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"refusing to install: {path} cannot be resolved ({exc}).") from exc
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"refusing to install: {path} cannot be resolved ({exc}).") from exc


def _copy_agent_files(src_dir: Path, files: list[Path], dst_dir: Path, repo: Path) -> None:
    """Copy the selected agent files into a fresh `dst_dir` (dir metadata as `copytree` does)."""
    repo_real = _real(repo)
    _check_real_dir_in_repo(src_dir, repo, repo_real, "copy")
    for path in files:
        _lstat_regular_in_repo(path, repo, repo_real, "copy")
    dst_dir.mkdir()
    for path in files:
        _lstat_regular_in_repo(path, repo, repo_real, "copy")
        _install_lib.copy_plugin_entry(path, dst_dir / path.name, repo, None)
    _check_real_dir_in_repo(src_dir, repo, repo_real, "copy")
    try:
        shutil.copystat(src_dir, dst_dir, follow_symlinks=False)
    except OSError as exc:
        raise ValueError(f"refusing to copy {src_dir}: metadata could not be copied ({exc}).") from exc


# ---------------------------------------------------------------------------
# Agent rendering (ADR-007, D4)
# ---------------------------------------------------------------------------
def render_agent(repo_root: Path, name: str, cfg: Mapping[str, Any], overlay: Mapping[str, Any]) -> str:
    """Antigravity agent document for `name`: core config + overlay `agent_runtime` (D4).

    Body prose outside the tuning markers comes from the core role file `agents/<name>.md`.
    ValueError if the overlay has no `agent_runtime` entry for the agent.
    """
    agents = cfg["agents"]
    if name not in agents:
        raise ValueError(f"{name}: not a configured agent")
    eff = _harness.effective_agent(name, agents[name], overlay)
    runtime = eff["runtime"]
    if runtime is None:
        raise ValueError(f"{_HARNESS_REL.as_posix()} overlay: agent_runtime.agents.{name}: missing")
    spec = dict(eff)
    spec["model"] = eff["native_model"]
    core_file = Path(repo_root) / "agents" / f"{name}.md"
    existing = core_file.read_text(encoding="utf-8") if core_file.is_file() else None
    return _render.render_agent_document(
        name,
        spec,
        dict(cfg),
        existing,
        runtime=runtime,
        overlay_instructions=eff["overlay_instructions"],
    )


def generated_artifacts(repo_root: Path, cfg: Mapping[str, Any], overlay: Mapping[str, Any]) -> dict[Path, str | None]:
    """`harnesses/antigravity/agents/<n>.md` for every configured agent (core path-checks them)."""
    root = Path(repo_root)
    return {
        root / _AGENTS_REL / f"{name}.md": render_agent(root, name, cfg, overlay)
        for name in cfg["agents"]
    }


def custom_agent_files(repo_root: Path, name: str) -> list[Path]:
    """Files `tune.py reset` may delete for a custom agent: only its generated agent file."""
    if not isinstance(name, str) or not _AGENT_NAME.fullmatch(name):
        raise ValueError(f"{name!r}: not a valid agent name")
    return [Path(repo_root) / _AGENTS_REL / f"{name}.md"]


# ---------------------------------------------------------------------------
# Validation (remaining plugin.json rules; allow-lists and hook floor are core)
# ---------------------------------------------------------------------------
def _regular_file_problem(
    base: Path, rel_parts: tuple[str, ...], label: str, *, anchor: Path | None = None
) -> str | None:
    """Error mentioning `label` unless `base/rel_parts` is a non-symlink regular file under `anchor`."""
    cur = base
    for idx, part in enumerate(rel_parts):
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return f"{label} does not exist."
        except NotADirectoryError:
            return f"{label} must be a regular file."
        except OSError as exc:
            return f"{label} could not be checked ({exc})."
        if stat.S_ISLNK(st.st_mode):
            return f"{label} path must not contain a symlink."
        if idx < len(rel_parts) - 1 and not stat.S_ISDIR(st.st_mode):
            return f"{label} parent is not a directory."
    if not stat.S_ISREG(st.st_mode):
        return f"{label} must be a regular file."
    try:
        anchor_real = _real(anchor if anchor is not None else base)
        path_real = _real(cur)
    except ValueError as exc:
        return f"{label} cannot be resolved ({exc})."
    if not path_real.is_relative_to(anchor_real):
        return f"{label} resolves outside expected root."
    return None


def _logo_problem(logo: Any, layout: Mapping[str, Path]) -> str | None:
    if not isinstance(logo, str) or not logo or logo.startswith("/") or "://" in logo:
        return "'logo' must be a relative file path inside the plugin."
    parts = Path(logo).parts
    if not parts or any(p in ("", ".", "..") for p in parts) or "\\" in logo:
        return "'logo' must be a relative file path inside the plugin."
    source = layout.get(parts[0])
    if source is None:
        return f"Logo file is not part of the installed plugin: {logo}"
    return _regular_file_problem(source.parent, (source.name, *parts[1:]), f"Logo file {logo}", anchor=source)


def validate(repo_root: Path, cfg: Mapping[str, Any], overlay: Mapping[str, Any], report: Any) -> None:
    """Remaining `plugin.json` checks: logo (resolved via `plugin_layout`), prompts, brand names."""
    rel = (_HARNESS_REL / _MANIFEST).as_posix()
    try:
        root = _real(Path(repo_root))
    except ValueError as exc:
        report.error(rel, f"Cannot resolve repository root for plugin.json: {exc}")
        return
    manifest_problem = _regular_file_problem(root, (_HARNESS_REL / _MANIFEST).parts, f"plugin.json manifest ({rel})")
    if manifest_problem:
        report.error(rel, manifest_problem)
        return
    path = root / _HARNESS_REL / _MANIFEST
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        report.error(rel, f"Invalid JSON in plugin.json: {exc}")
        return
    if not isinstance(data, dict):
        report.error(rel, "plugin.json root must be a JSON object.")
        return
    display = data.get("displayName", "")
    if isinstance(display, str) and display.lower().startswith(_BRAND_PREFIXES):
        report.warning(rel, f"Plugin 'displayName' ({display}) should not start with a platform brand prefix.")
    prompts = data.get("suggestedPrompts")
    if prompts is not None:
        if not isinstance(prompts, list) or len(prompts) > 3:
            report.error(rel, "'suggestedPrompts' must be a list of at most 3 strings.")
        elif any(not isinstance(item, str) or not item.strip() for item in prompts):
            report.error(rel, "Every entry in 'suggestedPrompts' must be a non-empty string.")
    if "logo" in data:
        problem = _logo_problem(data["logo"], dict(plugin_layout(root)))
        if problem:
            report.error(rel, problem)
