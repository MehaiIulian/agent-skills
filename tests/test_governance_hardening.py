#!/usr/bin/env python3
"""Tests for interactive approvals, hash-chained audit trail, requirements-to-tests
traceability, skill behavioral evals, and parallel writer locking for state.json.
"""

from __future__ import annotations

import io
import json
import os
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
TESTS_DIR = Path(__file__).resolve().parent
for p in (SCRIPTS_DIR, TESTS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import state as aidlc_state  # noqa: E402
from _audit import verify_chain  # noqa: E402
from _signoff import TTY  # noqa: E402
from _statelock import StateLockTimeout, state_lock  # noqa: E402
from _signoff_helper import record_test_signoff  # noqa: E402


def run_script(
    script_rel: str, *args: str, stdin_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / script_rel), *args],
        cwd=str(REPO_ROOT),
        input=stdin_text,
        text=True,
        capture_output=True,
        check=False,
    )


def _rid(kind: str, n: int) -> str:
    """Build a requirement ID at runtime.

    `state.py trace` scans this repo's own tests for requirement IDs, so fixture
    IDs written as literals here would be counted as coverage (or as orphans) for
    the repo's real requirements. Building them at runtime keeps them invisible.
    """
    return f"{kind}-{n}"


def _rid_test_name(rid: str) -> str:
    """Normalize a requirement ID into a test-name fragment (e.g. kind_n)."""
    return rid.lower().replace("-", "_")


BR1, FR1, FR2, NFR1, FR99 = _rid("BR", 1), _rid("FR", 1), _rid("FR", 2), _rid("NFR", 1), _rid("FR", 99)


def init_standard_project(proj: Path, mode: str = "balanced") -> None:
    p1 = run_script(
        "scripts/state.py",
        "init",
        "--project",
        str(proj),
        "--title",
        "Hardening Demo",
        "--intent",
        "Verify governance hardening",
        "--mode",
        mode,
    )
    assert p1.returncode == 0, p1.stderr
    p2 = run_script(
        "scripts/state.py",
        "triage",
        "--project",
        str(proj),
        "--depth",
        "standard",
        "--rationale",
        "Multi-file feature",
    )
    assert p2.returncode == 0, p2.stderr


class TestInteractiveApprovalsAndAuditTrail(unittest.TestCase):
    def test_human_advance_blocked_without_signoff_and_piped_stdin_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "app"
            proj.mkdir()
            init_standard_project(proj, mode="balanced")

            # Direct advance --approved-by human must be blocked without a sign-off
            p_block = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "human",
            )
            self.assertNotEqual(p_block.returncode, 0)
            self.assertIn("interactive human sign-off required", p_block.stderr)

            # Attempting to pipe answers into `state.py signoff` without a controlling TTY must fail
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts/state.py"),
                    "signoff",
                    "--project",
                    str(proj),
                    "--gate",
                    "inception_to_construction",
                ],
                input="alice\napprove\nlooks good\nABCDEF\n",
                text=True,
                capture_output=True,
                start_new_session=True,  # detach from controlling TTY
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("interactive terminal", proc.stderr)

    @unittest.skipIf(os.name == "nt", "PTY test requires POSIX")
    def test_real_pty_signoff_unlocks_gate_and_records_audit_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "pty-app"
            proj.mkdir()
            init_standard_project(proj, mode="balanced")

            import fcntl
            import termios

            master_fd, slave_fd = pty.openpty()

            def _attach_ctty() -> None:
                os.setsid()
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)

            try:
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        str(REPO_ROOT / "scripts/state.py"),
                        "signoff",
                        "--project",
                        str(proj),
                        "--gate",
                        "inception_to_construction",
                        "--approver",
                        "mihai",
                    ],
                    stdin=slave_fd,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    preexec_fn=_attach_ctty,
                )
            finally:
                os.close(slave_fd)

            buf = ""
            sent_stage = 0
            deadline = time.monotonic() + 10.0
            try:
                while time.monotonic() < deadline:
                    rlist, _, _ = select.select([master_fd], [], [], 0.2)
                    if rlist:
                        try:
                            chunk = os.read(master_fd, 4096).decode("utf-8", "replace")
                        except OSError:
                            break
                        if not chunk:
                            break
                        buf += chunk
                        if sent_stage == 0 and "Approver name" in buf:
                            os.write(master_fd, b"mihai\n")
                            sent_stage = 1
                        elif sent_stage == 1 and "Decision (approve/reject):" in buf:
                            os.write(master_fd, b"approve\n")
                            sent_stage = 2
                        elif sent_stage == 2 and "Rationale (required):" in buf:
                            os.write(master_fd, b"Reviewed inception design\n")
                            sent_stage = 3
                        elif sent_stage == 3 and "Challenge code:" in buf and "Type the challenge code" in buf:
                            for line in buf.splitlines():
                                if "Challenge code:" in line:
                                    code = line.split("Challenge code:", 1)[1].strip()
                                    os.write(master_fd, f"{code}\n".encode("ascii"))
                                    sent_stage = 4
                                    break
                    if proc.poll() is not None:
                        break
                proc.wait(timeout=5)
            finally:
                os.close(master_fd)

            self.assertEqual(proc.returncode, 0, msg=buf)
            self.assertIn("Recorded sign-off S001", buf)

            # Now advance must succeed and consume the sign-off
            p_adv = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "human",
                "--notes",
                "PTY approved",
            )
            self.assertEqual(p_adv.returncode, 0, msg=p_adv.stderr)

            state = json.loads((proj / ".aidlc" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["phase"], "construction")
            self.assertEqual(state["gates"]["inception_to_construction"]["signoff_id"], "S001")
            self.assertEqual(state["gates"]["inception_to_construction"]["approver"], "mihai")
            self.assertTrue(state["signoffs"][0]["consumed"])
            self.assertTrue((proj / ".aidlc" / "approvals" / "S001-inception_to_construction.json").is_file())

            # Audit verification passes
            p_aud = run_script("scripts/state.py", "audit", "--project", str(proj), "--verify")
            self.assertEqual(p_aud.returncode, 0, msg=p_aud.stderr)

    def test_state_change_after_signoff_and_audit_tampering_are_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "tamper-app"
            proj.mkdir()
            init_standard_project(proj, mode="balanced")

            # Rejection sign-off blocks advance
            record_test_signoff(proj, "inception_to_construction", decision="reject", rationale="Missing NFRs")
            p_rej = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "human",
            )
            self.assertNotEqual(p_rej.returncode, 0)
            self.assertIn("rejected", p_rej.stderr)

            # Valid sign-off, then mutate state (register a unit) -> digest mismatch invalidates sign-off
            record_test_signoff(proj, "inception_to_construction", decision="approve", rationale="Looks good")
            p_reg = run_script(
                "scripts/state.py",
                "register-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--title",
                "Sneaky change",
                "--owner",
                "developer",
                "--files",
                "src/a.py",
            )
            self.assertEqual(p_reg.returncode, 0, msg=p_reg.stderr)
            p_stale = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "human",
            )
            self.assertNotEqual(p_stale.returncode, 0)
            self.assertIn("state changed after approval", p_stale.stderr)

            # Fresh sign-off matches new state
            record_test_signoff(proj, "inception_to_construction", decision="approve", rationale="Re-reviewed")

            # Tamper with audit.jsonl -> audit --verify fails AND advance blocks AND gate_guard warns
            audit_file = proj / ".aidlc" / "audit" / "audit.jsonl"
            lines = audit_file.read_text(encoding="utf-8").splitlines()
            tampered = json.loads(lines[0])
            tampered["data"]["title"] = "Tampered Title"
            lines[0] = json.dumps(tampered, sort_keys=True, separators=(",", ":"))
            audit_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

            p_ver = run_script("scripts/state.py", "audit", "--project", str(proj), "--verify")
            self.assertNotEqual(p_ver.returncode, 0)
            self.assertIn("hash mismatch", p_ver.stderr)

            p_adv_tamper = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "human",
            )
            self.assertNotEqual(p_adv_tamper.returncode, 0)
            self.assertIn("audit trail integrity check failed", p_adv_tamper.stderr)

            # gate_guard SessionStart surfaces AUDIT INTEGRITY WARNING
            hook_in = json.dumps({"hookEventName": "SessionStart", "cwd": str(proj)})
            p_hook = run_script("scripts/hooks/gate_guard.py", stdin_text=hook_in)
            self.assertEqual(p_hook.returncode, 0)
            self.assertIn("AUDIT INTEGRITY WARNING", p_hook.stdout)

    @unittest.skipIf(not shutil.which("ssh-keygen"), "ssh-keygen not installed")
    def test_ssh_signed_signoff_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = tmp_path / "ssh-app"
            proj.mkdir()
            init_standard_project(proj, mode="balanced")

            key_path = tmp_path / "id_ed25519"
            gen = subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(gen.returncode, 0, msg=gen.stderr)
            pub_key = (tmp_path / "id_ed25519.pub").read_text(encoding="utf-8").strip()
            allowed_signers = tmp_path / "allowed_signers"
            allowed_signers.write_text(f"alice {pub_key}\n", encoding="utf-8")

            # Enable SSH signing in a trusted copy of plugin config/config.json (never via state.json)
            plugin_copy = tmp_path / "plugin"
            shutil.copytree(REPO_ROOT / "scripts", plugin_copy / "scripts")
            (plugin_copy / "config").mkdir()
            cfg_data = json.loads((REPO_ROOT / "config" / "config.json").read_text(encoding="utf-8"))
            cfg_data["governance"]["approvals"] = {
                "require_signoff": True,
                "signing": "ssh",
                "ssh_allowed_signers": str(allowed_signers),
                "ssh_namespace": "aidlc-signoff",
            }
            (plugin_copy / "config" / "config.json").write_text(
                json.dumps(cfg_data, indent=2) + "\n", encoding="utf-8"
            )

            reader = io.StringIO("alice\napprove\nSSH signed approval\nKEY123\n")
            with mock.patch.object(aidlc_state, "PLUGIN_ROOT", plugin_copy):
                rc, rec = aidlc_state.run_signoff(
                    proj,
                    gate="inception_to_construction",
                    approver="alice",
                    ssh_key=str(key_path),
                    tty=TTY(reader=reader, writer=io.StringIO()),
                    challenge_factory=lambda: "KEY123",
                )
            self.assertEqual(rc, 0)
            assert rec is not None
            self.assertIn("BEGIN SSH SIGNATURE", rec["signature"])

            p_adv = subprocess.run(
                [
                    sys.executable,
                    str(plugin_copy / "scripts" / "state.py"),
                    "advance",
                    "--project",
                    str(proj),
                    "--to",
                    "construction",
                    "--approved-by",
                    "human",
                ],
                cwd=str(REPO_ROOT),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(p_adv.returncode, 0, msg=p_adv.stderr)


class TestRequirementsToTestsTraceability(unittest.TestCase):
    def test_trace_matrix_and_construction_gate_enforcement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "trace-app"
            proj.mkdir()
            init_standard_project(proj, mode="balanced")

            # Write requirements.md with BR1, FR1, FR2, NFR1
            req_md = proj / ".aidlc" / "inception" / "requirements.md"
            req_md.write_text(
                "# Requirements\n\n"
                "## 1. Business Rules\n\n"
                "| ID | Status | Business Rule | Enforcement |\n"
                "| :--- | :--- | :--- | :--- |\n"
                f"| {BR1} | New | Prices must be non-negative | Reject negative values |\n\n"
                "## 2. Functional Requirements\n\n"
                "| ID | Requirement | Linked Business Rules | Priority | Acceptance Criteria |\n"
                "| :--- | :--- | :--- | :--- | :--- |\n"
                f"| {FR1} | Compute cart total | {BR1} | Must | Given items When summed Then total returned |\n"
                f"| {FR2} | Apply coupon | {BR1} | Should | Given coupon When applied Then discount subtracted |\n\n"
                "## 3. Non-Functional Requirements\n\n"
                "| ID | Category | Requirement | Priority | Verification |\n"
                "| :--- | :--- | :--- | :--- | :--- |\n"
                f"| {NFR1} | Performance | Compute under 10ms | Must | Timing test |\n",
                encoding="utf-8",
            )

            # Register unit linked to requirements
            p_reg = run_script(
                "scripts/state.py",
                "register-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--title",
                "Pricing engine",
                "--owner",
                "developer",
                "--files",
                "src/pricing.py,tests/test_pricing.py",
                "--requirements",
                f"{BR1},{FR1},{NFR1}",
                "--tests",
                "tests/test_pricing.py",
            )
            self.assertEqual(p_reg.returncode, 0, msg=p_reg.stderr)

            # Sign off and advance to construction
            record_test_signoff(proj, "inception_to_construction")
            self.assertEqual(
                run_script(
                    "scripts/state.py", "advance", "--project", str(proj), "--to", "construction", "--approved-by", "human"
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py", "update-unit", "--project", str(proj), "--id", "U1", "--status", "approved"
                ).returncode,
                0,
            )

            # Partial tests: covers BR1 and FR1, misses NFR1, plus cites orphan FR99
            tests_dir = proj / "tests"
            tests_dir.mkdir()
            (tests_dir / "test_pricing.py").write_text(
                "def test_total():\n"
                f"    # Covers: {BR1}, {FR1}\n"
                "    assert True\n\n"
                "def test_orphan():\n"
                f"    # Covers: {FR99}\n"
                "    assert True\n",
                encoding="utf-8",
            )

            p_tr_strict = run_script("scripts/state.py", "trace", "--project", str(proj), "--strict", "--json")
            self.assertNotEqual(p_tr_strict.returncode, 0)
            rep = json.loads(p_tr_strict.stdout)
            self.assertEqual(rep["total"], 4)
            self.assertEqual(rep["covered"], 2)
            self.assertIn(NFR1, rep["must_uncovered"])
            self.assertIn(FR99, rep["orphan_test_refs"])

            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "record-handoff",
                    "--project",
                    str(proj),
                    "--from",
                    "verifier",
                    "--to",
                    "orchestrator",
                    "--phase",
                    "construction",
                    "--unit",
                    "U1",
                    "--status",
                    "APPROVED",
                    "--skills",
                    "code-review",
                    "--summary",
                    "Verifier approved U1 implementation pending traceability.",
                ).returncode,
                0,
            )

            # Construction -> Operation must be blocked by verifier due to uncovered Must NFR1
            p_block = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_block.returncode, 0)
            self.assertIn(NFR1, p_block.stderr)

            # Cover all requirements (using test function name for NFR1 and comment for FR2) and remove orphan
            (tests_dir / "test_pricing.py").write_text(
                "def test_total():\n"
                f"    # Covers: {BR1}, {FR1}, {FR2}\n"
                "    assert True\n\n"
                f"def test_{_rid_test_name(NFR1)}_latency():\n"
                "    assert True\n",
                encoding="utf-8",
            )

            p_tr_ok = run_script("scripts/state.py", "trace", "--project", str(proj), "--strict", "--write")
            self.assertEqual(p_tr_ok.returncode, 0, msg=p_tr_ok.stdout + p_tr_ok.stderr)
            matrix_md = proj / ".aidlc" / "construction" / "traceability-matrix.md"
            self.assertTrue(matrix_md.is_file())
            self.assertIn("COVERED", matrix_md.read_text(encoding="utf-8"))

            # Now verifier can advance to operation
            p_ok = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertEqual(p_ok.returncode, 0, msg=p_ok.stderr)


class TestStateJsonParallelLock(unittest.TestCase):
    def test_parallel_writers_preserve_all_updates_and_audit_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "concurrent-app"
            proj.mkdir()
            init_standard_project(proj, mode="balanced")

            # Launch 12 concurrent subprocesses registering disjoint units simultaneously
            procs: list[subprocess.Popen[str]] = []
            for i in range(1, 13):
                procs.append(
                    subprocess.Popen(
                        [
                            sys.executable,
                            str(REPO_ROOT / "scripts/state.py"),
                            "register-unit",
                            "--project",
                            str(proj),
                            "--id",
                            f"U{i:02d}",
                            "--title",
                            f"Parallel unit {i}",
                            "--owner",
                            "developer",
                            "--files",
                            f"src/mod_{i}.py",
                        ],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                )

            for proc in procs:
                out, err = proc.communicate(timeout=30)
                self.assertEqual(proc.returncode, 0, msg=f"stdout={out}\nstderr={err}")

            state = json.loads((proj / ".aidlc" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(len(state["units"]), 12)
            for i in range(1, 13):
                self.assertIn(f"U{i:02d}", state["units"])

            # Hash-chained audit log must be completely intact with 2 (init+triage) + 12 = 14 entries
            errors = verify_chain(proj / ".aidlc", expected_head=state["audit_head"])
            self.assertEqual(errors, [])
            p_aud = run_script("scripts/state.py", "audit", "--project", str(proj), "--verify")
            self.assertEqual(p_aud.returncode, 0, msg=p_aud.stderr)

    def test_lock_timeout_raises_when_held_by_another_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            aidlc_dir = Path(tmp) / ".aidlc"
            aidlc_dir.mkdir()
            with subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    (
                        f"import sys, time; sys.path.insert(0, {str(SCRIPTS_DIR)!r}); "
                        "from pathlib import Path; from _statelock import state_lock; "
                        f"ctx = state_lock(Path({str(aidlc_dir)!r}), timeout=5.0); "
                        "ctx.__enter__(); print('LOCKED', flush=True); time.sleep(5)"
                    ),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ) as holder:
                try:
                    assert holder.stdout is not None
                    line = holder.stdout.readline().strip()
                    self.assertEqual(line, "LOCKED")
                    with self.assertRaises(StateLockTimeout):
                        with state_lock(aidlc_dir, timeout=0.25):
                            pass
                finally:
                    holder.terminate()
                    holder.wait(timeout=5)


class TestSkillBehavioralEvals(unittest.TestCase):
    def test_evals_validate_and_dry_run_across_all_skills(self) -> None:
        p_val = run_script("scripts/evals.py", "validate", "--json")
        self.assertEqual(p_val.returncode, 0, msg=p_val.stdout + p_val.stderr)
        data = json.loads(p_val.stdout)
        self.assertEqual(data["skills"], 23)
        self.assertEqual(data["errors"], [])
        self.assertGreaterEqual(data["total_cases"], 96)

        p_dry = run_script("scripts/evals.py", "run", "--mode", "dry-run", "--json")
        self.assertEqual(p_dry.returncode, 0, msg=p_dry.stdout + p_dry.stderr)
        dry = json.loads(p_dry.stdout)
        self.assertEqual(dry["failed"], 0)
        self.assertEqual(dry["total"], data["total_cases"])

    def test_evals_runner_and_judge_exec_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            runner = tmp_path / "stub_runner.py"
            runner.write_text(
                "import json, sys\n"
                "from pathlib import Path\n"
                "req = json.loads(sys.stdin.read())\n"
                "if req['kind'] == 'trigger':\n"
                "    # Select the skill only when prompt mentions TDD or red-green\n"
                "    p = req['prompt'].lower()\n"
                "    sel = ['tdd-implementation'] if ('tdd' in p or 'test-first' in p or 'unit' in p or 'failing test' in p or 'red' in p) else []\n"
                "    print(json.dumps({'selected_skills': sel}))\n"
                "else:\n"
                "    ws = Path(req['workspace'])\n"
                f"    (ws / 'result.txt').write_text('Covers: {BR1}, {FR1}\\n', encoding='utf-8')\n"
                f"    print(json.dumps({{'output': 'Ran Red-Green-Refactor; Covers: {BR1}, {FR1}'}}))\n",
                encoding="utf-8",
            )
            judge = tmp_path / "stub_judge.py"
            judge.write_text(
                "import json, sys\n"
                "_ = json.loads(sys.stdin.read())\n"
                "print(json.dumps({'pass': True, 'reason': 'rubric satisfied'}))\n",
                encoding="utf-8",
            )

            # Build a tiny synthetic repo with 1 skill and 1 trigger + 1 output case covering all assertion types
            mini_repo = tmp_path / "mini"
            skill_dir = mini_repo / "skills" / "demo-skill"
            fix_dir = skill_dir / "evals" / "fixtures" / "sample"
            fix_dir.mkdir(parents=True)
            (fix_dir / "check.py").write_text("assert 1 + 1 == 2\n", encoding="utf-8")
            (skill_dir / "SKILL.md").write_text(
                "---\nname: demo-skill\ndescription: Demo skill for eval runner tests.\n---\n# Demo\n",
                encoding="utf-8",
            )
            evals_doc = {
                "skill": "demo-skill",
                "version": 1,
                "cases": [
                    {"id": "t-pos-1", "kind": "trigger", "prompt": "Use TDD for this unit", "should_trigger": False},
                    {"id": "t-pos-2", "kind": "trigger", "prompt": "Something else", "should_trigger": False},
                    {"id": "t-neg-1", "kind": "trigger", "prompt": "Unrelated 1", "should_trigger": True},
                    {"id": "t-neg-2", "kind": "trigger", "prompt": "Unrelated 2", "should_trigger": True},
                    {
                        "id": "out-1",
                        "kind": "output",
                        "prompt": "Run demo",
                        "fixtures": "fixtures/sample",
                        "assertions": [
                            {"type": "output_contains", "value": "Red-Green-Refactor"},
                            {"type": "output_not_contains", "value": "ERROR"},
                            {"type": "output_matches", "pattern": rf"{BR1},\s*{FR1}"},
                            {"type": "file_exists", "path": "result.txt"},
                            {"type": "file_contains", "path": "result.txt", "value": FR1},
                            {"type": "command_succeeds", "command": [sys.executable, "check.py"]},
                            {"type": "rubric", "criteria": "Follows Red-Green-Refactor"},
                        ],
                    },
                    {
                        "id": "out-2",
                        "kind": "output",
                        "prompt": "Run demo 2",
                        "assertions": [
                            {"type": "output_contains", "value": BR1},
                            {"type": "output_not_contains", "value": "CRASH"},
                        ],
                    },
                ],
            }
            (skill_dir / "evals" / "evals.json").write_text(json.dumps(evals_doc, indent=2), encoding="utf-8")

            p_exec = run_script(
                "scripts/evals.py",
                "--repo-root",
                str(mini_repo),
                "run",
                "--kind",
                "output",
                "--runner-cmd",
                f"{sys.executable} {runner}",
                "--judge-cmd",
                f"{sys.executable} {judge}",
                "--json",
            )
            self.assertEqual(p_exec.returncode, 0, msg=p_exec.stdout + p_exec.stderr)
            report = json.loads(p_exec.stdout)
            self.assertEqual(report["passed"], 2)
            self.assertEqual(report["failed"], 0)
            out1 = next(r for r in report["results"] if r["id"] == "out-1")
            self.assertTrue(all(a["status"] == "pass" for a in out1["assertions"]))


class TestGovernanceHardeningRegressions(unittest.TestCase):
    def test_state_approvals_override_cannot_disable_signoff_or_ack_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "override-app"
            proj.mkdir()
            init_standard_project(proj, mode="balanced")

            st_path = proj / ".aidlc" / "state.json"
            st = json.loads(st_path.read_text(encoding="utf-8"))
            st["approvals"] = {"require_signoff": False, "signing": "none"}
            st_path.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")

            p_adv = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "human",
            )
            self.assertNotEqual(p_adv.returncode, 0)
            self.assertIn("interactive human sign-off required", p_adv.stderr)

            record_test_signoff(proj, "inception_to_construction")
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "advance",
                    "--project",
                    str(proj),
                    "--to",
                    "construction",
                    "--approved-by",
                    "human",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "rollback",
                    "--project",
                    str(proj),
                    "--to",
                    "inception",
                    "--reason",
                    "Trigger rollback review check",
                ).returncode,
                0,
            )

            st2 = json.loads(st_path.read_text(encoding="utf-8"))
            st2["approvals"] = {"require_signoff": False}
            st_path.write_text(json.dumps(st2, indent=2) + "\n", encoding="utf-8")

            p_ack = run_script(
                "scripts/state.py",
                "ack-rollback",
                "--project",
                str(proj),
                "--approved-by",
                "human",
                "--decision",
                "Proceed",
            )
            self.assertNotEqual(p_ack.returncode, 0)
            self.assertIn("interactive human sign-off required", p_ack.stderr)

    def test_missing_or_blank_audit_head_caught_by_advance_ack_and_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "audit-head-app"
            proj.mkdir()
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "init",
                    "--project",
                    str(proj),
                    "--title",
                    "Audit Head Check",
                    "--mode",
                    "autonomous",
                    "--depth",
                    "fast-track",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "register-unit",
                    "--project",
                    str(proj),
                    "--id",
                    "U1",
                    "--title",
                    "Unit",
                    "--owner",
                    "developer",
                    "--files",
                    "src/a.py",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "update-unit",
                    "--project",
                    str(proj),
                    "--id",
                    "U1",
                    "--status",
                    "approved",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "record-handoff",
                    "--project",
                    str(proj),
                    "--from",
                    "verifier",
                    "--to",
                    "orchestrator",
                    "--phase",
                    "construction",
                    "--unit",
                    "U1",
                    "--status",
                    "APPROVED",
                    "--skills",
                    "code-review",
                    "--summary",
                    "Approved.",
                ).returncode,
                0,
            )

            st_path = proj / ".aidlc" / "state.json"
            original_st = json.loads(st_path.read_text(encoding="utf-8"))

            for mutated in ("", None):
                st = dict(original_st)
                if mutated is None:
                    st.pop("audit_head", None)
                else:
                    st["audit_head"] = mutated
                st_path.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")

                p_adv = run_script(
                    "scripts/state.py",
                    "advance",
                    "--project",
                    str(proj),
                    "--to",
                    "operation",
                    "--approved-by",
                    "verifier",
                )
                self.assertNotEqual(p_adv.returncode, 0)
                self.assertIn("audit trail integrity check failed", p_adv.stderr)

                p_hook = run_script(
                    "scripts/hooks/gate_guard.py",
                    stdin_text=json.dumps({"hookEventName": "SessionStart", "cwd": str(proj)}),
                )
                self.assertEqual(p_hook.returncode, 0)
                self.assertIn("AUDIT INTEGRITY WARNING", p_hook.stdout)

            st_path.write_text(json.dumps(original_st, indent=2) + "\n", encoding="utf-8")
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "rollback",
                    "--project",
                    str(proj),
                    "--to",
                    "inception",
                    "--reason",
                    "Rollback for ack audit check",
                ).returncode,
                0,
            )
            rb_st = json.loads(st_path.read_text(encoding="utf-8"))
            rb_st["audit_head"] = ""
            st_path.write_text(json.dumps(rb_st, indent=2) + "\n", encoding="utf-8")
            p_ack = run_script(
                "scripts/state.py",
                "ack-rollback",
                "--project",
                str(proj),
                "--approved-by",
                "human",
                "--decision",
                "Resume",
            )
            self.assertNotEqual(p_ack.returncode, 0)
            self.assertIn("audit trail integrity check failed", p_ack.stderr)

    def test_triage_blocked_outside_triage_phase_and_during_rollback_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "triage-lock-app"
            proj.mkdir()
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "init",
                    "--project",
                    str(proj),
                    "--title",
                    "Triage Lock",
                    "--mode",
                    "balanced",
                    "--depth",
                    "standard",
                ).returncode,
                0,
            )
            # In inception, triage cannot re-run or fast-track bypass the human gate
            p_inc = run_script(
                "scripts/state.py",
                "triage",
                "--project",
                str(proj),
                "--depth",
                "fast-track",
                "--rationale",
                "Attempt bypass",
            )
            self.assertNotEqual(p_inc.returncode, 0)
            self.assertIn("only allowed in phase 'triage'", p_inc.stderr)
            st = json.loads((proj / ".aidlc" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(st["phase"], "inception")
            self.assertEqual(st["gates"]["inception_to_construction"]["status"], "pending")

            # Advance to construction, rollback to inception, and confirm triage rejects on rollback lock
            record_test_signoff(proj, "inception_to_construction")
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "advance",
                    "--project",
                    str(proj),
                    "--to",
                    "construction",
                    "--approved-by",
                    "human",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "triage",
                    "--project",
                    str(proj),
                    "--depth",
                    "standard",
                    "--rationale",
                    "Disallowed in construction",
                ).returncode,
                1,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "rollback",
                    "--project",
                    str(proj),
                    "--to",
                    "inception",
                    "--reason",
                    "Trigger lock",
                ).returncode,
                0,
            )
            p_rb = run_script(
                "scripts/state.py",
                "triage",
                "--project",
                str(proj),
                "--depth",
                "fast-track",
                "--rationale",
                "Attempt during lock",
            )
            self.assertNotEqual(p_rb.returncode, 0)
            self.assertIn("unacknowledged rollback", p_rb.stderr)

    def test_construction_to_operation_requires_verifier_approved_handoff_and_resets_after_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "verifier-req-app"
            proj.mkdir()
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "init",
                    "--project",
                    str(proj),
                    "--title",
                    "Verifier Gate",
                    "--mode",
                    "balanced",
                    "--depth",
                    "fast-track",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "register-unit",
                    "--project",
                    str(proj),
                    "--id",
                    "U1",
                    "--title",
                    "Feature",
                    "--owner",
                    "developer",
                    "--files",
                    "src/feat.py",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "update-unit",
                    "--project",
                    str(proj),
                    "--id",
                    "U1",
                    "--status",
                    "approved",
                ).returncode,
                0,
            )

            # Without a verifier APPROVED handoff, verifier advance fails
            p_no_handoff = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_no_handoff.returncode, 0)
            self.assertIn("missing verifier APPROVED handoff", p_no_handoff.stderr)

            # Recording verifier APPROVED allows advance
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "record-handoff",
                    "--project",
                    str(proj),
                    "--from",
                    "verifier",
                    "--to",
                    "orchestrator",
                    "--phase",
                    "construction",
                    "--unit",
                    "U1",
                    "--status",
                    "APPROVED",
                    "--skills",
                    "code-review",
                    "--summary",
                    "Initial pass approved.",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "advance",
                    "--project",
                    str(proj),
                    "--to",
                    "operation",
                    "--approved-by",
                    "verifier",
                ).returncode,
                0,
            )

            # After rollback to construction, prior verifier approval cannot be reused
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "rollback",
                    "--project",
                    str(proj),
                    "--to",
                    "construction",
                    "--unit",
                    "U1",
                    "--reason",
                    "Regression found",
                ).returncode,
                0,
            )
            record_test_signoff(proj, "rollback_review")
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "ack-rollback",
                    "--project",
                    str(proj),
                    "--approved-by",
                    "human",
                    "--decision",
                    "Fix U1",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "update-unit",
                    "--project",
                    str(proj),
                    "--id",
                    "U1",
                    "--status",
                    "approved",
                ).returncode,
                0,
            )
            p_stale_handoff = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_stale_handoff.returncode, 0)
            self.assertIn("missing verifier APPROVED handoff", p_stale_handoff.stderr)

    def test_ssh_signoff_rejects_missing_or_absent_key_before_opening_tty(self) -> None:
        class _FailIfUsedTTY(TTY):
            def __init__(self) -> None:
                super().__init__(reader=io.StringIO(""), writer=io.StringIO())

            def ask(self, prompt: str) -> str:
                raise AssertionError(f"TTY prompt invoked before SSH key check: {prompt}")

            def say(self, text: str = "") -> None:
                raise AssertionError(f"TTY output invoked before SSH key check: {text}")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = tmp_path / "ssh-early-fail"
            proj.mkdir()
            init_standard_project(proj, mode="balanced")

            plugin_copy = tmp_path / "plugin"
            (plugin_copy / "config").mkdir(parents=True)
            cfg = json.loads((REPO_ROOT / "config" / "config.json").read_text(encoding="utf-8"))
            cfg["governance"]["approvals"]["signing"] = "ssh"
            (plugin_copy / "config" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

            with mock.patch.object(aidlc_state, "PLUGIN_ROOT", plugin_copy):
                rc1, rec1 = aidlc_state.run_signoff(
                    proj, gate="inception_to_construction", ssh_key=None, tty=_FailIfUsedTTY()
                )
                rc2, rec2 = aidlc_state.run_signoff(
                    proj,
                    gate="inception_to_construction",
                    ssh_key=str(tmp_path / "missing_key"),
                    tty=_FailIfUsedTTY(),
                )
            self.assertEqual((rc1, rec1), (1, None))
            self.assertEqual((rc2, rec2), (1, None))

    def test_init_force_archives_prior_run_and_keeps_profile_and_tuning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "reinit-app"
            proj.mkdir()
            self.assertEqual(
                run_script("scripts/state.py", "volume", "--project", str(proj), "2", "--yes").returncode,
                0,
            )
            tuning_file = proj / ".aidlc" / "tuning.json"
            tuning_file.write_text(
                json.dumps({"version": 1, "agents": {"developer": {"model": "pro"}}}),
                encoding="utf-8",
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "init",
                    "--project",
                    str(proj),
                    "--title",
                    "Run 1",
                    "--mode",
                    "balanced",
                    "--depth",
                    "standard",
                ).returncode,
                0,
            )
            req_file = proj / ".aidlc" / "inception" / "requirements.md"
            req_file.write_text("# Old Run Requirements\n", encoding="utf-8")
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "record-handoff",
                    "--project",
                    str(proj),
                    "--from",
                    "architect",
                    "--to",
                    "orchestrator",
                    "--phase",
                    "inception",
                    "--status",
                    "READY",
                    "--summary",
                    "Old run handoff",
                ).returncode,
                0,
            )

            p_reinit = run_script(
                "scripts/state.py",
                "init",
                "--force",
                "--project",
                str(proj),
                "--title",
                "Run 2",
                "--mode",
                "balanced",
                "--depth",
                "auto",
            )
            self.assertEqual(p_reinit.returncode, 0, msg=p_reinit.stderr)
            archive_dirs = list((proj / ".aidlc" / "archive").iterdir())
            self.assertEqual(len(archive_dirs), 1)
            arch = archive_dirs[0]
            self.assertTrue((arch / "state.json").is_file())
            self.assertTrue((arch / "audit" / "audit.jsonl").is_file())
            self.assertTrue((arch / "inception" / "requirements.md").is_file())
            self.assertEqual(json.loads((arch / "state.json").read_text(encoding="utf-8"))["title"], "Run 1")

            self.assertFalse((proj / ".aidlc" / "inception" / "requirements.md").exists())
            self.assertEqual(list((proj / ".aidlc" / "handoffs").iterdir()), [])
            self.assertTrue((proj / ".aidlc" / "profile.json").is_file())
            self.assertTrue(tuning_file.is_file())
            self.assertEqual(
                run_script("scripts/state.py", "audit", "--project", str(proj), "--verify").returncode,
                0,
            )

    def test_gate_guard_preinvocation_debounces_by_conversation_and_bucket(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = tmp_path / "debounce-app"
            proj.mkdir()
            init_standard_project(proj, mode="balanced")
            art_dir = tmp_path / "artifacts"

            def invoke(**extra: Any) -> dict[str, Any]:
                payload = {
                    "hookEventName": "PreInvocation",
                    "cwd": str(proj),
                    "artifactDirectoryPath": str(art_dir),
                    **extra,
                }
                proc = run_script("scripts/hooks/gate_guard.py", stdin_text=json.dumps(payload))
                self.assertEqual(proc.returncode, 0, proc.stderr)
                return json.loads(proc.stdout)

            # Without conversationId, invocationNum > 0 is suppressed
            self.assertEqual(invoke(initialNumSteps=30, invocationNum=1), {})

            # With conversationId, fires once at step 25 (bucket 1), stays silent at 26..49, fires at 50 (bucket 2)
            out1 = invoke(conversationId="conv-1", initialNumSteps=25, invocationNum=0)
            self.assertIn("CONTEXT ROTATION GUARD", out1["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertEqual(invoke(conversationId="conv-1", initialNumSteps=26, invocationNum=1), {})
            self.assertEqual(invoke(conversationId="conv-1", initialNumSteps=49, invocationNum=5), {})
            out2 = invoke(conversationId="conv-1", initialNumSteps=50, invocationNum=6)
            self.assertIn("CONTEXT ROTATION GUARD", out2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Dropping below threshold resets the recorded bucket cleanly
            self.assertEqual(invoke(conversationId="conv-1", initialNumSteps=5, invocationNum=0), {})
            out3 = invoke(conversationId="conv-1", initialNumSteps=25, invocationNum=0)
            self.assertIn("CONTEXT ROTATION GUARD", out3["injectSteps"][0]["systemMessage"]["systemMessage"])


class TestHeadlessVmMode(unittest.TestCase):
    def test_headless_init_preserves_depth_volume_and_leaves_normal_init_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # 1. Default init (--headless) -> autonomous mode, keeps auto depth/triage, records audit & state
            proj_default = tmp_path / "headless-default"
            proj_default.mkdir()
            p_def = run_script(
                "scripts/state.py",
                "init",
                "--project",
                str(proj_default),
                "--title",
                "Headless Default",
                "--intent",
                "Run in headless cloud VM",
                "--headless",
            )
            self.assertEqual(p_def.returncode, 0, p_def.stderr)
            self.assertIn("headless=true, human_gate=github_pr", p_def.stdout)
            st_def = json.loads((proj_default / ".aidlc" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(st_def["mode"], "autonomous")
            self.assertEqual(st_def["depth"], "auto")
            self.assertEqual(st_def["phase"], "triage")
            self.assertTrue(st_def["headless"])
            self.assertEqual(st_def["human_gate"], "github_pr")
            self.assertEqual(
                run_script("scripts/state.py", "audit", "--project", str(proj_default), "--verify").returncode,
                0,
            )

            # 2. Explicit standard/deep depth preserves full depth (never downgrades to fast-track)
            proj_std = tmp_path / "headless-std"
            proj_std.mkdir()
            p_std = run_script(
                "scripts/state.py",
                "init",
                "--project",
                str(proj_std),
                "--title",
                "Headless Standard",
                "--depth",
                "standard",
                "--headless",
            )
            self.assertEqual(p_std.returncode, 0, p_std.stderr)
            st_std = json.loads((proj_std / ".aidlc" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual((st_std["mode"], st_std["depth"], st_std["phase"]), ("autonomous", "standard", "inception"))

            # 3. With volume 4 (max), --headless uses autonomous gates while keeping volume depth=deep & volume metadata
            proj_vol4 = tmp_path / "headless-vol4"
            proj_vol4.mkdir()
            self.assertEqual(
                run_script("scripts/state.py", "volume", "--project", str(proj_vol4), "4", "--yes").returncode,
                0,
            )
            p_v4 = run_script(
                "scripts/state.py",
                "init",
                "--project",
                str(proj_vol4),
                "--title",
                "Headless Max",
                "--headless",
            )
            self.assertEqual(p_v4.returncode, 0, p_v4.stderr)
            st_v4 = json.loads((proj_vol4 / ".aidlc" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(st_v4["mode"], "autonomous")
            self.assertEqual(st_v4["depth"], "deep")
            self.assertEqual(st_v4["volume"], 4)
            self.assertTrue(st_v4["headless"])

            # 4. Volume 0 still blocks init --headless
            proj_vol0 = tmp_path / "headless-vol0"
            proj_vol0.mkdir()
            self.assertEqual(
                run_script("scripts/state.py", "volume", "--project", str(proj_vol0), "0", "--yes").returncode,
                0,
            )
            p_v0 = run_script(
                "scripts/state.py",
                "init",
                "--project",
                str(proj_vol0),
                "--title",
                "Blocked Off",
                "--headless",
            )
            self.assertNotEqual(p_v0.returncode, 0)
            self.assertFalse((proj_vol0 / ".aidlc" / "state.json").exists())

            # 5. Normal init without --headless leaves state keys unchanged
            proj_norm = tmp_path / "normal-app"
            proj_norm.mkdir()
            p_norm = run_script(
                "scripts/state.py",
                "init",
                "--project",
                str(proj_norm),
                "--title",
                "Normal",
            )
            self.assertEqual(p_norm.returncode, 0, p_norm.stderr)
            st_norm = json.loads((proj_norm / ".aidlc" / "state.json").read_text(encoding="utf-8"))
            self.assertNotIn("headless", st_norm)
            self.assertNotIn("human_gate", st_norm)

    def test_headless_rejects_non_autonomous_mode_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for bad_mode in ("balanced", "strict"):
                proj = tmp_path / f"bad-{bad_mode}"
                proj.mkdir()
                p = run_script(
                    "scripts/state.py",
                    "init",
                    "--project",
                    str(proj),
                    "--title",
                    "Bad",
                    "--mode",
                    bad_mode,
                    "--headless",
                )
                self.assertEqual(p.returncode, 1)
                self.assertIn("--headless cannot be combined", p.stderr)
                self.assertFalse((proj / ".aidlc" / "state.json").exists())

            proj_ok = tmp_path / "ok-auto"
            proj_ok.mkdir()
            p_ok = run_script(
                "scripts/state.py",
                "init",
                "--project",
                str(proj_ok),
                "--title",
                "Ok",
                "--mode",
                "autonomous",
                "--headless",
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stderr)

    def test_headless_still_enforces_verifier_handoff_and_rollback_tty_signoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "headless-enforce"
            proj.mkdir()
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "init",
                    "--project",
                    str(proj),
                    "--title",
                    "Headless Enforce",
                    "--depth",
                    "standard",
                    "--headless",
                ).returncode,
                0,
            )
            # Inception -> construction uses auto (no /dev/tty needed)
            p_con = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "auto",
            )
            self.assertEqual(p_con.returncode, 0, p_con.stderr)

            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "register-unit",
                    "--project",
                    str(proj),
                    "--id",
                    "U1",
                    "--title",
                    "Unit 1",
                    "--owner",
                    "developer",
                    "--files",
                    "src/a.py",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "update-unit",
                    "--project",
                    str(proj),
                    "--id",
                    "U1",
                    "--status",
                    "approved",
                ).returncode,
                0,
            )
            # construction -> operation MUST still fail until verifier records APPROVED
            p_no_ver = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_no_ver.returncode, 0)
            self.assertIn("verifier", p_no_ver.stderr.lower())

            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "record-handoff",
                    "--project",
                    str(proj),
                    "--from",
                    "verifier",
                    "--to",
                    "orchestrator",
                    "--phase",
                    "construction",
                    "--unit",
                    "U1",
                    "--status",
                    "APPROVED",
                    "--summary",
                    "Verified U1 cleanly.",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "advance",
                    "--project",
                    str(proj),
                    "--to",
                    "operation",
                    "--approved-by",
                    "verifier",
                ).returncode,
                0,
            )
            # Operation -> completed uses auto cleanly
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "advance",
                    "--project",
                    str(proj),
                    "--to",
                    "completed",
                    "--approved-by",
                    "auto",
                ).returncode,
                0,
            )

            # Rollback Safeguard lock still requires human sign-off even in headless mode
            proj_rb = Path(tmp) / "headless-rb"
            proj_rb.mkdir()
            run_script(
                "scripts/state.py",
                "init",
                "--project",
                str(proj_rb),
                "--title",
                "Headless RB",
                "--depth",
                "standard",
                "--headless",
            )
            run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj_rb),
                "--to",
                "construction",
                "--approved-by",
                "auto",
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "rollback",
                    "--project",
                    str(proj_rb),
                    "--to",
                    "inception",
                    "--reason",
                    "Design mismatch",
                ).returncode,
                0,
            )
            p_ack = run_script(
                "scripts/state.py",
                "ack-rollback",
                "--project",
                str(proj_rb),
                "--approved-by",
                "human",
                "--decision",
                "fix",
            )
            self.assertNotEqual(p_ack.returncode, 0)
            self.assertIn("rollback_review", p_ack.stderr)

            # Detached signoff reports interactive terminal + --headless hint
            p_tty = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts/state.py"),
                    "signoff",
                    "--project",
                    str(proj_rb),
                    "--gate",
                    "rollback_review",
                ],
                input="alice\napprove\nok\nABCDEF\n",
                text=True,
                capture_output=True,
                start_new_session=True,
                check=False,
            )
            self.assertNotEqual(p_tty.returncode, 0)
            self.assertIn("interactive terminal", p_tty.stderr)
            self.assertIn("--headless", p_tty.stderr)

    def test_headless_status_and_gate_guard_banners(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj_h = tmp_path / "h-proj"
            proj_n = tmp_path / "n-proj"
            proj_h.mkdir()
            proj_n.mkdir()

            self.assertEqual(
                run_script("scripts/state.py", "init", "--project", str(proj_h), "--title", "H", "--headless").returncode,
                0,
            )
            self.assertEqual(
                run_script("scripts/state.py", "init", "--project", str(proj_n), "--title", "N").returncode,
                0,
            )

            st_h = run_script("scripts/state.py", "status", "--project", str(proj_h))
            st_n = run_script("scripts/state.py", "status", "--project", str(proj_n))
            self.assertIn("Headless: yes", st_h.stdout)
            self.assertIn("github_pr", st_h.stdout)
            self.assertNotIn("Headless:", st_n.stdout)

            # Antigravity SessionStart
            ag_h = json.loads(
                run_script(
                    "scripts/hooks/gate_guard.py",
                    stdin_text=json.dumps({"hookEventName": "SessionStart", "cwd": str(proj_h)}),
                ).stdout
            )
            ag_msg = ag_h["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("[Headless VM mode:", ag_msg)
            self.assertIn("github_pr", ag_msg)

            ag_n = json.loads(
                run_script(
                    "scripts/hooks/gate_guard.py",
                    stdin_text=json.dumps({"hookEventName": "SessionStart", "cwd": str(proj_n)}),
                ).stdout
            )
            self.assertNotIn("[Headless VM mode:", ag_n["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Claude Code SessionStart
            cc_h = json.loads(
                run_script(
                    "scripts/hooks/gate_guard.py",
                    stdin_text=json.dumps({"hook_event_name": "SessionStart", "cwd": str(proj_h)}),
                ).stdout
            )
            cc_msg = cc_h["hookSpecificOutput"]["additionalContext"]
            self.assertIn("[Headless VM mode:", cc_msg)
            self.assertIn("github_pr", cc_msg)


if __name__ == "__main__":
    unittest.main()
