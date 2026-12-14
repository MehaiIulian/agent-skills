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


CC = adapter(CLAUDE)
AG = adapter(ANTIGRAVITY)
render_home_note = _install_lib.render_home_note
