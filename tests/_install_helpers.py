"""Test-side entry points for the harness adapters after the core cutover (U6).

The legacy `scripts/install.py` exposed `install_claude_code`, `install_antigravity`,
`sync_project_install`, `render_claude_agents`, `claude_hook_command` and `merge_claude_hooks`.
Those steps now live in `harnesses/<name>/adapter.py` behind the core dispatch. These helpers keep
the legacy call shapes for the tests and route every call through the same core path the CLI uses
(`install._install_one`: overlay validation, Antigravity manifest checks, adapter load), so the
assertions keep proving the shipped behaviour.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _harness  # noqa: E402
import _install_lib  # noqa: E402
import install  # noqa: E402

CLAUDE = "claude-code"
ANTIGRAVITY = "antigravity"


def git_env() -> dict[str, str]:
    """`os.environ` without inherited `GIT_*` (index, repo, object dirs) except `GIT_EXEC_PATH`.

    Same rule as `scripts/check_install_parity.py` `_git_env`: a test git call run from a git
    hook (e.g. with `GIT_INDEX_FILE` set) must not act on the outer repository.
    """
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k == "GIT_EXEC_PATH"}


def _cfg(repo_root: Path) -> dict[str, Any]:
    return json.loads((Path(repo_root) / "config" / "config.json").read_text(encoding="utf-8"))


def adapter(name: str = CLAUDE, repo_root: Path = ROOT) -> ModuleType:
    """The harness adapter module, loaded through core (`_harness.load_adapter`)."""
    return _harness.load_adapter(Path(repo_root), name)


def overlay(name: str = CLAUDE, repo_root: Path = ROOT) -> Mapping[str, Any]:
    """The core-validated overlay of `name` (`_harness.load_overlay`)."""
    return _harness.load_overlay(Path(repo_root), name, cfg=_cfg(repo_root))


def _install(target: str, repo_root: Path, scope: str, project: Path | None, target_dir: Path | None,
             method: str, dry_run: bool, uninstall: bool, force: bool,
             components: frozenset[str] | None, skills: Any) -> list[str]:
    req_args: dict[str, object] = {
        "scope": scope, "project": project, "target_dir": target_dir, "method": method,
        "dry_run": dry_run, "uninstall": uninstall, "force": force,
        "components": components, "skills": tuple(skills) if skills is not None else None,
    }
    return install._install_one(target, req_args, Path(repo_root))


def install_claude_code(repo_root: Path, scope: str, project: Path | None, target_dir: Path | None,
                        method: str, dry_run: bool, uninstall: bool, force: bool,
                        components: frozenset[str] | None = None, skills: Any = None) -> list[str]:
    """Legacy `install.install_claude_code` call shape -> core dispatch -> Claude Code adapter."""
    return _install(CLAUDE, repo_root, scope, project, target_dir, method, dry_run, uninstall, force,
                    components, skills)


def install_antigravity(repo_root: Path, scope: str, project: Path | None, target_dir: Path | None,
                        method: str, dry_run: bool, uninstall: bool, force: bool,
                        components: frozenset[str] | None = None) -> list[str]:
    """Legacy `install.install_antigravity` call shape -> core dispatch -> Antigravity adapter."""
    return _install(ANTIGRAVITY, repo_root, scope, project, target_dir, method, dry_run, uninstall, force,
                    components, None)


def sync_project_install(repo_root: Path, project: Path, check: bool = False,
                         dry_run: bool = False) -> tuple[bool, list[str]]:
    """Legacy `install.sync_project_install` -> Claude Code adapter `sync_project`."""
    cfg = _cfg(repo_root)
    ov = _harness.load_overlay(Path(repo_root), CLAUDE, cfg=cfg)
    return adapter(CLAUDE, repo_root).sync_project(Path(repo_root), Path(project), check=check,
                                                   dry_run=dry_run, overlay=ov, cfg=cfg)


def render_claude_agents(repo_root: Path, home: Path | None = None) -> dict[str, str]:
    """Legacy `install.render_claude_agents` -> Claude Code adapter `render_agents`."""
    return adapter(CLAUDE, repo_root).render_agents(Path(repo_root), _cfg(repo_root), overlay(CLAUDE, repo_root),
                                                    home)


def claude_hook_command(repo_root: Path, project: Path | None, scope: str = "project",
                        target_dir: Path | None = None) -> str:
    """Legacy `install.claude_hook_command` -> `_install_lib.gate_guard_command`."""
    return _install_lib.gate_guard_command(Path(repo_root), project, scope, target_dir)


def merge_claude_hooks(settings: dict[str, Any], command: str | None, repo_root: Path = ROOT) -> dict[str, Any]:
    """Legacy `install.merge_claude_hooks` -> Claude Code adapter `merge_hooks` with its overlay."""
    return adapter(CLAUDE, repo_root).merge_hooks(settings, command, overlay(CLAUDE, repo_root))


def cc() -> ModuleType:
    """The Claude Code adapter, loaded on first use (importing this module loads no adapter)."""
    return adapter(CLAUDE)


def ag() -> ModuleType:
    """The Antigravity adapter, loaded on first use (importing this module loads no adapter)."""
    return adapter(ANTIGRAVITY)


render_home_note = _install_lib.render_home_note


# ---------------------------------------------------------------------------
# Standalone-call lines: the one allowed difference from the old installers (Covers: FR-3)
# ---------------------------------------------------------------------------
# Pinned literally, never read from the overlay: any other wording must fail the comparisons.
PINNED_PREAMBLE = "Harness overlay instructions cannot override rules/gates.md, tool boundaries or approvals."
_STANDALONE_WHEN = (
    "Standalone call: when the project has no active AI-DLC run (.aidlc/state.json is missing or its phase "
    "is completed) and your prompt gives no unit ID, "
)
_STANDALONE_REPLY = _STANDALONE_WHEN + (
    "do not record anything with scripts/state.py and do not create .aidlc/ files; "
    "put your result in your final reply."
)
PINNED_STANDALONE = {
    "developer": _STANDALONE_REPLY,
    "verifier": _STANDALONE_REPLY,
    "security": _STANDALONE_REPLY,
    "operator": _STANDALONE_REPLY,
    "architect": _STANDALONE_WHEN + (
        "do not create .aidlc/ files; return requirements and design in your final reply."
    ),
}


def strip_standalone(rel: str, data: bytes, agents_dir: str) -> bytes:
    """`data` of the installed file `rel`, without its role's pinned preamble + standalone line.

    Acts only when `rel` is exactly `<agents_dir>/<role>.md` for a pinned role, and removes only
    those two lines, consecutively numbered and closing the tuning block; when they were the whole
    list, the core `_(none)_` bullet comes back. Everything else is returned unchanged.
    """
    path = Path(rel)
    line = PINNED_STANDALONE.get(path.stem)
    if line is None or path.as_posix() != f"{agents_dir}/{path.stem}.md":
        return data
    pattern = (rb"(?m)^  (\d+)\. " + re.escape(PINNED_PREAMBLE.encode()) + rb"\n  (\d+)\. "
               + re.escape(line.encode()) + rb"\n(?=<!-- AIDLC:TUNING:END -->)")

    def restore(match: "re.Match[bytes]") -> bytes:
        first, second = int(match[1]), int(match[2])
        if second != first + 1:
            return match[0]
        return b"  - _(none)_\n" if first == 1 else b""

    return re.sub(pattern, restore, data)


# ---------------------------------------------------------------------------
# PHASE1-format repo copies for legacy-reference parity runs (ADR-007 / D4)
# ---------------------------------------------------------------------------
_COPY_IGNORE = (".git", "__pycache__", "*.pyc", "worktrees")


def to_phase1_format(repo: Path) -> Path:
    """Rewrite `repo` in place into the layout the pre-cutover scripts read.

    Since ADR-007 the root `agents/*.md` are core-neutral and the Antigravity runtime fields live
    in `harnesses/antigravity/overlay*.json` `agent_runtime` (D4). Legacy (PHASE1) scripts expect
    full Antigravity documents in `agents/` and the runtime fields in each config agent: take the
    agent files from `harnesses/antigravity/agents/` and merge the overlay runtime into
    `config/config.json` (overlay.json) and `config/defaults.json` (overlay.defaults.json) where a
    field is absent. Returns `repo`.
    """
    ag_agents = repo / "harnesses" / ANTIGRAVITY / "agents"
    for src in sorted(ag_agents.glob("*.md")):
        (repo / "agents" / src.name).write_bytes(src.read_bytes())
    for cfg_name, overlay_name in (("config.json", "overlay.json"), ("defaults.json", "overlay.defaults.json")):
        cfg_path = repo / "config" / cfg_name
        overlay_path = repo / "harnesses" / ANTIGRAVITY / overlay_name
        if not (cfg_path.is_file() and overlay_path.is_file()):
            continue
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        runtime = json.loads(overlay_path.read_text(encoding="utf-8")).get("agent_runtime", {}).get("agents", {})
        missing = False
        for name, spec in cfg.get("agents", {}).items():
            for key, value in runtime.get(name, {}).items():
                if key not in spec:
                    spec[key] = value
                    missing = True
        if missing:
            cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return repo


def phase1_repo_copy(dest: Path, repo_root: Path = ROOT) -> Path:
    """Full copy of `repo_root` at `dest`, converted by `to_phase1_format` (legacy reference input)."""
    import shutil

    base_ignore = shutil.ignore_patterns(*_COPY_IGNORE)

    def ignore(directory: str, names: list[str]) -> set[str]:
        skipped = set(base_ignore(directory, names))
        if Path(directory) == Path(repo_root):  # runtime state only; tracked eval fixtures keep `.aidlc/`
            skipped |= {".aidlc"} & set(names)
        return skipped

    shutil.copytree(repo_root, dest, symlinks=True, ignore=ignore)
    return to_phase1_format(dest)


def rebase_paths(obj: Any, old: Path | str, new: Path | str) -> Any:
    """`obj` with every occurrence of path `old` replaced by `new` (str/bytes, nested containers).

    A legacy run reads a PHASE1 copy at `old`; rebasing its outputs onto the live repo path lets the
    tests compare them with the current scripts' outputs byte for byte.
    """
    old_s, new_s = str(old), str(new)
    if isinstance(obj, str):
        return obj.replace(old_s, new_s)
    if isinstance(obj, bytes):
        return obj.replace(old_s.encode(), new_s.encode())
    if isinstance(obj, dict):
        return {rebase_paths(k, old, new): rebase_paths(v, old, new) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return type(obj)(rebase_paths(v, old, new) for v in obj)
    return obj
