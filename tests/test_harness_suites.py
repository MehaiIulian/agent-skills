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
import subprocess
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


def suite_summary(results: list) -> tuple[list[str], list[str]]:
    """(registered harnesses whose suite did not run, one `<harness>: <Ran ...> | <OK/FAILED ...>` line each).

    U4 verifier r3 N-1: the set of suites run must equal `_harness.HARNESSES`, and each child's
    unittest summary (test count, skip count) is surfaced instead of only its exit status.
    """
    ran = [r.harness for r in results]
    missing = [name for name in _harness.HARNESSES if name not in ran]
    lines = []
    for result in results:
        out = result.output.splitlines()
        counts = [ln.strip() for ln in out if ln.startswith("Ran ")]
        verdict = [ln.strip() for ln in out if ln.startswith(("OK", "FAILED"))]
        lines.append(f"{result.harness}: {(counts or ['no summary'])[-1]} | {(verdict or ['no verdict'])[-1]}")
    return missing, lines


class RepoHarnessSuites(unittest.TestCase):
    """Covers: FR-20 (the repo's own harness suites, out of process)."""

    def test_fr_20_every_harness_suite_passes_in_a_child_process(self) -> None:
        results = _harness.run_harness_suites(REPO_ROOT)
        missing, lines = suite_summary(results)
        print("\n[harness suites] " + "; ".join(lines), file=sys.stderr)
        self.assertEqual(missing, [], "every registered harness must run its own suite (N-1)")
        self.assertEqual(len(results), len(_harness.HARNESSES))
        for result in results:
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
    """Covers: FR-20, BR-13 (d), advisory L-a, security M-1/L-1."""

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

    def test_n_1_missing_harness_dir_is_reported_and_summary_surfaced(self) -> None:
        self.harness("antigravity", {"test_ok.py": PASSING})
        results = _harness.run_harness_suites(self.root, timeout=120)
        missing, lines = suite_summary(results)
        self.assertEqual(missing, [n for n in _harness.HARNESSES if n != "antigravity"])
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"^antigravity: Ran 1 test in [0-9.]+s \| OK$")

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


    @unittest.skipUnless(os.name == "posix", "process groups are POSIX-only")
    def test_l_1_descendant_holding_the_pipe_cannot_stall_the_runner(self) -> None:
        # Security L-1: a descendant in its own session keeps stdout open after the group kill.
        pidfile = self.root / "holder.pid"
        body = (
            "import pathlib, subprocess, sys, time, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_s(self):\n"
            "        h = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)\n"
            f"        pathlib.Path({str(pidfile)!r}).write_text(str(h.pid))\n"
            "        print('PARTIAL-MARK', flush=True)\n"
            "        time.sleep(30)\n"
        )
        self.harness("antigravity", {"test_hold.py": body})
        started = time.monotonic()
        res = _harness.run_harness_suites(self.root, timeout=2)[0]
        elapsed = time.monotonic() - started
        if pidfile.exists():
            self.addCleanup(_kill_quietly, int(pidfile.read_text(encoding="utf-8")))
        self.assertLess(elapsed, 2 + 10)
        self.assertFalse(res.ok)
        self.assertIn("timed out", res.output)
        self.assertIn("PARTIAL-MARK", res.output)  # partial output kept

    @unittest.skipUnless(os.name == "posix", "process groups and SIGINT delivery are POSIX-only")
    def test_m_1_interrupting_the_runner_kills_the_suite_tree(self) -> None:
        # Security M-1: Ctrl-C reaches only the runner (the suite has its own session); the runner
        # must kill the suite's process group before re-raising, or the suite runs on unbounded.
        pidfile = self.root / "suite.pid"
        body = (
            "import os, pathlib, subprocess, sys, time, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_s(self):\n"
            "        gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],\n"
            "                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            f"        pathlib.Path({str(pidfile) + '.tmp'!r}).write_text(f'{{os.getpid()}} {{gc.pid}}')\n"
            f"        os.replace({str(pidfile) + '.tmp'!r}, {str(pidfile)!r})\n"
            "        time.sleep(60)\n"
        )
        self.harness("antigravity", {"test_slow.py": body})
        script = (
            "import signal, sys\n"
            "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
            f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
            "import _harness\n"
            f"_harness.run_harness_suites({str(self.root)!r}, timeout=120)\n"
        )
        runner = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(_kill_quietly, runner.pid)
        deadline = time.monotonic() + 20
        while not pidfile.exists() and time.monotonic() < deadline and runner.poll() is None:
            time.sleep(0.05)
        self.assertTrue(pidfile.exists(), "fixture suite never started")
        pids = [int(p) for p in pidfile.read_text(encoding="utf-8").split()]
        for pid in pids:
            self.addCleanup(_kill_quietly, pid)
        runner.send_signal(signal.SIGINT)
        self.assertNotEqual(runner.wait(timeout=10), 0)
        for pid in pids:
            self.assertTrue(_wait_dead(pid, 5.0), f"suite process {pid} survived the interrupted runner")


if __name__ == "__main__":
    unittest.main()
