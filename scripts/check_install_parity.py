#!/usr/bin/env python3
"""OC-1 install parity tool (ADR-006, design §3.6; FR-1, FR-2, NFR-4, NFR-8).

Runs the four OC-1 install commands literally, as subprocesses, with an
explicit temp ``HOME`` and empty temp ``--project`` dirs, and records a
manifest of what they install::

    {relpath: {"type": "file", "sha256", "sha256_nopath"} | {"type": "symlink", "target"}}

Only the absolute repo path (``<REPO>``) and the temp roots (``<HOME>``,
``<PROJECT>``) are normalised. ``sha256_nopath`` ignores lines that contain the
repo path, which OC-1 allows to differ.

Subcommands::

    snapshot [--repo <dir>] --out <file>
    golden --check | --write [--harness claude-code|antigravity] [--repo <dir>]
    compare-rev --base <rev> [--head <rev>] [--repo <dir>]   (needs git)
    isolation [--repo <dir>]                                  (needs git)
    run-installs [--repo <dir>]

Exit codes: 0 ok, 1 parity failure, 2 invalid revision or missing git.
Stdlib only. Installs never touch the real ``$HOME``, the repo or a real project.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence, Union

DEFAULT_REPO = Path(__file__).resolve().parents[1]

# The four OC-1 commands. ``None`` marks the temp project dir argument.
COMMANDS: dict[str, tuple[str | None, ...]] = {
    "claude-code-user": ("claude-code", "--scope", "user"),
    "claude-code-project": ("claude-code", "--scope", "project", "--project", None, "--with-hooks"),
    "antigravity-user": ("antigravity", "--scope", "user"),
    "antigravity-project": ("antigravity", "--scope", "project", "--project", None),
}
HARNESS_COMMANDS: dict[str, tuple[str, ...]] = {
    "claude-code": ("claude-code-user", "claude-code-project"),
    "antigravity": ("antigravity-user", "antigravity-project"),
}
# D6: Antigravity-loaded artifacts. Everything else in the plugin dir is pass-through.
ANTIGRAVITY_LOADED = ("plugin.json", "hooks.json", "agents", "skills", "rules", "assets")
GOLDEN_SCOPE = {
    "claude-code": "all files installed by the claude-code commands",
    "antigravity": "Antigravity-loaded artifacts only (D6): " + ", ".join(ANTIGRAVITY_LOADED),
}
# Isolation acceptance scenario: a valid per-agent model override in the probed overlay.
OVERLAY_MODEL_OVERRIDE = {"claude-code": "haiku", "antigravity": "flash"}
PROBE_TEMPLATE = "\0isolation-probe {harness}\n"
SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")

Roots = Union[Mapping[str, str], Sequence[tuple[str, str]]]


class InvalidRevision(Exception):
    """A rev that is not a commit, or that looks like an option."""


class GitMissing(Exception):
    """``git`` is not on PATH."""


# --------------------------------------------------------------------------- normalisation


def _pairs(roots: Roots) -> list[tuple[str, str]]:
    """``(path, placeholder)`` pairs from ``{placeholder: path}`` or a pair list."""
    if isinstance(roots, Mapping):
        return [(path, placeholder) for placeholder, path in roots.items()]
    return list(roots)


def normalise(data: bytes, roots: Roots) -> bytes:
    """Replace each root path with its placeholder, longest path first."""
    for path, placeholder in sorted(_pairs(roots), key=lambda pair: len(pair[0]), reverse=True):
        if path:
            data = data.replace(os.fsencode(path), placeholder.encode())
    return data


def file_entry(data: bytes, roots: Roots) -> dict:
    text = normalise(data, roots)
    kept = b"\n".join(line for line in text.split(b"\n") if b"<REPO>" not in line)
    return {
        "type": "file",
        "sha256": hashlib.sha256(text).hexdigest(),
        "sha256_nopath": hashlib.sha256(kept).hexdigest(),
    }


def plugin_relpath(key: str) -> str:
    """Path inside the Antigravity plugin dir (``.../plugins/<name>/<rel>``)."""
    parts = key.split("/")
    if "plugins" in parts:
        index = parts.index("plugins")
        if len(parts) > index + 2:
            return "/".join(parts[index + 2 :])
    return "/".join(parts[1:])


def is_loaded(cmd_id: str, key: str) -> bool:
    """D6: every Claude output is in scope; Antigravity only the loaded artifacts."""
    if not cmd_id.startswith("antigravity"):
        return True
    return plugin_relpath(key).split("/", 1)[0] in ANTIGRAVITY_LOADED


# --------------------------------------------------------------------------- installs


@dataclass
class CommandRun:
    cmd_id: str
    argv: list[str]
    returncode: int
    roots: dict[str, Path] = field(default_factory=dict)  # placeholder -> temp dir
    output: str = ""


def _install_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # never write __pycache__ into the repo
    return env


def run_command(repo: Path, cmd_id: str, workdir: Path) -> CommandRun:
    """Run one OC-1 command with ``HOME=<workdir>/home-<id>`` and an empty project dir."""
    repo = Path(repo).resolve()
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    workdir = workdir.resolve()
    home = workdir / f"home-{cmd_id}"
    home.mkdir()
    roots = {"<HOME>": home}
    template = COMMANDS[cmd_id]
    if None in template:
        roots["<PROJECT>"] = workdir / f"proj-{cmd_id}"
        roots["<PROJECT>"].mkdir()
    args = [str(roots["<PROJECT>"]) if arg is None else arg for arg in template]
    argv = [sys.executable, str(repo / "scripts" / "install.py"), *args]
    proc = subprocess.run(
        argv, cwd=str(workdir), env=_install_env(home), capture_output=True, text=True, timeout=600, shell=False
    )
    return CommandRun(cmd_id, argv, proc.returncode, roots, proc.stdout + proc.stderr)


def collect(run: CommandRun, repo: Path) -> dict[str, dict]:
    """Manifest of every file and symlink under the run's temp roots (never followed)."""
    pairs = [(str(Path(repo).resolve()), "<REPO>")] + [(str(path), ph) for ph, path in run.roots.items()]
    files: dict[str, dict] = {}
    for placeholder, root in run.roots.items():
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for name in dirnames + filenames:
                full = os.path.join(dirpath, name)
                key = placeholder + "/" + os.path.relpath(full, root).replace(os.sep, "/")
                mode = os.lstat(full).st_mode
                if stat.S_ISLNK(mode):
                    target = normalise(os.fsencode(os.readlink(full)), pairs)
                    files[key] = {"type": "symlink", "target": os.fsdecode(target)}
                elif stat.S_ISREG(mode):
                    with open(full, "rb") as fh:
                        files[key] = file_entry(fh.read(), pairs)
    return dict(sorted(files.items()))


def _display_argv(run: CommandRun, repo: Path) -> list[str]:
    pairs = [(str(Path(repo).resolve()), "<REPO>")] + [(str(path), ph) for ph, path in run.roots.items()]
    return ["python3"] + [os.fsdecode(normalise(os.fsencode(arg), pairs)) for arg in run.argv[1:]]


def snapshot(repo: Path, commands: Iterable[str] | None = None) -> dict:
    """Run the OC-1 commands into fresh temp dirs and return the normalised manifest."""
    repo = Path(repo).resolve()
    work = Path(tempfile.mkdtemp(prefix="oc1-snapshot-"))
    try:
        result = {}
        for cmd_id in commands or COMMANDS:
            run = run_command(repo, cmd_id, work)
            result[cmd_id] = {
                "argv": _display_argv(run, repo),
                "returncode": run.returncode,
                "files": collect(run, repo),
            }
        return {"version": 1, "commands": result}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def dump_json(data: dict) -> str:
    return json.dumps(data, indent=2, sort_keys=True) + "\n"


def run_installs(repo: Path) -> int:
    work = Path(tempfile.mkdtemp(prefix="oc1-installs-"))
    try:
        first_error = 0
        for cmd_id in COMMANDS:
            run = run_command(repo, cmd_id, work)
            print(f"{cmd_id}: exit {run.returncode}")
            if run.returncode and not first_error:
                print(run.output, file=sys.stderr)
                first_error = run.returncode
        return first_error
    finally:
        shutil.rmtree(work, ignore_errors=True)


# --------------------------------------------------------------------------- classification


def classify_entry(old: dict | None, new: dict | None) -> str | None:
    """``None`` when identical, ``path-line-only`` when only repo-path lines differ, else ``FAIL``."""
    if old == new:
        return None
    if old and new and old["type"] == new["type"] == "file" and old["sha256_nopath"] == new["sha256_nopath"]:
        return "path-line-only"
    return "FAIL"


def compare_manifests(
    base: dict,
    head: dict,
    commands: Iterable[str],
    pass_through: Callable[[str, str, dict | None], bool] | None = None,
) -> list[tuple[str, str, str]]:
    """``(class, cmd_id, path)`` for every difference between two snapshots."""
    found: list[tuple[str, str, str]] = []
    for cmd_id in commands:
        old_run = base["commands"].get(cmd_id)
        new_run = head["commands"].get(cmd_id)
        if old_run is None or new_run is None:
            found.append(("FAIL", cmd_id, "<missing command>"))
            continue
        if old_run["argv"] != new_run["argv"]:
            found.append(("FAIL", cmd_id, "<argv>"))
        if old_run["returncode"] != new_run["returncode"]:
            found.append(("FAIL", cmd_id, "<returncode>"))
        old_files, new_files = old_run["files"], new_run["files"]
        for key in sorted(set(old_files) | set(new_files)):
            verdict = classify_entry(old_files.get(key), new_files.get(key))
            if verdict == "FAIL" and pass_through and not is_loaded(cmd_id, key):
                if pass_through(cmd_id, key, new_files.get(key)):
                    verdict = "pass-through"
            if verdict:
                found.append((verdict, cmd_id, key))
    return found


def _scoped(snap: dict, harness: str) -> dict:
    commands = {}
    for cmd_id in HARNESS_COMMANDS[harness]:
        run = snap["commands"][cmd_id]
        files = {key: entry for key, entry in run["files"].items() if is_loaded(cmd_id, key)}
        commands[cmd_id] = {"argv": run["argv"], "returncode": run["returncode"], "files": files}
    return {"version": 1, "harness": harness, "scope": GOLDEN_SCOPE[harness], "commands": commands}


def golden_path(repo: Path, harness: str) -> Path:
    return Path(repo) / "harnesses" / harness / "install-golden.json"


def golden(repo: Path, harnesses: Sequence[str], write: bool) -> tuple[int, list[str]]:
    repo = Path(repo).resolve()
    commands = [cmd_id for harness in harnesses for cmd_id in HARNESS_COMMANDS[harness]]
    snap = snapshot(repo, commands)
    lines: list[str] = []
    failed = False
    for harness in harnesses:
        current = _scoped(snap, harness)
        path = golden_path(repo, harness)
        if write:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(dump_json(current), encoding="utf-8")
            count = sum(len(run["files"]) for run in current["commands"].values())
            lines.append(f"wrote {path.relative_to(repo)} ({count} entries)")
            continue
        try:
            expected = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            lines.append(f"FAIL\t{harness}\tcannot read golden: {exc}")
            failed = True
            continue
        diffs = compare_manifests(expected, current, HARNESS_COMMANDS[harness])
        lines.extend("\t".join(diff) for diff in diffs)
        failed = failed or any(diff[0] == "FAIL" for diff in diffs)
        lines.append(f"golden {harness}: {'FAIL' if any(d[0] == 'FAIL' for d in diffs) else 'OK'}")
    return (1 if failed else 0), lines


# --------------------------------------------------------------------------- git helpers


def _git_bin() -> str:
    git = shutil.which("git")
    if not git:
        raise GitMissing("git is required for this subcommand")
    return git


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        [_git_bin(), "-C", str(repo), *args], capture_output=True, check=check, shell=False
    )


def resolve_rev(repo: Path, rev: str) -> str:
    """NFR-8: validate ``rev`` as a commit; only the resolved SHA is used afterwards."""
    proc = _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}", check=False)
    sha = proc.stdout.decode("ascii", "replace").strip()
    if proc.returncode != 0 or not SHA_RE.fullmatch(sha):
        raise InvalidRevision(rev)
    return sha


def compare_rev(repo: Path, base: str, head: str = "HEAD") -> tuple[int, list[str]]:
    """Snapshot two commits from clean detached worktrees and classify every difference."""
    repo = Path(repo).resolve()
    base_sha = resolve_rev(repo, base)
    head_sha = resolve_rev(repo, head)
    tmp = Path(tempfile.mkdtemp(prefix="oc1-compare-"))
    created: list[Path] = []
    try:
        snaps = {}
        for label, sha in (("base", base_sha), ("head", head_sha)):
            worktree = tmp.resolve() / label
            _git(repo, "worktree", "add", "--detach", "--quiet", str(worktree), sha)
            created.append(worktree)
            snaps[label] = snapshot(worktree)
        head_root = created[1]
        names = _git(repo, "diff", "--name-only", "-z", base_sha, head_sha, "--").stdout
        changed = {os.fsdecode(name) for name in names.split(b"\0") if name}

        def pass_through(cmd_id: str, key: str, entry: dict | None) -> bool:
            # D6: a non-loaded Antigravity path is explained only when its source
            # changed between the revs and the installed bytes equal the head source.
            rel = plugin_relpath(key)
            if rel not in changed:
                return False
            source = head_root / rel
            if entry is None:
                return not os.path.lexists(source)
            if entry["type"] != "file" or not os.path.lexists(source):
                return False
            if not stat.S_ISREG(os.lstat(source).st_mode):
                return False
            with open(source, "rb") as fh:
                return file_entry(fh.read(), {"<REPO>": str(head_root)})["sha256"] == entry["sha256"]

        diffs = compare_manifests(snaps["base"], snaps["head"], COMMANDS, pass_through)
    finally:
        for worktree in created:
            _git(repo, "worktree", "remove", "--force", str(worktree), check=False)
        _git(repo, "worktree", "prune", check=False)
        shutil.rmtree(tmp, ignore_errors=True)
    lines = ["\t".join(diff) for diff in diffs]
    counts = {name: sum(1 for diff in diffs if diff[0] == name) for name in ("FAIL", "path-line-only", "pass-through")}
    lines.append(
        f"compare-rev {base_sha[:12]}..{head_sha[:12]}: "
        + ", ".join(f"{count} {name}" for name, count in counts.items())
    )
    return (1 if counts["FAIL"] else 0), lines


# --------------------------------------------------------------------------- isolation probe


def _inside(path: str, root: str) -> bool:
    return os.path.commonpath([path, root]) == root


def copy_tracked_tree(src: Path, dst: Path) -> None:
    """Copy the git-tracked tree (working-tree bytes); tracked symlinks stay links, never followed."""
    listing = _git(Path(src), "ls-files", "-z", "--cached").stdout
    dst = Path(dst)
    dst.mkdir(parents=True)
    root = os.path.realpath(dst)
    for raw in sorted(set(listing.split(b"\0")) - {b""}):
        rel = os.fsdecode(raw)
        source = os.path.join(src, rel)
        target = os.path.join(root, rel)
        try:
            mode = os.lstat(source).st_mode
        except FileNotFoundError:
            continue  # tracked but deleted in the working tree
        parent = os.path.dirname(target)
        os.makedirs(parent, exist_ok=True)
        if not _inside(os.path.realpath(parent), root):
            raise ValueError(f"refusing to write outside the copy: {rel}")
        if stat.S_ISLNK(mode):
            os.symlink(os.readlink(source), target)
        elif stat.S_ISREG(mode):
            shutil.copyfile(source, target, follow_symlinks=False)
            os.chmod(target, stat.S_IMODE(mode))


def _replace_file(path: str, data: bytes, root: str) -> None:
    """Unlink-then-write after asserting ``path`` resolves inside ``root``."""
    if not _inside(os.path.realpath(path), root):
        raise ValueError(f"probe path resolves outside the temp root: {path}")
    os.unlink(path)
    with open(path, "xb") as fh:
        fh.write(data)


def write_probes(root: Path, harness: str) -> int:
    """Overwrite every regular file under ``harnesses/<harness>/`` with an invalid probe."""
    real_root = os.path.realpath(root)
    harness_dir = os.path.join(real_root, "harnesses", harness)
    if not os.path.lexists(harness_dir):
        return 0
    if not _inside(os.path.realpath(harness_dir), real_root):
        raise ValueError(f"harness dir resolves outside the temp root: {harness_dir}")
    probe = PROBE_TEMPLATE.format(harness=harness).encode()
    count = 0
    for dirpath, _dirnames, filenames in os.walk(harness_dir):
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            if stat.S_ISREG(os.lstat(path).st_mode):
                _replace_file(path, probe, real_root)
                count += 1
    return count


def isolation(repo: Path) -> tuple[int, list[str]]:
    """Probe each harness dir and require the other harness's installs to stay identical."""
    repo = Path(repo).resolve()
    lines: list[str] = []
    failed = False
    for harness, other in (("claude-code", "antigravity"), ("antigravity", "claude-code")):
        tmp = Path(tempfile.mkdtemp(prefix="oc1-isolation-"))
        try:
            probed = tmp / "probe"
            copy_tracked_tree(repo, probed)
            before = snapshot(probed, HARNESS_COMMANDS[other])
            count = write_probes(probed, harness)
            diffs = compare_manifests(before, snapshot(probed, HARNESS_COMMANDS[other]), HARNESS_COMMANDS[other])
            lines.extend(f"FAIL\tprobe harnesses/{harness}\t{cmd_id}\t{key}" for _c, cmd_id, key in diffs)
            lines.append(f"isolation probe harnesses/{harness} ({count} files) -> {other}: {'FAIL' if diffs else 'OK'}")
            failed = failed or bool(diffs)

            scenario = tmp / "scenario"
            copy_tracked_tree(repo, scenario)
            overlay = scenario / "harnesses" / harness / "overlay.json"
            if not os.path.lexists(overlay):
                lines.append(f"isolation scenario harnesses/{harness}/overlay.json: skipped (no overlay)")
                continue
            data = json.loads(overlay.read_text(encoding="utf-8"))
            data.setdefault("models", {}).setdefault("agents", {})["architect"] = OVERLAY_MODEL_OVERRIDE[harness]
            _replace_file(str(overlay), (json.dumps(data, indent=2) + "\n").encode(), os.path.realpath(scenario))
            diffs = compare_manifests(before, snapshot(scenario, HARNESS_COMMANDS[other]), HARNESS_COMMANDS[other])
            lines.extend(f"FAIL\toverride harnesses/{harness}\t{cmd_id}\t{key}" for _c, cmd_id, key in diffs)
            lines.append(f"isolation scenario harnesses/{harness} model override -> {other}: {'FAIL' if diffs else 'OK'}")
            failed = failed or bool(diffs)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return (1 if failed else 0), lines


# --------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="OC-1 install parity tool (ADR-006).")
    sub = parser.add_subparsers(dest="command", required=True)

    def with_repo(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        p.add_argument("--repo", type=Path, default=DEFAULT_REPO, help="agent-skills checkout (default: this repo)")
        return p

    snap = with_repo(sub.add_parser("snapshot", help="write the normalised manifest of the 4 OC-1 installs"))
    snap.add_argument("--out", type=Path, required=True)
    gold = with_repo(sub.add_parser("golden", help="check or write harnesses/<h>/install-golden.json"))
    mode = gold.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    gold.add_argument("--harness", choices=sorted(HARNESS_COMMANDS))
    cmp_ = with_repo(sub.add_parser("compare-rev", help="classify install differences between two commits"))
    cmp_.add_argument("--base", required=True)
    cmp_.add_argument("--head", default="HEAD")
    with_repo(sub.add_parser("isolation", help="probe each harness dir against the other harness"))
    with_repo(sub.add_parser("run-installs", help="run the 4 OC-1 commands into temp dirs"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "snapshot":
            args.out.write_text(dump_json(snapshot(args.repo)), encoding="utf-8")
            print(f"wrote {args.out}")
            return 0
        if args.command == "run-installs":
            return run_installs(args.repo)
        if args.command == "golden":
            harnesses = [args.harness] if args.harness else sorted(HARNESS_COMMANDS)
            code, lines = golden(args.repo, harnesses, write=args.write)
        elif args.command == "compare-rev":
            code, lines = compare_rev(args.repo, args.base, args.head)
        else:
            code, lines = isolation(args.repo)
    except GitMissing as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except InvalidRevision as exc:
        print(f"error: invalid revision: {exc.args[0]!r}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
