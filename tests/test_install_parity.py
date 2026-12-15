"""OC-1 install parity tool tests (U1: BR-4, BR-5, BR-8, FR-1, FR-2, FR-9, FR-15, NFR-2, NFR-4, NFR-8).

Every install runs as a subprocess with an explicit temp ``HOME`` and temp
project dirs; the real ``$HOME`` is never used. Temp git repos are built from
the tracked tree only, so nothing here depends on untracked content such as
``.claude/worktrees/``.
"""

from __future__ import annotations

import hashlib
import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "scripts" / "check_install_parity.py"
HAS_GIT = shutil.which("git") is not None
GIT_ID = ["-c", "user.name=parity", "-c", "user.email=parity@example.invalid", "-c", "commit.gpgsign=false"]
COMMAND_IDS = {"claude-code-user", "claude-code-project", "antigravity-user", "antigravity-project"}
AG_USER = "<HOME>/.gemini/config/plugins/agent-skills/"
AG_PROJECT = "<PROJECT>/.agents/plugins/agent-skills/"
AG_ROOTS = {"antigravity-user": AG_USER, "antigravity-project": AG_PROJECT}
FROZEN = (
    "scripts/hooks/gate_guard.py",
    "scripts/state.py",
    "scripts/_audit.py",
    "scripts/_signoff.py",
    "scripts/_statelock.py",
    "scripts/_volume.py",
    "scripts/_traceability.py",
)


def _load_tool():
    spec = importlib.util.spec_from_file_location("check_install_parity", TOOL)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations via sys.modules
    spec.loader.exec_module(module)
    return module


def _run_tool(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, str(TOOL), *args], capture_output=True, text=True, env=env, timeout=600
    )


def _git(repo: Path, *args: str) -> str:
    """Security 4: never inherit GIT_* (e.g. a pre-commit hook's GIT_INDEX_FILE) into temp-repo git calls."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    out = subprocess.run(
        ["git", "-C", str(repo), *GIT_ID, *args], capture_output=True, text=True, check=True, env=env
    )
    return out.stdout.strip()


def _tree_hash(root: Path) -> str:
    """Hash of every dir, file (bytes) and symlink (target) under ``root``."""
    digest = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(dirnames + filenames):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root)
            mode = os.lstat(path).st_mode
            if stat.S_ISLNK(mode):
                digest.update(f"L {rel} -> {os.readlink(path)}\n".encode())
            elif stat.S_ISREG(mode):
                with open(path, "rb") as fh:
                    digest.update(f"F {rel} {hashlib.sha256(fh.read()).hexdigest()}\n".encode())
            else:
                digest.update(f"D {rel}\n".encode())
    return digest.hexdigest()


def _append(path: Path, text: str) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(text)


def _replace_once(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise AssertionError(f"expected one {old!r} in {path}")
    path.write_text(text.replace(old, new), encoding="utf-8")


# Install code the mutations below edit (U6: install.py only dispatches to the harness adapters).
AG_ADAPTER = "harnesses/antigravity/adapter.py"
INSTALL_LIB = "scripts/_install_lib.py"


def _after_plugin_copy(repo: Path, code: str) -> None:
    """Insert ``code`` (using ``plugin_dst``) into the Antigravity adapter's ``install`` of a temp
    repo right after every plugin entry is copied."""
    line = '    notes = [f"skipped {path}: not a configured agent file (not shipped)" for path in skipped]\n'
    _replace_once(repo / AG_ADAPTER, line, "    plugin_dst = dst\n" + code + line)


def _mutate_install(repo: Path, move_hook: bool = False, drop_home_lines: bool = False, append_plugin: bool = False) -> None:
    """Edit the install code of a temp repo (``scripts/_install_lib.py``, the Antigravity adapter)
    to produce realistic install regressions."""
    lib = repo / INSTALL_LIB
    if move_hook:  # the settings.json hook command points to a missing script
        _replace_once(lib, "(repo_root / GATE_GUARD_MARKER).resolve()", '(repo_root / "scripts/hooks/moved.py").resolve()')
    if drop_home_lines:  # every rendered line naming the repo path disappears
        _append(
            lib,
            "\n\n_parity_home_note = render_home_note\n\n\n"
            "def render_home_note(repo_root):\n"
            "    root = str(repo_root.resolve())\n"
            '    return "\\n".join(line for line in _parity_home_note(repo_root).split("\\n") if root not in line)\n',
        )
    if append_plugin:  # the Antigravity install rewrites two pass-through files
        _after_plugin_copy(
            repo,
            '    for _name in ("LICENSE", "README.md"):\n'
            '        with open(plugin_dst / _name, "a", encoding="utf-8") as _fh:\n'
            '            _fh.write("\\nappended by install\\n")\n',
        )


def _file(sha: str = "0" * 64) -> dict:
    return {"type": "file", "sha256": sha}


def _manifest(files: dict[str, dict], cmd_id: str = "antigravity-user") -> dict:
    return {"version": 1, "commands": {cmd_id: {"argv": ["python3"], "returncode": 0, "files": files}}}


class ParityTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def make_tmp(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="parity-test-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return tmp

    def make_git_repo(self) -> Path:
        """A temp git repo holding a copy of this repo's tracked tree, one commit."""
        repo = self.make_tmp() / "repo"
        self.tool.copy_tracked_tree(REPO, repo)
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        return repo


class NormalisationTests(ParityTestCase):
    def test_repo_and_temp_roots_become_placeholders(self) -> None:
        roots = {"<REPO>": "/x/agent-skills", "<HOME>": "/t/home-1", "<PROJECT>": "/t/home-1/proj"}
        data = b"hook /x/agent-skills/scripts/hooks/gate_guard.py\nhome /t/home-1/a proj /t/home-1/proj/b\n"
        self.assertEqual(
            self.tool.normalise(data, roots),
            b"hook <REPO>/scripts/hooks/gate_guard.py\nhome <HOME>/a proj <PROJECT>/b\n",
        )

    def test_any_normalised_difference_is_fail(self) -> None:
        """Security 1: a changed or deleted <REPO> line is a real change, never path-line-only."""
        roots = {"<REPO>": "/x/one"}
        base = self.tool.file_entry(b"same\nrepo at /x/one\n", roots)
        self.assertNotIn("sha256_nopath", base)
        moved = self.tool.file_entry(b"same\nrepo at /x/one/moved\n", roots)
        deleted = self.tool.file_entry(b"same\n", roots)
        self.assertEqual(self.tool.classify_entry(base, moved), "FAIL")
        self.assertEqual(self.tool.classify_entry(base, deleted), "FAIL")
        elsewhere = self.tool.file_entry(b"same\nrepo at /y/two\n", {"<REPO>": "/y/two"})
        self.assertIsNone(self.tool.classify_entry(base, elsewhere))

    def test_json_escaped_repo_paths_are_normalised(self) -> None:
        for path in ('/x/a"b\\c', "/x/\u00fcber"):
            for ascii_only in (True, False):
                with self.subTest(path=path, ascii_only=ascii_only):
                    data = json.dumps({"command": f'python3 "{path}/hook.py"'}, ensure_ascii=ascii_only).encode()
                    self.assertEqual(
                        self.tool.normalise(data, {"<REPO>": path}),
                        json.dumps({"command": 'python3 "<REPO>/hook.py"'}).encode(),
                    )


class ScopeTests(ParityTestCase):
    """D6 scope: in scope by default; pass-through only for listed plugin entries (security 2/3, F-1)."""

    def classes(self, base: dict, head: dict) -> dict[str, str]:
        diffs = self.tool.compare_manifests(base, head, list(head["commands"]), lambda *_args: True)
        return {key: verdict for verdict, _cmd, key in diffs}

    def test_paths_outside_the_plugin_dir_are_in_scope(self) -> None:
        cases = {
            "antigravity-user": ["<HOME>/.gemini/settings.json", "<HOME>/.gemini/config/plugins/agent-skills",
                                 "<HOME>/.gemini/config/plugins/other/README.md"],
            "antigravity-project": ["<PROJECT>/.agents/mcp.json"],
        }
        for cmd_id, keys in cases.items():
            with self.subTest(cmd_id=cmd_id):
                head = _manifest({key: _file() for key in keys}, cmd_id)
                self.assertEqual(self.classes(_manifest({}, cmd_id), head), {key: "FAIL" for key in keys})
                for key in keys:
                    self.assertTrue(self.tool.in_golden_scope(cmd_id, key), key)

    def test_frozen_governance_runtime_never_passes_through(self) -> None:
        base = _manifest({AG_USER + rel: _file() for rel in FROZEN})
        changed = _manifest({AG_USER + rel: _file("1" * 64) for rel in FROZEN})
        self.assertEqual(self.classes(base, changed), {AG_USER + rel: "FAIL" for rel in FROZEN})
        self.assertEqual(self.classes(base, _manifest({})), {AG_USER + rel: "FAIL" for rel in FROZEN})
        for rel in FROZEN:
            self.assertTrue(self.tool.in_golden_scope("antigravity-user", AG_USER + rel), rel)

    def test_only_listed_plugin_entries_may_pass_through(self) -> None:
        passing = ["README.md", "LICENSE", ".gitignore", ".github/workflows/ci.yml", "config/config.json",
                   "docs/architecture.md", "harnesses/antigravity/x.json", "scripts/install.py", "workflows/pipeline.py"]
        failing = ["skills/workflow/SKILL.md", "plugin.json", "hooks.json", "assets/logo.svg", "newdir/x.md",
                   "scripts", "README.md/x", "CLAUDE.md"]
        head = _manifest({AG_USER + rel: _file() for rel in passing + failing})
        expected = {AG_USER + rel: "pass-through" for rel in passing}
        expected.update({AG_USER + rel: "FAIL" for rel in failing})
        self.assertEqual(self.classes(_manifest({}), head), expected)
        for rel in passing:
            self.assertFalse(self.tool.in_golden_scope("antigravity-user", AG_USER + rel), rel)
        self.assertTrue(self.tool.in_golden_scope("claude-code-user", "<HOME>/.claude/README.md"))

    def test_argv_or_returncode_change_alone_is_fail(self) -> None:
        """F-10, FR-1: identical files never hide a changed command line or exit code."""
        for field, value, marker in (("argv", ["python3", "-x"], "<argv>"), ("returncode", 1, "<returncode>")):
            with self.subTest(field=field):
                head = _manifest({})
                head["commands"]["antigravity-user"][field] = value
                self.assertEqual(
                    self.tool.compare_manifests(_manifest({}), head, ["antigravity-user"], lambda *_args: True),
                    [("FAIL", "antigravity-user", marker)],
                )


class HardeningTests(ParityTestCase):
    def test_install_env_drops_python_injection_vars(self) -> None:
        with mock.patch.dict(os.environ, {"PYTHONPATH": "/evil", "PYTHONSTARTUP": "/evil.py"}):
            env = self.tool._install_env(Path("/t/home"))
        self.assertNotIn("PYTHONPATH", env)
        self.assertNotIn("PYTHONSTARTUP", env)
        self.assertEqual(env["HOME"], "/t/home")

    def test_git_error_is_one_line_and_exit_2(self) -> None:
        err = subprocess.CalledProcessError(128, ["git", "worktree", "add"], stderr=b"fatal: boom\nmore\n")
        stderr = io.StringIO()
        with mock.patch.object(self.tool, "compare_rev", side_effect=err), contextlib.redirect_stderr(stderr):
            code = self.tool.main(["compare-rev", "--base", "HEAD"])
        self.assertEqual(code, 2)
        lines = stderr.getvalue().splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("error: git worktree add failed"), lines)

    def test_rev_is_validated_after_end_of_options(self) -> None:
        done = subprocess.CompletedProcess([], 0, stdout=b"a" * 40 + b"\n", stderr=b"")
        with mock.patch.object(self.tool, "_git_bin", return_value="git"), mock.patch.object(
            self.tool.subprocess, "run", return_value=done
        ) as run:
            self.assertEqual(self.tool.resolve_rev(Path("/r"), "-x"), "a" * 40)
        argv = run.call_args.args[0]
        self.assertLess(argv.index("--end-of-options"), argv.index("-x^{commit}"))

    def test_git_drops_every_inherited_git_var_but_exec_path(self) -> None:
        """F-13, NFR-8: no GIT_* config, object-dir or repo override reaches git; GIT_EXEC_PATH stays."""
        env = {
            "GIT_CONFIG_PARAMETERS": "'core.hooksPath=/evil'",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.hooksPath",
            "GIT_CONFIG_VALUE_0": "/evil",
            "GIT_OBJECT_DIRECTORY": "/evil",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": "/evil",
            "GIT_DIR": "/evil",
            "GIT_EXEC_PATH": "/opt/git-core",
            "PARITY_KEEP": "1",
        }
        done = subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"")
        with mock.patch.dict(os.environ, env), mock.patch.object(
            self.tool, "_git_bin", return_value="git"
        ), mock.patch.object(self.tool.subprocess, "run", return_value=done) as run:
            self.tool._git(Path("/r"), "status")
        passed = run.call_args.kwargs["env"]
        self.assertEqual({key for key in passed if key.startswith("GIT_")}, {"GIT_EXEC_PATH"})
        self.assertEqual(passed["GIT_EXEC_PATH"], "/opt/git-core")
        self.assertEqual(passed["PARITY_KEEP"], "1")


class SnapshotTests(ParityTestCase):
    def test_snapshot_is_deterministic_and_normalised(self) -> None:
        first = self.tool.snapshot(REPO)
        second = self.tool.snapshot(REPO)
        self.assertEqual(first, second)
        self.assertEqual(set(first["commands"]), COMMAND_IDS)
        dump = json.dumps(first)
        self.assertNotIn(str(REPO), dump)
        self.assertNotIn(tempfile.gettempdir() + "/", dump)
        for cmd_id, run in first["commands"].items():
            with self.subTest(cmd_id=cmd_id):
                self.assertEqual(run["returncode"], 0)
                self.assertTrue(run["files"])
                self.assertTrue(all(k.startswith(("<HOME>/", "<PROJECT>/")) for k in run["files"]))
        settings = first["commands"]["claude-code-project"]["files"]["<PROJECT>/.claude/settings.json"]
        self.assertEqual(settings["type"], "file")

    def test_snapshot_cli_writes_sorted_json(self) -> None:
        out = self.make_tmp() / "snap.json"
        proc = _run_tool("snapshot", "--repo", str(REPO), "--out", str(out))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        text = out.read_text(encoding="utf-8")
        data = json.loads(text)
        self.assertEqual(text, json.dumps(data, indent=2, sort_keys=True) + "\n")
        self.assertEqual(set(data["commands"]), COMMAND_IDS)

    @unittest.skipUnless(HAS_GIT, "git is required to copy the tracked tree")
    def test_snapshot_never_writes_real_home_or_repo(self) -> None:
        tmp = self.make_tmp()
        repo = tmp / "repo"
        self.tool.copy_tracked_tree(REPO, repo)
        sentinel_home = tmp / "real-home"
        sentinel_home.mkdir()
        before = _tree_hash(repo)
        with mock.patch.dict(os.environ, {"HOME": str(sentinel_home)}):
            self.tool.snapshot(repo)
        self.assertEqual(_tree_hash(repo), before)
        self.assertEqual(list(sentinel_home.iterdir()), [])

    def test_run_installs_cli_succeeds(self) -> None:
        proc = _run_tool("run-installs", "--repo", str(REPO))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class GoldenTests(ParityTestCase):
    def test_goldens_exist_with_d6_scope(self) -> None:
        claude = json.loads((REPO / "harnesses/claude-code/install-golden.json").read_text(encoding="utf-8"))
        anti = json.loads((REPO / "harnesses/antigravity/install-golden.json").read_text(encoding="utf-8"))
        self.assertEqual(set(claude["commands"]), {"claude-code-user", "claude-code-project"})
        self.assertEqual(set(anti["commands"]), {"antigravity-user", "antigravity-project"})
        self.assertIn("<PROJECT>/.claude/settings.json", claude["commands"]["claude-code-project"]["files"])
        for run in claude["commands"].values():
            self.assertFalse(any("sha256_nopath" in entry for entry in run["files"].values()))
        for cmd_id, run in anti["commands"].items():
            with self.subTest(cmd_id=cmd_id):
                self.assertTrue(all(self.tool.in_golden_scope(cmd_id, key) for key in run["files"]))
                rels = {self.tool.plugin_relpath(cmd_id, key) for key in run["files"]}
                self.assertLessEqual({"plugin.json", "hooks.json", "skills/workflow/SKILL.md", *FROZEN}, rels)
                self.assertNotIn("README.md", rels)
                self.assertNotIn("scripts/install.py", rels)

    @unittest.skipUnless(HAS_GIT, "git is required to copy the tracked tree")
    def test_golden_check_passes_on_tracked_tree(self) -> None:
        """F-11: untracked/ignored working-tree files never decide the golden check."""
        proc = _run_tool("golden", "--check", "--repo", str(self.golden_repo()))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def golden_repo(self) -> Path:
        repo = self.make_tmp() / "repo"
        self.tool.copy_tracked_tree(REPO, repo)
        for harness in ("claude-code", "antigravity"):
            golden = Path("harnesses", harness, "install-golden.json")
            (repo / golden).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / golden, repo / golden)
        return repo

    @unittest.skipUnless(HAS_GIT, "git is required to copy the tracked tree")
    def test_golden_check_fails_on_hook_path_repo_line_and_frozen_file_changes(self) -> None:
        """Security 1 + 2, FR-15: these used to be path-line-only / out of the golden."""
        repo = self.golden_repo()
        _mutate_install(repo, move_hook=True, drop_home_lines=True)
        (repo / "scripts/hooks/gate_guard.py").unlink()
        proc = _run_tool("golden", "--check", "--repo", str(repo))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("FAIL\tclaude-code-project\t<PROJECT>/.claude/settings.json\n", proc.stdout)
        self.assertIn("FAIL\tclaude-code-user\t<HOME>/.claude/rules/aidlc.md\n", proc.stdout)
        self.assertIn(f"FAIL\tantigravity-user\t{AG_USER}scripts/hooks/gate_guard.py\n", proc.stdout)
        self.assertNotIn("path-line-only", proc.stdout)

    @unittest.skipUnless(HAS_GIT, "git is required to copy the tracked tree")
    def test_golden_check_fails_when_a_loaded_artifact_changes(self) -> None:
        repo = self.golden_repo()
        proc = _run_tool("golden", "--check", "--repo", str(repo))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        _append(repo / "skills/workflow/SKILL.md", "\nparity drift line\n")
        proc = _run_tool("golden", "--check", "--repo", str(repo), "--harness", "antigravity")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("FAIL", proc.stdout)
        self.assertIn("skills/workflow/SKILL.md", proc.stdout)


@unittest.skipUnless(HAS_GIT, "git is required to copy the tracked tree")
class PropagationTests(ParityTestCase):
    def test_skill_edit_reaches_all_four_installs(self) -> None:
        """FR-9 / BR-4: one skills/ source feeds every install."""
        tmp = self.make_tmp()
        repo = tmp / "repo"
        self.tool.copy_tracked_tree(REPO, repo)
        marker = "FR-9 propagation marker line"
        _append(repo / "skills/workflow/SKILL.md", f"\n{marker}\n")
        for cmd_id in sorted(COMMAND_IDS):
            with self.subTest(cmd_id=cmd_id):
                run = self.tool.run_command(repo, cmd_id, tmp / "work")
                self.assertEqual(run.returncode, 0)
                hits = [
                    Path(dirpath) / "SKILL.md"
                    for root in run.roots.values()
                    for dirpath, _dirs, files in os.walk(root)
                    if "SKILL.md" in files and dirpath.replace(os.sep, "/").endswith("/skills/workflow")
                ]
                self.assertEqual(len(hits), 1, hits)
                self.assertIn(marker, hits[0].read_text(encoding="utf-8"))


@unittest.skipUnless(HAS_GIT, "git is required for compare-rev")
class CompareRevTests(ParityTestCase):
    def worktree_entries(self, repo: Path) -> int:
        return _git(repo, "worktree", "list", "--porcelain").count("worktree ")

    def test_classifies_pass_through_and_fail(self) -> None:
        repo = self.make_git_repo()
        base = _git(repo, "rev-parse", "HEAD")
        _append(repo / "README.md", "\npass-through edit\n")
        _append(repo / "scripts/validate.py", "\n# pass-through edit\n")
        _git(repo, "commit", "-qam", "pass-through only")
        explained = _git(repo, "rev-parse", "HEAD")

        proc = _run_tool("compare-rev", "--repo", str(repo), "--base", base, "--head", explained)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(f"pass-through\tantigravity-user\t{AG_USER}README.md\n", proc.stdout)
        self.assertRegex(proc.stdout, r"pass-through\tantigravity-project\t<PROJECT>/\S+/scripts/validate\.py\n")
        self.assertNotIn("FAIL\t", proc.stdout)

        _append(repo / "skills/workflow/SKILL.md", "\nbehaviour change\n")
        _git(repo, "commit", "-qam", "skill change")
        proc = _run_tool("compare-rev", "--repo", str(repo), "--base", base)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"FAIL\tclaude-code-user\t<HOME>/\.claude/skills/workflow/SKILL\.md")
        self.assertRegex(proc.stdout, r"FAIL\tantigravity-project\t<PROJECT>/\S+/skills/workflow/SKILL\.md")
        self.assertEqual(self.worktree_entries(repo), 1)

    def test_fails_on_repo_lines_frozen_files_and_install_written_pass_through(self) -> None:
        """Security 1 + 2, F-2: none of these may be explained away."""
        repo = self.make_git_repo()
        base = _git(repo, "rev-parse", "HEAD")
        _mutate_install(repo, move_hook=True, drop_home_lines=True, append_plugin=True)
        _append(repo / "README.md", "\nsource edit\n")
        (repo / "scripts/hooks/gate_guard.py").unlink()
        _git(repo, "commit", "-qam", "regressions")

        proc = _run_tool("compare-rev", "--repo", str(repo), "--base", base)
        out = proc.stdout
        self.assertEqual(proc.returncode, 1, out + proc.stderr)
        self.assertIn("FAIL\tclaude-code-project\t<PROJECT>/.claude/settings.json\n", out)
        self.assertIn("FAIL\tclaude-code-user\t<HOME>/.claude/rules/aidlc.md\n", out)
        for rel in ("scripts/hooks/gate_guard.py", "LICENSE", "README.md"):
            self.assertIn(f"FAIL\tantigravity-user\t{AG_USER}{rel}\n", out)
        # The edited shipped install code passes through; the adapter is not shipped in the plugin.
        self.assertIn(f"pass-through\tantigravity-user\t{AG_USER}{INSTALL_LIB}\n", out)
        self.assertNotIn(AG_ADAPTER, out)
        self.assertNotIn("path-line-only", out)
        self.assertEqual(self.worktree_entries(repo), 1)

    def commit_all(self, repo: Path, message: str) -> str:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", message)
        return _git(repo, "rev-parse", "HEAD")

    def fails(self, stdout: str) -> set[tuple[str, str]]:
        return {tuple(line.split("\t")[1:]) for line in stdout.splitlines() if line.startswith("FAIL\t")}

    def test_install_only_changes_to_unchanged_sources_fail(self) -> None:
        """F-7, D6, FR-2: an install-side change to a pass-through file whose source is not in the diff fails."""
        repo = self.make_git_repo()
        original = (repo / AG_ADAPTER).read_bytes()
        _mutate_install(repo, append_plugin=True)  # base appends to LICENSE and README.md
        _after_plugin_copy(repo, '    (plugin_dst / "docs/architecture.md").unlink()\n')  # base skips a doc
        base = self.commit_all(repo, "base install rewrites and skips pass-through files")
        (repo / AG_ADAPTER).write_bytes(original)
        head = self.commit_all(repo, "head install copies them verbatim")

        proc = _run_tool("compare-rev", "--repo", str(repo), "--base", base, "--head", head)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        expected = {(cmd_id, root + rel) for cmd_id, root in AG_ROOTS.items()
                    for rel in ("LICENSE", "README.md", "docs/architecture.md")}
        self.assertEqual(self.fails(proc.stdout), expected)
        # The edited adapter is not shipped in the plugin: it is neither a FAIL nor a pass-through.
        self.assertNotIn(AG_ADAPTER, proc.stdout)
        self.assertIn(": 6 FAIL, 0 pass-through\n", proc.stdout)

    def test_missing_outputs_pass_through_only_when_the_source_is_gone(self) -> None:
        """F-8, F-9, D6, FR-2: deleted/renamed sources pass through; a dropped copy of a live source fails."""
        repo = self.make_git_repo()
        base = _git(repo, "rev-parse", "HEAD")
        _after_plugin_copy(
            repo,
            '    for _rel in ("config/config.json", "docs/customization-guide.md"):\n'
            "        (plugin_dst / _rel).unlink()\n",
        )
        _append(repo / "docs/customization-guide.md", "\nsource still exists\n")
        _git(repo, "rm", "-q", "docs/outcomes/harness-core-split.md")
        _git(repo, "mv", "docs/architecture.md", "docs/architecture-renamed.md")
        head = self.commit_all(repo, "drop two copies, delete and rename docs")

        proc = _run_tool("compare-rev", "--repo", str(repo), "--base", base, "--head", head)
        out = proc.stdout
        self.assertEqual(proc.returncode, 1, out + proc.stderr)
        expected = {(cmd_id, root + rel) for cmd_id, root in AG_ROOTS.items()
                    for rel in ("config/config.json", "docs/customization-guide.md")}
        self.assertEqual(self.fails(out), expected)
        for rel in ("docs/outcomes/harness-core-split.md", "docs/architecture.md", "docs/architecture-renamed.md"):
            for cmd_id, root in AG_ROOTS.items():
                self.assertIn(f"pass-through\t{cmd_id}\t{root}{rel}\n", out)
        self.assertEqual(self.worktree_entries(repo), 1)

    def test_git_env_and_repo_hooks_are_ignored(self) -> None:
        """Security 6: GIT_DIR & co. are stripped and checkout hooks never run."""
        repo = self.make_tmp() / "small"
        repo.mkdir()
        (repo / "a.txt").write_text("a\n", encoding="utf-8")
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "one")
        head = _git(repo, "rev-parse", "HEAD")
        marker = repo.parent / "hook-ran"
        hook = repo / ".git/hooks/post-checkout"
        hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
        hook.chmod(0o755)
        bogus = str(repo.parent / "bogus")
        env = {"GIT_DIR": bogus, "GIT_WORK_TREE": bogus, "GIT_INDEX_FILE": bogus}
        with mock.patch.dict(os.environ, env), mock.patch.object(
            self.tool, "snapshot", return_value={"version": 1, "commands": {}}
        ):
            code, _lines = self.tool.compare_rev(repo, head, head)
        self.assertEqual(code, 1)  # the stub snapshot has no commands
        self.assertFalse(marker.exists())
        self.assertEqual(self.worktree_entries(repo), 1)

    def test_option_like_and_non_commit_revs_are_rejected(self) -> None:
        repo = self.make_git_repo()
        tree = _git(repo, "rev-parse", "HEAD^{tree}")
        for rev in ("--output=x", tree, "no-such-rev"):
            with self.subTest(rev=rev):
                proc = _run_tool("compare-rev", "--repo", str(repo), f"--base={rev}")
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn("invalid revision", proc.stderr)
                self.assertEqual(self.worktree_entries(repo), 1)
        self.assertFalse((repo / "x").exists())

    def test_no_worktree_left_after_snapshot_error(self) -> None:
        repo = self.make_git_repo()
        head = _git(repo, "rev-parse", "HEAD")
        made: list[str] = []
        real_mkdtemp = tempfile.mkdtemp

        def tracking_mkdtemp(*args, **kwargs):
            path = real_mkdtemp(*args, **kwargs)
            made.append(path)
            return path

        events: list[str] = []
        real_git, real_rmtree = self.tool._git, self.tool.shutil.rmtree

        def tracking_git(*args, **kwargs):
            events.append(" ".join(args[1:3]))
            return real_git(*args, **kwargs)

        def tracking_rmtree(*args, **kwargs):
            events.append("rmtree")
            return real_rmtree(*args, **kwargs)

        with mock.patch.object(self.tool, "snapshot", side_effect=RuntimeError("injected")), mock.patch.object(
            self.tool.tempfile, "mkdtemp", side_effect=tracking_mkdtemp
        ), mock.patch.object(self.tool, "_git", side_effect=tracking_git), mock.patch.object(
            self.tool.shutil, "rmtree", side_effect=tracking_rmtree
        ):
            with self.assertRaises(RuntimeError):
                self.tool.compare_rev(repo, head, head)
        self.assertLess(events.index("rmtree"), events.index("worktree prune"), events)
        self.assertEqual(self.worktree_entries(repo), 1)
        self.assertFalse((repo / ".git/worktrees").exists() and any((repo / ".git/worktrees").iterdir()))
        self.assertTrue(made)
        self.assertFalse(any(os.path.lexists(path) for path in made))


@unittest.skipUnless(HAS_GIT, "git is required to build the tracked-tree fixture")
class ProbeSafetyTests(ParityTestCase):
    def test_tracked_symlink_is_copied_as_link_and_never_written_through(self) -> None:
        tmp = self.make_tmp()
        outside = tmp / "outside.txt"
        outside.write_text("outside\n", encoding="utf-8")
        src = tmp / "src"
        (src / "harnesses/claude-code").mkdir(parents=True)
        (src / "harnesses/claude-code/data.txt").write_text("data\n", encoding="utf-8")
        os.symlink(str(outside), src / "harnesses/claude-code/link")
        _git(src, "init", "-q")
        _git(src, "add", "-A")

        dst = tmp / "copy"
        self.tool.copy_tracked_tree(src, dst)
        link = dst / "harnesses/claude-code/link"
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), str(outside))

        self.tool.write_probes(dst, "claude-code")
        self.assertEqual(outside.read_text(encoding="utf-8"), "outside\n")
        self.assertTrue(link.is_symlink())
        self.assertEqual((dst / "harnesses/claude-code/data.txt").read_bytes(), b"\0isolation-probe claude-code\n")

    def test_probe_refuses_paths_resolving_outside_the_temp_root(self) -> None:
        tmp = self.make_tmp()
        outside_dir = tmp / "outside"
        outside_dir.mkdir()
        (outside_dir / "victim.txt").write_text("keep\n", encoding="utf-8")
        root = tmp / "copy"
        (root / "harnesses").mkdir(parents=True)
        os.symlink(str(outside_dir), root / "harnesses/antigravity")
        with self.assertRaises(ValueError):
            self.tool.write_probes(root, "antigravity")
        self.assertEqual((outside_dir / "victim.txt").read_text(encoding="utf-8"), "keep\n")


if __name__ == "__main__":
    unittest.main()
