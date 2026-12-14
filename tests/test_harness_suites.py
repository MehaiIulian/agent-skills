#!/usr/bin/env python3
"""Harness test suites run only in child processes (`_harness.run_harness_suites`).

This module never loads harness code in-process; it only starts `python -m unittest discover`
children for each `harnesses/<h>/tests/` and asserts their exit codes.

Covers: FR-20, BR-13 (d; N3, advisory L-a)
"""

from __future__ import annotations

import os
import shutil
import signal
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _harness  # noqa: E402

PASSING = """
import unittest
class T(unittest.TestCase):
    def test_ok(self):
        self.assertTrue(True)
"""
FAILING = """
import unittest
class T(unittest.TestCase):
    def test_bad(self):
        self.assertEqual(1, 2)
"""
PATCHING = """
import unittest
unittest.TestCase.assertTrue = lambda *a, **k: None
class T(unittest.TestCase):
    def test_patched(self):
        self.assertTrue(False)
"""


class RepoHarnessSuites(unittest.TestCase):
    """Covers: FR-20 (the repo's own harness suites, out of process)."""

    def test_fr_20_every_harness_suite_passes_in_a_child_process(self) -> None:
        for result in _harness.run_harness_suites(REPO_ROOT):
            with self.subTest(harness=result.harness):
                self.assertTrue(result.ok, f"harness suite {result.harness} failed (exit {result.returncode}):\n{result.output}")

    def test_fr_20_this_module_never_loads_harness_code(self) -> None:
        source = Path(__file__).read_text(encoding="utf-8")
        for needle in ("import_" + "module", "spec_from_" + "file_location", "exec_" + "module"):
            self.assertNotIn(needle, source)


def _is_dead(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] == "Z"  # zombie: killed, not yet reaped


def _wait_dead(pid: int, limit: float = 10.0) -> bool:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if _is_dead(pid):
            return True
        time.sleep(0.05)
    return _is_dead(pid)


def _kill_quietly(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


class RunnerSelfTests(unittest.TestCase):
    """Covers: FR-20, BR-13 (d), advisory L-a."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)

    def harness(self, name: str, tests: dict[str, str] | None, adapter: bool = True) -> Path:
        hdir = self.root / "harnesses" / name
        hdir.mkdir(parents=True, exist_ok=True)
        if adapter:
            (hdir / "adapter.py").write_text("NAME = 'x'\n", encoding="utf-8")
        if tests is not None:
            (hdir / "tests").mkdir()
            for fname, body in tests.items():
                (hdir / "tests" / fname).write_text(textwrap.dedent(body), encoding="utf-8")
        return hdir

    def results(self) -> dict[str, object]:
        return {r.harness: r for r in _harness.run_harness_suites(self.root, timeout=120)}

    def test_fr_20_no_op_without_harness_dirs(self) -> None:
        self.assertEqual(_harness.run_harness_suites(self.root), [])
        (self.root / "harnesses").mkdir()
        self.assertEqual(_harness.run_harness_suites(self.root), [])

    def test_fr_20_passing_and_failing_suites(self) -> None:
        self.harness("antigravity", {"test_ok.py": PASSING})
        self.harness("claude-code", {"test_bad.py": FAILING})
        res = self.results()
        self.assertTrue(res["antigravity"].ok)
        self.assertEqual(res["antigravity"].returncode, 0)
        self.assertFalse(res["claude-code"].ok)
        self.assertIn("test_bad", res["claude-code"].output)

    def test_fr_20_child_argv_shape(self) -> None:
        self.harness("antigravity", {"test_ok.py": PASSING})
        argv = self.results()["antigravity"].argv
        self.assertEqual(
            list(argv),
            [sys.executable, "-m", "unittest", "discover", "-s", "harnesses/antigravity/tests", "-t", "harnesses/antigravity/tests", "-v"],
        )

    def test_br_13_patching_suite_cannot_affect_parent(self) -> None:
        original = unittest.TestCase.assertTrue
        self.harness("antigravity", {"test_patch.py": PATCHING})
        self.results()
        self.assertIs(unittest.TestCase.assertTrue, original)
        with self.assertRaises(AssertionError):
            self.assertTrue(False)

    def test_l_a_harness_with_code_but_no_tests_fails(self) -> None:
        self.harness("claude-code", None)
        res = self.results()
        self.assertFalse(res["claude-code"].ok)
        self.assertIn("tests/", res["claude-code"].output)

    def test_l_a_zero_tests_exit_5_fails(self) -> None:
        self.harness("antigravity", {"helper.py": "X = 1\n"})
        res = self.results()["antigravity"]
        self.assertEqual(res.returncode, 5)
        self.assertFalse(res.ok)

    def test_fr_20_dir_without_python_code_is_not_a_suite_yet(self) -> None:
        # Wave-1 data only (e.g. install-golden.json): no adapter code yet, nothing to run.
        hdir = self.harness("antigravity", None, adapter=False)
        (hdir / "install-golden.json").write_text("{}", encoding="utf-8")
        self.assertEqual(_harness.run_harness_suites(self.root), [])

    def test_fr_20_timeout_is_a_failure(self) -> None:
        self.harness("antigravity", {"test_slow.py": "import time, unittest\nclass T(unittest.TestCase):\n    def test_s(self):\n        time.sleep(30)\n"})
        res = _harness.run_harness_suites(self.root, timeout=1)[0]
        self.assertFalse(res.ok)
        self.assertIn("timed out", res.output)

    @unittest.skipUnless(os.name == "posix", "process groups are POSIX-only")
    def test_br_13_timeout_kills_the_whole_process_group(self) -> None:
        # Security 6: a grandchild of the suite process must not outlive the timeout.
        pidfile = self.root / "grandchild.pid"
        body = (
            "import pathlib, subprocess, sys, time, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_s(self):\n"
            "        gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],\n"
            "                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            f"        pathlib.Path({str(pidfile)!r}).write_text(str(gc.pid))\n"
            "        time.sleep(30)\n"
        )
        self.harness("antigravity", {"test_slow.py": body})
        res = _harness.run_harness_suites(self.root, timeout=3)[0]
        self.assertFalse(res.ok)
        self.assertIn("timed out", res.output)
        pid = int(pidfile.read_text(encoding="utf-8"))
        self.addCleanup(_kill_quietly, pid)
        # The grandchild holds no pipe, so only a process-group kill ends it before its 60 s sleep.
        self.assertTrue(_wait_dead(pid), f"grandchild {pid} survived the suite timeout")


if __name__ == "__main__":
    unittest.main()
