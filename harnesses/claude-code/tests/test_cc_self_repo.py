"""Self-repo Claude Code artifacts after the D8 split (unit U8).

`.claude/agents/` is untracked and produced by the bootstrap command named in
`harnesses/claude-code/CLAUDE.md`; `.claude/settings.json` stays the only tracked file under
`.claude/`. Running the bootstrap in a clean clone must leave `git status --porcelain` empty and
produce exactly the agent files `tune.py` generates (no drift, `tune.py apply` changes nothing).
Every CLI runs in a subprocess; the git scenarios are skipped without git or outside a git checkout.

Covers: FR-14, BR-3 (D8, L6)
Run with `python3 -m unittest discover -s harnesses/claude-code/tests -t harnesses/claude-code/tests`.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
HARNESS_MD = REPO / "harnesses" / "claude-code" / "CLAUDE.md"
BOOTSTRAP = "python3 scripts/install.py claude-code --scope project --project . --only agents"
BOOTSTRAP_ARGV = ["scripts/install.py", "claude-code", "--scope", "project", "--project", ".", "--only", "agents"]
IGNORED = (".claude/agents/", ".claude/aidlc-managed.json", ".claude/worktrees/")


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)


def _in_git_checkout() -> bool:
    if shutil.which("git") is None:
        return False
    p = _git(REPO, "rev-parse", "--show-toplevel")
    return p.returncode == 0 and Path(p.stdout.strip()).resolve() == REPO.resolve()


GIT_OK = _in_git_checkout()


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("CLAUDE_PROJECT_DIR", None)
    return env


def _tree(root: Path) -> dict[str, str]:
    """sha256 of every regular file under `root`, excluding `.git/`."""
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if rel.parts[0] == ".git" or "__pycache__" in rel.parts or not path.is_file():
            continue
        out[rel.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


class TestBootstrapDocumented(unittest.TestCase):
    def test_harness_claude_md_names_bootstrap(self) -> None:
        self.assertIn(BOOTSTRAP, HARNESS_MD.read_text(encoding="utf-8"))
        self.assertEqual(BOOTSTRAP.split()[1:], BOOTSTRAP_ARGV)

    def test_bootstrap_outputs_gitignored(self) -> None:
        lines = [line.strip() for line in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()]
        for entry in IGNORED:
            self.assertIn(entry, lines, msg=entry)
        self.assertNotIn(".claude/settings.json", lines)
        self.assertNotIn(".claude/", lines)


@unittest.skipUnless(GIT_OK, "needs git and a git checkout of the repo")
class TestSelfRepoBootstrap(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="cc-self-repo-")
        cls.clone = Path(cls._tmp.name) / "agent-skills"
        p = subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(REPO), str(cls.clone)],
                           capture_output=True, text=True, check=False)
        if p.returncode != 0:
            cls._tmp.cleanup()
            raise unittest.SkipTest(f"git clone failed: {p.stderr.strip()}")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def _run(self, *argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, *argv], cwd=self.clone, capture_output=True, text=True,
                              check=False, env=_env())

    def test_only_settings_json_tracked(self) -> None:
        self.assertEqual(_git(REPO, "ls-files", ".claude").stdout.splitlines(), [".claude/settings.json"])
        self.assertEqual(_git(self.clone, "ls-files", ".claude").stdout.splitlines(), [".claude/settings.json"])

    def test_bootstrap_in_clean_clone(self) -> None:
        settings = self.clone / ".claude" / "settings.json"
        settings_before = settings.read_bytes()
        self.assertFalse((self.clone / ".claude" / "agents").exists(), "a fresh clone carries no agents")
        self.assertEqual(_git(self.clone, "status", "--porcelain").stdout, "")

        p = self._run(*BOOTSTRAP_ARGV)
        self.assertEqual(p.returncode, 0, msg=p.stderr)

        # Every bootstrap output is gitignored; settings.json is untouched.
        self.assertEqual(_git(self.clone, "status", "--porcelain").stdout, "")
        self.assertEqual(settings.read_bytes(), settings_before)
        cfg = json.loads((self.clone / "config" / "config.json").read_text(encoding="utf-8"))
        enabled = sorted(f"{n}.md" for n, s in cfg["agents"].items()  # adapter rule `is_enabled`
                         if s.get("enabled") and (s.get("mainAgent") or s.get("subagent")))
        agents_dir = self.clone / ".claude" / "agents"
        self.assertEqual(sorted(p.name for p in agents_dir.iterdir()), enabled)
        for name in enabled:
            ignored = _git(self.clone, "check-ignore", "-q", f".claude/agents/{name}")
            self.assertEqual(ignored.returncode, 0, msg=name)

        # Identical to what tune.py generates: no drift, and `apply` rewrites nothing.
        check = self._run("scripts/tune.py", "apply", "--check")
        self.assertEqual(check.returncode, 0, msg=check.stdout + check.stderr)
        before = _tree(self.clone)
        apply = self._run("scripts/tune.py", "apply")
        self.assertEqual(apply.returncode, 0, msg=apply.stdout + apply.stderr)
        self.assertEqual(_tree(self.clone), before)
        self.assertEqual(_git(self.clone, "status", "--porcelain").stdout, "")

        # A hand edit in a bootstrapped agent is drift (tune.py apply --check and validate.py).
        edited = agents_dir / enabled[0]
        edited.write_text(edited.read_text(encoding="utf-8") + "\nhand edit\n", encoding="utf-8")
        check = self._run("scripts/tune.py", "apply", "--check")
        self.assertEqual(check.returncode, 1)
        self.assertIn(f".claude/agents/{enabled[0]}", check.stdout + check.stderr)
        val = self._run("scripts/validate.py")
        self.assertNotEqual(val.returncode, 0)
        self.assertIn(f".claude/agents/{enabled[0]}", val.stdout + val.stderr)

        # Re-running the bootstrap restores the generated file; the tree stays clean.
        p = self._run(*BOOTSTRAP_ARGV)
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertEqual(self._run("scripts/tune.py", "apply", "--check").returncode, 0)
        self.assertEqual(_git(self.clone, "status", "--porcelain").stdout, "")


if __name__ == "__main__":
    unittest.main()
