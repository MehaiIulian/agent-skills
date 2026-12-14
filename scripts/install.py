#!/usr/bin/env python3
"""Install or export AI-DLC Agent Skills: core CLI and dispatch (ADR-001, design §3.1).

Every harness-specific step lives in `harnesses/<name>/adapter.py`. This script parses the
flags, validates the harness overlay (core, before any adapter is imported), runs the core
manifest checks for Antigravity, then loads only the requested adapter and calls its
`install(req)`. `all` runs one child process per registered harness (FR-18).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _harness  # noqa: E402

# CLI vocabulary of the `--only` flag (component names accepted on the command line).
INSTALL_COMPONENTS = ("skills", "agents", "rules", "hooks")
DEFAULT_COMPONENTS = frozenset({"skills", "agents", "rules"})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Install or export AI-DLC Agent Skills across coding agent platforms."
    )
    parser.add_argument(
        "target",
        choices=[*_harness.HARNESSES, "all"],
    )
    parser.add_argument(
        "--scope",
        choices=["user", "project"],
        default=None,
        help="Install scope. Default: 'project' when --project is given, otherwise 'user'.",
    )
    parser.add_argument("--project", help="Target project directory (for project scope).")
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


def _child_argv(target: str, args: argparse.Namespace, repo_root: Path, project: Path | None) -> list[str]:
    """argv of one `all` child: every set option as a single `--opt=value` token (FR-18, N10)."""
    argv = [sys.executable, str(Path(__file__).resolve()), target]
    if args.scope is not None:
        argv.append(f"--scope={args.scope}")
    if project is not None:
        argv.append(f"--project={project}")
    argv.append(f"--method={args.method}")
    for flag in ("dry_run", "uninstall", "force"):
        if getattr(args, flag):
            argv.append(f"--{flag.replace('_', '-')}")
    argv.append(f"--repo-root={repo_root}")
    return argv


def _run_all(args: argparse.Namespace, repo_root: Path, project: Path | None) -> int:
    for target in _harness.HARNESSES:
        sys.stdout.flush()
        sys.stderr.flush()
        code = subprocess.run(_child_argv(target, args, repo_root, project), shell=False, check=False).returncode
        if code != 0:
            return code
    return 0


def _read_json(path: Path, rel: str) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"{rel}: missing") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{rel}: unreadable: {exc}") from None


def check_antigravity_manifests(repo_root: Path) -> None:
    """Fail closed on a bad `plugin.json` allow-list or hook floor (U5 security r1 #2/#3)."""
    hdir = _harness.harness_dir(repo_root, "antigravity")
    problems: list[tuple[str, str]] = []
    rel = "harnesses/antigravity/plugin.json"
    problems += _harness.check_plugin_manifest(_read_json(hdir / "plugin.json", rel), rel)
    rel = "harnesses/antigravity/hooks.json"
    problems += _harness.validate_hook_wiring("antigravity", _read_json(hdir / "hooks.json", rel), rel, None)
    if problems:
        raise ValueError("; ".join(f"{field}: {msg}" for field, msg in problems))


def _install_one(target: str, req_args: dict[str, object], repo_root: Path) -> list[str]:
    cfg = _read_json(repo_root / "config" / "config.json", "config/config.json")
    overlay = _harness.load_overlay(repo_root, target, cfg=cfg)  # core validation before any adapter
    if target == "antigravity" and not req_args["uninstall"]:
        check_antigravity_manifests(repo_root)
    module = _harness.load_adapter(repo_root, target)
    req = _harness.InstallRequest(repo_root=repo_root, overlay=overlay, cfg=cfg, **req_args)
    return list(_harness.call_adapter(module, "install", req))


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    project = Path(args.project).resolve() if args.project else None
    target_dir = Path(args.target_dir).resolve() if args.target_dir else None
    explicit_scope = args.scope
    # Passing --project means "install into that project" unless --scope user is explicit,
    # so a project-targeted install can never silently land in the user's home config.
    if args.scope is None:
        args.scope = "project" if project is not None else "user"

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
    skills: tuple[str, ...] | None = None
    if args.skills is not None:
        if args.target != "claude-code":
            print("Error: --skills is only supported for the claude-code target.", file=sys.stderr)
            return 1
        skills = tuple(s.strip() for s in args.skills.split(",") if s.strip())
        if not skills:
            print("Error: --skills needs at least one skill name.", file=sys.stderr)
            return 1

    if args.target == "all":
        args.scope = explicit_scope
        return _run_all(args, repo_root, project)

    req_args: dict[str, object] = {
        "scope": args.scope, "project": project, "target_dir": target_dir, "method": args.method,
        "dry_run": args.dry_run, "uninstall": args.uninstall, "force": args.force,
        "components": components, "skills": skills,
    }
    try:
        logs = _install_one(args.target, req_args, repo_root)
    except (ValueError, OSError, _harness.AdapterIntegrityError) as exc:
        print(f"Error ({args.target}): {exc}", file=sys.stderr)
        return 1
    print(f"[{args.target}]")
    for line in logs:
        print(f"  {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
