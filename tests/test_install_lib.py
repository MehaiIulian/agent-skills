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
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _install_lib as lib  # noqa: E402
sys.path.insert(0, str(REPO_ROOT / "tests"))
import _install_helpers as H  # noqa: E402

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


def make_repo(
    parent: Path, name: str = "agent-skills", with_git: bool = True, with_agents: bool = True
) -> Path:
    """Fixture repo; `with_agents=False` is a fresh clone without a `.agents` directory."""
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
    if not with_agents:
        shutil.rmtree(repo / ".agents")
    if with_git:
        git(repo, "init", "-q")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "init")
    return repo


def layout_sources(repo: Path) -> list[Path]:
    return [repo / n for n in ("README.md", "config", "scripts", "skills")] + [
        repo / "harnesses" / "antigravity" / "plugin.json"
    ]


def assert_all_modes_refused(tc: unittest.TestCase, dst: Path, repo: Path, *watched: Path) -> None:
    """Step 0 refuses dst in every mode (install, dry-run, uninstall, uninstall dry-run, check)
    and every watched tree keeps its hash."""
    before = [tree_hash(w) for w in watched]
    sources = layout_sources(repo)
    calls = {
        "install": lambda: lib.prepare_plugin_dir(dst, repo, sources, False),
        "dry-run": lambda: lib.prepare_plugin_dir(dst, repo, sources, True),
        "uninstall": lambda: lib.remove_plugin_dir(dst, repo, sources, False),
        "uninstall dry-run": lambda: lib.remove_plugin_dir(dst, repo, sources, True),
        "check": lambda: lib.check_plugin_destination(dst, repo, sources),
    }
    for label, call in calls.items():
        with tc.subTest(mode=label, dst=str(dst)):
            with tc.assertRaises(ValueError):
                call()
            tc.assertEqual([tree_hash(w) for w in watched], before)


def write_plugin_json(directory: Path) -> None:
    """Mark `directory` as a previous plugin install (D14: top-level plugin.json)."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "plugin.json").write_text("{}\n", encoding="utf-8")


class VerbatimGuardTests(unittest.TestCase):
    """L3: existing guards are copied verbatim and behave exactly like the install.py originals.

    U6 cutover: `scripts/install.py` no longer carries these guards, so the originals are pinned
    as literals taken from `scripts/install.py` at PHASE1_BASE (5e3f338): the sha256 of each
    function's source, the constants, and the observed outcomes (`{root}` = the temp dir).
    """

    PHASE1_BASE = "5e3f3386675c5f232d5f78b95ddbf91105f893f1"
    VERBATIM = {
        "is_self_install": "a794d49bcf5189dd4bd046f7a0b86672a1b7cd84684ccb9ee832a17f7444a8dd",
        "render_home_note": "5b2f1f2183d9b735e51508f79fc44e5588c425d4e19f7c6c5191b24f12773d62",
        "_copy_filtered_tree": "a693e0857cabf438ab92771b1b304f1cea1d1528405372d524b0f4eac2663f6b",
        "_install_dir_entry": "d91c871e5ddeca6837db70c8c5eae386a5dc0c81f590dd26032c962b102fe711",
        "_remove_path": "0476f401040d72b871c95f6c89c1456318b109042970a32544aa8fb30e71184b",
        "_iter_skills": "8231d8bc70537604f882fdf640b5e1525a6b0d8ca2187b85c400471b7631f9e2",
        "_within": "933617edc99eee6edb83dd8d29af8b278e31d2de2d43574bd49f95be3e7248ef",
        "_present": "f24a61be88f7e5c6bb6c37eba9390f274f0d21b984da4b2399360c7676ca2b70",
        "_guard": "d06db356016b16814b5258d47077ece651ecb9e65e13bf2ba81a52d67a85a453",
        "_check_project_base": "956a7a44cf1dc4ab34b22078fb582bd3f34ded6f54651339bd74a5361db66dbf",
        "_check_component_dirs": "4095553c6adf190e9754f2d3bfd5a6eed018c06916066ee26ff830b3d2b532c1",
        "_trusted_deny": "9c55b278f3252bce7820a34d553cca1bdefc7565220b8de63ca155f47cf55a6b",
        "_check_plain_destinations": "97c78421dcd537c015e10bb53b9c18e2b532b79c096b2cb655fdc352886aa1d3",
    }
    # The only intended deviations from the originals, as (current, original) text: undone before
    # hashing, so any other edit still breaks the pin. U11 verifier r1 F-1 / r2 F-4: skill copies
    # skip `.git` entries and git directories (`skill_copy_ignore`).
    DEVIATIONS = {
        "_install_dir_entry": (
            "            shutil.copytree(src, dst, ignore=skill_copy_ignore)\n",
            "            shutil.copytree(\n"
            '                src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc")\n'
            "            )\n",
        ),
    }

    def test_br_12_guard_sources_are_verbatim(self) -> None:
        for name, digest in self.VERBATIM.items():
            with self.subTest(function=name):
                source = inspect.getsource(getattr(lib, name))
                if name in self.DEVIATIONS:
                    current, original = self.DEVIATIONS[name]
                    self.assertEqual(source.count(current), 1)
                    source = source.replace(current, original)
                self.assertEqual(hashlib.sha256(source.encode("utf-8")).hexdigest(), digest)

    def test_br_5_constants_equal_install(self) -> None:
        self.assertEqual(lib.PLUGIN_NAME, "agent-skills")
        self.assertEqual(
            lib.PLUGIN_IGNORED_ENTRIES,
            {".git", "__pycache__", ".aidlc", "tests", ".pytest_cache", ".claude", "CLAUDE.md"},
        )
        self.assertEqual(lib.COMPONENT_DIRS, ("skills", "agents", "rules"))
        self.assertEqual(lib.GATE_GUARD_MARKER, "scripts/hooks/gate_guard.py")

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

            def refused(path: str, culprit: str) -> tuple[str, str]:
                return ("error", f"refusing to write or remove {path}: {culprit} is a symlink (or path) "
                                 f"outside {root}/base.")

            cases = [
                (base / "skills" / "s", base, False, ("ok", None)),
                (base / "skills" / "s", base, True, ("ok", None)),
                (base / "agents" / "a.md", base, True, refused(f"{root}/base/agents/a.md", f"{root}/base/agents/a.md")),
                (base / "agents" / "a.md", base, False, refused(f"{root}/base/agents/a.md", f"{root}/base/agents")),
                (base / "file.md", base, True, refused(f"{root}/base/file.md", f"{root}/base/file.md")),
                (base / "file.md", base, False, ("ok", None)),
                (root / "elsewhere", base, False, refused(f"{root}/elsewhere", f"{root}")),
            ]
            for path, b, follow, expected in cases:
                with self.subTest(path=str(path), follow=follow):
                    self.assertEqual(self.outcome_of(lib._guard, path, b, follow), expected)
            self.assertEqual(
                self.outcome_of(lib._check_component_dirs, base),
                ("error", f"refusing to install: {root}/base/agents is a symlink outside {root}/base."),
            )
            project = root / "proj"
            project.mkdir()
            (project / ".claude").symlink_to(outside, target_is_directory=True)
            self.assertEqual(
                self.outcome_of(lib._check_project_base, project, project / ".claude"),
                ("error", f"refusing to install into {root}/proj/.claude: it is a symlink or resolves "
                          f"outside {root}/proj. Use a real .claude directory (or an explicit --target-dir)."),
            )
            expected_deny = {f"Agent({p.stem})" for p in (REPO_ROOT / "agents").glob("*.md")} | {
                f"Skill({p.parent.name})" for p in (REPO_ROOT / "skills").glob("*/SKILL.md")
            }
            self.assertEqual(lib._trusted_deny(REPO_ROOT), expected_deny)

    def test_br_12_remove_path_equals_install(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for mod in (lib,):  # the install.py original is pinned verbatim (VERBATIM digest)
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
                    self.assertEqual(lib.gate_guard_command(*args), H.claude_hook_command(*args))

    def test_br_9_antigravity_command_matches_hooks_json(self) -> None:
        self.assertEqual(lib.ANTIGRAVITY_GATE_GUARD_COMMAND, "python3 ./scripts/hooks/gate_guard.py")
        hooks_file = REPO_ROOT / "harnesses" / "antigravity" / "hooks.json"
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
        write_plugin_json(dst)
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
        write_plugin_json(dst)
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
        write_plugin_json(dst)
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

    def test_br_12_d14_plain_user_dir_refused(self) -> None:
        dst = self.root / "wrong" / "agent-skills"
        (dst / "notes").mkdir(parents=True)
        (dst / "notes" / "todo.txt").write_text("mine\n", encoding="utf-8")
        assert_all_modes_refused(self, dst, self.repo, self.repo, dst)
        # R2-4: the message says it is not a previous install and how to clear a leftover.
        with self.assertRaisesRegex(ValueError, "not a previous plugin install.*remove it manually"):
            lib.check_plugin_destination(dst, self.repo, self.sources)

    def test_br_12_d14_plugin_json_must_be_a_file_or_symlink(self) -> None:
        dst = self.root / "wrong" / "agent-skills"
        (dst / "plugin.json").mkdir(parents=True)
        (dst / "plugin.json" / "x").write_text("x", encoding="utf-8")
        assert_all_modes_refused(self, dst, self.repo, self.repo, dst)
        shutil.rmtree(dst / "plugin.json")
        # HIGH-1 (security r2): a symlink plugin.json (symlink-method install) is a valid marker
        # whatever it points to (a file, a directory, nothing); it is never followed.
        before = tree_hash(self.repo)
        for target in (self.repo / "plugin.json", self.repo / "skills", self.root / "missing.json"):
            with self.subTest(target=str(target)):
                (dst / "plugin.json").symlink_to(target)
                (dst / "old").mkdir()
                lib.check_plugin_destination(dst, self.repo, self.sources)
                lib.prepare_plugin_dir(dst, self.repo, self.sources, False)
                self.assertEqual(list(dst.iterdir()), [])
                self.assertEqual(tree_hash(self.repo), before)

    def test_br_12_d14_symlink_method_layout_reinstalled_and_uninstalled(self) -> None:
        dst = self.root / "plugins" / "agent-skills"
        before = tree_hash(self.repo)

        def build() -> None:
            dst.mkdir(parents=True, exist_ok=True)
            (dst / "plugin.json").symlink_to(self.repo / "harnesses" / "antigravity" / "plugin.json")
            for name in ("README.md", "config", "scripts", "skills"):
                (dst / name).symlink_to(self.repo / name)

        build()
        lib.prepare_plugin_dir(dst, self.repo, self.sources, True)
        self.assertEqual(len(list(dst.iterdir())), 5)
        lib.prepare_plugin_dir(dst, self.repo, self.sources, False)
        self.assertTrue(dst.is_dir() and not dst.is_symlink())
        self.assertEqual(list(dst.iterdir()), [])
        build()
        self.assertEqual(lib.remove_plugin_dir(dst, self.repo, self.sources, True), f"[dry-run] remove {dst}")
        self.assertEqual(lib.remove_plugin_dir(dst, self.repo, self.sources, False), f"removed: {dst}")
        self.assertFalse(os.path.lexists(dst))
        self.assertEqual(tree_hash(self.repo), before)

    def test_br_12_d15_regular_file_destination_refused(self) -> None:
        plugins = self.root / "plugins"
        plugins.mkdir()
        dst = plugins / "agent-skills"
        dst.write_text("mine\n", encoding="utf-8")
        assert_all_modes_refused(self, dst, self.repo, self.repo, plugins)
        self.assertEqual(dst.read_text(encoding="utf-8"), "mine\n")
        with self.assertRaisesRegex(ValueError, "not a directory or a symlink"):
            lib.check_plugin_destination(dst, self.repo, self.sources)
        if hasattr(os, "mkfifo"):
            dst.unlink()
            os.mkfifo(dst)
            assert_all_modes_refused(self, dst, self.repo, self.repo)
            self.assertTrue(os.path.lexists(dst))

    def test_br_12_pathspec_env_cannot_hide_tracked_destination(self) -> None:
        same_case = self.repo / ".agents" / "x" / "agent-skills"
        write_plugin_json(same_case)  # untracked marker: only the tracked check refuses it
        upper_case = self.repo / ".agents" / "X" / "AGENT-SKILLS"
        for var in ("GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS",
                    "GIT_ICASE_PATHSPECS"):
            with mock.patch.dict(os.environ, {var: "1"}):
                for dst in (same_case, upper_case):
                    with self.subTest(var=var, dst=str(dst)):
                        assert_all_modes_refused(self, dst, self.repo, self.repo)
        self.assertTrue((same_case / "tracked.md").is_file())

    def test_br_5_self_install_without_agents_dir(self) -> None:
        # R2-1: a fresh clone has no `<repo>/.agents`; the self-install must still work.
        for with_git in (True, False):
            with self.subTest(with_git=with_git):
                repo = make_repo(self.root / f"fresh-{with_git}", with_git=with_git, with_agents=False)
                sources = layout_sources(repo)
                dst = repo / ".agents" / "plugins" / "agent-skills"
                before = tree_hash(repo)
                lib.check_plugin_destination(dst, repo, sources)
                lib.prepare_plugin_dir(dst, repo, sources, True)
                self.assertIsNone(lib.remove_plugin_dir(dst, repo, sources, True))
                self.assertEqual(tree_hash(repo), before)
                lib.prepare_plugin_dir(dst, repo, sources, False)
                self.assertTrue(dst.is_dir() and not dst.is_symlink())
                (dst / "f").write_text("x", encoding="utf-8")
                write_plugin_json(dst)
                lib.prepare_plugin_dir(dst, repo, sources, False)
                self.assertEqual(list(dst.iterdir()), [])
                write_plugin_json(dst)
                self.assertEqual(lib.remove_plugin_dir(dst, repo, sources, False), f"removed: {dst}")
                if with_git:
                    self.assertEqual(git(repo, "status", "--porcelain"), "")
                (repo / ".agents" / "plugins").rmdir()
                (repo / ".agents").rmdir()
                self.assertEqual(tree_hash(repo), before)

    def test_br_12_without_agents_dir_only_agents_subpaths_allowed(self) -> None:
        for with_git in (True, False):
            repo = make_repo(self.root / f"fresh-{with_git}", with_git=with_git, with_agents=False)
            for dst in (repo / ".agents", repo / ".agentsx" / "agent-skills",
                        repo / ".AGENTS" / "plugins" / "agent-skills", repo / "tests" / "x",
                        repo / "agent-skills"):
                with self.subTest(with_git=with_git, dst=str(dst)):
                    assert_all_modes_refused(self, dst, repo, repo)
                    self.assertFalse(os.path.lexists(repo / ".agents"))

    def test_br_12_empty_agents_dir_itself_refused(self) -> None:
        # R2-5: `.agents` itself is refused by position, not only by tracked files or D14.
        bare = make_repo(self.root / "nogit", with_git=False)
        shutil.rmtree(bare / ".agents" / "x")
        assert_all_modes_refused(self, bare / ".agents", bare, bare)
        self.assertTrue((bare / ".agents").is_dir())

    def test_br_12_d14_empty_dir_or_previous_install_reused(self) -> None:
        dst = self.root / "plugins" / "agent-skills"
        dst.mkdir(parents=True)
        lib.prepare_plugin_dir(dst, self.repo, self.sources, False)
        self.assertEqual(list(dst.iterdir()), [])
        write_plugin_json(dst)
        (dst / "skills").mkdir()
        lib.prepare_plugin_dir(dst, self.repo, self.sources, False)
        self.assertEqual(list(dst.iterdir()), [])
        write_plugin_json(dst)
        self.assertEqual(lib.remove_plugin_dir(dst, self.repo, self.sources, False), f"removed: {dst}")

    def test_br_12_dot_dot_and_root_names_refused(self) -> None:
        # check only: never run a destructive mode against these names.
        for dst in (Path("/"), self.root / "missing" / "..", self.root / ".."):
            with self.subTest(dst=str(dst)):
                with self.assertRaises(ValueError):
                    lib.check_plugin_destination(dst, self.repo, self.sources)

    def test_br_12_tracked_check_is_case_insensitive(self) -> None:
        assert_all_modes_refused(self, self.repo / ".agents" / "X" / "AGENT-SKILLS", self.repo, self.repo)

    def test_br_12_destination_inside_external_layout_source_refused(self) -> None:
        ext = self.root / "ext"
        (ext / "s").mkdir(parents=True)
        (ext / "s" / "SKILL.md").write_text("skill\n", encoding="utf-8")
        shutil.rmtree(self.repo / "skills")
        (self.repo / "skills").symlink_to(ext, target_is_directory=True)
        plugins = self.root / "plugins"
        plugins.symlink_to(ext, target_is_directory=True)
        for dst in (ext / "agent-skills", ext / "s" / "agent-skills", plugins / "agent-skills"):
            assert_all_modes_refused(self, dst, self.repo, self.repo, ext)

    def test_br_12_no_git_repo_ancestor_refused(self) -> None:
        holder = self.root / "n" / "agent-skills"
        plain = make_repo(holder, with_git=False)
        write_plugin_json(holder)
        assert_all_modes_refused(self, holder, plain, holder)
        assert_all_modes_refused(self, self.root / "n", plain, holder)

    def test_nfr_1_unresolvable_parent_fails_closed_with_value_error(self) -> None:
        loop = self.root / "loop"
        loop.symlink_to(loop)
        with self.assertRaises(ValueError):
            lib.check_plugin_destination(loop / "agent-skills", self.repo, self.sources)
        with mock.patch.object(Path, "resolve", side_effect=RuntimeError("Symlink loop")):
            with self.assertRaises(ValueError):
                lib.check_plugin_destination(self.root / "plugins" / "agent-skills", self.repo, self.sources)


@unittest.skipUnless(HAS_GIT, "git is required")
class NestedLayoutAndGitFailureTests(unittest.TestCase):
    """D12(a) / F-1 / M-3 (E1): main clone nested under the destination, worktree elsewhere;
    F-3: the git common dir is still found when git cannot run, refused when rev-parse fails."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.holder = self.root / "n" / "agent-skills"
        self.main = make_repo(self.holder)  # <tmp>/n/agent-skills/agent-skills
        self.wt = self.root / "elsewhere" / "wt"
        git(self.main, "worktree", "add", "-q", str(self.wt))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_br_12_e1_destination_holding_main_clone_refused(self) -> None:
        assert_all_modes_refused(self, self.holder, self.wt, self.holder)
        self.assertTrue((self.main / ".git").is_dir())

    def test_br_12_d12a_common_dir_ancestor_refused_even_with_plugin_json(self) -> None:
        write_plugin_json(self.holder)
        assert_all_modes_refused(self, self.holder, self.wt, self.holder)
        self.assertTrue((self.main / ".git").is_dir())

    def test_br_12_worktree_ancestor_refused(self) -> None:
        ancestor = self.root / "elsewhere"
        write_plugin_json(ancestor)
        assert_all_modes_refused(self, ancestor, self.wt, ancestor, self.holder)

    def test_br_12_common_dir_found_when_git_cannot_run(self) -> None:
        with mock.patch.object(lib, "_run_git", return_value=None):
            for dst in (self.main / ".git" / "agent-skills", self.holder):
                write_plugin_json(self.holder)
                assert_all_modes_refused(self, dst, self.wt, self.holder)
            lib.check_plugin_destination(self.wt / ".agents" / "plugins" / "agent-skills", self.wt, [])

    def test_br_12_unparsable_git_file_refused_when_git_cannot_run(self) -> None:
        (self.wt / ".git").write_text("not a gitdir line\n", encoding="utf-8")
        with mock.patch.object(lib, "_run_git", return_value=None):
            with self.assertRaises(ValueError):
                lib.check_plugin_destination(self.root / "plugins" / "agent-skills", self.wt, [])

    def test_br_12_stale_gitdir_or_commondir_refused_when_git_cannot_run(self) -> None:
        # LOW-1 (security r2): the stdlib parse must land on an existing directory.
        stale = make_repo(self.root / "stale", with_git=False)
        (stale / ".git").write_text("gitdir: /nonexistent-aidlc-gitdir\n", encoding="utf-8")
        (self.main / ".git" / "worktrees" / "wt" / "commondir").write_text("../../nonexistent\n", encoding="utf-8")
        with mock.patch.object(lib, "_run_git", return_value=None):
            for repo in (stale, self.wt):
                with self.subTest(repo=str(repo)):
                    with self.assertRaises(ValueError):
                        lib.check_plugin_destination(self.root / "plugins" / "agent-skills", repo, [])

    def test_br_12_relative_gitdir_resolved_against_repo_root(self) -> None:
        # LOW-2 (security r2): a relative `gitdir:` is relative to the repo root, never the cwd.
        gitdir = self.main / ".git" / "worktrees" / "wt"
        (self.wt / ".git").write_text(f"gitdir: {os.path.relpath(gitdir, self.wt)}\n", encoding="utf-8")
        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            with mock.patch.object(lib, "_run_git", return_value=None):
                self.assertEqual(lib._git_common_dir(self.wt), (self.main / ".git").resolve())
        finally:
            os.chdir(cwd)

    def test_br_12_git_failure_errors_quote_first_stderr_line(self) -> None:
        # R2-3 / LOW-4: the first stderr line of a failing git call is in the error.
        failed = subprocess.CompletedProcess(["git"], 128, b"", b"fatal: boom\nhint: second line\n")
        calls = {
            "rev-parse": lambda: lib._git_common_dir(self.wt),
            "ls-files": lambda: lib.tracked_files(self.wt),
            "ls-files pathspec": lambda: lib._tracked_inside(self.wt, Path(".agents/p/agent-skills")),
        }
        with mock.patch.object(lib, "_run_git", return_value=failed):
            for label, call in calls.items():
                with self.subTest(call=label):
                    with self.assertRaisesRegex(ValueError, "fatal: boom") as cm:
                        call()
                    self.assertNotIn("second line", str(cm.exception))

    def test_br_12_rev_parse_failure_refused(self) -> None:
        broken = make_repo(self.root / "broken", with_git=False)
        (broken / ".git").write_text("gitdir: /nonexistent-aidlc-gitdir\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            lib.check_plugin_destination(self.root / "plugins" / "agent-skills", broken, [])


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

    def test_br_12_d14_bare_clone_refused(self) -> None:
        bare = self.root / "bare" / lib.PLUGIN_NAME
        git(self.root, "clone", "-q", "--bare", str(self.main), str(bare))
        assert_all_modes_refused(self, bare, self.wt, bare, self.main)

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

    def test_br_12_tracked_files_none_only_when_git_cannot_run(self) -> None:
        with mock.patch.object(lib, "_run_git", return_value=None):
            self.assertIsNone(lib.tracked_files(self.repo))
        broken = make_repo(self.root / "broken", with_git=False)
        (broken / ".git").write_text("gitdir: /nonexistent-aidlc-gitdir\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            lib.tracked_files(broken)
        with self.assertRaises(ValueError):
            lib.pass_through_entries(broken)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores permissions")
    def test_nfr_1_unreadable_source_entry_fails_closed(self) -> None:
        locked = self.repo / "skills" / "locked"
        (locked / "inner").mkdir(parents=True)
        locked.chmod(0o644)
        out = self.root / "out"
        try:
            with self.assertRaises(ValueError):
                lib.check_source_symlinks(self.repo, [self.repo / "skills"], None)
            with self.assertRaises(ValueError):
                lib.copy_plugin_entry(locked / "inner", out / "inner", self.repo, None)
        finally:
            locked.chmod(0o755)
        self.assertFalse(os.path.lexists(out))

    def test_nfr_1_source_symlink_loop_fails_closed(self) -> None:
        loop = self.repo / "skills" / "loop"
        loop.symlink_to(loop)
        git(self.repo, "add", "skills/loop")
        for tracked in (lib.tracked_files(self.repo), None):
            with self.subTest(tracked=tracked is not None):
                with self.assertRaises(ValueError):
                    lib.check_source_symlinks(self.repo, [self.repo / "skills"], tracked)
        with mock.patch.object(Path, "resolve", side_effect=RuntimeError("Symlink loop")):
            with self.assertRaises(ValueError):
                lib.check_source_symlinks(self.repo, [self.repo / "skills"], None)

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


@unittest.skipUnless(HAS_GIT, "git is required")
class ClaudeDestinationTests(unittest.TestCase):
    """D17 (U6 security r1 M1): `check_claude_destination` refuses a Claude Code install base at
    the source repo, a layout source, the git common dir (or an ancestor), any git directory, or a
    repository root, before anything is written; normal bases and the self-install pass."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.main = make_repo(self.root)  # <tmp>/agent-skills with <tmp>/agent-skills/.git
        self.wt = self.root / "wt"
        git(self.main, "worktree", "add", "-q", str(self.wt))
        self.foreign = make_repo(self.root / "foreign", name="other")
        self.home = self.root / "home"
        self.home.mkdir()

    def refused(self, base: Path, reason: str, **kwargs: object) -> None:
        before = tree_hash(self.root)
        with self.subTest(base=str(base), **{k: str(v) for k, v in kwargs.items()}):
            with self.assertRaises(ValueError) as ctx:
                lib.check_claude_destination(base, self.wt, **kwargs)
            self.assertIn(reason, str(ctx.exception))
            self.assertEqual(tree_hash(self.root), before)

    def test_d17_source_repo_root_and_inside_refused(self) -> None:
        self.refused(self.wt, "source repository")
        self.refused(self.wt / "skills", "source repository")
        self.refused(self.wt / ".claude", "source repository")  # explicit --target-dir

    def test_d17_self_install_project_base_allowed(self) -> None:
        lib.check_claude_destination(self.wt / ".claude", self.wt, project=self.wt)

    def test_d17_project_inside_source_repo_refused(self) -> None:
        self.refused(self.wt / "skills" / ".claude", "source repository", project=self.wt / "skills")

    def test_d17_git_common_dir_inside_and_ancestor_refused(self) -> None:
        common = self.main / ".git"
        self.refused(common, "git directory")
        self.refused(common / "worktrees", "git directory")
        self.refused(self.root, "git directory")  # ancestor of the git common dir
        self.refused(common / ".claude", "git directory", project=common)  # --project <gitdir>

    def test_d17_symlink_to_git_common_dir_refused(self) -> None:
        link = self.home / ".claude"
        os.symlink(self.main / ".git", link)
        self.refused(link, "git directory")

    def test_d17_foreign_git_dir_and_bare_repo_refused(self) -> None:
        self.refused(self.foreign / ".git", "git directory")
        self.refused(self.foreign / ".git" / "refs", "git directory")
        bare = self.root / "bare.git"
        git(self.root, "clone", "-q", "--bare", str(self.foreign), str(bare))
        self.refused(bare, "git directory")
        self.refused(self.foreign / ".git" / ".claude", "git directory", project=self.foreign / ".git")

    def test_d17_repository_roots_refused(self) -> None:
        self.refused(self.foreign, "contains a .git entry")
        self.refused(self.main, "git directory")  # main clone: an ancestor of the common dir
        pointer = self.root / "pointer"
        pointer.mkdir()
        (pointer / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
        self.refused(pointer, "contains a .git entry")

    def test_d17_project_that_is_a_repository_allowed(self) -> None:
        lib.check_claude_destination(self.foreign / ".claude", self.wt, project=self.foreign)
        (self.foreign / ".claude").mkdir()
        lib.check_claude_destination(self.foreign / ".claude", self.wt, project=self.foreign)

    def test_d17_layout_source_outside_repo_refused(self) -> None:
        outside = self.root / "shared-skills"
        outside.mkdir()
        self.refused(outside / "nested", "layout source", layout_sources=[outside])

    def test_d17_normal_bases_allowed(self) -> None:
        lib.check_claude_destination(self.home / ".claude", self.wt)
        (self.home / ".claude").mkdir()
        lib.check_claude_destination(self.home / ".claude", self.wt)
        lib.check_claude_destination(self.root / "custom", self.wt)
        project = self.root / "project"
        project.mkdir()
        lib.check_claude_destination(project / ".claude", self.wt, project=project)

    def test_d17_repo_without_git_still_refuses_inside(self) -> None:
        plain = make_repo(self.root / "plain", with_git=False)
        with self.assertRaises(ValueError):
            lib.check_claude_destination(plain / "skills", plain)
        lib.check_claude_destination(plain / ".claude", plain, project=plain)


@unittest.skipUnless(HAS_GIT, "git is required")
class ClaudeUserBaseD17aTests(unittest.TestCase):
    """D17a: the user-scope `~/.claude` base is exempt like `<project>/.claude` (a dotfiles repo, or
    an ancestor of the source repo / git common dir) but never when it is or resolves into a git
    dir or the source repo; every write target under a base is checked on its own."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.user = self.root / "home" / ".claude"
        self.user.mkdir(parents=True)

    def test_d17a_dotfiles_user_base_allowed_only_for_user_scope(self) -> None:
        repo = make_repo(self.root / "src")
        git(self.user, "init", "-q")
        lib.check_claude_destination(self.user, repo, user_scope=True)
        with self.assertRaises(ValueError):
            lib.check_claude_destination(self.user, repo)  # --target-dir keeps D17

    def test_d17a_user_base_ancestor_of_source_repo_allowed_only_for_user_scope(self) -> None:
        repo = make_repo(self.user / "plugins" / "x")
        lib.check_claude_destination(self.user, repo, user_scope=True)
        with self.assertRaises(ValueError):
            lib.check_claude_destination(self.user, repo)

    def test_d17a_user_base_into_git_dir_or_source_repo_still_refused(self) -> None:
        repo = make_repo(self.root / "src")
        for target, reason in ((repo / ".git", "git directory"), (repo, "source repository"),
                               (repo / "skills", "source repository")):
            link = self.root / "home2" / ".claude"
            link.parent.mkdir(exist_ok=True)
            os.symlink(target, link)
            with self.subTest(target=str(target)):
                with self.assertRaises(ValueError) as ctx:
                    lib.check_claude_destination(link, repo, user_scope=True)
                self.assertIn(reason, str(ctx.exception))
            link.unlink()

    def targets_refused(self, repo: Path, targets: list[tuple[Path, bool]], reason: str) -> None:
        before = tree_hash(self.root)
        with self.assertRaises(ValueError) as ctx:
            lib.check_claude_targets(targets, repo)
        self.assertIn(reason, str(ctx.exception))
        self.assertEqual(tree_hash(self.root), before)

    def test_d17a_write_target_at_or_around_the_source_repo_refused(self) -> None:
        repo = make_repo(self.user / "skills", name="workflow")
        self.targets_refused(repo, [(self.user / "skills" / "workflow", False)], "source repository")
        self.targets_refused(repo, [(self.user / "skills", False)], "source repository")  # contains it
        self.targets_refused(repo, [(repo / "agents" / "a.md", True)], "source repository")

    def test_d17a_write_target_in_or_with_a_git_dir_refused(self) -> None:
        repo = make_repo(self.root / "src")
        clone = self.user / "skills" / "mine"
        git(self.root, "clone", "-q", str(repo), str(clone))
        self.targets_refused(repo, [(clone, False)], ".git")
        self.targets_refused(repo, [(clone / ".git" / "x.md", True)], "git directory")
        link = self.user / "agents"
        os.symlink(clone / ".git", link)  # a foreign git dir (not the source repo)
        self.targets_refused(repo, [(link / "developer.md", True)], "git directory")

    def test_d17a_layout_source_target_refused(self) -> None:
        repo = make_repo(self.root / "src")
        outside = self.root / "shared" / "skill"
        outside.mkdir(parents=True)
        os.symlink(outside, self.user / "agents")
        with self.assertRaises(ValueError) as ctx:
            lib.check_claude_targets([(self.user / "agents" / "x.md", True)], repo, layout_sources=[outside])
        self.assertIn("layout source", str(ctx.exception))

    def test_d17a_normal_targets_and_symlink_reinstall_allowed(self) -> None:
        repo = make_repo(self.root / "src")
        (self.user / "skills").mkdir()
        os.symlink(repo / "skills" / "s", self.user / "skills" / "s")  # symlink-method install
        lib.check_claude_targets(
            [(self.user / "skills" / "s", False), (self.user / "agents" / "developer.md", True),
             (self.user / "rules" / "aidlc.md", True), (self.user / "settings.json", True)], repo)

    def test_d17a_self_install_targets_inside_the_repo_allowed(self) -> None:
        repo = make_repo(self.root / "src")
        lib.check_claude_targets([(repo / ".claude" / "skills" / "s", False)], repo, self_install=True)
        with self.assertRaises(ValueError):
            lib.check_claude_targets([(repo / ".claude" / "skills" / "s", False)], repo)
        with self.assertRaises(ValueError):  # self-install never writes into a git dir
            lib.check_claude_targets([(repo / ".git" / "x", True)], repo, self_install=True)


@unittest.skipUnless(HAS_GIT, "git is required")
class ClaudeTargetContentsU11Tests(unittest.TestCase):
    """U11 security r1: a real directory target is walked (symlinks never followed) and refused
    when it holds any `.git` entry or git directory (M-1); an existing file target that is not a
    regular file is refused (L-1); a `--target-dir` base containing the source repo is refused
    (L-2); git-dir refusals name the resolved git dir and the link (L-4). Nothing is written."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.repo = make_repo(self.root / "src")
        self.user = self.root / "home" / ".claude"
        self.skill = self.user / "skills" / "workflow"
        (self.skill / "vendor").mkdir(parents=True)
        (self.skill / "SKILL.md").write_text("skill\n", encoding="utf-8")

    def refused(self, targets: list[tuple[Path, bool]], *reasons: str) -> None:
        before = tree_hash(self.root)
        with self.assertRaises(ValueError) as ctx:
            lib.check_claude_targets(targets, self.repo)
        for reason in reasons:
            self.assertIn(reason, str(ctx.exception))
        self.assertEqual(tree_hash(self.root), before)

    def test_m_1_nested_repository_inside_a_skill_dir_refused(self) -> None:
        lib_dir = self.skill / "vendor" / "lib"
        lib_dir.mkdir()
        git(lib_dir, "init", "-q")
        self.refused([(self.skill, False)], "contains a .git entry", str(lib_dir / ".git"))

    def test_m_1_nested_git_file_and_dot_git_symlink_refused(self) -> None:
        sub = self.skill / "vendor" / "sub"
        sub.mkdir()
        (sub / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
        self.refused([(self.skill, False)], str(sub / ".git"))
        (sub / ".git").unlink()
        os.symlink(self.root / "nowhere", sub / ".git")
        self.refused([(self.skill, False)], str(sub / ".git"))

    def test_m_1_nested_bare_git_dir_refused(self) -> None:
        bare = self.skill / "vendor" / "lib.git"
        git(self.root, "init", "-q", "--bare", str(bare))
        self.refused([(self.skill, False)], "git directory", str(bare))

    def test_m_1_symlinked_dir_inside_a_target_is_not_followed(self) -> None:
        foreign = make_repo(self.root / "foreign", name="other")
        os.symlink(foreign, self.skill / "vendor" / "link")
        os.symlink(foreign / ".git", self.skill / "vendor" / "gitlink")
        (self.skill / "vendor" / "deep" / "er").mkdir(parents=True)
        (self.skill / "vendor" / "deep" / "er" / "f.txt").write_text("f\n", encoding="utf-8")
        lib.check_claude_targets([(self.skill, False)], self.repo)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads any directory")
    def test_m_1_unreadable_dir_inside_a_target_fails_closed(self) -> None:
        locked = self.skill / "vendor" / "locked"
        locked.mkdir()
        locked.chmod(0o100)  # searchable (its entries can be stat-ed) but not listable
        self.addCleanup(locked.chmod, 0o755)
        with self.assertRaises(ValueError) as ctx:
            lib.check_claude_targets([(self.skill, False)], self.repo)
        self.assertIn("could not be checked", str(ctx.exception))

    def test_l_1_existing_file_target_that_is_not_a_regular_file_refused(self) -> None:
        agents = self.user / "agents"
        (agents / "developer.md").mkdir(parents=True)
        (agents / "developer.md" / "keep.txt").write_text("k\n", encoding="utf-8")
        self.refused([(agents / "developer.md", True)], "not a regular file")
        os.mkfifo(agents / "verifier.md")
        self.refused([(agents / "verifier.md", True)], "not a regular file")
        os.symlink(agents / "developer.md", agents / "security.md")
        self.refused([(agents / "security.md", True)], "not a regular file")

    def test_l_1_regular_missing_and_dangling_file_targets_allowed(self) -> None:
        agents = self.user / "agents"
        agents.mkdir()
        (agents / "developer.md").write_text("old\n", encoding="utf-8")
        os.symlink(self.root / "missing.md", agents / "verifier.md")
        lib.check_claude_targets(
            [(agents / "developer.md", True), (agents / "verifier.md", True),
             (agents / "architect.md", True), (self.user / "settings.json", True)], self.repo)

    def test_l_2_target_dir_containing_the_source_repo_refused(self) -> None:
        main = make_repo(self.root / "main", name="repo")
        wt = main / ".claude" / "worktrees" / "x"
        git(main, "worktree", "add", "-q", str(wt))
        before = tree_hash(self.root)
        with self.assertRaises(ValueError) as ctx:
            lib.check_claude_destination(main / ".claude", wt)  # --target-dir
        self.assertIn("contains the source repository", str(ctx.exception))
        self.assertEqual(tree_hash(self.root), before)
        lib.check_claude_destination(main / ".claude", wt, project=main)  # project scope unchanged
        lib.check_claude_destination(main / ".claude", wt, user_scope=True)  # D17a user base

    def test_l_4_git_dir_refusal_names_the_resolved_dir_and_the_link(self) -> None:
        foreign = make_repo(self.root / "foreign", name="other")
        shutil.rmtree(self.skill)
        os.symlink(foreign / ".git", self.skill)
        with self.assertRaises(ValueError) as ctx:
            lib.check_claude_targets([(self.skill, False)], self.repo)
        self.assertIn(f"git directory {foreign / '.git'} (via {self.skill})", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            lib.check_claude_destination(self.skill, self.repo, user_scope=True)
        self.assertIn(f"git directory {foreign / '.git'}", str(ctx.exception))
        self.assertNotIn("(via", str(ctx.exception))  # the base is resolved first


@unittest.skipUnless(HAS_GIT, "git is required")
class SkillCopyIgnoresGitTests(unittest.TestCase):
    """U11 verifier r1 F-1 / security r2 L-5: a copy install never takes a `.git` entry (directory,
    file or symlink) from a skill source, so the M-1 target check never refuses its own output."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.clone = self.root / "clone"
        (self.clone / "vendor" / "sub").mkdir(parents=True)
        (self.clone / "SKILL.md").write_text("---\nname: clone\n---\n", encoding="utf-8")
        (self.clone / "vendor" / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.clone, "init", "-q")
        (self.clone / "vendor" / "sub" / ".git").write_text("gitdir: /nonexistent\n", encoding="utf-8")
        os.symlink(self.clone / ".git", self.clone / "vendor" / ".git")
        self.link = self.root / "skills" / "clone"
        self.link.parent.mkdir()
        os.symlink(self.clone, self.link)  # a git clone symlinked into skills/<name>

    def test_f_1_copy_install_skips_every_git_entry_and_installs_twice(self) -> None:
        before = tree_hash(self.clone)
        dst = self.root / "out" / "skills" / "clone"
        for _ in range(2):
            lib.check_claude_targets([(dst, False)], self.root / "nowhere")
            lib._install_dir_entry(self.link, dst, "copy", dry_run=False, force=False)
            found = [Path(d, n) for d, ds, fs in os.walk(dst) for n in ds + fs if n == ".git"]
            self.assertEqual(found, [])
        self.assertEqual((dst / "vendor" / "a.txt").read_text(encoding="utf-8"), "a\n")
        self.assertTrue((dst / "vendor" / "sub").is_dir())
        self.assertEqual(tree_hash(self.clone), before)

    def test_f_1_skill_copy_filter_names_git(self) -> None:
        ignore = shutil.ignore_patterns(*lib.SKILL_COPY_IGNORED)
        self.assertEqual(ignore(".", [".git", "__pycache__", "x.pyc", "SKILL.md"]), {".git", "__pycache__", "x.pyc"})
        names = [".git", "__pycache__", "x.pyc", "SKILL.md", "vendor"]
        self.assertEqual(lib.skill_copy_ignore(str(self.clone), names), {".git", "__pycache__", "x.pyc"})

    def assert_no_git_dir(self, root: Path) -> None:
        found = [Path(d) for d, _, _ in os.walk(root) if lib._is_git_dir(Path(d))]
        found += [Path(d, n) for d, ds, fs in os.walk(root) for n in ds + fs if n == ".git"]
        self.assertEqual(found, [], root)

    def test_f_4_copy_install_skips_bare_git_dirs_and_installs_twice(self) -> None:
        # Covers: U11 verifier r2 F-4 (a bare repo in a skill source is never copied)
        git(self.root, "init", "-q", "--bare", str(self.clone / "vendor" / "store"))
        outside = self.root / "outside.git"
        git(self.root, "init", "-q", "--bare", str(outside))
        os.symlink(outside, self.clone / "vendor" / "linked")  # copytree follows it: skipped too
        look = self.clone / "vendor" / "lookalike"  # HEAD is a directory: not a git dir, copied
        for name in ("HEAD", "objects", "refs"):
            (look / name).mkdir(parents=True)
            (look / name / "keep.txt").write_text(f"{name}\n", encoding="utf-8")
        self.assertEqual(lib.skill_copy_ignore(str(self.clone / "vendor"), ["store", "linked", "lookalike", "a.txt"]),
                         {"store", "linked"})
        before = (tree_hash(self.clone), tree_hash(outside))
        dst = self.root / "out" / "skills" / "clone"
        for _ in range(2):
            lib.check_claude_targets([(dst, False)], self.root / "nowhere")
            lib._install_dir_entry(self.link, dst, "copy", dry_run=False, force=False)
            self.assert_no_git_dir(dst)
        self.assertFalse((dst / "vendor" / "store").exists())
        self.assertFalse((dst / "vendor" / "linked").exists())
        self.assertEqual((dst / "vendor" / "lookalike" / "HEAD" / "keep.txt").read_text(encoding="utf-8"), "HEAD\n")
        self.assertEqual((dst / "vendor" / "a.txt").read_text(encoding="utf-8"), "a\n")
        self.assertEqual((tree_hash(self.clone), tree_hash(outside)), before)

    def test_f_4_skill_root_that_is_a_git_dir_is_not_copied_as_one(self) -> None:
        bare = self.root / "bare"
        git(self.root, "init", "-q", "--bare", str(bare))
        (bare / "SKILL.md").write_text("---\nname: bare\n---\n", encoding="utf-8")
        self.assertIn("HEAD", lib.skill_copy_ignore(str(bare), ["HEAD", "SKILL.md", "objects", "refs"]))
        before = tree_hash(bare)
        dst = self.root / "out" / "skills" / "bare"
        for _ in range(2):
            lib.check_claude_targets([(dst, False)], self.root / "nowhere")
            lib._install_dir_entry(bare, dst, "copy", dry_run=False, force=False)
            self.assert_no_git_dir(dst)
        self.assertTrue((dst / "SKILL.md").is_file())
        self.assertFalse((dst / "HEAD").exists())
        self.assertEqual(tree_hash(bare), before)

    def test_f_4_a_target_that_holds_a_bare_git_dir_stays_refused(self) -> None:
        dst = self.root / "out" / "skills" / "clone"
        lib._install_dir_entry(self.link, dst, "copy", dry_run=False, force=False)
        git(self.root, "init", "-q", "--bare", str(dst / "vendor" / "store"))
        with self.assertRaises(ValueError) as ctx:
            lib.check_claude_targets([(dst, False)], self.root / "nowhere")
        self.assertIn(f"it contains the git directory {dst / 'vendor' / 'store'}", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
