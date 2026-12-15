"""Shared core install helpers for AI-DLC harness adapters (design §3.1, ADR-001, ADR-009).

Existing containment guards are copied verbatim from `install.py` (L3); new are the core-owned
hook command (BR-9) and the Antigravity plugin destination safety (BR-12: step-0
`check_plugin_destination`, `prepare_plugin_dir`, `remove_plugin_dir`) and git-tracked
pass-through (FR-4, N9). Stdlib only, Python 3.12 (NFR-1). Adapters import this module, never
`install` (which runs as `__main__`).
"""

from __future__ import annotations

import fnmatch
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

PLUGIN_NAME = "agent-skills"
# Claude Code-only files (".claude", "CLAUDE.md") never ship inside the Antigravity plugin copy.
PLUGIN_IGNORED_ENTRIES = {".git", "__pycache__", ".aidlc", "tests", ".pytest_cache", ".claude", "CLAUDE.md"}
# Name patterns a skill copy skips; `skill_copy_ignore` adds git directories (see there).
SKILL_COPY_IGNORED = (".git", "__pycache__", "*.pyc")
COMPONENT_DIRS = ("skills", "agents", "rules")
# Marks the AI-DLC gate_guard hook (same string as install.CLAUDE_HOOK_MARKER).
GATE_GUARD_MARKER = "scripts/hooks/gate_guard.py"

# ---------------------------------------------------------------------------
# Existing helpers and guards, verbatim from install.py (L3)
# ---------------------------------------------------------------------------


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
            shutil.copytree(src, dst, ignore=skill_copy_ignore)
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


# ---------------------------------------------------------------------------
# New core helpers (BR-9, BR-12, FR-4): hook command, step-0 destination check,
# plugin dir preparation/removal, git-tracked pass-through and copy.
# ---------------------------------------------------------------------------

ANTIGRAVITY_GATE_GUARD_COMMAND = "python3 ./scripts/hooks/gate_guard.py"

# Never part of the composed Antigravity plugin's pass-through entries (design §3.5, L2).
PLUGIN_EXCLUDED_ENTRIES = frozenset(
    {
        ".git", "__pycache__", ".aidlc", "tests", ".pytest_cache", ".claude", "CLAUDE.md",
        ".agents", "harnesses", "agents", "plugin.json", "hooks.json",
    }
)

_GIT_TIMEOUT_SECONDS = 60
# Variables that would point git at another repository than `-C <repo>`.
_GIT_REDIRECT_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                     "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES")
# Variables that change how `:(literal,icase)` pathspecs match (R2-2 / MEDIUM-1): with
# GIT_LITERAL_PATHSPECS=1 the magic is read literally and a tracked destination matches nothing.
_GIT_PATHSPEC_ENV = ("GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS",
                     "GIT_ICASE_PATHSPECS")


def gate_guard_command(
    repo_root: Path,
    project: Path | None,
    scope: str = "project",
    target_dir: Path | None = None,
) -> str:
    """Core-owned Claude Code hook command (BR-9); same strings as `install.claude_hook_command`.

    `$CLAUDE_PROJECT_DIR` only for a project-scope self-install (no `--target-dir`); the absolute
    script path otherwise, plus `--user-scope` for user scope.
    """
    if is_self_install(repo_root, project, scope, target_dir):
        return f'python3 "$CLAUDE_PROJECT_DIR"/{GATE_GUARD_MARKER}'
    command = f'python3 "{(repo_root / GATE_GUARD_MARKER).resolve()}"'
    return f"{command} --user-scope" if scope == "user" else command


def _run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[bytes] | None:
    """Run `git -C <repo> <args>` without a shell; None when git cannot run at all."""
    env = {
        k: v for k, v in os.environ.items() if k not in _GIT_REDIRECT_ENV + _GIT_PATHSPEC_ENV
    }
    try:
        return subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            shell=False,
            env=env,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _git_failure(proc: subprocess.CompletedProcess[bytes]) -> str:
    """` (<first stderr line>)` of a failed git call, or "" when git wrote nothing (R2-3)."""
    lines = os.fsdecode(proc.stderr or b"").strip().splitlines()
    return f" ({lines[0].strip()})" if lines else ""


def _lstat_id(path: Path) -> tuple[int, int] | None:
    """`(st_dev, st_ino)` of `path` itself (never followed); None if nothing is there.

    Any other lstat failure (e.g. an untraversable parent, which Python 3.12 `Path.exists()`
    raises as PermissionError) fails closed with ValueError.
    """
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise ValueError(f"refusing to use {path}: it could not be checked ({exc}).") from exc
    return (st.st_dev, st.st_ino)


def _chain_index(path: Path, root_id: tuple[int, int] | None) -> int | None:
    """Index in `[path, *path.parents]` of the entry whose identity is `root_id`, else None."""
    if root_id is None:
        return None
    for idx, node in enumerate([path, *path.parents]):
        if _lstat_id(node) == root_id:
            return idx
    return None


def _inside(path: Path, root_id: tuple[int, int] | None) -> bool:
    """`path` (absolute, resolved ancestors) is the object `root_id` or lies under it."""
    return _chain_index(path, root_id) is not None


def _resolve(path: Path) -> Path:
    """`path.resolve()` that fails closed: a symlink loop (RuntimeError on Python 3.12) or any
    OSError becomes ValueError."""
    try:
        return path.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"refusing to use {path}: it could not be resolved ({exc}).") from exc


def _resolved_id(path: Path) -> tuple[int, int] | None:
    return _lstat_id(_resolve(path))


def _is_dir(path: Path) -> bool:
    """`Path.is_dir()` (symlinks followed) that fails closed: False only when nothing is there,
    ValueError for any other stat error (Python 3.12 raises PermissionError, 3.14 hides it)."""
    try:
        return stat.S_ISDIR(os.stat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise ValueError(f"refusing to use {path}: it could not be checked ({exc}).") from exc


def _read_git_pointer(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"refusing to use the repository: {path} could not be read ({exc}).") from exc


def _parse_git_common_dir(repo_root: Path) -> Path:
    """Stdlib reading of the git common dir (no git binary): `.git` dir, or a `.git` file's
    `gitdir:` line (relative to `repo_root`), then that dir's `commondir` file if present.
    Unparsable, or not landing on an existing directory (stale pointer, LOW-1): ValueError."""
    dotgit = repo_root / ".git"
    if _is_dir(dotgit):
        gitdir = dotgit
    else:
        text = _read_git_pointer(dotgit)
        line = text.splitlines()[0] if text else ""
        if not line.startswith("gitdir:") or not line[len("gitdir:"):].strip():
            raise ValueError(f"refusing to use the repository: {dotgit} has no `gitdir:` line.")
        gitdir = repo_root / line[len("gitdir:"):].strip()
    commondir = gitdir / "commondir"
    if _lstat_id(commondir) is not None:
        pointer = _read_git_pointer(commondir)
        if not pointer:
            raise ValueError(f"refusing to use the repository: {commondir} is empty.")
        gitdir = gitdir / pointer
    common = _resolve(gitdir)
    if not _is_dir(common):
        raise ValueError(f"refusing to use the repository: its git directory {common} does not exist.")
    return common


def _git_common_dir(repo_root: Path) -> Path | None:
    """Resolved git common dir of `repo_root`; None when it has no `.git` entry (no git repo).

    `git rev-parse --git-common-dir` when git runs; the stdlib parse when git cannot run at all;
    ValueError when `.git` exists but rev-parse fails (fail closed, F-3).
    """
    if _lstat_id(repo_root / ".git") is None:
        return None
    proc = _run_git(repo_root, "rev-parse", "--git-common-dir")
    if proc is None:
        return _parse_git_common_dir(repo_root)
    out = os.fsdecode(proc.stdout).strip()
    if proc.returncode != 0 or not out:
        raise ValueError(
            f"refusing to use {repo_root}: `git rev-parse --git-common-dir` failed{_git_failure(proc)}."
        )
    return _resolve(repo_root / out)


def _tracked_inside(repo_root: Path, rel: Path) -> bool:
    """True when git lists a tracked file at or under `rel` (case-insensitive, M-2); False
    without git."""
    if _lstat_id(repo_root / ".git") is None:
        return False
    proc = _run_git(repo_root, "ls-files", "-z", "--", ":(literal,icase)" + rel.as_posix())
    if proc is None:
        return False
    if proc.returncode != 0:
        raise ValueError(
            f"refusing to install into {repo_root / rel}: git ls-files failed{_git_failure(proc)}."
        )
    return bool(proc.stdout)


def _check_real(real: Path, dst: Path, repo_root: Path, layout_sources: list[Path]) -> None:
    repo = _resolve(repo_root)
    repo_id = _lstat_id(repo)
    real_id = _lstat_id(real)

    def refuse(reason: str) -> None:
        raise ValueError(f"refusing to install into or remove {dst}: {reason}.")

    if real_id is not None and real_id == repo_id:
        refuse(f"it is the repository root {repo}")
    if _inside(repo, real_id):
        refuse(f"it is an ancestor of the repository {repo}")
    common = _git_common_dir(repo_root)
    if common is not None:
        if _inside(real, _lstat_id(common)):
            refuse(f"it lies inside the git directory {common}")
        if _inside(common, real_id):
            refuse(f"it is the git directory {common} or one of its ancestors")
    for source in layout_sources:
        if _inside(real, _resolved_id(source)):
            refuse(f"it lies inside the plugin source {source}")
    repo_idx = _chain_index(real, repo_id)
    if repo_idx is not None:
        rel = Path(*real.parts[len(real.parts) - repo_idx:])
        if not _under_agents(repo, real, rel):
            refuse(f"inside {repo} only destinations under {repo / '.agents'} are allowed")
        if _tracked_inside(repo_root, rel):
            refuse(f"it contains files tracked by git in {repo}")
    try:
        st = os.lstat(real)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError as exc:
        refuse(f"it could not be checked ({exc})")
    if stat.S_ISLNK(st.st_mode):
        return
    if not stat.S_ISDIR(st.st_mode):
        refuse("it is not a directory or a symlink (a regular or special file is never removed)")
    if _lstat_id(real / ".git") is not None:
        refuse("it contains a .git entry (a git clone or worktree)")
    _check_reusable(real, refuse)


def _under_agents(repo: Path, real: Path, rel: Path) -> bool:
    """BR-5/D3: inside the repo only destinations strictly under `<repo>/.agents` are allowed.

    `.agents` present: identity walk over the existing ancestors of `real`. Absent (a fresh
    clone, R2-1): `rel` must start with exactly `.agents` and name something below it.
    """
    agents_id = _lstat_id(repo / ".agents")
    if agents_id is None:
        return len(rel.parts) >= 2 and rel.parts[0] == ".agents"
    agents_idx = _chain_index(real, agents_id)
    return agents_idx is not None and agents_idx >= 1


def _check_reusable(real: Path, refuse: Any) -> None:
    """D14: an existing real directory is emptied or removed only when it is empty or has a
    top-level `plugin.json` (a previous plugin install) that is a regular file or a symlink
    (symlink-method install, HIGH-1); the symlink is never followed, a directory is refused."""
    try:
        names = os.listdir(real)
        if not names:
            return
        marker = os.lstat(real / "plugin.json") if "plugin.json" in names else None
    except OSError as exc:
        refuse(f"it could not be checked ({exc})")
    if marker is None or not (stat.S_ISREG(marker.st_mode) or stat.S_ISLNK(marker.st_mode)):
        refuse(
            "it is a non-empty directory without a top-level plugin.json, so it is not a previous "
            "plugin install; if it is a leftover of an interrupted install, remove it manually"
        )


def check_plugin_destination(dst: Path, repo_root: Path, layout_sources: list[Path]) -> None:
    """Step 0 (BR-12, H4, N1, N4, HIGH-1/D12, D14): raise ValueError unless `dst` is a safe
    plugin dir.

    Runs before any unlink, rmtree, mkdir or write, for install, uninstall and dry-run. The
    parent is resolved, `dst` itself is never followed, and "is/inside" is decided by
    `(st_dev, st_ino)` identity over the existing ancestors, never by string prefix. An existing
    real directory must be empty or hold a top-level `plugin.json` (D14); a regular or special
    file is refused (D15); a symlink is accepted here and later only unlinked.
    """
    if dst.name in ("", ".", ".."):
        raise ValueError(f"refusing to install into or remove {dst}: it has no plain final name.")
    real = _resolve(dst.parent) / dst.name
    _check_real(real, dst, repo_root, layout_sources)


def prepare_plugin_dir(
    dst: Path, repo_root: Path, layout_sources: list[Path], dry_run: bool
) -> None:
    """Leave `dst` as an empty real directory (install). `dry_run` runs step 0 only.

    Step 0 (which refuses a regular or special file, D15); a symlink (legacy whole-repo link) is
    unlinked, never followed; a real dir is emptied entry by entry (`_guard(follow=False)`,
    unlink or stdlib `rmtree`); mkdir; then step 0 again on the result.
    """
    check_plugin_destination(dst, repo_root, layout_sources)
    if dry_run:
        return
    try:
        st = os.lstat(dst)
    except (FileNotFoundError, NotADirectoryError):
        st = None
    if st is not None:
        if stat.S_ISDIR(st.st_mode):
            base = dst.resolve()
            for entry in sorted(dst.iterdir()):
                _guard(entry, base, follow=False)
                if stat.S_ISDIR(os.lstat(entry).st_mode):
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
        else:
            dst.unlink()
    dst.mkdir(parents=True, exist_ok=True)
    st = os.lstat(dst)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise ValueError(f"refusing to install into {dst}: it is not a real directory.")
    check_plugin_destination(dst, repo_root, layout_sources)


def remove_plugin_dir(
    dst: Path, repo_root: Path, layout_sources: list[Path], dry_run: bool
) -> str | None:
    """Uninstall: step 0, then today's `_remove_path` (unlinks a symlink, rmtrees a real dir)."""
    check_plugin_destination(dst, repo_root, layout_sources)
    return _remove_path(dst, dry_run)


def _is_regular_file(path: Path) -> bool:
    """`Path.is_file()` (symlinks followed) that fails closed like `_is_dir`."""
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise ValueError(f"refusing to use {path}: it could not be checked ({exc}).") from exc


def _is_git_dir(node: Path) -> bool:
    """git's own test for a git directory: a `HEAD` file plus `objects/` and `refs/` directories."""
    return _is_regular_file(node / "HEAD") and _is_dir(node / "objects") and _is_dir(node / "refs")


def skill_copy_ignore(directory: str, names: list[str]) -> set[str]:
    """`shutil.copytree` ignore callable for a skill copy (and the claude-code drift hash).

    U11 verifier r1 F-1, r2 F-4 / security r2 L-5. Skips the `SKILL_COPY_IGNORED` names (any
    `.git` file, directory or symlink), every entry that is a git directory by `_is_git_dir`
    (symlinks followed, as copytree follows them: a bare repository, a symlink to one) and, when
    the listed directory is itself a git directory (only the skill root can be, every other one is
    skipped by its parent), its `HEAD` file. Guarantee: no `.git` entry and no directory that
    `_is_git_dir` accepts, the root included, is ever produced in the copy, so the M-1 / git-dir
    target checks never refuse the next install, uninstall or sync because of the install's own
    output. A target that already holds one stays refused. Fails closed (ValueError) when an
    entry cannot be checked.
    """
    ignored = set(shutil.ignore_patterns(*SKILL_COPY_IGNORED)(directory, names))
    ignored.update(name for name in names if _is_git_dir(Path(directory, name)))
    if "HEAD" in names and _is_git_dir(Path(directory)):
        ignored.add("HEAD")
    return ignored


def _enclosing_git_dir(real: Path) -> Path | None:
    """The first of `real` and its existing ancestors that looks like a git directory, else None.
    Catches any repository's `.git`, a bare repository or a linked worktree's git dir under the
    common dir."""
    for node in (real, *real.parents):
        if _lstat_id(node) is None or not _is_dir(node):
            continue
        if _is_git_dir(node):
            return node
    return None


def _git_dir_label(git_dir: Path) -> str:
    """L-4: the resolved git dir, plus the path it was reached through when that differs."""
    resolved = _resolve(git_dir)
    return str(resolved) if resolved == git_dir else f"{resolved} (via {git_dir})"


def _nested_git_entry(real: Path) -> str | None:
    """M-1: walk the real directory `real` (symlinks never followed) and describe the first `.git`
    entry (file, directory or symlink) or git directory found below it, else None. A directory
    that cannot be listed fails closed with ValueError."""

    def fail(exc: OSError) -> None:
        raise ValueError(f"refusing to use {real}: {exc.filename} could not be checked ({exc}).") from exc

    for dirpath, dirnames, filenames in os.walk(real, onerror=fail, followlinks=False):
        if ".git" in dirnames or ".git" in filenames:
            return f"it contains a .git entry at {Path(dirpath, '.git')} (a repository, not an AI-DLC entry)"
        for name in dirnames:
            node = Path(dirpath, name)
            if not os.path.islink(node) and _is_git_dir(node):
                return f"it contains the git directory {node}"
    return None


def check_claude_destination(
    base: Path,
    repo_root: Path,
    *,
    project: Path | None = None,
    user_scope: bool = False,
    layout_sources: Iterable[Path] = (),
) -> None:
    """D17 (U6 security r1 M1): raise ValueError unless `base` is a safe Claude Code install base.

    Called by the claude-code adapter before any write (install, dry-run, uninstall, sync) with
    the user base (`~/.claude`), an explicit `--target-dir`, or, for project scope, the base
    `<project>/.claude` together with `project=<project>`. `base` is resolved (a symlinked
    `~/.claude` is judged by its target) and "is/inside" is decided by `(st_dev, st_ino)` identity
    over the existing ancestors (D12 helpers). Refused: a base inside any git directory, the
    source repo's git common dir or an ancestor of it, a base that is or lies inside the source
    repo or a layout source (except the self-install `<repo>/.claude` with `project=<repo>`), and,
    outside project scope, a real directory containing a `.git` entry (a repository root). An
    explicit `--target-dir` base (neither `project` nor `user_scope`) must also not contain the
    source repo (L-2, e.g. `<main>/.claude` above a nested linked worktree).

    D17a: `user_scope=True` (the resolved user `~/.claude`, never `--target-dir`) is exempt like
    `<project>/.claude`: it may be a git repo itself (dotfiles) or an ancestor of the source repo /
    git common dir. Its write targets are then checked one by one (`check_claude_targets`).
    """
    real = _resolve(base)
    repo = _resolve(repo_root)
    real_id = _lstat_id(real)

    def refuse(reason: str) -> None:
        raise ValueError(f"refusing to install into or remove {base}: {reason}.")

    common = _git_common_dir(repo_root)
    if common is not None:
        if _inside(real, _lstat_id(common)):
            refuse(f"it lies inside the git directory {common}")
        if not user_scope and _inside(common, real_id):
            refuse(f"it is the git directory {common} or one of its ancestors")
    git_dir = _enclosing_git_dir(real)
    if git_dir is not None:
        refuse(f"it lies inside the git directory {_git_dir_label(git_dir)}")
    self_install = project is not None and _resolve(project) == repo and real == repo / ".claude"
    if not self_install:
        if _inside(real, _lstat_id(repo)):
            refuse(f"it is or lies inside the source repository {repo}")
        if project is None and not user_scope and _inside(repo, real_id):
            # L-2: an explicit --target-dir base never contains the source repo.
            refuse(f"it contains the source repository {repo}")
        for source in layout_sources:
            if _inside(real, _resolved_id(source)):
                refuse(f"it lies inside the layout source {source}")
    if project is None and not user_scope and _is_dir(real) and _lstat_id(real / ".git") is not None:
        refuse("it contains a .git entry (a repository root, not a Claude Code directory)")


def check_claude_targets(
    targets: Iterable[tuple[Path, bool]],
    repo_root: Path,
    *,
    layout_sources: Iterable[Path] = (),
    self_install: bool = False,
) -> None:
    """D17a: raise ValueError unless every Claude Code write/removal target is safe.

    `targets` are `(path, follow)` pairs: `follow=True` for files that are written through a
    symlink (resolved fully), `False` for skill entries (a symlink is unlinked, never followed, so
    only the parent is resolved). A target must not be, contain, or lie inside the source repo
    (allowed inside it for the self-install), a layout source, the git common dir or any git
    directory; an existing `follow=True` target must be a regular file (L-1), and a real directory
    target must hold no `.git` entry or git directory at any depth (M-1). Writes nothing.
    """
    repo = _resolve(repo_root)
    repo_id = _lstat_id(repo)
    common = _git_common_dir(repo_root)
    common_id = None if common is None else _lstat_id(common)
    sources = [(source, _resolved_id(source)) for source in layout_sources]
    for path, follow in targets:
        _present(path)  # an uncheckable target keeps the install's "<path> could not be checked"
        real = _resolve(path) if follow else _resolve(path.parent) / path.name
        real_id = _lstat_id(real)

        def refuse(reason: str) -> None:
            raise ValueError(f"refusing to write or remove {path}: {reason}.")

        if _inside(repo, real_id) or (not self_install and _inside(real, repo_id)):
            refuse(f"it is, contains or lies inside the source repository {repo}")
        if common is not None and (_inside(real, common_id) or _inside(common, real_id)):
            refuse(f"it is, contains or lies inside the git directory {common}")
        git_dir = _enclosing_git_dir(real)
        if git_dir is not None:
            refuse(f"it lies inside the git directory {_git_dir_label(git_dir)}")
        for source, source_id in sources:
            if _inside(real, source_id) or _inside(_resolve(source), real_id):
                refuse(f"it is, contains or lies inside the layout source {source}")
        if real_id is None:
            continue
        if follow and not _is_regular_file(real):
            refuse("it exists and is not a regular file")  # L-1: a directory, FIFO, socket...
        if not os.path.islink(real) and _is_dir(real):
            nested = _nested_git_entry(real)  # M-1: any depth, symlinks never followed
            if nested is not None:
                refuse(nested)


def tracked_files(repo_root: Path) -> frozenset[str] | None:
    """POSIX paths tracked by git (`git ls-files -z`, no shell); None only without `.git` or when
    git cannot run; ValueError when git runs and fails (M-4: never fall back to the working tree)."""
    if _lstat_id(repo_root / ".git") is None:
        return None
    proc = _run_git(repo_root, "ls-files", "-z")
    if proc is None:
        return None
    if proc.returncode != 0:
        raise ValueError(
            f"refusing to list the files of {repo_root}: git ls-files failed{_git_failure(proc)}."
        )
    return frozenset(os.fsdecode(p) for p in proc.stdout.split(b"\0") if p)


def pass_through_entries(repo_root: Path) -> list[str]:
    """Top-level repo entries shipped as-is in the composed plugin, sorted (NFR-4).

    With git: first components of the tracked files that exist in the working tree. Without
    git: today's working-tree listing. Minus `PLUGIN_EXCLUDED_ENTRIES` and `*.pyc`.
    """
    tracked = tracked_files(repo_root)
    if tracked is not None:
        names = {p.split("/", 1)[0] for p in tracked}
        names = {n for n in names if _lstat_id(repo_root / n) is not None}
    else:
        names = {p.name for p in repo_root.iterdir()}
    return sorted(n for n in names if n not in PLUGIN_EXCLUDED_ENTRIES and not fnmatch.fnmatch(n, "*.pyc"))


_PLUGIN_COPY_IGNORE = shutil.ignore_patterns(*PLUGIN_IGNORED_ENTRIES, "*.pyc")


def _tracked_dirs(tracked: frozenset[str]) -> frozenset[str]:
    dirs: set[str] = set()
    for path in tracked:
        parts = path.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            dirs.add("/".join(parts[:i]))
    return frozenset(dirs)


def _copy_filter(repo_root: Path, tracked: frozenset[str] | None) -> Any:
    """copytree `ignore` callable: today's patterns, plus (with git) tracked paths only (N9)."""
    repo = repo_root.resolve()
    keep = None if tracked is None else tracked | _tracked_dirs(tracked)

    def ignore(dirpath: str, names: list[str]) -> set[str]:
        ignored = set(_PLUGIN_COPY_IGNORE(dirpath, names))
        if keep is None:
            return ignored
        for name in names:
            if name in ignored:
                continue
            path = Path(dirpath, name)
            logical = os.path.relpath(path, repo_root)
            try:
                resolved = path.resolve().relative_to(repo).as_posix()
            except (ValueError, OSError, RuntimeError):
                resolved = None
            if Path(logical).as_posix() not in keep and resolved not in keep:
                ignored.add(name)
        return ignored

    return ignore


def check_source_symlinks(
    repo_root: Path, sources: list[Path], tracked: frozenset[str] | None
) -> None:
    """ValueError if anything that would be copied from `sources` is a symlink resolving outside
    the repo (L2). In-repo symlinks are followed (and their targets checked in turn)."""
    repo_id = _lstat_id(_resolve(repo_root))
    ignore = _copy_filter(repo_root, tracked)
    seen: set[tuple[int, int]] = set()

    def visit(path: Path) -> None:
        if os.path.islink(path) and not _inside(_resolve(path), repo_id):
            raise ValueError(f"refusing to copy {path}: it is a symlink resolving outside {repo_root}.")
        if not _is_dir(path):
            return
        ident = _resolved_id(path)
        if ident is None or ident in seen:
            return
        seen.add(ident)
        try:
            names = sorted(os.listdir(path))
        except OSError as exc:
            raise ValueError(f"refusing to copy {path}: it could not be listed ({exc}).") from exc
        skipped = ignore(str(path), names)
        for name in names:
            if name not in skipped:
                visit(path / name)

    for source in sources:
        visit(source)


def copy_plugin_entry(
    src: Path, dst: Path, repo_root: Path, tracked: frozenset[str] | None
) -> None:
    """Copy one pass-through entry (`--method copy`): today's ignore patterns at every depth,
    tracked files only when git is available (N9); outside symlinks refused before any write."""
    check_source_symlinks(repo_root, [src], tracked)
    if _is_dir(src):
        shutil.copytree(src, dst, ignore=_copy_filter(repo_root, tracked))
        return
    rel = Path(os.path.relpath(src, repo_root)).as_posix()
    if tracked is not None and rel not in tracked:
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
