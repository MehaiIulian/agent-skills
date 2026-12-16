"""Unit U4: record and report per-project tuning in `state.py` and the `gate_guard` hook.

Covers: BR-6, BR-7, BR-8, FR-11, FR-12.
"""

from __future__ import annotations

import errno
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _tuning  # noqa: E402

TUNING = {
    "version": 1,
    "agents": {"developer": {"model": "pro"}},
    "orchestration": {"max_parallel_subagents": 2},
}
SUMMARY = _tuning.describe_tuning(TUNING)
CHANGED_STATUS = "(changed since run start; applies to next run)"
CHANGED_HOOK = "changed since this run started; applies to next run"
INIT_STATE_KEYS = {
    "version", "title", "intent", "mode", "depth", "triage_rationale", "phase", "created_at",
    "updated_at", "audit_head", "gates", "units", "handoffs", "rollbacks", "signoffs",
    "pending_rollback_review",
}


def run_state(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "state.py"), *args],
        cwd=str(REPO_ROOT), text=True, capture_output=True, check=False,
    )


def run_guard(payload: dict) -> dict:
    """Run gate_guard without an inherited CLAUDE_PROJECT_DIR so tests are deterministic."""
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "hooks" / "gate_guard.py")],
        input=json.dumps(payload), text=True, capture_output=True, check=False, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def load_gate_guard() -> ModuleType:
    """Import scripts/hooks/gate_guard.py in-process (for mocking filesystem calls)."""
    spec = importlib.util.spec_from_file_location("gate_guard_under_test", SCRIPTS_DIR / "hooks" / "gate_guard.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def session_text(out: dict) -> str:
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


class _Project(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.proj = Path(self._tmp.name) / "proj"
        self.proj.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_tuning(self, data: object | str) -> None:
        path = self.proj / ".aidlc" / "tuning.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def init(self, *extra: str) -> subprocess.CompletedProcess[str]:
        return run_state("init", "--project", str(self.proj), "--title", "T", *extra)

    def state(self) -> dict:
        return json.loads((self.proj / ".aidlc" / "state.json").read_text(encoding="utf-8"))

    def audit_init(self) -> dict:
        lines = (self.proj / ".aidlc" / "audit" / "audit.jsonl").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if json.loads(line).get("event") == "init"][-1]

    def status(self) -> subprocess.CompletedProcess[str]:
        return run_state("status", "--project", str(self.proj))

    def session(self) -> dict:
        return run_guard({"hook_event_name": "SessionStart", "cwd": str(self.proj)})


class TestInitRecordsTuning(_Project):
    def test_fr_11_br_8_init_records_tuning_snapshot_and_audit_digest(self) -> None:
        self.write_tuning(TUNING)
        p = self.init()
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        digest = _tuning.tuning_digest(TUNING)
        self.assertEqual(
            self.state()["tuning"],
            {"digest": digest, "summary": SUMMARY, "max_parallel_subagents": 2},
        )
        self.assertEqual(self.audit_init()["data"]["tuning"], digest)
        audit = run_state("audit", "--project", str(self.proj), "--verify")
        self.assertEqual(audit.returncode, 0, msg=audit.stdout + audit.stderr)

    def test_fr_11_br_1_no_tuning_keeps_state_and_audit_unchanged(self) -> None:
        p = self.init()
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertEqual(set(self.state()), INIT_STATE_KEYS)
        self.assertEqual(
            self.audit_init()["data"],
            {"title": "T", "mode": "balanced", "depth": "auto", "phase": "triage", "force": False},
        )

    def test_br_6_fr_11_invalid_tuning_fails_init_before_creating_state(self) -> None:
        self.write_tuning({"version": 1, "agents": {"nobody": {"model": "pro"}}})
        p = self.init()
        self.assertEqual(p.returncode, 1)
        self.assertIn("Error:", p.stderr)
        self.assertIn("nobody", p.stderr)
        self.assertFalse((self.proj / ".aidlc" / "state.json").exists())
        self.assertFalse((self.proj / ".aidlc" / "audit").exists())
        self.assertFalse((self.proj / ".aidlc" / "inception").exists())

    def test_br_6_deeply_nested_tuning_fails_init_without_traceback(self) -> None:
        # Covers: BR-6 (hardening: RecursionError from json.loads)
        self.write_tuning("[" * 200000)
        p = self.init()
        self.assertEqual(p.returncode, 1)
        self.assertIn("Error:", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertFalse((self.proj / ".aidlc" / "state.json").exists())
        self.assertFalse((self.proj / ".aidlc" / "audit").exists())

    def test_br_6_malformed_tuning_fails_init(self) -> None:
        self.write_tuning("{not json")
        p = self.init()
        self.assertEqual(p.returncode, 1)
        self.assertIn("not valid JSON", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertFalse((self.proj / ".aidlc" / "state.json").exists())

    def test_br_7_tuning_cap_beats_volume_cap(self) -> None:
        self.assertEqual(run_state("volume", "--project", str(self.proj), "1", "--yes").returncode, 0)
        self.write_tuning(TUNING)
        self.assertEqual(self.init().returncode, 0)
        st = self.state()
        self.assertEqual(st["volume_settings"]["max_parallel_subagents"], 1)  # volume code untouched
        self.assertEqual(st["tuning"]["max_parallel_subagents"], 2)

    def test_br_7_volume_cap_applies_when_tuning_leaves_it(self) -> None:
        self.assertEqual(run_state("volume", "--project", str(self.proj), "1", "--yes").returncode, 0)
        self.write_tuning({"version": 1, "agents": {"developer": {"model": "pro"}}})
        self.assertEqual(self.init().returncode, 0)
        self.assertEqual(self.state()["tuning"]["max_parallel_subagents"], 1)


class TestStatusReportsTuning(_Project):
    def test_fr_11_status_shows_run_tuning(self) -> None:
        self.write_tuning(TUNING)
        self.init()
        p = self.status()
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertIn(f"Tuning : {SUMMARY}\n", p.stdout)
        self.assertNotIn("changed since", p.stdout)

    def test_br_8_status_flags_tuning_edit_after_init(self) -> None:
        self.write_tuning(TUNING)
        self.init()
        self.write_tuning({**TUNING, "orchestration": {"max_parallel_subagents": 3}})
        p = self.status()
        self.assertIn(f"Tuning : {SUMMARY} {CHANGED_STATUS}", p.stdout)
        self.assertEqual(self.state()["tuning"]["summary"], SUMMARY)

    def test_br_8_status_flags_removed_and_added_tuning(self) -> None:
        self.write_tuning(TUNING)
        self.init()
        (self.proj / ".aidlc" / "tuning.json").unlink()
        self.assertIn(CHANGED_STATUS, self.status().stdout)

        other = self.proj / "other"
        other.mkdir()
        self.proj = other
        self.init()
        self.write_tuning(TUNING)
        out = self.status().stdout
        self.assertIn("Tuning : ", out)
        self.assertIn(CHANGED_STATUS, out)

    def test_br_6_status_reports_unreadable_tuning_without_traceback(self) -> None:
        self.write_tuning(TUNING)
        self.init()
        self.write_tuning("[1, 2")
        p = self.status()
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertIn("Tuning : unreadable (", p.stdout)
        self.assertNotIn("Traceback", p.stderr)

    def test_br_6_status_reports_deeply_nested_tuning_without_traceback(self) -> None:
        # Covers: BR-6 (hardening: RecursionError from json.loads)
        self.write_tuning(TUNING)
        self.init()
        self.write_tuning("[" * 200000)
        p = self.status()
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertIn(f"Tuning : {SUMMARY}\nTuning : unreadable (", p.stdout)
        self.assertNotIn("Traceback", p.stderr)

    def test_br_6_status_reports_invalid_tuning_contents_after_run_summary(self) -> None:
        # Covers: BR-6, BR-8 (hardening: status validates contents like the hook)
        self.write_tuning(TUNING)
        self.init()
        self.write_tuning({"version": 1, "agents": {"nobody": {"model": "pro"}}})
        p = self.status()
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertIn(f"Tuning : {SUMMARY}\nTuning : invalid (", p.stdout)
        self.assertIn("nobody", p.stdout)
        self.assertNotIn("changed since", p.stdout)
        self.assertNotIn("unreadable", p.stdout)

    def test_br_6_status_reports_invalid_tuning_on_untuned_run(self) -> None:
        # Covers: BR-6
        self.init()
        self.write_tuning({"version": 1, "agents": {"nobody": {}}})
        out = self.status().stdout
        tuning_lines = [line for line in out.splitlines() if line.startswith("Tuning")]
        self.assertEqual(len(tuning_lines), 1, msg=out)
        self.assertTrue(tuning_lines[0].startswith("Tuning : invalid ("), msg=out)
        self.assertIn("nobody", tuning_lines[0])

    def test_br_1_status_without_tuning_has_no_tuning_line(self) -> None:
        self.init()
        self.assertNotIn("Tuning", self.status().stdout)


class TestHookReportsTuning(_Project):
    def test_fr_12_no_state_session_start_includes_tuning(self) -> None:
        self.write_tuning(TUNING)
        self.assertEqual(session_text(self.session()), f"[{SUMMARY}]")

    def test_fr_12_no_state_with_volume_appends_tuning_after_volume(self) -> None:
        run_state("volume", "--project", str(self.proj), "2", "--yes")
        untuned = session_text(self.session())
        self.write_tuning(TUNING)
        self.assertEqual(session_text(self.session()), f"{untuned} [{SUMMARY}]")

    def test_fr_12_active_run_includes_tuning(self) -> None:
        self.write_tuning(TUNING)
        self.init()
        text = session_text(self.session())
        self.assertIn("[AI-DLC Active Session]", text)
        self.assertIn(f"[{SUMMARY}]", text)
        self.assertNotIn(CHANGED_HOOK, text)

    def test_br_8_fr_12_active_run_flags_changed_tuning(self) -> None:
        self.write_tuning(TUNING)
        self.init()
        self.write_tuning({**TUNING, "orchestration": {"max_parallel_subagents": 3}})
        self.assertIn(CHANGED_HOOK, session_text(self.session()))
        (self.proj / ".aidlc" / "tuning.json").unlink()
        self.assertIn(CHANGED_HOOK, session_text(self.session()))

    def test_br_8_fr_12_active_untuned_run_flags_added_tuning(self) -> None:
        self.init()
        self.write_tuning(TUNING)
        text = session_text(self.session())
        self.assertIn(SUMMARY, text)
        self.assertIn(CHANGED_HOOK, text)

    def test_fr_12_completed_run_includes_tuning(self) -> None:
        self.init()
        st = self.state()
        st["phase"] = "completed"
        (self.proj / ".aidlc" / "state.json").write_text(json.dumps(st), encoding="utf-8")
        self.assertEqual(self.session(), {})
        self.write_tuning(TUNING)
        self.assertEqual(session_text(self.session()), f"[{SUMMARY}]")

    def test_br_6_hook_reports_unreadable_or_invalid_tuning_and_never_blocks(self) -> None:
        self.write_tuning("{oops")
        text = session_text(self.session())
        self.assertTrue(text.startswith("[Project tuning unreadable: "), msg=text)
        self.write_tuning({"version": 1, "agents": {"nobody": {}}})
        self.assertIn("[Project tuning unreadable: ", session_text(self.session()))
        forced = self.init("--force")  # init refuses invalid tuning; the hook still works with state absent
        self.assertEqual(forced.returncode, 1, msg=forced.stdout + forced.stderr)
        self.assertFalse((self.proj / ".aidlc" / "state.json").exists())
        self.assertIn("[Project tuning unreadable: ", session_text(self.session()))

    def test_br_6_hook_tuning_line_survives_stat_errors(self) -> None:
        # Covers: BR-6, FR-12 (hardening: .exists()/.is_symlink() OSError never drops the summary)
        guard = load_gate_guard()
        self.write_tuning("{oops")
        with mock.patch.object(Path, "exists", side_effect=PermissionError("denied")), \
                mock.patch.object(Path, "is_symlink", side_effect=PermissionError("denied")):
            text = guard._tuning_line(self.proj)
        self.assertTrue(text.startswith("[Project tuning unreadable: "), msg=text)

    def test_br_6_fr_12_hook_reports_uncheckable_tuning_path_mocked_lstat(self) -> None:
        # Covers: BR-6, FR-12 (LOW-1: an lstat PermissionError on tuning.json is reported, not '')
        guard = load_gate_guard()
        self.write_tuning(TUNING)
        target = self.proj / ".aidlc" / "tuning.json"
        real_lstat, real_stat = os.lstat, os.stat

        def deny(real):
            def fake(path, *args, **kwargs):
                if Path(path) == target:
                    raise PermissionError(13, "Permission denied", str(path))
                return real(path, *args, **kwargs)
            return fake

        with mock.patch("os.lstat", side_effect=deny(real_lstat)), \
                mock.patch("os.stat", side_effect=deny(real_stat)), \
                mock.patch("builtins.open", side_effect=PermissionError(13, "Permission denied")):
            text = guard._tuning_line(self.proj)
        self.assertTrue(text.startswith("[Project tuning unreadable: "), msg=text)

    def test_br_6_fr_12_hook_reports_untraversable_aidlc_dir(self) -> None:
        # Covers: BR-6, FR-12 (LOW-1: chmod 000 .aidlc is reported, never raises, never blocks)
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores directory permissions")
        self.write_tuning(TUNING)
        aidlc = self.proj / ".aidlc"
        aidlc.chmod(0)
        try:
            text = load_gate_guard()._tuning_line(self.proj)
            self.assertTrue(text.startswith("[Project tuning unreadable: "), msg=text)
            self.assertIn("[Project tuning unreadable: ", session_text(self.session()))
        finally:
            aidlc.chmod(0o755)

    def test_br_6_fr_12_session_start_survives_untraversable_aidlc_py312_semantics(self) -> None:
        # Covers: BR-6, FR-12 (Python <= 3.12 Path.is_file/exists re-raise EACCES; 3.14 returns
        # False). An untraversable .aidlc must read as "no state / no marker", not abort SessionStart.
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores directory permissions")
        ignored = {errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP}

        def is_file_312(path: Path) -> bool:
            try:
                return stat.S_ISREG(path.stat().st_mode)
            except OSError as exc:
                if exc.errno not in ignored:
                    raise
                return False

        def exists_312(path: Path, *, follow_symlinks: bool = True) -> bool:
            try:
                path.stat(follow_symlinks=follow_symlinks)
            except OSError as exc:
                if exc.errno not in ignored:
                    raise
                return False
            return True

        guard = load_gate_guard()
        self.write_tuning(TUNING)
        aidlc = self.proj / ".aidlc"
        aidlc.chmod(0)
        payload = {"hook_event_name": "SessionStart", "cwd": str(self.proj)}
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        try:
            with mock.patch.object(Path, "is_file", is_file_312), \
                    mock.patch.object(Path, "exists", exists_312), \
                    mock.patch.dict(os.environ, env, clear=True):
                text = session_text(guard.handle_payload(payload))
        finally:
            aidlc.chmod(0o755)
        self.assertIn("[Project tuning unreadable: ", text)

    def test_br_1_untuned_hook_line_stays_empty_after_lstat_check(self) -> None:
        # Covers: BR-1, FR-12 (LOW-1 fix keeps untuned projects silent)
        guard = load_gate_guard()
        self.assertEqual(guard._tuning_line(self.proj), "")
        (self.proj / ".aidlc").mkdir()
        self.assertEqual(guard._tuning_line(self.proj), "")

    def test_br_1_untuned_hook_output_matches_today(self) -> None:
        self.assertEqual(self.session(), {})
        self.init()
        expected = (
            "[AI-DLC Active Session] Title: T | Phase: triage | Mode: balanced | Depth: auto | "
            "Active units: none. Read .aidlc/state.json before making changes."
        )
        self.assertEqual(session_text(self.session()), expected)

    def test_fr_12_pre_tool_use_unchanged_by_tuning(self) -> None:
        self.init("--depth", "standard")  # phase inception: edits outside .aidlc/ are asked
        payload = {
            "hook_event_name": "PreToolUse", "cwd": str(self.proj), "tool_name": "Edit",
            "tool_input": {"file_path": str(self.proj / "a.py")},
        }
        untuned = run_guard(payload)
        self.write_tuning(TUNING)
        self.assertEqual(run_guard(payload), untuned)
        self.assertNotIn("tuning", json.dumps(untuned).lower())

    def test_fr_12_pre_tool_use_without_state_stays_silent(self) -> None:
        run_state("volume", "--project", str(self.proj), "2", "--yes")
        self.write_tuning(TUNING)
        self.assertEqual(run_guard({
            "hook_event_name": "PreToolUse", "cwd": str(self.proj), "tool_name": "Edit",
            "tool_input": {"file_path": str(self.proj / "a.py")},
        }), {})


class TestHookMultiRootSessionStart(unittest.TestCase):
    """Antigravity multi-root (`workspacePaths`) SessionStart: volume and tuning name one root."""

    TUNING_A = {"version": 1, "agents": {"developer": {"model": "pro"}}}
    TUNING_B = {"version": 1, "agents": {"verifier": {"model": "pro"}}}

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.a = base / "a"
        self.b = base / "b"
        for root, tuning in ((self.a, self.TUNING_A), (self.b, self.TUNING_B)):
            root.mkdir()
            p = run_state("volume", "--project", str(root), "2", "--yes")
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            (root / ".aidlc" / "tuning.json").write_text(json.dumps(tuning), encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def message(self) -> str:
        out = run_guard({"hookEventName": "SessionStart", "workspacePaths": [str(self.a), str(self.b)]})
        steps = out.get("injectSteps", [])
        self.assertEqual(len(steps), 1, msg=out)
        return steps[0]["systemMessage"]["systemMessage"]

    def test_fr_12_multi_root_no_state_names_root_and_reports_its_tuning(self) -> None:
        text = self.message()
        self.assertIn(f"for {self.a}", text)
        self.assertNotIn(str(self.b), text)
        self.assertIn("[Project tuning:", text)
        self.assertIn(f"[{_tuning.describe_tuning(self.TUNING_A)}]", text)
        self.assertNotIn(_tuning.describe_tuning(self.TUNING_B), text)

    def test_fr_12_multi_root_completed_run_names_root_and_reports_its_tuning(self) -> None:
        p = run_state("init", "--project", str(self.b), "--title", "Done")
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        state_file = self.b / ".aidlc" / "state.json"
        st = json.loads(state_file.read_text(encoding="utf-8"))
        st["phase"] = "completed"
        state_file.write_text(json.dumps(st), encoding="utf-8")

        text = self.message()
        # The completed run lives in b, so volume and tuning both describe b (not the first root).
        self.assertIn(f"for {self.b}", text)
        self.assertNotIn(f"for {self.a}", text)
        self.assertIn("[Project tuning:", text)
        self.assertIn(f"[{_tuning.describe_tuning(self.TUNING_B)}]", text)
        self.assertNotIn(_tuning.describe_tuning(self.TUNING_A), text)


if __name__ == "__main__":
    unittest.main()
