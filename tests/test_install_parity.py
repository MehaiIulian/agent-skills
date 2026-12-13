"""OC-1 install parity tool tests (U1: BR-4, BR-5, FR-1, FR-2, FR-9, NFR-2, NFR-4, NFR-8).

Every install runs as a subprocess with an explicit temp ``HOME`` and temp
project dirs; the real ``$HOME`` is never used. Temp git repos are built from
the tracked tree only, so nothing here depends on untracked content such as
``.claude/worktrees/``.
"""

from __future__ import annotations

import hashlib
import importlib.util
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
    out = subprocess.run(["git", "-C", str(repo), *GIT_ID, *args], capture_output=True, text=True, check=True)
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

    def test_path_lines_are_ignored_only_by_the_nopath_hash(self) -> None:
        roots = {"<REPO>": "/x/one"}
        first = self.tool.file_entry(b"same\nrepo at /x/one\n", roots)
        second = self.tool.file_entry(b"same\nrepo is <REPO>\n".replace(b"<REPO>", b"/x/one"), roots)
        self.assertNotEqual(first["sha256"], second["sha256"])
        self.assertEqual(first["sha256_nopath"], second["sha256_nopath"])
        third = self.tool.file_entry(b"other\nrepo at /x/one\n", roots)
        self.assertNotEqual(first["sha256_nopath"], third["sha256_nopath"])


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
        for cmd_id, run in anti["commands"].items():
            with self.subTest(cmd_id=cmd_id):
                rels = {self.tool.plugin_relpath(key) for key in run["files"]}
                tops = {rel.split("/", 1)[0] for rel in rels}
                self.assertLessEqual(tops, set(self.tool.ANTIGRAVITY_LOADED))
                self.assertIn("plugin.json", rels)
                self.assertIn("hooks.json", rels)
                self.assertIn("skills/workflow/SKILL.md", rels)

    def test_golden_check_passes_on_current_tree(self) -> None:
        proc = _run_tool("golden", "--check", "--repo", str(REPO))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_golden_check_fails_when_a_loaded_artifact_changes(self) -> None:
        repo = self.make_tmp() / "repo"
        self.tool.copy_tracked_tree(REPO, repo)
        for harness in ("claude-code", "antigravity"):
            golden = Path("harnesses", harness, "install-golden.json")
            (repo / golden).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / golden, repo / golden)
        proc = _run_tool("golden", "--check", "--repo", str(repo))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        _append(repo / "skills/workflow/SKILL.md", "\nparity drift line\n")
        proc = _run_tool("golden", "--check", "--repo", str(repo), "--harness", "antigravity")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("FAIL", proc.stdout)
        self.assertIn("skills/workflow/SKILL.md", proc.stdout)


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

    def test_classifies_path_line_only_pass_through_and_fail(self) -> None:
        repo = self.make_git_repo()
        base = _git(repo, "rev-parse", "HEAD")
        install = repo / "scripts/install.py"
        text = install.read_text(encoding="utf-8")
        self.assertIn("AI-DLC is installed from `{root}`", text)
        install.write_text(text.replace("AI-DLC is installed from `{root}`", "AI-DLC lives at `{root}`"), encoding="utf-8")
        _append(repo / "README.md", "\npass-through edit\n")
        _git(repo, "commit", "-qam", "path-line and pass-through only")
        explained = _git(repo, "rev-parse", "HEAD")

        proc = _run_tool("compare-rev", "--repo", str(repo), "--base", base, "--head", explained)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("path-line-only\tclaude-code-user\t<HOME>/.claude/rules/aidlc.md", proc.stdout)
        self.assertRegex(proc.stdout, r"pass-through\tantigravity-user\t<HOME>/\S+/README\.md")
        self.assertNotIn("FAIL\t", proc.stdout)

        _append(repo / "skills/workflow/SKILL.md", "\nbehaviour change\n")
        _git(repo, "commit", "-qam", "skill change")
        proc = _run_tool("compare-rev", "--repo", str(repo), "--base", base)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"FAIL\tclaude-code-user\t<HOME>/\.claude/skills/workflow/SKILL\.md")
        self.assertRegex(proc.stdout, r"FAIL\tantigravity-project\t<PROJECT>/\S+/skills/workflow/SKILL\.md")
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

        with mock.patch.object(self.tool, "snapshot", side_effect=RuntimeError("injected")), mock.patch.object(
            self.tool.tempfile, "mkdtemp", side_effect=tracking_mkdtemp
        ):
            with self.assertRaises(RuntimeError):
                self.tool.compare_rev(repo, head, head)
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
