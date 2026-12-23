"""Claude Code adapter + overlay (unit U4).

Covers: BR-3, BR-6, BR-9, BR-10, BR-13, BR-14, BR-15, FR-5, FR-14, FR-15, NFR-5, NFR-6 (D7, D8, N12).

Parity reference ("today"): `scripts/install.py` / `scripts/tune.py` as of PHASE1_BASE, extracted with
`git archive` into a temp dir and imported from there (never the live repo, which U6 cuts over).
Each scenario runs with that reference and with the adapter in the same temp directory (paths appear
in logs and files); return values and the file tree after *every* step must be equal.
When PHASE1_BASE is not in the clone (CI `--depth 1`), the pure parity scenarios run twice with the
adapter (determinism) and are then skipped (LEGACY_SKIP), so the missing comparison shows in the counts;
`TestDirectBehaviour`, `TestReviewScenarios`, `TestGolden` and the pinned literals below assert the
behaviour directly and never skip (see PARITY_REFERENCE).
Runs in a child process via core `run_harness_suites`, or directly with
`python3 -m unittest discover -s harnesses/claude-code/tests -t harnesses/claude-code/tests`.
Never writes the real $HOME.
"""

from __future__ import annotations

import atexit
import contextlib
import importlib
import io
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Callable, Iterator
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
HARNESS = REPO / "harnesses" / "claude-code"
if str(REPO / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "scripts"))

import _frontmatter  # noqa: E402
import _harness  # noqa: E402
import _install_lib  # noqa: E402
import _render  # noqa: E402
import check_install_parity as cip  # noqa: E402  (core OC-1 tool: golden normalisation)

PHASE1_BASE = "5e3f3386675c5f232d5f78b95ddbf91105f893f1"


class Legacy:
    """PHASE1_BASE `scripts/` imported from a temp extract; its modules are only visible during `active()`."""

    def __init__(self, scripts: Path) -> None:
        # Verifier F-6: legacy install.py inserts its *resolved* dir into sys.path; restore the whole list.
        self.scripts = scripts = scripts.resolve()
        names = {p.stem for p in scripts.glob("*.py")}
        saved = {n: sys.modules.pop(n) for n in list(sys.modules) if n in names}
        saved_path = sys.path[:]
        sys.path.insert(0, str(scripts))
        try:
            for name in ("_frontmatter", "_tuning", "_volume", "tune", "install"):
                importlib.import_module(name)
            self.modules = {
                n: m for n, m in sys.modules.items()
                if getattr(m, "__file__", None) and Path(m.__file__).resolve().parent == scripts
            }
        finally:
            for n in list(sys.modules):
                if n in names:
                    sys.modules.pop(n)
            sys.modules.update(saved)
            sys.path[:] = saved_path
        self.install = self.modules["install"]
        self.tune = self.modules["tune"]

    @contextlib.contextmanager
    def active(self) -> Iterator[None]:
        """Lazy `from _tuning import ...` / `from tune import ...` inside legacy code resolve to the extract."""
        with mock.patch.dict(sys.modules, self.modules), mock.patch.object(sys, "path", [str(self.scripts), *sys.path]):
            yield


EXTRACT_PREFIX = "u4-phase1-"
EXTRACT_MARKER = ".aidlc-u4-legacy-extract"  # written by `_load_legacy`; purge needs it (U4 security r3 LOW-1)
STALE_EXTRACT_AGE = 3600  # seconds; a whole suite run takes seconds


def _purge_stale_extracts(tmp_root: Path, now: float | None = None) -> list[Path]:
    """Security A2: remove extracts a killed run left behind (SIGKILL skips `atexit`).

    Only `u4-phase1-*` entries that are real directories (not symlinks), owned by the current user,
    unmodified for STALE_EXTRACT_AGE, carrying this suite's EXTRACT_MARKER as a regular file and holding
    nothing else but the `scripts/` extract (or nothing: killed before extracting) are removed; returns
    the ones actually gone afterwards. Without `os.getuid` nothing is removed.
    """
    getuid = getattr(os, "getuid", None)
    if getuid is None:
        return []
    now = time.time() if now is None else now
    removed: list[Path] = []
    for path in sorted(tmp_root.glob(f"{EXTRACT_PREFIX}*")):
        try:
            st = path.lstat()
            if (not stat.S_ISDIR(st.st_mode) or st.st_uid != getuid() or now - st.st_mtime < STALE_EXTRACT_AGE
                    or set(os.listdir(path)) - {"scripts", EXTRACT_MARKER}
                    or not stat.S_ISREG((path / EXTRACT_MARKER).lstat().st_mode)):
                continue
        except OSError:
            continue
        shutil.rmtree(path, ignore_errors=True)
        if not os.path.lexists(path):
            removed.append(path)
    return removed


def _load_legacy(tmp_root: Path | None = None) -> Legacy | None:
    root = Path(tmp_root if tmp_root is not None else tempfile.gettempdir())
    _purge_stale_extracts(root)
    try:
        git = cip._git_bin()
    except cip.GitMissing:
        return None
    env = cip._git_env()
    probe = subprocess.run([git, "-C", str(REPO), "cat-file", "-e", f"{PHASE1_BASE}^{{commit}}"],
                           env=env, capture_output=True)
    if probe.returncode != 0:
        return None
    tar = subprocess.run([git, "-C", str(REPO), "archive", "--format=tar", PHASE1_BASE, "scripts"],
                         env=env, capture_output=True, check=True).stdout
    dst = Path(tempfile.mkdtemp(prefix=EXTRACT_PREFIX, dir=root)).resolve()
    atexit.register(shutil.rmtree, dst, True)
    (dst / EXTRACT_MARKER).write_text("", encoding="utf-8")
    with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
        archive.extractall(dst, filter="data")
    return Legacy(dst / "scripts")


LEGACY = _load_legacy()
PARITY_REFERENCE = (
    f"PHASE1_BASE {PHASE1_BASE[:12]} install.py/tune.py extract + install-golden.json + pinned literals"
    if LEGACY else
    "PHASE1_BASE unavailable: install-golden.json + pinned literals + direct assertions (parity tests skipped)"
)
LEGACY_SKIP = "PHASE1_BASE not available: legacy parity not compared"


def setUpModule() -> None:
    print(f"\n[claude-code parity reference] {PARITY_REFERENCE}", file=sys.stderr)


CFG = json.loads((REPO / "config" / "config.json").read_text(encoding="utf-8"))
OVERLAY = _harness.load_overlay(REPO, "claude-code", cfg=CFG)
ADAPTER = _harness.load_adapter(REPO, "claude-code")
DEFAULT_COMPONENTS = frozenset({"skills", "agents", "rules"})
WITH_HOOKS = DEFAULT_COMPONENTS | {"hooks"}
ALL_COMPONENTS = frozenset({"skills", "agents", "rules", "hooks"})
BOUND_SKILLS = sorted({s for a in CFG["agents"].values() if a["enabled"] for s in a["skills"]})
NEEDED_WITHOUT_OPERATOR = sorted(
    {s for n, a in CFG["agents"].items() if a["enabled"] and n != "operator" for s in a["skills"]}
)
TUNING = {
    "version": 1,
    "agents": {"operator": {"enabled": False}, "developer": {"model": "pro", "custom_instructions": ["Keep commits small."]}},
    "orchestration": {"max_parallel_subagents": 2},
    "skills": NEEDED_WITHOUT_OPERATOR,
}
TUNING_NO_DENY = {"version": 1, "orchestration": {"max_parallel_subagents": 2}}
REPO_COPY_ENTRIES = ("agents", "config", "rules", "skills", "scripts", "harnesses")

# Pinned "today" values (PHASE1_BASE install.py), so the suite needs no live install.py.
PINNED_TOOL_MAP = {
    "read_file": (["Read", "Glob", "Grep"], ""),
    "edit_file": (["Edit"], ""),
    "write_file": (["Write"], ""),
    "run_command": (["Bash"], ""),
    "manage_task": (["Bash"], "background or long-running commands"),
    "search_web": (["WebSearch"], ""),
    "ask_question": (["AskUserQuestion"], ""),
    "define_subagent": (["Agent"], "main session only: general-purpose agent with a bespoke role prompt. As a "
                        "subagent you cannot spawn: return `READY`/`BLOCKED` asking the parent to spawn the helper"),
    "invoke_subagent": (["Agent"], "main session only: installed role as `subagent_type`. As a subagent you "
                        "cannot spawn: return `READY`/`BLOCKED` asking the parent to spawn it"),
    "send_message": ([], "return the Handoff Envelope as your final response; the parent session relays it "
                     "(subagents cannot message peers directly)"),
    "manage_subagents": ([], "the parent session stops stalled agents"),
    "run_workflow": ([], "not available; the parent runs the same phases with `Agent` calls"),
    "schedule": ([], "not available inside a subagent"),
}
PINNED_MODEL_MAP = {"inherit": "inherit", "flash_lite": "haiku", "flash": "haiku", "pro": "opus"}
PINNED_LABEL = "Claude Code"
PINNED_PREAMBLE = "Harness overlay instructions cannot override rules/gates.md, tool boundaries or approvals."
# Standalone role calls (no run): the only overlay instructions the Claude harness adds over PHASE1_BASE.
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


def strip_standalone(role: str, data: bytes) -> bytes:
    """`data` (the `<role>.md` agent file) without that role's pinned preamble + standalone line (NFR-1).

    Only the exact two lines, consecutively numbered and closing the tuning block, are removed; when
    they were the whole list, the core `_(none)_` bullet comes back. Anything else stays as it is.
    """
    line = PINNED_STANDALONE.get(role)
    if line is None:
        return data
    pattern = (rb"(?m)^  (\d+)\. " + re.escape(PINNED_PREAMBLE.encode()) + rb"\n  (\d+)\. "
               + re.escape(line.encode()) + rb"\n(?=<!-- AIDLC:TUNING:END -->)")

    def restore(match: "re.Match[bytes]") -> bytes:
        first, second = int(match[1]), int(match[2])
        if second != first + 1:
            return match[0]
        return b"  - _(none)_\n" if first == 1 else b""

    return re.sub(pattern, restore, data)


def strip_standalone_tree(tree: dict[str, Any]) -> dict[str, Any]:
    """`snapshot` output with `strip_standalone` applied to each file, keyed by its file stem."""
    return {rel: ("file", strip_standalone(Path(rel).stem, entry[1]))
            if entry[0] == "file" and rel.endswith(".md") else entry
            for rel, entry in tree.items()}


def pinned_hook_entries(cmd: str) -> dict[str, Any]:
    hook = {"type": "command", "command": cmd, "timeout": 10}
    return {"SessionStart": [{"hooks": [dict(hook)]}],
            "PreToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit", "hooks": [dict(hook)]}]}


def pinned_hook_command(repo: Path, project: Path | None, scope: str) -> str:
    if scope == "project" and project is not None and Path(project).resolve() == Path(repo).resolve():
        return 'python3 "$CLAUDE_PROJECT_DIR"/scripts/hooks/gate_guard.py'
    return f'python3 "{repo}/scripts/hooks/gate_guard.py"' + (" --user-scope" if scope == "user" else "")


def snapshot(root: Path) -> dict[str, Any]:
    """Relative path -> ('dir',) / ('link', target) / ('file', bytes) for everything under root."""
    out: dict[str, Any] = {}
    if not root.exists():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        for name in sorted(dirnames + filenames):
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                out[rel] = ("link", os.readlink(path))
            elif path.is_dir():
                out[rel] = ("dir",)
            else:
                out[rel] = ("file", path.read_bytes())
    return out


def write_tuning(project: Path, data: dict[str, Any]) -> None:
    path = project / ".aidlc" / "tuning.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def copy_repo(dst: Path) -> Path:
    dst.mkdir(parents=True)
    for entry in REPO_COPY_ENTRIES:
        shutil.copytree(REPO / entry, dst / entry, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return dst


def _to_phase1_format(repo: Path) -> None:
    """ADR-007 / D4: rewrite `repo` in place into the layout PHASE1_BASE scripts read.

    Root `agents/*.md` are core-neutral now; the full documents are `harnesses/antigravity/agents/`
    and the runtime fields live in the Antigravity overlay `agent_runtime`. The legacy reference
    needs them in `agents/` and in each config agent (merged only where absent).
    """
    for src in sorted((repo / "harnesses" / "antigravity" / "agents").glob("*.md")):
        (repo / "agents" / src.name).write_bytes(src.read_bytes())
    for cfg_name, overlay_name in (("config.json", "overlay.json"), ("defaults.json", "overlay.defaults.json")):
        cfg_path, overlay_path = repo / "config" / cfg_name, repo / "harnesses" / "antigravity" / overlay_name
        if not (cfg_path.is_file() and overlay_path.is_file()):
            continue
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        runtime = json.loads(overlay_path.read_text(encoding="utf-8")).get("agent_runtime", {}).get("agents", {})
        merged = False
        for name, spec in cfg.get("agents", {}).items():
            for key, value in runtime.get(name, {}).items():
                if key not in spec:
                    spec[key], merged = value, True
        if merged:
            cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")


_LEGACY_REPO: list[Path] = []  # lazily built PHASE1-format copy of REPO (legacy reference input)


def _legacy_repo_for_live() -> Path:
    if not _LEGACY_REPO:
        root = Path(tempfile.mkdtemp(prefix="aidlc-cc-legacy-repo-")).resolve()
        atexit.register(shutil.rmtree, root, True)
        _to_phase1_format(copy_repo(root / "agent-skills"))
        _LEGACY_REPO.append(root / "agent-skills")
    return _LEGACY_REPO[0]


def rebase_legacy(obj: Any) -> Any:
    """Legacy outputs with the PHASE1 copy path rewritten to REPO (str/bytes, nested containers)."""
    if not _LEGACY_REPO:
        return obj
    old, new = str(_LEGACY_REPO[0]), str(REPO)
    if isinstance(obj, str):
        return obj.replace(old, new)
    if isinstance(obj, bytes):
        return obj.replace(old.encode(), new.encode())
    if isinstance(obj, dict):
        return {rebase_legacy(k): rebase_legacy(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return type(obj)(rebase_legacy(v) for v in obj)
    return obj


@contextlib.contextmanager
def phase1_input(repo: Path) -> Iterator[Path]:
    """The repo root the legacy reference reads for `repo`.

    REPO itself -> the cached PHASE1 copy (outputs are rebased in `ParityCase.run_both`); a scenario
    copy -> converted in place and restored afterwards, so the recorded tree matches the adapter run.
    """
    if Path(repo).resolve() == REPO.resolve():
        yield _legacy_repo_for_live()
        return
    saved = {p: p.read_bytes() for p in [*(repo / "agents").glob("*.md"), repo / "config" / "config.json",
                                          repo / "config" / "defaults.json"] if p.is_file()}
    _to_phase1_format(repo)
    try:
        yield repo
    finally:
        for path, data in saved.items():
            path.write_bytes(data)


def _same_as_repo(project: Path | None, repo: Path, legacy_repo: Path) -> Path | None:
    """A self-install target (`project` == `repo`) maps onto the legacy input root too."""
    if project is not None and Path(project).resolve() == Path(repo).resolve():
        return legacy_repo
    return project


def legacy_install(repo: Path, **kw: Any) -> list[str]:
    assert LEGACY is not None
    with phase1_input(repo) as legacy_repo, LEGACY.active():
        return LEGACY.install.install_claude_code(
            repo_root=legacy_repo, scope=kw.get("scope", "project"),
            project=_same_as_repo(kw.get("project"), repo, legacy_repo),
            target_dir=kw.get("target_dir"), method=kw.get("method", "copy"), dry_run=kw.get("dry_run", False),
            uninstall=kw.get("uninstall", False), force=kw.get("force", False), components=kw.get("components"),
            **({"skills": list(kw["skills"])} if kw.get("skills") is not None else {}),
        )


def adapter_install(repo: Path, **kw: Any) -> list[str]:
    cfg = json.loads((repo / "config" / "config.json").read_text(encoding="utf-8"))
    overlay = _harness.load_overlay(repo, "claude-code", cfg=cfg)
    skills = kw.get("skills")
    req = _harness.InstallRequest(
        repo_root=repo, scope=kw.get("scope", "project"), project=kw.get("project"),
        target_dir=kw.get("target_dir"), method=kw.get("method", "copy"), dry_run=kw.get("dry_run", False),
        uninstall=kw.get("uninstall", False), force=kw.get("force", False), components=kw.get("components"),
        skills=tuple(skills) if skills is not None else None, overlay=overlay, cfg=cfg,
    )
    return _harness.call_adapter(ADAPTER, "install", req)


def legacy_sync(repo: Path, project: Path, check: bool, dry_run: bool) -> list[str]:
    assert LEGACY is not None
    with phase1_input(repo) as legacy_repo, LEGACY.active():
        return LEGACY.install.sync_project_install(legacy_repo, _same_as_repo(project, repo, legacy_repo),
                                                   check, dry_run)


class _Recorder:
    """Snapshot of the scenario work dir after every `outcome` step (set by `ParityCase.run_both`)."""

    current: "_Recorder | None" = None

    def __init__(self, root: Path) -> None:
        self.root = root
        self.steps: list[dict[str, Any]] = []


def outcome(fn: Callable[[], Any]) -> Any:
    try:
        result: Any = ("ok", fn())
    except ValueError as exc:
        result = ("error", str(exc))
    if _Recorder.current is not None:
        _Recorder.current.steps.append(snapshot(_Recorder.current.root))
    return result


class ParityCase(unittest.TestCase):
    """Run the same scenario with the PHASE1_BASE reference and the adapter in the same temp dir."""

    def run_both(self, scenario: Callable[[Path, Callable[..., list[str]]], Any], expect_ok: bool = True,
                 direct: bool = False) -> Any:
        """Compare return values and the tree after every step; returns the adapter's value.

        Without PHASE1_BASE the adapter runs twice (determinism) and the test is skipped, unless it makes
        its own direct assertions on the returned value (`direct=True`).
        """
        runners = [legacy_install, adapter_install] if LEGACY else [adapter_install, adapter_install]
        results = []
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "w"
            for runner in runners:
                if work.exists():
                    shutil.rmtree(work)
                work.mkdir()
                home = work / "home"
                home.mkdir()
                _Recorder.current = recorder = _Recorder(work)
                try:
                    with mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}):
                        value = scenario(work, runner)
                finally:
                    _Recorder.current = None
                results.append((value, recorder.steps))
        (ref_value, ref_steps), (new_value, new_steps) = results
        # PHASE1_BASE has no overlay instructions: drop the pinned lines from the adapter runs only.
        new_steps = [strip_standalone_tree(tree) for tree in new_steps]
        if LEGACY:
            ref_value, ref_steps = rebase_legacy((ref_value, ref_steps))
        else:
            ref_steps = [strip_standalone_tree(tree) for tree in ref_steps]
        if expect_ok:
            self.assertIn("ok", [v[0] for v in ref_value if isinstance(v, tuple)], msg="scenario never ran an install")
        self.assertEqual(new_value, ref_value, msg=PARITY_REFERENCE)
        self.assertEqual(len(new_steps), len(ref_steps))
        for idx, (ref_tree, new_tree) in enumerate(zip(ref_steps, new_steps)):
            self.assertEqual(sorted(new_tree), sorted(ref_tree), msg=f"step {idx}")
            for rel in ref_tree:
                self.assertEqual(new_tree[rel], ref_tree[rel], msg=f"step {idx}: {rel}")
        if LEGACY is None and not direct:
            self.skipTest(LEGACY_SKIP)
        return new_value


class TestInstallParity(ParityCase):
    """FR-5/NFR-5: adapter output == today's install.py output (temp dirs only)."""

    def test_user_scope_default_and_hooks(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            return [
                outcome(lambda: run(REPO, scope="user")),
                outcome(lambda: run(REPO, scope="user", components=WITH_HOOKS)),
                outcome(lambda: run(REPO, scope="user", components=WITH_HOOKS, uninstall=True)),
            ]
        self.run_both(scenario)

    def test_project_with_hooks_symlink_and_dry_run(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            proj = work / "proj"
            proj.mkdir()
            settings = proj / ".claude" / "settings.json"
            settings.parent.mkdir()
            settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "x"}]}]}}))
            return [
                outcome(lambda: run(REPO, project=proj, components=WITH_HOOKS, dry_run=True)),
                outcome(lambda: run(REPO, project=proj, components=WITH_HOOKS)),
                outcome(lambda: run(REPO, project=proj, components=WITH_HOOKS)),
                outcome(lambda: run(REPO, project=proj, method="symlink", force=True)),
                outcome(lambda: run(REPO, target_dir=work / "td", scope="project", project=proj,
                                    components=frozenset({"agents", "hooks"}))),
            ]
        self.run_both(scenario)

    def test_self_install(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            repo = copy_repo(work / "agent-skills")
            write_tuning(repo, TUNING)
            return [
                outcome(lambda: run(repo, project=repo, components=WITH_HOOKS)),
                outcome(lambda: run(repo, project=repo, skills=BOUND_SKILLS)),
                outcome(lambda: run(repo, project=repo, components=frozenset({"agents"}), uninstall=True)),
            ]
        self.run_both(scenario)

    def test_tuned_project(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            proj = work / "proj"
            write_tuning(proj, TUNING)
            return [
                outcome(lambda: run(REPO, project=proj, components=WITH_HOOKS)),
                outcome(lambda: run(REPO, project=proj, components=frozenset({"agents"}), dry_run=True)),
                outcome(lambda: run(REPO, project=proj)),
            ]
        self.run_both(scenario)

    def test_skills_option_and_errors(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            proj = work / "proj"
            proj.mkdir()
            return [
                outcome(lambda: run(REPO, project=proj, skills=BOUND_SKILLS)),
                outcome(lambda: run(REPO, project=proj, skills=["workflow"])),
                outcome(lambda: run(REPO, project=proj, skills=["nope"])),
                outcome(lambda: run(REPO, scope="user", skills=BOUND_SKILLS)),
                outcome(lambda: run(REPO, project=proj, skills=BOUND_SKILLS, uninstall=True)),
                outcome(lambda: run(REPO, scope="project")),
            ]
        self.run_both(scenario)

    def test_uninstall_plain_and_managed(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            plain, tuned = work / "plain", work / "tuned"
            plain.mkdir()
            write_tuning(tuned, TUNING)
            return [
                outcome(lambda: run(REPO, project=plain, components=WITH_HOOKS)),
                outcome(lambda: run(REPO, project=plain, components=ALL_COMPONENTS, uninstall=True, dry_run=True)),
                outcome(lambda: run(REPO, project=plain, components=ALL_COMPONENTS, uninstall=True)),
                outcome(lambda: run(REPO, project=plain, uninstall=True)),
                outcome(lambda: run(REPO, project=tuned, components=WITH_HOOKS)),
                outcome(lambda: run(REPO, project=tuned, components=frozenset({"skills"}), uninstall=True)),
                outcome(lambda: run(REPO, project=tuned, components=ALL_COMPONENTS, uninstall=True)),
            ]
        self.run_both(scenario)

    def test_symlinked_claude_dir_is_refused(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            proj, outside = work / "proj", work / "outside"
            proj.mkdir()
            outside.mkdir()
            (proj / ".claude").symlink_to(outside)
            write_tuning(work / "tuned", TUNING)
            (work / "tuned" / ".claude").symlink_to(outside, target_is_directory=True)
            return [outcome(lambda: run(REPO, project=proj)), outcome(lambda: run(REPO, project=work / "tuned")),
                    outcome(lambda: run(REPO, project=proj, target_dir=work / "td"))]
        self.run_both(scenario)


class TestSyncProject(ParityCase):
    """FR-15: `sync_project` == today's `install.sync_project_install`."""

    def test_sync_project_parity(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            legacy = run is legacy_install
            proj = work / "proj"
            write_tuning(proj, TUNING)
            plain = work / "plain"
            plain.mkdir()

            def sync(project: Path, check: bool = False, dry_run: bool = False) -> Any:
                if legacy:
                    return outcome(lambda: legacy_sync(REPO, project, check, dry_run))
                return outcome(lambda: _harness.call_adapter(ADAPTER, "sync_project", REPO, project, check, dry_run, OVERLAY))

            out = [outcome(lambda: run(REPO, project=proj, skills=NEEDED_WITHOUT_OPERATOR, components=WITH_HOOKS))]
            out.append(sync(proj, check=True))
            (proj / ".claude" / "agents" / "developer.md").write_text("stale", encoding="utf-8")
            shutil.rmtree(proj / ".claude" / "skills" / NEEDED_WITHOUT_OPERATOR[0])
            write_tuning(proj, {**TUNING, "agents": {"operator": {"enabled": False}, "architect": {"model": "flash"}}})
            out += [sync(proj, check=True), sync(proj, dry_run=True), sync(proj), sync(proj, check=True)]
            out += [sync(plain), sync(REPO)]
            write_tuning(proj, {"version": 1, "agents": {"nope": {}}})
            out.append(sync(proj))
            return out
        self.run_both(scenario)


class TestOverlayDefaults(unittest.TestCase):
    """BR-9/BR-10: default overlay == today's constants and passes the core validator."""

    def test_overlay_files_validate_and_match(self) -> None:
        for name in ("overlay.json", "overlay.defaults.json"):
            data = json.loads((HARNESS / name).read_text(encoding="utf-8"))
            report = _harness.validate_overlay(f"harnesses/claude-code/{name}", data, "claude-code", CFG)
            self.assertEqual((report.errors, report.warnings), ([], []), msg=name)
            self.assertTrue((HARNESS / name).read_bytes().isascii(), msg=name)
        self.assertEqual(_harness.thaw(_harness.load_overlay(REPO, "claude-code", defaults=True, cfg=CFG)),
                         _harness.thaw(OVERLAY))

    def test_tool_map_model_map_and_label_equal_install_constants(self) -> None:
        plain = _harness.thaw(OVERLAY)
        got = [(tool, entry["native"], entry["note"]) for tool, entry in plain["tools"]["map"].items()]
        want = [(tool, list(n), note) for tool, (n, note) in PINNED_TOOL_MAP.items()]
        self.assertEqual(got, want)  # order + notes
        self.assertEqual(plain["models"]["tier_map"], PINNED_MODEL_MAP)
        self.assertEqual(plain["tools"]["label"], PINNED_LABEL)
        if LEGACY:  # the pins themselves equal PHASE1_BASE
            legacy = LEGACY.install
            self.assertEqual([(t, list(n), note) for t, (n, note) in legacy.HARNESS_TOOL_MAPS["claude-code"].items()], want)
            self.assertEqual(legacy.CLAUDE_MODEL_MAP, PINNED_MODEL_MAP)
            self.assertEqual(legacy.HARNESS_LABELS["claude-code"], PINNED_LABEL)

    def test_hook_entries_equal_install(self) -> None:
        user = {"Stop": [{"hooks": [{"type": "command", "command": "keep"}]}],
                "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "user-pre"}]}]}
        for scope, project in (("project", REPO), ("project", Path("/tmp/x")), ("user", None)):
            cmd = _install_lib.gate_guard_command(REPO, project, scope, None)
            self.assertEqual(cmd, pinned_hook_command(REPO, project, scope), msg=scope)
            entries = ADAPTER.hook_entries(cmd, OVERLAY)
            self.assertEqual(entries, pinned_hook_entries(cmd))
            merged = ADAPTER.merge_hooks({"hooks": user}, cmd, OVERLAY)
            self.assertEqual(merged, {"hooks": {"Stop": user["Stop"], "PreToolUse": user["PreToolUse"] + entries["PreToolUse"],
                                                "SessionStart": entries["SessionStart"]}})
            self.assertEqual(ADAPTER.merge_hooks(merged, cmd, OVERLAY), merged)  # replaced, never duplicated
            self.assertEqual(ADAPTER.merge_hooks(merged, None, OVERLAY), {"hooks": user})
            if LEGACY:
                legacy = LEGACY.install
                self.assertEqual(cmd, legacy.claude_hook_command(REPO, project, scope, None))
                self.assertEqual(entries, legacy._claude_hook_entries(cmd))
                self.assertEqual(merged, legacy.merge_claude_hooks({"hooks": user}, cmd))
                self.assertEqual(ADAPTER.merge_hooks(merged, None, OVERLAY), legacy.merge_claude_hooks(merged, None))

    def test_execution_policy_line_is_a_frozen_constant(self) -> None:
        # D7: the Claude tuning block keeps the Execution Policy line from a constant, not config.
        self.assertEqual(ADAPTER.EXECUTION_POLICY, "sandbox")
        self.assertEqual(ADAPTER.RUNTIME_LINES, (_render.execution_policy_line("sandbox"),))
        self.assertIsInstance(ADAPTER.RUNTIME_LINES, tuple)


class TestAdapterContract(unittest.TestCase):
    """BR-13a/N12, FR-14: module constants, generated artifacts, custom agent files."""

    def test_constants(self) -> None:
        self.assertEqual(ADAPTER.NAME, "claude-code")
        self.assertEqual(ADAPTER.LABEL, "Claude Code")
        self.assertEqual(ADAPTER.CLI_FEATURES, frozenset({"components", "skills"}))
        for attr in ("install", "generated_artifacts", "validate", "sync_project",
                     "project_install_hint", "custom_agent_files"):
            self.assertTrue(callable(getattr(ADAPTER, attr)), msg=attr)

    def test_settings_artifact_equals_tracked_bytes(self) -> None:
        arts = _harness.call_adapter(ADAPTER, "generated_artifacts", REPO, CFG, OVERLAY)
        value = arts[Path(".claude/settings.json")]
        self.assertIsInstance(value, str)
        self.assertEqual(value.encode("utf-8"), (REPO / ".claude" / "settings.json").read_bytes())
        cmd = _install_lib.gate_guard_command(REPO, REPO, "project", None)
        self.assertEqual(_harness.check_claude_settings(json.loads(value), ".claude/settings.json", cmd,
                                                        _install_lib._trusted_deny(REPO), tracked=True), [])
        for path, text in arts.items():
            _harness.check_artifact_path(REPO, "claude-code", path, set(CFG["agents"]), value=text)

    def test_agent_artifacts_iff_dir_exists_and_match_tune(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo(Path(tmp) / "agent-skills")
            cfg = json.loads((repo / "config" / "config.json").read_text(encoding="utf-8"))
            arts = ADAPTER.generated_artifacts(repo, cfg, OVERLAY)
            self.assertEqual(list(arts), [Path(".claude/settings.json")])
            (repo / ".claude" / "agents").mkdir(parents=True)
            cfg["agents"]["researcher"]["enabled"] = False
            arts = ADAPTER.generated_artifacts(repo, cfg, OVERLAY)
            self.assertEqual(set(arts), {Path(".claude/settings.json")} | {Path(f".claude/agents/{n}.md") for n in cfg["agents"]})
            self.assertIsNone(arts[Path(".claude/agents/researcher.md")])
            for path, text in arts.items():
                _harness.check_artifact_path(repo, "claude-code", path, set(cfg["agents"]), value=text)
            if not LEGACY:
                return  # bootstrap-bytes comparison: test_bootstrapped_agent_files_equal_artifacts
            # Same files as PHASE1_BASE tune.py `_sync_claude_agents` writes.
            with LEGACY.active():
                tune = LEGACY.tune
                # D4: PHASE1 config carried the runtime fields; the Claude line uses the frozen D7 value.
                runtime = {"commandExecutionPolicy": ADAPTER.EXECUTION_POLICY, "inheritMcp": True,
                           "inheritCustomizations": True}
                rendered = {n: tune.render_agent_document(n, {**s, **runtime}, cfg, existing_text=(repo / "agents" / f"{n}.md").read_text(encoding="utf-8"))
                            for n, s in cfg["agents"].items()}
                tune._sync_claude_agents(repo, cfg, rendered, write=True)
            for name in cfg["agents"]:
                path = repo / ".claude" / "agents" / f"{name}.md"
                want = path.read_text(encoding="utf-8") if path.is_file() else None
                got = arts[Path(f".claude/agents/{name}.md")]
                if got is not None:
                    got = strip_standalone(name, got.encode("utf-8")).decode("utf-8")
                self.assertEqual(got, want, msg=name)

    def test_bootstrapped_agent_files_equal_artifacts(self) -> None:
        # D8: `.claude/agents/*.md` are a gitignored bootstrap output, not tracked. Direct: the files the
        # documented bootstrap CLI writes into a repo copy are exactly the adapter's agent artifacts
        # (what `tune.py apply --check` compares); the render itself is pinned by TestGolden.
        settings = Path(".claude/settings.json")
        with temp_work() as work:
            repo = copy_repo(work / "agent-skills")
            proc = subprocess.run(
                [sys.executable, str(repo / "scripts" / "install.py"), "claude-code", "--scope", "project",
                 "--project", str(repo), "--only", "agents"],
                cwd=str(repo), text=True, capture_output=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
            arts = ADAPTER.generated_artifacts(repo, CFG, OVERLAY)
            self.assertEqual(set(arts) - {settings}, {Path(f".claude/agents/{n}.md") for n in CFG["agents"]})
            written = {p.relative_to(repo): p.read_text(encoding="utf-8")
                       for p in (repo / ".claude" / "agents").iterdir()}
            self.assertEqual(written, {p: t for p, t in arts.items() if p != settings and t is not None})
        # This checkout: agent artifacts exist only with a local bootstrap (none in a fresh clone);
        # the tracked settings artifact is always there (bytes: test_settings_artifact_equals_tracked_bytes).
        arts = ADAPTER.generated_artifacts(REPO, CFG, OVERLAY)
        local = REPO / ".claude" / "agents"
        if not local.is_dir():
            self.assertEqual(list(arts), [settings])
            return
        for name in CFG["agents"]:
            path = local / f"{name}.md"
            self.assertEqual(arts[Path(f".claude/agents/{name}.md")], path.read_text(encoding="utf-8"), msg=name)

    def test_installed_agents_carry_floor_natives(self) -> None:
        # BR-6/BR-10: translated tools keep floor natives; read-only roles get no write/spawn natives.
        for name, spec in CFG["agents"].items():
            text = ADAPTER.render_agent(REPO, name, spec, CFG, OVERLAY)
            fm, _ = _frontmatter.parse_frontmatter(text)
            self.assertEqual(_harness.check_native_tools(name, fm["tools"], OVERLAY["tools"]["map"]), [], msg=name)
            self.assertEqual(_harness.check_agent_frontmatter("claude-code", fm, f".claude/agents/{name}.md"), [], msg=name)

    def test_custom_agent_files(self) -> None:
        files = ADAPTER.custom_agent_files(REPO, "myagent")
        self.assertEqual(files, [Path(".claude/agents/myagent.md")])
        for path in files:
            _harness.check_artifact_path(REPO, "claude-code", path, {"myagent"}, kind="custom_agent")

    def test_validate_is_a_no_op_and_hint_matches_tune(self) -> None:
        self.assertIsNone(ADAPTER.validate(REPO, CFG, OVERLAY, object()))
        proj = Path("/tmp/some project")
        hint = ADAPTER.project_install_hint(REPO, proj)
        self.assertEqual(hint, f"python3 {shlex.quote(str(REPO / 'scripts' / 'install.py'))} claude-code --project "
                               f"{shlex.quote(str(proj))}")
        if LEGACY:
            self.assertEqual(hint, LEGACY.tune._install_command(REPO, proj))


class TestReviewScenarios(ParityCase):
    """Round-1 findings: per-step parity plus direct assertions that hold without PHASE1_BASE (never skipped)."""

    def test_prefix_named_custom_agent_keeps_file_name_order(self) -> None:
        # Verifier F-1 (FR-5): `verifier-x.md` sorts before `verifier.md`, as today's file-name order.
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            repo = copy_repo(work / "agent-skills")
            cfg = read_json(repo / "config" / "config.json")
            cfg["agents"]["verifier-x"] = dict(cfg["agents"]["verifier"])
            (repo / "config" / "config.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
            # In sync with config, as `tune.py` keeps every `agents/*.md`: only the name differs.
            text = (repo / "agents" / "verifier.md").read_text(encoding="utf-8")
            text = text.replace("name: verifier\n", "name: verifier-x\n", 1).replace(
                "- **Agent**: `verifier`", "- **Agent**: `verifier-x`", 1)
            (repo / "agents" / "verifier-x.md").write_text(text, encoding="utf-8")
            # ...and its Antigravity file + overlay runtime entry (ADR-007 / D4), as `create-agent` writes them.
            ag_dir = repo / "harnesses" / "antigravity"
            ag_text = (ag_dir / "agents" / "verifier.md").read_text(encoding="utf-8")
            ag_text = ag_text.replace("name: verifier\n", "name: verifier-x\n", 1).replace(
                "- **Agent**: `verifier`", "- **Agent**: `verifier-x`", 1)
            (ag_dir / "agents" / "verifier-x.md").write_text(ag_text, encoding="utf-8")
            overlay = read_json(ag_dir / "overlay.json")
            runtime = overlay["agent_runtime"]["agents"]
            runtime["verifier-x"] = dict(runtime["verifier"])
            (ag_dir / "overlay.json").write_text(json.dumps(overlay, indent=2) + "\n", encoding="utf-8")
            proj = work / "proj"
            proj.mkdir()
            return [outcome(lambda: run(repo, project=proj)), outcome(lambda: run(repo, scope="user")),
                    outcome(lambda: run(repo, project=proj, uninstall=True))]
        value = self.run_both(scenario, direct=True)
        for status, logs in value:
            self.assertEqual(status, "ok")
            names = [Path(line.split()[-1]).name for line in logs if "/.claude/agents/" in line]
            self.assertIn("verifier-x.md", names)
            self.assertEqual(names, sorted(names))

    def test_user_hooks_in_gate_guard_events_survive(self) -> None:
        # Security 2 (M6, M25): user PreToolUse/SessionStart hooks survive; gate_guard replaced, not duplicated.
        user_hooks = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "user-pre"}]}],
                      "SessionStart": [{"hooks": [{"type": "command", "command": "user-start"}]}]}

        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            proj = work / "proj"
            paths = {"project": proj / ".claude" / "settings.json", "user": work / "home" / ".claude" / "settings.json"}
            out = []
            for scope, path in paths.items():
                write_json(path, {"hooks": user_hooks})
                kw = {"project": proj} if scope == "project" else {"scope": "user"}
                for comps, uninstall in ((WITH_HOOKS, False), (WITH_HOOKS, False), (ALL_COMPONENTS, True)):
                    out.append(outcome(lambda: run(REPO, components=comps, uninstall=uninstall, **kw)))
                    out.append((scope, read_json(path)))
            return out
        value = self.run_both(scenario, direct=True)
        states = [v for v in value if v[0] in ("project", "user")]
        self.assertEqual(len(states), 6)
        for idx, (scope, data) in enumerate(states):
            if idx % 3 == 2:
                self.assertEqual(data, {"hooks": user_hooks}, msg=scope)
                continue
            cmd = pinned_hook_command(REPO, REPO / "nope" if scope == "project" else None, scope)
            want = pinned_hook_entries(cmd)
            self.assertEqual(data["hooks"]["PreToolUse"], user_hooks["PreToolUse"] + want["PreToolUse"], msg=scope)
            self.assertEqual(data["hooks"]["SessionStart"], user_hooks["SessionStart"] + want["SessionStart"], msg=scope)

    def test_user_deny_survives_tampered_manifest(self) -> None:
        # Security 2 (M8, M16): a manifest listing user deny entries never removes them.
        user_deny = ["Bash(rm -rf *)", "Skill(my-skill)", "Agent(my-agent)"]

        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            proj = work / "proj"
            write_tuning(proj, TUNING)
            settings, manifest = proj / ".claude" / "settings.json", proj / ".claude" / "aidlc-managed.json"
            write_json(settings, {"permissions": {"deny": user_deny}})

            def tamper() -> None:
                data = read_json(manifest)
                data["deny"] = sorted(set(data["deny"]) | set(user_deny))
                write_json(manifest, data)

            out = [outcome(lambda: run(REPO, project=proj, components=WITH_HOOKS)), read_json(settings)]
            tamper()
            out += [outcome(lambda: run(REPO, project=proj, components=WITH_HOOKS)), read_json(settings)]
            tamper()
            out += [outcome(lambda: run(REPO, project=proj, components=ALL_COMPONENTS, uninstall=True)),
                    read_json(settings)]
            return out
        value = self.run_both(scenario, direct=True)
        self.assertEqual([v[0] for v in value[0::2]], ["ok", "ok", "ok"])
        for state in value[1::2]:
            self.assertTrue(set(user_deny) <= set(state["permissions"]["deny"]), msg=state)
        self.assertIn("Agent(operator)", value[1]["permissions"]["deny"])
        self.assertEqual(value[5], {"permissions": {"deny": user_deny}})

    def test_symlinked_settings_json_outside_is_refused(self) -> None:
        # Security 2: `.claude/settings.json` -> outside the project is refused; the outside file is untouched.
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            target = work / "outside" / "settings.json"
            write_json(target, {"keep": 1})
            plain, tuned = work / "plain", work / "tuned"
            write_tuning(tuned, TUNING)
            for proj in (plain, tuned):
                (proj / ".claude").mkdir(parents=True)
                (proj / ".claude" / "settings.json").symlink_to(target)
            return [outcome(lambda: run(REPO, project=plain, components=WITH_HOOKS)),
                    outcome(lambda: run(REPO, project=tuned, components=WITH_HOOKS)),
                    outcome(lambda: run(REPO, project=tuned)),
                    outcome(lambda: run(REPO, project=plain, components=ALL_COMPONENTS, uninstall=True)),
                    target.read_bytes()]
        value = self.run_both(scenario, expect_ok=False, direct=True)
        self.assertEqual([v[0] for v in value[:4]], ["error"] * 4)
        self.assertEqual(value[4], json.dumps({"keep": 1}).encode())

    def test_bad_manifest_and_permissions_shapes(self) -> None:
        # Security 5 (M28, M26) + verifier F-4: unknown manifest components, empty and non-object permissions.
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            bogus, empty, listed = work / "bogus", work / "empty", work / "listed"
            write_tuning(bogus, TUNING)
            out = [outcome(lambda: run(REPO, project=bogus, components=WITH_HOOKS))]
            manifest = bogus / ".claude" / "aidlc-managed.json"
            write_json(manifest, {**read_json(manifest), "components": ["agents", "bogus"]})
            out += [outcome(lambda: run(REPO, project=bogus)),
                    outcome(lambda: run(REPO, project=bogus, components=ALL_COMPONENTS, uninstall=True))]
            write_tuning(empty, TUNING_NO_DENY)
            write_json(empty / ".claude" / "settings.json", {"permissions": {}})
            out += [outcome(lambda: run(REPO, project=empty, components=WITH_HOOKS)),
                    read_json(empty / ".claude" / "settings.json")]
            write_tuning(listed, TUNING)
            write_json(listed / ".claude" / "settings.json", {"permissions": []})
            out.append(outcome(lambda: run(REPO, project=listed, components=WITH_HOOKS)))
            return out
        value = self.run_both(scenario, direct=True)
        for err in value[1:3]:
            self.assertEqual(err[0], "error")
            self.assertIn("unknown component(s): bogus", err[1])
        self.assertEqual(value[3][0], "ok")
        self.assertEqual(value[4]["permissions"], {})
        self.assertEqual(value[5], ("error", f"{work_path(value[5])}: 'permissions' must be an object; "
                                             "fix it before installing AI-DLC project settings."))


def work_path(err: tuple[str, str]) -> str:
    """The settings path named in an error message (temp dir differs per run)."""
    return err[1].split(": 'permissions'", 1)[0]


@contextlib.contextmanager
def temp_work() -> Iterator[Path]:
    """A resolved temp dir with HOME/USERPROFILE at `<work>/home` (never the real $HOME)."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        home = work / "home"
        home.mkdir()
        with mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}):
            yield work


def adapter_sync(project: Path, check: bool = False, dry_run: bool = False) -> Any:
    return _harness.call_adapter(ADAPTER, "sync_project", REPO, project, check, dry_run, OVERLAY)


class TestDirectBehaviour(unittest.TestCase):
    """Verifier F-5/F-7, security A1 (FR-5, FR-15, BR-9): adapter behaviour asserted directly,
    so a shallow clone without PHASE1_BASE still checks it (these tests never skip)."""

    def test_sync_project_check_dry_run_and_apply(self) -> None:
        # FR-15 (M18, M30, I11, I14): check/dry-run write nothing; apply repairs; project hook command.
        with temp_work() as work:
            proj = work / "proj"
            write_tuning(proj, {"version": 1, "agents": {"operator": {"enabled": False}}})
            adapter_install(REPO, project=proj, skills=NEEDED_WITHOUT_OPERATOR, components=WITH_HOOKS)
            base = proj / ".claude"
            settings, manifest = base / "settings.json", base / "aidlc-managed.json"
            cmd = pinned_hook_command(REPO, proj, "project")
            self.assertNotIn("--user-scope", cmd)
            installed = read_json(settings)
            self.assertEqual(installed["hooks"], pinned_hook_entries(cmd))
            self.assertEqual((read_json(manifest)["skills_source"], read_json(manifest)["skills"]),
                             ("cli", sorted(NEEDED_WITHOUT_OPERATOR)))
            clean = snapshot(proj)
            for kw in ({"check": True}, {"dry_run": True}, {}):
                self.assertEqual(adapter_sync(proj, **kw), (True, []), msg=kw)
                self.assertEqual(snapshot(proj), clean, msg=kw)

            (base / "agents" / "developer.md").write_text("stale", encoding="utf-8")
            shutil.rmtree(base / "skills" / NEEDED_WITHOUT_OPERATOR[0])
            write_json(settings, {**installed, "hooks": pinned_hook_entries(pinned_hook_command(REPO, proj, "user"))})
            want = (False, [".claude/agents/developer.md", f".claude/skills/{NEEDED_WITHOUT_OPERATOR[0]} (missing)",
                            ".claude/settings.json"])
            drifted = snapshot(proj)
            for kw in ({"check": True}, {"dry_run": True}, {"check": True, "dry_run": True}):
                self.assertEqual(adapter_sync(proj, **kw), want, msg=kw)
                self.assertEqual(snapshot(proj), drifted, msg=kw)
            self.assertEqual(adapter_sync(proj), want)
            self.assertEqual(snapshot(proj), clean)
            self.assertEqual(read_json(settings), installed)
            self.assertEqual(adapter_sync(proj, check=True), (True, []))

    def test_sync_project_symlink_method_and_no_manifest(self) -> None:
        # FR-15 (I5): symlink installs report a wrong target / a copied dir; no manifest / home write nothing.
        first, second = NEEDED_WITHOUT_OPERATOR[:2]
        with temp_work() as work:
            proj, plain = work / "proj", work / "plain"
            write_tuning(proj, TUNING)
            plain.mkdir()
            adapter_install(REPO, project=proj, method="symlink")
            link = proj / ".claude" / "skills" / first
            self.assertEqual(adapter_sync(proj, check=True), (True, []))
            link.unlink()
            link.symlink_to(REPO / "skills" / second, target_is_directory=True)
            self.assertEqual(adapter_sync(proj, check=True),
                             (False, [f".claude/skills/{first} (wrong symlink target)"]))
            link.unlink()
            link.mkdir()
            self.assertEqual(adapter_sync(proj, check=True), (False, [f".claude/skills/{first} (not a symlink)"]))
            self.assertEqual(adapter_sync(plain), (True, [
                f"no AI-DLC project install manifest at {plain / '.claude' / 'aidlc-managed.json'}; "
                f"run install.py claude-code --project {plain}"]))
            self.assertEqual(snapshot(plain), {})
        self.assertEqual(adapter_sync(REPO), (True, [ADAPTER.SELF_INSTALL_NOTE]))

    def test_uninstall_updates_deny_manifest_and_keeps_hooks(self) -> None:
        # Security A1 (M19, I3, I10, I12): per-component uninstall of managed deny entries and manifest.
        user_deny = ["Bash(rm -rf *)"]
        skill_deny = [f"Skill({p.name})" for p in _install_lib._iter_skills(REPO)
                      if p.name not in NEEDED_WITHOUT_OPERATOR]
        self.assertTrue(skill_deny)
        with temp_work() as work:
            proj = work / "proj"
            write_tuning(proj, TUNING)
            settings, manifest = proj / ".claude" / "settings.json", proj / ".claude" / "aidlc-managed.json"
            write_json(settings, {"permissions": {"deny": user_deny}})
            adapter_install(REPO, project=proj, components=WITH_HOOKS)
            hooks = pinned_hook_entries(pinned_hook_command(REPO, proj, "project"))
            self.assertEqual(read_json(settings),
                             {"permissions": {"deny": user_deny + ["Agent(operator)"] + skill_deny}, "hooks": hooks})
            installed = read_json(manifest)
            self.assertEqual((installed["components"], installed["deny"]),
                             (sorted(WITH_HOOKS), sorted(["Agent(operator)"] + skill_deny)))

            before = snapshot(proj)
            logs = adapter_install(REPO, project=proj, components=frozenset({"skills"}), uninstall=True, dry_run=True)
            self.assertEqual(snapshot(proj), before)
            self.assertEqual(logs[-2:], [f"[dry-run] remove managed permissions.deny entries in {settings}",
                                         f"[dry-run] update {manifest}"])

            logs = adapter_install(REPO, project=proj, components=frozenset({"skills"}), uninstall=True)
            self.assertEqual(logs[-2:], [f"removed managed permissions.deny entries: {settings}",
                                         f"updated: {manifest}"])
            self.assertEqual(read_json(settings),
                             {"permissions": {"deny": user_deny + ["Agent(operator)"]}, "hooks": hooks})
            self.assertEqual(read_json(manifest), {**installed, "components": ["agents", "hooks", "rules"],
                                                   "deny": ["Agent(operator)"]})
            self.assertEqual(sorted((proj / ".claude" / "skills").iterdir()), [])

            logs = adapter_install(REPO, project=proj, components=ALL_COMPONENTS, uninstall=True)
            self.assertIn(f"removed: {manifest}", logs)
            self.assertEqual(read_json(settings), {"permissions": {"deny": user_deny}})
            self.assertFalse(manifest.exists())

            only = work / "only"
            write_tuning(only, TUNING)
            adapter_install(REPO, project=only, components=frozenset({"agents"}))
            only_settings = only / ".claude" / "settings.json"
            self.assertEqual(read_json(only_settings), {"permissions": {"deny": ["Agent(operator)"]}})
            logs = adapter_install(REPO, project=only, components=frozenset({"agents"}), uninstall=True)
            self.assertEqual(logs[-2:], [f"removed empty: {only_settings}",
                                         f"removed: {only / '.claude' / 'aidlc-managed.json'}"])
            self.assertFalse(only_settings.exists())

    def test_symlink_outside_refused_before_any_write(self) -> None:
        # NFR-2 (I6, M13, M31): every destination is checked before the first write; nothing is half-installed.
        cases = (("tuned", "agents/developer.md"), ("plain", "agents/developer.md"), ("tuned", "settings.json"))
        for kind, rel in cases:
            with self.subTest(kind=kind, rel=rel), temp_work() as work:
                proj, outside = work / "proj", work / "outside"
                outside.write_text('{"keep": 1}', encoding="utf-8")
                if kind == "tuned":
                    write_tuning(proj, TUNING)
                link = proj / ".claude" / rel
                link.parent.mkdir(parents=True)
                link.symlink_to(outside)
                before = snapshot(proj)
                with self.assertRaisesRegex(ValueError, f"refusing to write or remove {link}"):
                    adapter_install(REPO, project=proj, components=WITH_HOOKS)
                self.assertEqual(snapshot(proj), before)
                self.assertEqual(outside.read_text(encoding="utf-8"), '{"keep": 1}')

    def test_settings_and_manifest_shapes_and_disabled_agents(self) -> None:
        # Verifier F-7 (I1, I4, I7, I8; M27): verbatim-moved checks asserted directly.
        cmd = pinned_hook_command(REPO, None, "user")
        user = {"hooks": {"Stop": [{"matcher": "x", "hooks": []}]}}
        merged = ADAPTER.merge_hooks(user, cmd, OVERLAY)
        self.assertEqual(merged["hooks"]["Stop"], user["hooks"]["Stop"])
        self.assertEqual(ADAPTER.merge_hooks(merged, None, OVERLAY), user)
        cfg = json.loads(json.dumps(CFG))
        cfg["agents"]["operator"]["enabled"] = False
        names = list(ADAPTER.render_agents(REPO, cfg, OVERLAY))
        self.assertEqual(names, sorted(f"{n}.md" for n in CFG["agents"] if n != "operator"))
        with temp_work() as work:
            plain, tuned = work / "plain", work / "tuned"
            write_json(plain / ".claude" / "settings.json", {"hooks": {"PreToolUse": {"matcher": "Bash"}}})
            before = snapshot(plain)
            with self.assertRaisesRegex(ValueError, "'hooks.PreToolUse' must be a list"):
                adapter_install(REPO, project=plain, components=WITH_HOOKS)
            self.assertEqual(snapshot(plain), before)
            write_tuning(tuned, TUNING)
            write_json(tuned / ".claude" / "settings.json", {"permissions": {"deny": "Bash"}})
            before = snapshot(tuned)
            with self.assertRaisesRegex(ValueError, "'permissions.deny' must be a list"):
                adapter_install(REPO, project=tuned)
            self.assertEqual(snapshot(tuned), before)
            (tuned / ".claude" / "settings.json").unlink()
            adapter_install(REPO, project=tuned)
            manifest = tuned / ".claude" / "aidlc-managed.json"
            write_json(manifest, {**read_json(manifest), "method": "bogus"})
            before = snapshot(tuned)
            for call in (lambda: adapter_install(REPO, project=tuned), lambda: adapter_sync(tuned, check=True)):
                with self.assertRaisesRegex(ValueError, "'method' must be copy or symlink"):
                    call()
            self.assertEqual(snapshot(tuned), before)


class TestReferenceLoader(unittest.TestCase):
    """Verifier F-6, security A2: the PHASE1_BASE loader leaves nothing behind."""

    FAKE_INSTALL = "import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parent))\n"

    def test_loader_restores_sys_path_with_symlinked_tmpdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real, link = Path(tmp) / "real", Path(tmp) / "link"
            real.mkdir()
            link.symlink_to(real, target_is_directory=True)
            scripts = link / "u4-phase1-fake" / "scripts"
            scripts.mkdir(parents=True)
            for name in ("_frontmatter", "_tuning", "_volume", "tune"):
                (scripts / f"{name}.py").write_text("", encoding="utf-8")
            (scripts / "install.py").write_text(self.FAKE_INSTALL, encoding="utf-8")
            path_before = sys.path[:]
            legacy = Legacy(scripts)
            self.assertEqual(sys.path, path_before)
            self.assertIs(sys.modules["_frontmatter"], _frontmatter)
            self.assertNotIn(legacy.install, list(sys.modules.values()))
            with legacy.active():
                self.assertIs(sys.modules["install"], legacy.install)
            self.assertEqual(sys.path, path_before)
            if LEGACY is None:
                return  # the git extract itself needs PHASE1_BASE; the loader above is what it uses
            extracted = _load_legacy(tmp_root=link)
            assert extracted is not None
            try:
                self.assertEqual(extracted.scripts, extracted.scripts.resolve())
                self.assertEqual(sys.path, path_before)
            finally:
                shutil.rmtree(extracted.scripts.parent, ignore_errors=True)

    def test_stale_extracts_are_purged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = 1_000_000.0
            now = old + STALE_EXTRACT_AGE + 1

            def make(name: str, entries: tuple[str, ...] = ("scripts",), mtime: float = old,
                     marker: bool = True) -> Path:
                path = root / name
                path.mkdir()
                for entry in entries:
                    (path / entry).mkdir()
                if marker:
                    (path / EXTRACT_MARKER).write_text("", encoding="utf-8")
                os.utime(path, (mtime, mtime))
                return path

            stale, empty = make("u4-phase1-stale"), make("u4-phase1-empty", ())
            # U4 security r3 LOW-1: a look-alike dir without this suite's marker is never deleted.
            foreign = make("u4-phase1-x", marker=False)
            (foreign / "scripts" / "data.txt").write_text("keep", encoding="utf-8")
            os.utime(foreign, (old, old))
            linked_marker = make("u4-phase1-linkmark", marker=False)
            (linked_marker / EXTRACT_MARKER).symlink_to(target_file := root / "marker-target")
            target_file.write_text("", encoding="utf-8")
            os.utime(linked_marker, (old, old))
            kept = [make("u4-phase1-fresh", mtime=now - 60), make("u4-phase1-extra", ("scripts", "other")),
                    make("u4-phase2-stale"), foreign, linked_marker]
            target = make("outside")
            (root / "u4-phase1-link").symlink_to(target, target_is_directory=True)
            (root / "u4-phase1-file").write_text("", encoding="utf-8")
            os.utime(root / "u4-phase1-file", (old, old))
            if not hasattr(os, "getuid"):  # no owner check possible: never delete
                self.assertEqual(_purge_stale_extracts(root, now), [])
                return
            with mock.patch.object(os, "getuid", return_value=os.getuid() + 1):
                self.assertEqual(_purge_stale_extracts(root, now), [])  # another user's dirs
            self.assertEqual(_purge_stale_extracts(root, now), [empty, stale])
            self.assertEqual(sorted(p.name for p in root.iterdir()),
                             sorted([p.name for p in kept] + ["outside", "u4-phase1-link", "u4-phase1-file",
                                                              "marker-target"]))
            self.assertTrue((target / "scripts").is_dir())
            self.assertEqual((foreign / "scripts" / "data.txt").read_text(encoding="utf-8"), "keep")

    def test_purge_reports_only_paths_actually_removed(self) -> None:
        # U4 security r3 LOW-2: a dir rmtree could not remove is not reported.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "u4-phase1-stuck"
            (path / "scripts").mkdir(parents=True)
            (path / EXTRACT_MARKER).write_text("", encoding="utf-8")
            os.utime(path, (1.0, 1.0))
            if not hasattr(os, "getuid"):
                self.skipTest("no owner check: purge never deletes")
            with mock.patch.object(shutil, "rmtree"):
                self.assertEqual(_purge_stale_extracts(root, STALE_EXTRACT_AGE + 10.0), [])


class TestOverlayPrecedence(unittest.TestCase):
    """Verifier F-2 / security 3 (BR-9, BR-15): tuned model > overlay per-agent model > core tier."""

    def test_tuned_model_beats_overlay_agent_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            repo = copy_repo(work / "agent-skills")
            path = repo / "harnesses" / "claude-code" / "overlay.json"
            data = read_json(path)
            data["models"]["agents"] = {"developer": "opus"}
            path.write_text(json.dumps(data), encoding="utf-8")
            projects = {"tuned": {"version": 1, "agents": {"developer": {"model": "flash"}}},
                        "untuned": {"version": 1, "agents": {"architect": {"model": "flash"}}}, "plain": None}
            models = {}
            with mock.patch.dict(os.environ, {"HOME": str(work / "home")}):
                for name, tuning in projects.items():
                    proj = work / name
                    proj.mkdir()
                    if tuning:
                        write_tuning(proj, tuning)
                    adapter_install(repo, project=proj, components=frozenset({"agents"}))
                    fm = {a: _frontmatter.parse_frontmatter((proj / ".claude" / "agents" / f"{a}.md").read_text())[0]
                          for a in ("developer", "architect")}
                    models[name] = (fm["developer"].get("model"), fm["architect"].get("model"))
        arch = PINNED_MODEL_MAP[CFG["agents"]["architect"]["model"]]
        self.assertEqual(models["tuned"][0], "haiku")
        self.assertEqual(models["untuned"], ("opus", "haiku"))
        self.assertEqual(models["plain"][0], "opus")
        self.assertEqual(models["tuned"][1], None if arch == "inherit" else arch)

    def test_overlay_instruction_follows_preamble_and_core_instructions(self) -> None:
        # Security 4 (FR-19): core instructions, then the fixed preamble, then the overlay instruction.
        overlay = _harness.thaw(OVERLAY)
        overlay["instructions"]["agents"]["developer"] = ["Overlay says hi."]
        spec = {**CFG["agents"]["developer"], "custom_instructions": ["Core first."]}
        text = ADAPTER.render_agent(REPO, "developer", spec, CFG, overlay)
        self.assertEqual(_render.OVERLAY_INSTRUCTIONS_PREAMBLE, PINNED_PREAMBLE)
        positions = [text.index(f"  {n}. {line}\n") for n, line in
                     ((1, "Core first."), (2, PINNED_PREAMBLE), (3, "Overlay says hi."))]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("Overlay says hi.", ADAPTER.render_agent(REPO, "developer", spec, CFG, OVERLAY))


class TestStandaloneInstructions(unittest.TestCase):
    """Standalone role calls, asserted directly (never skipped).

    Covers: FR-1, FR-2, BR-1, BR-2, NFR-1.
    """

    def test_overlay_pins_exactly_the_five_roles(self) -> None:
        # Covers: FR-1, FR-2
        for name in ("overlay.json", "overlay.defaults.json"):
            got = read_json(HARNESS / name)["instructions"]["agents"]
            self.assertEqual(got, {role: [line] for role, line in PINNED_STANDALONE.items()}, msg=name)
            for role, lines in got.items():
                for line in lines:
                    self.assertIn("(.aidlc/state.json is missing or its phase is completed) and your prompt "
                                  "gives no unit ID", line, msg=(name, role))
                    self.assertTrue(line.isascii() and line.isprintable(), msg=(name, role))

    def test_installed_roles_carry_preamble_then_their_line(self) -> None:
        # Covers: FR-1, FR-2, BR-1
        with temp_work() as work:
            proj = work / "proj"
            proj.mkdir()
            adapter_install(REPO, project=proj, components=frozenset({"agents"}))
            texts = {p.stem: p.read_text(encoding="utf-8") for p in (proj / ".claude" / "agents").glob("*.md")}
        for role, line in PINNED_STANDALONE.items():
            # Custom instructions from tune.py come first, so the two list numbers are not fixed.
            found = re.search(rf"(?m)^  (\d+)\. {re.escape(PINNED_PREAMBLE)}\n  (\d+)\. {re.escape(line)}\n"
                              r"<!-- AIDLC:TUNING:END -->", texts[role])
            self.assertIsNotNone(found, msg=role)
            self.assertEqual(int(found[2]), int(found[1]) + 1, msg=role)
            self.assertEqual(texts[role].count("Standalone call:"), 1, msg=role)
        for role in ("researcher", "orchestrator"):
            self.assertNotIn(PINNED_PREAMBLE, texts[role], msg=role)
            self.assertNotIn("Standalone call", texts[role], msg=role)

    def test_instructions_are_the_only_difference_they_make(self) -> None:
        # Covers: BR-2, NFR-1 (frontmatter incl. tools and the rest of the body are unchanged).
        bare = _harness.thaw(OVERLAY)
        bare["instructions"]["agents"] = {}
        for role in PINNED_STANDALONE:
            for custom in ([], ["Core first.", "Core second."]):
                spec = {**CFG["agents"][role], "custom_instructions": custom}
                got = ADAPTER.render_agent(REPO, role, spec, CFG, OVERLAY).encode("utf-8")
                want = ADAPTER.render_agent(REPO, role, spec, CFG, bare).encode("utf-8")
                self.assertNotEqual(got, want, msg=(role, custom))
                self.assertEqual(strip_standalone(role, got), want, msg=(role, custom))

    def test_normaliser_leaves_unrelated_differences(self) -> None:
        # Covers: NFR-1
        bare = _harness.thaw(OVERLAY)
        bare["instructions"]["agents"] = {}
        spec = CFG["agents"]["developer"]
        want = ADAPTER.render_agent(REPO, "developer", spec, CFG, bare).encode("utf-8")
        line = PINNED_STANDALONE["developer"]
        for items in ([line, "Another extra line."], ["Another extra line.", line], [line + " Also this."],
                      [PINNED_STANDALONE["architect"]]):
            overlay = _harness.thaw(OVERLAY)
            overlay["instructions"]["agents"]["developer"] = items
            got = ADAPTER.render_agent(REPO, "developer", spec, CFG, overlay).encode("utf-8")
            self.assertNotEqual(strip_standalone("developer", got), want, msg=items)
        got = ADAPTER.render_agent(REPO, "developer", spec, CFG, OVERLAY).encode("utf-8")
        self.assertEqual(strip_standalone("researcher", got), got)
        self.assertEqual(strip_standalone("developer", got + b"tail\n"), want + b"tail\n")
        self.assertNotEqual(strip_standalone("developer", got.replace(b"## Core", b"## Kore", 1)), want)


class TestGolden(unittest.TestCase):
    """OC-1 (NFR-5): adapter installs == `harnesses/claude-code/install-golden.json` (needs no git history)."""

    def test_adapter_matches_install_golden(self) -> None:
        golden = read_json(HARNESS / "install-golden.json")
        commands = {"claude-code-user": {"scope": "user"},
                    "claude-code-project": {"scope": "project", "components": WITH_HOOKS}}
        self.assertEqual(set(golden["commands"]), set(commands))
        for cmd_id, kw in commands.items():
            with tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp).resolve()
                roots = {"<HOME>": work / f"home-{cmd_id}"}
                roots["<HOME>"].mkdir()
                if kw["scope"] == "project":
                    roots["<PROJECT>"] = work / f"proj-{cmd_id}"
                    roots["<PROJECT>"].mkdir()
                    kw = {**kw, "project": roots["<PROJECT>"]}
                home = str(roots["<HOME>"])
                with mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}):
                    adapter_install(REPO, **kw)
                got = cip.collect(cip.CommandRun(cmd_id, [], 0, roots), REPO)
                got = {k: v for k, v in got.items() if cip.in_golden_scope(cmd_id, k)}
                self.assertEqual(got, golden["commands"][cmd_id]["files"], msg=cmd_id)


class TestIsolation(ParityCase):
    """OC-4: an Antigravity overlay model override leaves Claude output unchanged."""

    def test_other_harness_overlay_does_not_change_claude_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo(Path(tmp) / "agent-skills")
            proj = Path(tmp) / "proj"
            proj.mkdir()
            adapter_install(repo, project=proj, components=WITH_HOOKS)
            before = snapshot(proj)
            arts_before = ADAPTER.generated_artifacts(repo, CFG, OVERLAY)
            other = repo / "harnesses" / "antigravity" / "overlay.json"
            other.write_text(json.dumps({"version": 1, "harness": "antigravity",
                                         "models": {"tier_map": {"inherit": "inherit", "flash_lite": "flash_lite",
                                                                 "flash": "flash", "pro": "pro"},
                                                    "agents": {"developer": "pro", "architect": "pro"}}}),
                             encoding="utf-8")
            shutil.rmtree(proj / ".claude")
            adapter_install(repo, project=proj, components=WITH_HOOKS)
            self.assertEqual(snapshot(proj), before)
            self.assertEqual(ADAPTER.generated_artifacts(repo, CFG, OVERLAY), arts_before)

    def test_adapter_source_stays_in_its_lane(self) -> None:
        source = (HARNESS / "adapter.py").read_text(encoding="utf-8")
        for needle in ("antigravity", "overlay.json", "import install", "from install", "import tune", "sys.path"):
            self.assertNotIn(needle, source, msg=needle)


if __name__ == "__main__":
    unittest.main()
