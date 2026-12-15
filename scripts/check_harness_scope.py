#!/usr/bin/env python3
"""Phase-2 harness scope check (FR-11, BR-3; NFR-1, NFR-8).

A Phase-2 harness PR may change only its own ``harnesses/<h>/`` directory::

    check_harness_scope.py --harness <h> [--base main] [--head HEAD] [--repo <dir>]
    check_harness_scope.py --report [--harness <h>] [--base main] [--head HEAD] [--repo <dir>]

Lists the paths of ``git diff --no-renames --name-only <base>...<head>`` outside
``harnesses/<h>/`` and exits 1 if there are any. ``--report`` prints every
changed path as ``<class>\\t<path>`` (class: ``core`` or a registered harness)
and always exits 0. ``--no-renames`` lists both sides of a rename, so a file
moved out of core into the harness dir is still reported.

Revisions are validated with ``git rev-parse --verify --end-of-options
<rev>^{commit}``; only the resolved SHAs are used afterwards. Git runs with the
inherited ``GIT_*`` variables stripped and repository hooks disabled.

Needs ``git``. Exit codes: 0 in scope (or ``--report``), 1 out-of-scope paths,
2 missing git, not a git work tree (a bare repo included), or an invalid
revision.
Stdlib only.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from _harness import HARNESSES

DEFAULT_REPO = Path(__file__).resolve().parents[1]
SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
CORE = "core"


class ScopeError(Exception):
    """Missing git, not a work tree, or an invalid revision (exit 2)."""


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    git = shutil.which("git")
    if not git:
        raise ScopeError("git is required for check_harness_scope.py")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k == "GIT_EXEC_PATH"}
    return subprocess.run([git, "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
                          capture_output=True, shell=False, env=env)


def resolve_rev(repo: Path, rev: str) -> str:
    """NFR-8: ``rev`` must name a commit; return its full SHA."""
    proc = _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}")
    sha = proc.stdout.decode("ascii", "replace").strip()
    if proc.returncode != 0 or not SHA_RE.fullmatch(sha):
        raise ScopeError(f"invalid revision: {rev!r}")
    return sha


def changed_paths(repo: Path, base: str, head: str) -> list[str]:
    """Paths changed on ``head`` since its merge base with ``base`` (both sides of renames)."""
    probe = _git(repo, "rev-parse", "--is-inside-work-tree")
    if probe.returncode != 0 or probe.stdout.strip() != b"true":
        raise ScopeError(f"not a git work tree: {repo}")
    base_sha, head_sha = resolve_rev(repo, base), resolve_rev(repo, head)
    proc = _git(repo, "diff", "--no-renames", "--name-only", "-z", f"{base_sha}...{head_sha}", "--")
    if proc.returncode != 0:
        raise ScopeError(f"git diff failed (exit {proc.returncode})")
    return sorted({os.fsdecode(name) for name in proc.stdout.split(b"\0") if name})


def classify(path: str) -> str:
    """``core`` or the registered harness whose directory contains ``path``."""
    for harness in HARNESSES:
        if path.startswith(f"harnesses/{harness}/"):
            return harness
    return CORE


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Phase-2 harness scope check (FR-11).")
    parser.add_argument("--harness", choices=HARNESSES, help="the harness this branch may change")
    parser.add_argument("--base", default="main", help="base revision (default: main)")
    parser.add_argument("--head", default="HEAD", help="head revision (default: HEAD)")
    parser.add_argument("--report", action="store_true", help="classify every changed path; always exit 0")
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO, help="git checkout (default: this repo)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.report and not args.harness:
        parser.error("--harness is required unless --report is given")
    try:
        paths = changed_paths(args.repo, args.base, args.head)
    except ScopeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.report:
        for path in paths:
            print(f"{classify(path)}\t{path}")
        return 0
    outside = [path for path in paths if classify(path) != args.harness]
    for path in outside:
        print(path)
    verdict = f"{len(outside)} path(s) outside harnesses/{args.harness}/" if outside else "in scope"
    print(f"scope {args.harness}: {verdict}", file=sys.stderr)
    return 1 if outside else 0


if __name__ == "__main__":
    raise SystemExit(main())
