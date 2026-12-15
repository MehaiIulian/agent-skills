"""Phase-2 scope tool `scripts/check_harness_scope.py` (FR-11, BR-3, NFR-1, NFR-8).

Every case runs the tool as a child process against a throwaway git repo, so
nothing here imports harness code or touches this checkout's git state.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "scripts" / "check_harness_scope.py"
GIT = shutil.which("git")


def _git_env() -> dict[str, str]:
    """A git env that never inherits the caller's repo/index (GIT_*), with a fixed identity."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
    )
    return env


@unittest.skipUnless(GIT, "git is required for the scope tool")
class ScopeToolTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="u7-scope-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "--quiet", "--initial-branch=main")
        self.write("README.md", "core\n")
        self.write("scripts/state.py", "# frozen\n")
        self.write("harnesses/antigravity/README.md", "ag\n")
        self.write("harnesses/claude-code/README.md", "cc\n")
        self.commit("base")
        self.git("switch", "--quiet", "-c", "phase2")

    # ------------------------------------------------------------------ helpers
    def git(self, *args: str) -> str:
        proc = subprocess.run([GIT, "-C", str(self.repo), *args], env=_git_env(),
                              capture_output=True, text=True, check=True)
        return proc.stdout.strip()

    def write(self, rel: str, text: str) -> None:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "--quiet", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def run_tool(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(TOOL), "--repo", str(self.repo), *args],
                              capture_output=True, text=True, timeout=120,
                              env=env if env is not None else _git_env())

    # ------------------------------------------------------------------ FR-11 acceptance
    def test_fr_11_harness_only_change_is_in_scope(self) -> None:
        self.write("harnesses/antigravity/README.md", "ag v2\n")
        self.commit("ag docs")
        proc = self.run_tool("--harness", "antigravity")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("README.md\n", proc.stdout.replace("harnesses/antigravity/README.md", ""))

    def test_fr_11_core_change_is_out_of_scope_and_listed(self) -> None:
        self.write("harnesses/antigravity/README.md", "ag v2\n")
        self.write("README.md", "core v2\n")
        self.commit("ag docs + core readme")
        proc = self.run_tool("--harness", "antigravity")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        listed = proc.stdout.splitlines()
        self.assertIn("README.md", listed)
        self.assertNotIn("harnesses/antigravity/README.md", listed)

    def test_fr_11_other_harness_dir_is_out_of_scope(self) -> None:
        self.write("harnesses/claude-code/README.md", "cc v2\n")
        self.commit("cc docs")
        proc = self.run_tool("--harness", "antigravity")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("harnesses/claude-code/README.md", proc.stdout.splitlines())
        # The same branch is in scope for its own harness.
        self.assertEqual(self.run_tool("--harness", "claude-code").returncode, 0)

    def test_fr_11_prefix_lookalike_dir_is_core(self) -> None:
        self.write("harnesses/antigravity-extra/x.md", "x\n")
        self.write("harnesses/antigravity.md", "x\n")
        self.commit("lookalikes")
        proc = self.run_tool("--harness", "antigravity")
        self.assertEqual(proc.returncode, 1)
        listed = proc.stdout.splitlines()
        self.assertIn("harnesses/antigravity-extra/x.md", listed)
        self.assertIn("harnesses/antigravity.md", listed)

    def test_fr_11_rename_out_of_core_lists_the_removed_core_path(self) -> None:
        # Without --no-renames, git would list only the new (in-scope) path.
        self.git("mv", "scripts/state.py", "harnesses/antigravity/state.py")
        self.commit("move frozen file into the harness dir")
        proc = self.run_tool("--harness", "antigravity")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("scripts/state.py", proc.stdout.splitlines())

    def test_fr_11_three_dot_diff_ignores_base_progress(self) -> None:
        self.write("harnesses/antigravity/README.md", "ag v2\n")
        self.commit("ag docs")
        self.git("switch", "--quiet", "main")
        self.write("README.md", "core moved on main\n")
        self.commit("core change on main")
        self.git("switch", "--quiet", "phase2")
        proc = self.run_tool("--harness", "antigravity", "--base", "main", "--head", "HEAD")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_fr_11_no_changes_is_in_scope(self) -> None:
        self.assertEqual(self.run_tool("--harness", "claude-code").returncode, 0)

    def test_fr_11_paths_with_spaces_and_unicode_are_listed_verbatim(self) -> None:
        self.write("docs/a b ș.md", "x\n")
        self.commit("odd name")
        proc = self.run_tool("--harness", "antigravity")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("docs/a b ș.md", proc.stdout.splitlines())

    def test_fr_11_report_classifies_and_always_exits_zero(self) -> None:
        self.write("README.md", "core v2\n")
        self.write("harnesses/antigravity/README.md", "ag v2\n")
        self.write("harnesses/claude-code/README.md", "cc v2\n")
        self.commit("touch all three")
        proc = self.run_tool("--harness", "antigravity", "--report")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertIn("core\tREADME.md", lines)
        self.assertIn("antigravity\tharnesses/antigravity/README.md", lines)
        self.assertIn("claude-code\tharnesses/claude-code/README.md", lines)

    def test_fr_11_report_works_without_harness(self) -> None:
        self.write("README.md", "core v2\n")
        self.commit("core")
        proc = self.run_tool("--report")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("core\tREADME.md", proc.stdout.splitlines())

    def test_fr_11_harness_required_without_report(self) -> None:
        proc = self.run_tool()
        self.assertEqual(proc.returncode, 2)

    def test_fr_11_unknown_harness_rejected(self) -> None:
        proc = self.run_tool("--harness", "../scripts")
        self.assertEqual(proc.returncode, 2)

    # ------------------------------------------------------------------ NFR-8 rev validation
    def test_nfr_8_option_like_rev_is_rejected_before_use(self) -> None:
        out = self.tmp / "pwned.txt"
        for rev in (f"--output={out}", "-p", f"--output={out}^{{commit}}"):
            with self.subTest(rev=rev):
                proc = self.run_tool("--harness", "antigravity", f"--base={rev}")
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn("invalid revision", proc.stderr)
                proc = self.run_tool("--harness", "antigravity", f"--head={rev}")
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertFalse(out.exists())

    def test_nfr_8_option_like_branch_name_resolves_as_a_rev(self) -> None:
        # Verifier r1 F-1: `--end-of-options` makes git read `-x` as a rev, not a flag.
        self.write("harnesses/antigravity/README.md", "ag v2\n")
        self.commit("ag docs")
        self.git("update-ref", "refs/heads/-x", "main")
        for args in (("--base=-x",), ("--base=main", "--head=-x")):
            with self.subTest(args=args):
                proc = self.run_tool("--harness", "antigravity", *args)
                self.assertIn(proc.returncode, (0, 1), proc.stdout + proc.stderr)
                self.assertNotIn("invalid revision", proc.stderr)
        proc = self.run_tool("--report", "--base=-x")
        self.assertEqual((proc.returncode, proc.stdout), (0, "antigravity\tharnesses/antigravity/README.md\n"),
                         proc.stderr)

    def test_nfr_8_non_commit_and_unknown_revs_are_rejected(self) -> None:
        tree = self.git("rev-parse", "HEAD^{tree}")
        blob = self.git("rev-parse", "HEAD:README.md")
        for rev in (tree, blob, "no-such-branch", "main..HEAD", ""):
            with self.subTest(rev=rev):
                proc = self.run_tool("--harness", "antigravity", "--base", rev)
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn("invalid revision", proc.stderr)

    def test_nfr_8_inherited_git_env_does_not_redirect_the_tool(self) -> None:
        # A stray GIT_DIR (e.g. from a hook) must not point the tool at another repo.
        other = self.tmp / "other.git"
        subprocess.run([GIT, "init", "--quiet", "--bare", str(other)], env=_git_env(), check=True)
        self.write("README.md", "core v2\n")
        self.commit("core")
        env = _git_env()
        env["GIT_DIR"] = str(other)
        proc = self.run_tool("--harness", "antigravity", env=env)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("README.md", proc.stdout.splitlines())

    # ------------------------------------------------------------------ NFR-1 git missing
    def test_nfr_1_missing_git_exits_2_and_says_so(self) -> None:
        empty = self.tmp / "empty-bin"
        empty.mkdir()
        env = _git_env()
        env["PATH"] = str(empty)
        proc = self.run_tool("--harness", "antigravity", env=env)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("git", proc.stderr)

    def test_nfr_1_not_a_git_repo_exits_2(self) -> None:
        plain = self.tmp / "plain"
        plain.mkdir()
        proc = subprocess.run([sys.executable, str(TOOL), "--repo", str(plain), "--harness", "antigravity"],
                              capture_output=True, text=True, timeout=60, env=_git_env())
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("not a git work tree", proc.stderr)

    def test_nfr_1_bare_repo_exits_2(self) -> None:
        # Verifier r1 F-2: a bare repo answers `--is-inside-work-tree` with exit 0 and "false".
        self.write("scripts/state.py", "# changed\n")
        self.commit("core change")
        bare = self.tmp / "bare.git"
        subprocess.run([GIT, "clone", "--quiet", "--bare", str(self.repo), str(bare)], env=_git_env(),
                       capture_output=True, check=True)
        proc = subprocess.run([sys.executable, str(TOOL), "--repo", str(bare), "--report",
                               "--base", "main", "--head", "phase2"],
                              capture_output=True, text=True, timeout=60, env=_git_env())
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertIn("not a git work tree", proc.stderr)


class ScopeToolStaticTest(unittest.TestCase):
    def test_nfr_1_stdlib_only_and_no_shell(self) -> None:
        source = TOOL.read_text(encoding="utf-8")
        self.assertNotIn("shell=True", source)
        self.assertIn("--no-renames", source)
        # Harness names come from the core registry, never from the filesystem.
        self.assertIn("HARNESSES", source)


if __name__ == "__main__":
    unittest.main()
