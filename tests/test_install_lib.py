"""U3 tests for the shared core install library `scripts/_install_lib.py`.

Requirement IDs: BR-5, BR-9 (gate_guard command), BR-12 (step-0 destination safety, incl. the
binding HIGH-1 / D12 worktree and foreign-clone cases), FR-4 (lib), FR-5 (lib), NFR-1, NFR-4.
Everything runs in temp dirs; trees are compared with a hash over dir paths, file bytes and
symlink targets.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _install_lib as lib  # noqa: E402
import install  # noqa: E402

HAS_GIT = shutil.which("git") is not None
GIT_ID = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]


def tree_hash(root: Path) -> str:
    """sha256 over every dir path, file bytes and symlink target under `root` (never followed)."""
    digest = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, root)
        digest.update(f"D {rel_dir}\n".encode())
        for name in sorted(dirnames + filenames):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root)
            if os.path.islink(path):
                digest.update(f"L {rel} -> {os.readlink(path)}\n".encode())
            elif os.path.isfile(path):
                with open(path, "rb") as fh:
                    digest.update(f"F {rel} {hashlib.sha256(fh.read()).hexdigest()}\n".encode())
    return digest.hexdigest()


def git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        ["git", *GIT_ID, "-C", str(cwd), *args],
        check=True, capture_output=True, text=True, env=env,
    ).stdout


def make_repo(parent: Path, name: str = "agent-skills", with_git: bool = True) -> Path:
    repo = parent / name
    for rel, text in {
        "README.md": "readme\n",
        "plugin.json": "{}\n",
        "hooks.json": "{}\n",
        "config/config.json": "{}\n",
        "skills/s/SKILL.md": "skill\n",
        "scripts/x.py": "print(1)\n",
        "tests/t.py": "pass\n",
        "agents/a.md": "agent\n",
        "harnesses/antigravity/plugin.json": "{}\n",
        ".agents/x/agent-skills/tracked.md": "tracked\n",
    }.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    if with_git:
        git(repo, "init", "-q")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "init")
    return repo


def layout_sources(repo: Path) -> list[Path]:
    return [repo / n for n in ("README.md", "config", "scripts", "skills")] + [
        repo / "harnesses" / "antigravity" / "plugin.json"
    ]


class VerbatimGuardTests(unittest.TestCase):
    """L3: existing guards are copied verbatim and behave exactly like the install.py originals."""

    VERBATIM = (
        "is_self_install", "render_home_note", "_copy_filtered_tree", "_install_dir_entry",
        "_remove_path", "_iter_skills", "_within", "_present", "_guard", "_check_project_base",
        "_check_component_dirs", "_trusted_deny", "_check_plain_destinations",
    )

    def test_br_12_guard_sources_are_verbatim(self) -> None:
        for name in self.VERBATIM:
            with self.subTest(function=name):
                self.assertEqual(
                    inspect.getsource(getattr(lib, name)), inspect.getsource(getattr(install, name))
                )

    def test_br_5_constants_equal_install(self) -> None:
        self.assertEqual(lib.PLUGIN_NAME, install.PLUGIN_NAME)
        self.assertEqual(lib.PLUGIN_IGNORED_ENTRIES, install.PLUGIN_IGNORED_ENTRIES)
        self.assertEqual(lib.COMPONENT_DIRS, install.COMPONENT_DIRS)
        self.assertEqual(lib.GATE_GUARD_MARKER, install.CLAUDE_HOOK_MARKER)

    def outcome_of(self, fn, *args):
        try:
            return ("ok", fn(*args))
        except ValueError as exc:
            return ("error", str(exc))

    def test_br_12_guard_behaviour_equals_install(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            base, outside = root / "base", root / "outside"
            (base / "skills").mkdir(parents=True)
            outside.mkdir()
            (base / "agents").symlink_to(outside, target_is_directory=True)
            (base / "file.md").symlink_to(outside / "x.md")
            cases = [
                (base / "skills" / "s", base, False), (base / "skills" / "s", base, True),
                (base / "agents" / "a.md", base, True), (base / "agents" / "a.md", base, False),
                (base / "file.md", base, True), (base / "file.md", base, False),
                (root / "elsewhere", base, False),
            ]
            for path, b, follow in cases:
                with self.subTest(path=str(path), follow=follow):
                    self.assertEqual(
                        self.outcome_of(lib._guard, path, b, follow),
                        self.outcome_of(install._guard, path, b, follow),
                    )
            for fn in ("_check_component_dirs",):
                self.assertEqual(
                    self.outcome_of(getattr(lib, fn), base), self.outcome_of(getattr(install, fn), base)
                )
            project = root / "proj"
            project.mkdir()
            (project / ".claude").symlink_to(outside, target_is_directory=True)
            self.assertEqual(
                self.outcome_of(lib._check_project_base, project, project / ".claude"),
                self.outcome_of(install._check_project_base, project, project / ".claude"),
            )
            self.assertEqual(lib._trusted_deny(REPO_ROOT), install._trusted_deny(REPO_ROOT))

    def test_br_12_remove_path_equals_install(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for mod in (lib, install):
                target = root / mod.__name__
                (target / "d").mkdir(parents=True)
                self.assertEqual(mod._remove_path(root / "none", False), None)
                self.assertEqual(mod._remove_path(target, True), f"[dry-run] remove {target}")
                self.assertTrue(target.exists())
                self.assertEqual(mod._remove_path(target, False), f"removed: {target}")
                self.assertFalse(target.exists())


class GateGuardCommandTests(unittest.TestCase):
    """BR-9: the hook command is core-owned and equals today's strings."""

    def test_br_9_command_equals_claude_hook_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp)
            cases = [
                (REPO_ROOT, REPO_ROOT, "project", None),
                (REPO_ROOT, other, "project", None),
                (REPO_ROOT, REPO_ROOT, "project", other),
                (REPO_ROOT, None, "user", None),
                (REPO_ROOT, None, "user", other),
            ]
            for args in cases:
                with self.subTest(args=args):
                    self.assertEqual(lib.gate_guard_command(*args), install.claude_hook_command(*args))

    def test_br_9_antigravity_command_matches_hooks_json(self) -> None:
        self.assertEqual(lib.ANTIGRAVITY_GATE_GUARD_COMMAND, "python3 ./scripts/hooks/gate_guard.py")
        hooks_file = REPO_ROOT / "hooks.json"
        if not hooks_file.is_file():
            hooks_file = REPO_ROOT / "harnesses" / "antigravity" / "hooks.json"
        commands = {
            h["command"]
            for key, value in json.loads(hooks_file.read_text(encoding="utf-8"))["gate-guard"].items()
            if isinstance(value, list)
            for item in value
            for h in (item.get("hooks", [item]))
        }
        self.assertEqual(commands, {lib.ANTIGRAVITY_GATE_GUARD_COMMAND})

    def test_br_12_excluded_entries_are_frozen(self) -> None:
        self.assertIsInstance(lib.PLUGIN_EXCLUDED_ENTRIES, frozenset)
        self.assertEqual(
            lib.PLUGIN_EXCLUDED_ENTRIES,
            frozenset({".git", "__pycache__", ".aidlc", "tests", ".pytest_cache", ".claude",
                       "CLAUDE.md", ".agents", "harnesses", "agents", "plugin.json", "hooks.json"}),
        )


@unittest.skipUnless(HAS_GIT, "git is required")
class DestinationStepZeroTests(unittest.TestCase):
    """BR-12 / FR-4 (N1, N4, H4): step 0 runs before any destructive step, for every mode."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.repo = make_repo(self.root / "parent")
        self.sources = layout_sources(self.repo)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def assert_refused_everywhere(self, dst: Path, repo: Path, *trees: Path) -> None:
        """install (prepare, copy and symlink share it), dry-run, uninstall, uninstall dry-run."""
        watched = [repo, *trees]
        before = [tree_hash(t) for t in watched]
        calls = [
            ("install", lambda: lib.prepare_plugin_dir(dst, repo, layout_sources(repo), False)),
            ("dry-run", lambda: lib.prepare_plugin_dir(dst, repo, layout_sources(repo), True)),
            ("uninstall", lambda: lib.remove_plugin_dir(dst, repo, layout_sources(repo), False)),
            ("uninstall dry-run", lambda: lib.remove_plugin_dir(dst, repo, layout_sources(repo), True)),
            ("check", lambda: lib.check_plugin_destination(dst, repo, layout_sources(repo))),
        ]
        for label, call in calls:
            with self.subTest(mode=label, dst=str(dst)):
                with self.assertRaises(ValueError):
                    call()
                self.assertEqual([tree_hash(t) for t in watched], before)

    def test_br_12_parent_of_repo_named_agent_skills_refused(self) -> None:
        self.assert_refused_everywhere(self.root / "parent" / "agent-skills", self.repo)

    def test_br_12_repo_ancestor_refused(self) -> None:
        self.assert_refused_everywhere(self.root / "parent", self.repo)

    def test_br_12_tracked_dir_inside_repo_refused(self) -> None:
        self.assert_refused_everywhere(self.repo / "tests" / "x", self.repo)

    def test_br_12_tracked_agents_destination_refused(self) -> None:
        self.assert_refused_everywhere(self.repo / ".agents" / "x" / "agent-skills", self.repo)

    def test_br_12_destination_inside_git_dir_refused(self) -> None:
        self.assert_refused_everywhere(self.repo / ".git" / "x", self.repo)
        self.assert_refused_everywhere(self.repo / ".git", self.repo)

    def test_br_12_alias_through_symlinked_repo_dir_refused(self) -> None:
        alias = self.root / "alias"
        alias.symlink_to(self.repo, target_is_directory=True)
        self.assert_refused_everywhere(alias / "tests" / "x", self.repo)
        self.assert_refused_everywhere(alias / "skills" / "agent-skills", self.repo)
        self.assert_refused_everywhere(alias / ".git" / "agent-skills", self.repo)

    def test_br_12_parent_symlinked_into_skills_refused(self) -> None:
        plugins = self.root / "plugins"
        plugins.symlink_to(self.repo / "skills", target_is_directory=True)
        self.assert_refused_everywhere(plugins / "agent-skills", self.repo)
        self.assertFalse(os.path.lexists(self.repo / "skills" / "agent-skills"))

    def test_br_12_destination_inside_layout_source_refused(self) -> None:
        self.assert_refused_everywhere(self.repo / "config" / "agent-skills", self.repo)

    def test_br_12_symlink_to_repo_destination_is_unlinked_not_followed(self) -> None:
        plugins = self.root / "plugins"
        plugins.mkdir()
        dst = plugins / "agent-skills"
        before = tree_hash(self.repo)
        dst.symlink_to(self.repo, target_is_directory=True)
        lib.prepare_plugin_dir(dst, self.repo, self.sources, False)
        self.assertFalse(dst.is_symlink())
        self.assertTrue(dst.is_dir())
        self.assertEqual(list(dst.iterdir()), [])
        self.assertEqual(tree_hash(self.repo), before)
        dst.rmdir()
        dst.symlink_to(self.repo, target_is_directory=True)
        self.assertEqual(lib.remove_plugin_dir(dst, self.repo, self.sources, False), f"removed: {dst}")
        self.assertFalse(os.path.lexists(dst))
        self.assertEqual(tree_hash(self.repo), before)

    def test_br_12_real_dir_entries_removed_without_following(self) -> None:
        dst = self.root / "plugins" / "agent-skills"
        (dst / "old").mkdir(parents=True)
        (dst / "old" / "f.txt").write_text("x", encoding="utf-8")
        (dst / "skills").symlink_to(self.repo / "skills", target_is_directory=True)
        (dst / "inner").mkdir()
        (dst / "inner" / "link").symlink_to(self.repo, target_is_directory=True)
        (dst / "README.md").symlink_to(self.repo / "README.md")
        before = tree_hash(self.repo)
        lib.prepare_plugin_dir(dst, self.repo, self.sources, False)
        self.assertEqual(list(dst.iterdir()), [])
        self.assertEqual(tree_hash(self.repo), before)

    def test_br_12_dry_run_runs_step_zero_only(self) -> None:
        dst = self.root / "plugins" / "agent-skills"
        lib.prepare_plugin_dir(dst, self.repo, self.sources, True)
        self.assertFalse(os.path.lexists(dst))
        self.assertIsNone(lib.remove_plugin_dir(dst, self.repo, self.sources, True))
        (dst / "x").mkdir(parents=True)
        self.assertEqual(
            lib.remove_plugin_dir(dst, self.repo, self.sources, True), f"[dry-run] remove {dst}"
        )
        self.assertTrue(dst.is_dir())

    def test_br_5_self_install_agents_plugins_allowed(self) -> None:
        dst = self.repo / ".agents" / "plugins" / "agent-skills"
        lib.check_plugin_destination(dst, self.repo, self.sources)
        lib.prepare_plugin_dir(dst, self.repo, self.sources, False)
        self.assertTrue(dst.is_dir() and not dst.is_symlink())
        (dst / "f").write_text("x", encoding="utf-8")
        lib.prepare_plugin_dir(dst, self.repo, self.sources, False)
        self.assertEqual(list(dst.iterdir()), [])
        self.assertEqual(lib.remove_plugin_dir(dst, self.repo, self.sources, False), f"removed: {dst}")
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_br_12_agents_dir_itself_refused(self) -> None:
        with self.assertRaises(ValueError):
            lib.check_plugin_destination(self.repo / ".agents", self.repo, self.sources)

    def test_br_12_without_git_agents_only(self) -> None:
        bare = make_repo(self.root / "nogit", with_git=False)
        lib.check_plugin_destination(bare / ".agents" / "plugins" / "agent-skills", bare, [])
        self.assert_refused_everywhere(bare / "tests" / "x", bare)

    def test_br_12_unrelated_destination_allowed(self) -> None:
        dst = self.root / "home" / ".gemini" / "config" / "plugins" / "agent-skills"
        lib.prepare_plugin_dir(dst, self.repo, self.sources, False)
        self.assertTrue(dst.is_dir())

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores permissions")
    def test_nfr_1_untraversable_parent_fails_closed_with_value_error(self) -> None:
        locked = self.root / "locked"
        (locked / "inner").mkdir(parents=True)
        locked.chmod(0)
        try:
            with self.assertRaises(ValueError):
                lib.check_plugin_destination(locked / "inner" / "agent-skills", self.repo, self.sources)
        finally:
            locked.chmod(0o755)


@unittest.skipUnless(HAS_GIT, "git is required")
class WorktreeAndForeignCloneTests(unittest.TestCase):
    """BINDING HIGH-1 / D12: from a linked worktree, the main clone or any other clone is refused."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.main = make_repo(self.root)  # <tmp>/agent-skills
        self.wt = self.root / "wt"
        git(self.main, "worktree", "add", "-q", str(self.wt))
        self.foreign_parent = self.root / "foreign"
        self.foreign_parent.mkdir()
        git(self.root, "clone", "-q", str(self.main), str(self.foreign_parent / "agent-skills"))
        self.foreign = self.foreign_parent / "agent-skills"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_all_modes(self, dst: Path, watched: Path) -> None:
        before = tree_hash(watched)
        sources = layout_sources(self.wt)
        calls = {
            "copy/symlink install": lambda: lib.prepare_plugin_dir(dst, self.wt, sources, False),
            "dry-run": lambda: lib.prepare_plugin_dir(dst, self.wt, sources, True),
            "uninstall": lambda: lib.remove_plugin_dir(dst, self.wt, sources, False),
            "uninstall dry-run": lambda: lib.remove_plugin_dir(dst, self.wt, sources, True),
        }
        for label, call in calls.items():
            with self.subTest(mode=label, dst=str(dst)):
                with self.assertRaises(ValueError):
                    call()
                self.assertEqual(tree_hash(watched), before)
        self.assertTrue((watched / ".git").exists())

    def test_br_12_main_clone_from_worktree_refused(self) -> None:
        # --target-dir <parent of main clone named agent-skills>
        self.run_all_modes(self.root / lib.PLUGIN_NAME, self.main)

    def test_br_12_git_common_dir_and_its_ancestors_refused(self) -> None:
        with self.assertRaises(ValueError):
            lib.check_plugin_destination(self.main / ".git", self.wt, [])
        with self.assertRaises(ValueError):
            lib.check_plugin_destination(self.main / ".git" / "worktrees", self.wt, [])

    def test_br_12_foreign_clone_refused(self) -> None:
        self.run_all_modes(self.foreign_parent / lib.PLUGIN_NAME, self.foreign)

    def test_br_12_dir_with_git_file_refused(self) -> None:
        other = self.root / "other" / "agent-skills"
        other.mkdir(parents=True)
        (other / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
        self.run_all_modes(other, other)

    def test_br_12_worktree_self_install_still_allowed(self) -> None:
        dst = self.wt / ".agents" / "plugins" / "agent-skills"
        lib.prepare_plugin_dir(dst, self.wt, layout_sources(self.wt), False)
        self.assertTrue(dst.is_dir())


@unittest.skipUnless(HAS_GIT, "git is required")
class PassThroughAndCopyTests(unittest.TestCase):
    """BR-12 / FR-4 (L2, N9): git-tracked pass-through, tracked-only copy, outside symlinks refused."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.repo = make_repo(self.root)
        (self.repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
        (self.repo / "config" / ".env").write_text("SECRET=2\n", encoding="utf-8")
        (self.repo / "scripts" / "__pycache__").mkdir()
        (self.repo / "scripts" / "__pycache__" / "x.pyc").write_bytes(b"\0")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_br_12_tracked_files(self) -> None:
        tracked = lib.tracked_files(self.repo)
        self.assertIn("config/config.json", tracked)
        self.assertNotIn(".env", tracked)
        self.assertNotIn("config/.env", tracked)
        no_git = make_repo(self.root / "plain", with_git=False)
        self.assertIsNone(lib.tracked_files(no_git))

    def test_br_12_pass_through_entries_with_git(self) -> None:
        self.assertEqual(lib.pass_through_entries(self.repo), ["README.md", "config", "scripts", "skills"])

    def test_br_12_pass_through_entries_without_git_fallback(self) -> None:
        plain = make_repo(self.root / "plain", with_git=False)
        (plain / ".env").write_text("x", encoding="utf-8")
        (plain / "stray.pyc").write_bytes(b"\0")
        self.assertEqual(
            lib.pass_through_entries(plain), [".env", "README.md", "config", "scripts", "skills"]
        )

    def test_nfr_4_pass_through_entries_order_stable(self) -> None:
        self.assertEqual(lib.pass_through_entries(self.repo), lib.pass_through_entries(self.repo))

    def test_br_12_copy_ships_tracked_files_only(self) -> None:
        tracked = lib.tracked_files(self.repo)
        out = self.root / "out"
        for name in lib.pass_through_entries(self.repo):
            lib.copy_plugin_entry(self.repo / name, out / name, self.repo, tracked)
        self.assertTrue((out / "config" / "config.json").is_file())
        self.assertFalse((out / "config" / ".env").exists())
        self.assertFalse((out / ".env").exists())
        self.assertFalse((out / "scripts" / "__pycache__").exists())
        self.assertEqual((out / "README.md").read_text(encoding="utf-8"), "readme\n")

    def test_br_12_copy_without_git_keeps_todays_behaviour(self) -> None:
        out = self.root / "out"
        lib.copy_plugin_entry(self.repo / "config", out / "config", self.repo, None)
        self.assertTrue((out / "config" / ".env").is_file())

    def test_br_12_outside_symlink_refused_before_writing(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret").write_text("s", encoding="utf-8")
        (self.repo / "skills" / "s" / "leak").symlink_to(outside, target_is_directory=True)
        git(self.repo, "add", "skills/s/leak")
        out = self.root / "out"
        with self.assertRaises(ValueError):
            lib.copy_plugin_entry(self.repo / "skills", out / "skills", self.repo, lib.tracked_files(self.repo))
        with self.assertRaises(ValueError):
            lib.check_source_symlinks(self.repo, [self.repo / "skills"], None)
        self.assertFalse(os.path.lexists(out))

    def test_br_12_in_repo_symlink_followed(self) -> None:
        (self.repo / "skills" / "alias.md").symlink_to(self.repo / "README.md")
        git(self.repo, "add", "skills/alias.md")
        out = self.root / "out"
        lib.copy_plugin_entry(self.repo / "skills", out / "skills", self.repo, lib.tracked_files(self.repo))
        self.assertFalse((out / "skills" / "alias.md").is_symlink())
        self.assertEqual((out / "skills" / "alias.md").read_text(encoding="utf-8"), "readme\n")


if __name__ == "__main__":
    unittest.main()
