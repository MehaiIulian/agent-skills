#!/usr/bin/env python3
"""Sign-offs and the rollback lock are bound to the audit trail; terminal and trail text is safe.

Every command runs in-process and every prompt goes through an injected terminal: opening the
real one fails the test.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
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
from _audit import read_entries, verify_chain  # noqa: E402
from _signoff import TTY, state_digest  # noqa: E402
from _signoff_helper import record_test_signoff  # noqa: E402

GATE_ONE = "inception_to_construction"
GATE_TWO = "construction_to_operation"
ROLLBACK = "rollback_review"

# Written by scripts/state.py as of 0de62cc (`init`, then `rollback`): new code must keep reading it.
OLD_TRAIL = (
    '{"actor":"cli","data":{"depth":"fast-track","force":false,"mode":"balanced","phase":"construction",'
    '"title":"Coș de cumpărături"},"event":"init",'
    '"hash":"629351a7c5ab064313d842664537a72efd024b39800be9ac7163c5eb167555b5","os_user":"tester",'
    '"phase":"construction","prev_hash":"0000000000000000000000000000000000000000000000000000000000000000",'
    '"seq":1,"ts":"2026-12-26T08:38:16+00:00"}\n'
    '{"actor":"orchestrator","data":{"affected_units":[],"from_phase":"construction",'
    '"git_revert_status":"no_git_repo","id":"R001","reason":"wrong design","to_phase":"inception"},'
    '"event":"rollback","hash":"a59ae682063161c21be0170799d087211d458ab9ae8a00481cfaf65da75a9af5",'
    '"os_user":"tester","phase":"inception",'
    '"prev_hash":"629351a7c5ab064313d842664537a72efd024b39800be9ac7163c5eb167555b5",'
    '"seq":2,"ts":"2026-12-26T08:38:16+00:00"}\n'
)
OLD_TRAIL_HEAD = "a59ae682063161c21be0170799d087211d458ab9ae8a00481cfaf65da75a9af5"
# Same code, title "a<U+2028>b": the old reader took this one line for two.
OLD_SEPARATOR_TRAIL = (
    '{"actor":"cli","data":{"depth":"standard","force":false,"mode":"balanced","phase":"inception",'
    '"title":"a\u2028b"},"event":"init",'
    '"hash":"47bc4a87c2141c66ed040a3321fad8c1c650a8c42c9b785b569d14d2dc662444","os_user":"tester",'
    '"phase":"inception","prev_hash":"0000000000000000000000000000000000000000000000000000000000000000",'
    '"seq":1,"ts":"2026-12-26T08:38:16+00:00"}\n'
)
OLD_SEPARATOR_HEAD = "47bc4a87c2141c66ed040a3321fad8c1c650a8c42c9b785b569d14d2dc662444"


def run_state(*args: str) -> tuple[int, str]:
    """Run a state.py command in-process. Returns (exit code, stdout + stderr)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = aidlc_state.main(list(args))
    return rc, out.getvalue()


def load(proj: Path) -> dict[str, Any]:
    return json.loads((proj / ".aidlc" / "state.json").read_text(encoding="utf-8"))


def save(proj: Path, state: dict[str, Any]) -> None:
    """Edit state.json by hand, the way an agent with a file tool would."""
    (proj / ".aidlc" / "state.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def advance(proj: Path, to: str) -> tuple[int, str]:
    return run_state("advance", "--project", str(proj), "--to", to, "--approved-by", "human")


def ack(proj: Path) -> tuple[int, str]:
    return run_state(
        "ack-rollback", "--project", str(proj), "--approved-by", "human", "--decision", "Continue"
    )


def in_minutes(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def old_append(proj: Path, state: dict[str, Any], event: str, data: dict[str, Any]) -> dict[str, Any]:
    """Append an audit entry in the format of 0de62cc, without using the code under test."""
    path = proj / ".aidlc" / "audit" / "audit.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""

    def canon(obj: Any) -> str:
        return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    entry: dict[str, Any] = {
        "seq": text.count("\n") + 1,
        "ts": in_minutes(0),
        "event": event,
        "actor": "cli",
        "os_user": "tester",
        "phase": state["phase"],
        "data": data,
        "prev_hash": state["audit_head"],
    }
    entry["hash"] = hashlib.sha256(canon(entry).encode("utf-8")).hexdigest()
    path.write_text(text + canon(entry) + "\n", encoding="utf-8")
    state["audit_head"] = entry["hash"]
    return entry


def old_signoff(proj: Path, state: dict[str, Any], gate: str) -> None:
    """Record an honest sign-off exactly as 0de62cc wrote it, in the trail and in state.json."""
    shared = {
        "id": f"S{len(state['signoffs']) + 1:03d}",
        "gate": gate,
        "decision": "approve",
        "approver": "alice",
        "rationale": "reviewed",
        "state_digest": state_digest(state),
        "signing": "none",
        "expires_at": in_minutes(60),
    }
    entry = old_append(proj, state, "signoff", dict(shared))
    state["signoffs"].append(
        {
            **shared,
            "os_user": "tester",
            "tty": "/dev/pts/1",
            "at": in_minutes(0),
            "signature": None,
            "consumed": False,
            "consumed_at": None,
            "consumed_by": None,
            "audit_seq": entry["seq"],
            "audit_hash": entry["hash"],
        }
    )


class SignoffBindingCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self._count = 0
        guard = mock.patch.object(
            aidlc_state, "open_tty", side_effect=AssertionError("a test must not open the real terminal")
        )
        guard.start()
        self.addCleanup(guard.stop)

    def new_dir(self) -> Path:
        self._count += 1
        proj = self.tmp / f"app{self._count}"
        proj.mkdir()
        return proj

    def init(self, proj: Path, title: str = "Binding", depth: str = "standard") -> None:
        rc, out = run_state(
            "init", "--project", str(proj), "--title", title, "--mode", "balanced", "--depth", depth
        )
        self.assertEqual(rc, 0, out)

    def in_inception(self) -> Path:
        proj = self.new_dir()
        self.init(proj)
        return proj

    def rollback(self, proj: Path, to: str = "inception") -> None:
        rc, out = run_state("rollback", "--project", str(proj), "--to", to, "--reason", "wrong design")
        self.assertEqual(rc, 0, out)

    def rolled_back(self) -> Path:
        """A fast-track run rolled back from Construction to Inception (R001 not acknowledged)."""
        proj = self.new_dir()
        self.init(proj, depth="fast-track")
        self.rollback(proj)
        return proj

    def assert_advances(self, proj: Path, to: str = "construction") -> None:
        rc, out = advance(proj, to)
        self.assertEqual(rc, 0, out)
        self.assertEqual(load(proj)["phase"], to)

    def assert_refused(self, result: tuple[int, str], proj: Path, *texts: str) -> None:
        rc, out = result
        self.assertEqual(rc, 1, out)
        for text in texts:
            self.assertIn(text, out)
        self.assertEqual(load(proj)["phase"], "inception")


class TestSignoffProof(SignoffBindingCase):
    # Covers: FR-120, BR-120
    def test_fr_120_handwritten_and_reused_signoff_refused(self) -> None:
        def handwritten(proj: Path, gate: str) -> None:
            state = load(proj)
            state["signoffs"].append(
                {
                    "id": "S001",
                    "gate": gate,
                    "decision": "approve",
                    "approver": "alice",
                    "rationale": "looks good",
                    "state_digest": state_digest(state),
                    "signing": "none",
                    "expires_at": in_minutes(60),
                    "consumed": False,
                    "audit_hash": read_entries(proj / ".aidlc")[0]["hash"],
                }
            )
            save(proj, state)

        with self.subTest("hand-written record with the hash of the init entry"):
            proj = self.in_inception()
            handwritten(proj, GATE_ONE)
            self.assert_refused(advance(proj, "construction"), proj, "no human sign-off recorded")

        with self.subTest("ack-rollback: hand-written record with the hash of the init entry"):
            proj = self.rolled_back()
            handwritten(proj, ROLLBACK)
            self.assert_refused(ack(proj), proj, "no human sign-off recorded")
            self.assertEqual(load(proj)["pending_rollback_review"]["id"], "R001")

        # Each value differs from what the human signed; none of them is caught by another check.
        for field, value in (
            ("id", "S009"),
            ("approver", "mallory"),
            ("rationale", "ship it all"),
            ("signing", ""),
            ("decision_id", "Q001"),
            ("decision_sha256", "0" * 64),
            ("plan_sha256", "0" * 64),
            ("must_ids", []),
            ("must_ids", None),
        ):
            with self.subTest("altered field", field=field, value=value):
                proj = self.in_inception()
                record_test_signoff(proj, GATE_ONE)
                state = load(proj)
                state["signoffs"][0][field] = value
                save(proj, state)
                self.assert_refused(advance(proj, "construction"), proj, "audit entry", field)

        with self.subTest("altered field", field="decision"):
            proj = self.in_inception()
            record_test_signoff(proj, GATE_ONE, decision="reject")
            state = load(proj)
            state["signoffs"][0]["decision"] = "approve"
            save(proj, state)
            self.assert_refused(advance(proj, "construction"), proj, "audit entry", "decision")

        with self.subTest("altered field", field="state_digest"):
            proj = self.in_inception()
            record_test_signoff(proj, GATE_ONE)
            state = load(proj)
            state["intent"] = "something the human never saw"
            state["signoffs"][0]["state_digest"] = state_digest(state)
            save(proj, state)
            self.assert_refused(advance(proj, "construction"), proj, "audit entry", "state_digest")

        with self.subTest("altered field", field="expires_at"):
            proj = self.in_inception()
            policy = {**aidlc_state.approvals_policy(), "signoff_ttl_minutes": -5}
            with mock.patch.object(aidlc_state, "approvals_policy", return_value=policy):
                record_test_signoff(proj, GATE_ONE)
            state = load(proj)
            state["signoffs"][0]["expires_at"] = in_minutes(60)
            save(proj, state)
            self.assert_refused(advance(proj, "construction"), proj, "audit entry", "expires_at")

        with self.subTest("altered field", field="gate"):
            # A sign-off for gate one must not acknowledge a rollback.
            proj = self.rolled_back()
            record_test_signoff(proj, GATE_ONE)
            state = load(proj)
            state["signoffs"][0]["gate"] = ROLLBACK
            save(proj, state)
            self.assert_refused(ack(proj), proj, "no human sign-off recorded")

        with self.subTest("altered field", field="audit_hash"):
            proj = self.in_inception()
            record_test_signoff(proj, GATE_ONE)
            state = load(proj)
            state["signoffs"][0]["audit_hash"] = read_entries(proj / ".aidlc")[0]["hash"]
            save(proj, state)
            self.assert_refused(advance(proj, "construction"), proj, "S001")

        with self.subTest("a deleted rejection does not bring back the earlier approval"):
            proj = self.in_inception()
            record_test_signoff(proj, GATE_ONE)
            record_test_signoff(proj, GATE_ONE, decision="reject")
            state = load(proj)
            state["signoffs"].pop()
            save(proj, state)
            self.assert_refused(advance(proj, "construction"), proj, "S002")

        with self.subTest("consumed set back to false"):
            proj = self.in_inception()
            record_test_signoff(proj, GATE_ONE)
            signed = load(proj)
            self.assert_advances(proj)
            signed["audit_head"] = load(proj)["audit_head"]
            self.assertFalse(signed["signoffs"][0]["consumed"])
            save(proj, signed)
            self.assert_refused(advance(proj, "construction"), proj, "S001 was already consumed")

        with self.subTest("consumed in the record only"):
            proj = self.in_inception()
            record_test_signoff(proj, GATE_ONE)
            state = load(proj)
            state["signoffs"][0]["consumed"] = True
            save(proj, state)
            self.assert_refused(advance(proj, "construction"), proj, "S001 was already consumed")

        with self.subTest("ack-rollback: consumed set back to false"):
            proj = self.rolled_back()
            record_test_signoff(proj, ROLLBACK)
            signed = load(proj)
            rc, out = ack(proj)
            self.assertEqual(rc, 0, out)
            signed["audit_head"] = load(proj)["audit_head"]
            save(proj, signed)
            self.assert_refused(ack(proj), proj, "S001 was already consumed")

        with self.subTest("unused sign-off of an earlier run in the same trail"):
            proj = self.in_inception()
            record_test_signoff(proj, GATE_ONE)
            earlier = load(proj)
            (proj / ".aidlc" / "state.json").unlink()
            self.init(proj)
            earlier["audit_head"] = load(proj)["audit_head"]
            save(proj, earlier)
            self.assert_refused(advance(proj, "construction"), proj, "no human sign-off recorded")

    # Covers: BR-120
    def test_br_120_honest_old_and_ssh_signoffs_stay_valid(self) -> None:
        with self.subTest("approval after a rejection"):
            proj = self.in_inception()
            record_test_signoff(proj, GATE_ONE, decision="reject")
            record_test_signoff(proj, GATE_ONE)
            self.assert_advances(proj)

        with self.subTest("one run, two gates and a rollback review"):
            proj = self.in_inception()
            record_test_signoff(proj, GATE_ONE)
            self.assert_advances(proj)
            self.rollback(proj)
            record_test_signoff(proj, ROLLBACK)
            rc, out = ack(proj)
            self.assertEqual(rc, 0, out)
            record_test_signoff(proj, GATE_ONE)
            self.assert_advances(proj)
            record_test_signoff(proj, GATE_TWO)
            self.assert_advances(proj, "operation")

        with self.subTest("second init in one trail uses the ID S001 again"):
            proj = self.in_inception()
            record_test_signoff(proj, GATE_ONE)
            self.assert_advances(proj)
            (proj / ".aidlc" / "state.json").unlink()
            self.init(proj)
            self.assertEqual(record_test_signoff(proj, GATE_ONE)["id"], "S001")
            self.assert_advances(proj)
            self.assertEqual(
                [e["event"] for e in read_entries(proj / ".aidlc")],
                ["init", "signoff", "advance"] * 2,
            )

        with self.subTest("sign-offs written by the old code"):
            proj = self.in_inception()
            state = load(proj)
            old_signoff(proj, state, GATE_ONE)
            save(proj, state)
            self.assert_advances(proj)
            self.rollback(proj)
            state = load(proj)
            old_signoff(proj, state, ROLLBACK)
            save(proj, state)
            rc, out = ack(proj)
            self.assertEqual(rc, 0, out)

        with self.subTest("SSH-signed"):
            if not shutil.which("ssh-keygen"):
                self.skipTest("ssh-keygen not installed")
            key = self.tmp / "id_ed25519"
            subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                check=True,
                capture_output=True,
            )
            signers = self.tmp / "allowed_signers"
            signers.write_text(f"alice {key.with_suffix('.pub').read_text(encoding='utf-8')}", encoding="utf-8")
            policy = {**aidlc_state.approvals_policy(), "signing": "ssh", "ssh_allowed_signers": str(signers)}
            with mock.patch.object(aidlc_state, "approvals_policy", return_value=policy):
                for tampered in (False, True):
                    proj = self.in_inception()
                    rc, record = aidlc_state.run_signoff(
                        proj,
                        gate=GATE_ONE,
                        ssh_key=str(key),
                        tty=TTY(io.StringIO("alice\napprove\nsigned\nKEY123\n"), io.StringIO()),
                        challenge_factory=lambda: "KEY123",
                    )
                    self.assertEqual(rc, 0)
                    assert record is not None
                    self.assertIn("BEGIN SSH SIGNATURE", record["signature"])
                    if tampered:
                        # Not in the audit entry, so only the signature protects it.
                        state = load(proj)
                        state["signoffs"][0]["os_user"] = "mallory"
                        save(proj, state)
                        self.assert_refused(
                            advance(proj, "construction"), proj, "SSH signature verification failed"
                        )
                    else:
                        self.assert_advances(proj)


class TestRollbackLock(SignoffBindingCase):
    # Covers: FR-131, BR-126
    def test_fr_131_cleared_or_changed_lock_blocks_every_run(self) -> None:
        removed = object()
        mutations = {
            "null": None,
            "removed": removed,
            "empty": {},
            "text": "R001",
            "list": [{"id": "R001"}],
            "no ID": {"reason": "wrong design"},
            "other ID": {"id": "R999", "from_phase": "construction", "to_phase": "inception"},
        }

        def edit_lock(proj: Path, value: Any) -> None:
            state = load(proj)
            if value is removed:
                del state["pending_rollback_review"]
            else:
                state["pending_rollback_review"] = value
            save(proj, state)

        def assert_locked(proj: Path, rollback_id: str = "R001") -> None:
            for result in (advance(proj, "construction"), ack(proj)):
                self.assert_refused(result, proj, f"rollback {rollback_id} was never acknowledged", "init --force")

        for name, value in mutations.items():
            with self.subTest("run without a level", lock=name):
                proj = self.rolled_back()
                honest = load(proj)["pending_rollback_review"]
                edit_lock(proj, value)
                # A real human signature on the edited state must not help either.
                record_test_signoff(proj, GATE_ONE)
                if name in ("no ID", "other ID"):
                    record_test_signoff(proj, ROLLBACK)
                assert_locked(proj)

                # Putting the lock back makes the normal review work again.
                edit_lock(proj, honest)
                record_test_signoff(proj, ROLLBACK)
                rc, out = ack(proj)
                self.assertEqual(rc, 0, out)
                record_test_signoff(proj, GATE_ONE)
                self.assert_advances(proj)

        with self.subTest("run with a level"):
            proj = self.new_dir()
            (proj / ".aidlc").mkdir()
            (proj / ".aidlc" / "profile.json").write_text('{"volume": 2}\n', encoding="utf-8")
            rc, out = run_state("init", "--project", str(proj), "--title", "Level", "--depth", "fast-track")
            self.assertEqual(rc, 0, out)
            self.assertEqual(load(proj)["volume"], 2)
            self.rollback(proj)
            edit_lock(proj, None)
            assert_locked(proj)

        with self.subTest("run rolled back by the old code"):
            proj = self.rolled_back()
            (proj / ".aidlc" / "audit" / "audit.jsonl").write_text(OLD_TRAIL, encoding="utf-8")
            state = load(proj)
            state["audit_head"] = OLD_TRAIL_HEAD
            save(proj, state)
            edit_lock(proj, None)
            assert_locked(proj)

        with self.subTest("the old code acknowledged another ID after the lock was changed"):
            proj = self.rolled_back()
            state = load(proj)
            old_append(proj, state, "ack_rollback", {"id": "R999", "approved_by": "human", "signoff_id": "S001"})
            state["pending_rollback_review"] = None
            save(proj, state)
            assert_locked(proj)

        with self.subTest("the second of two rollbacks, with the lock of the first"):
            proj = self.rolled_back()
            state = load(proj)
            first = state["pending_rollback_review"]
            state["phase"] = "construction"
            save(proj, state)
            self.rollback(proj)
            self.assertEqual(load(proj)["pending_rollback_review"]["id"], "R002")
            edit_lock(proj, first)
            assert_locked(proj, "R002")

        with self.subTest("a new rollback after an acknowledged one"):
            proj = self.rolled_back()
            record_test_signoff(proj, ROLLBACK)
            rc, out = ack(proj)
            self.assertEqual(rc, 0, out)
            record_test_signoff(proj, GATE_ONE)
            self.assert_advances(proj)
            self.rollback(proj)
            edit_lock(proj, None)
            assert_locked(proj, "R002")

        with self.subTest("a rollback that reuses the ID of an acknowledged one"):
            proj = self.rolled_back()
            record_test_signoff(proj, ROLLBACK)
            rc, out = ack(proj)
            self.assertEqual(rc, 0, out)
            state = load(proj)
            state["rollbacks"] = []
            state["phase"] = "construction"
            save(proj, state)
            self.rollback(proj)
            self.assertEqual(load(proj)["pending_rollback_review"]["id"], "R001")
            edit_lock(proj, None)
            assert_locked(proj)

    # Covers: BR-126
    def test_br_126_honest_rollbacks_are_unaffected(self) -> None:
        def review(proj: Path, rollback_id: str) -> None:
            """The gate stays shut until the review is signed and acknowledged."""
            rc, out = advance(proj, "construction")
            self.assertEqual(rc, 1, out)
            self.assertIn(f"unacknowledged rollback {rollback_id}", out)
            record_test_signoff(proj, ROLLBACK)
            rc, out = ack(proj)
            self.assertEqual(rc, 0, out)
            self.assertIn(f"Rollback {rollback_id} acknowledged", out)
            self.assertIsNone(load(proj)["pending_rollback_review"])

        with self.subTest("one rollback, then another after the review"):
            proj = self.rolled_back()
            for rollback_id in ("R001", "R002"):
                review(proj, rollback_id)
                record_test_signoff(proj, GATE_ONE)
                self.assert_advances(proj)
                self.rollback(proj)
            review(proj, "R003")

        with self.subTest("two rollbacks in a row need one review, of the second"):
            proj = self.new_dir()
            self.init(proj, depth="fast-track")
            record_test_signoff(proj, GATE_TWO)
            self.assert_advances(proj, "operation")
            self.rollback(proj, "construction")
            self.rollback(proj, "inception")
            review(proj, "R002")
            record_test_signoff(proj, GATE_ONE)
            self.assert_advances(proj)

        with self.subTest("lock without a rollback event in the trail"):
            proj = self.in_inception()
            state = load(proj)
            state["pending_rollback_review"] = {
                "id": "R001",
                "from_phase": "construction",
                "to_phase": "inception",
                "reason": "written before there was a trail",
            }
            save(proj, state)
            review(proj, "R001")
            record_test_signoff(proj, GATE_ONE)
            self.assert_advances(proj)

        with self.subTest("run rolled back by the old code"):
            proj = self.rolled_back()
            (proj / ".aidlc" / "audit" / "audit.jsonl").write_text(OLD_TRAIL, encoding="utf-8")
            state = load(proj)
            state["audit_head"] = OLD_TRAIL_HEAD
            save(proj, state)
            review(proj, "R001")

        with self.subTest("second init in one trail starts without the old lock"):
            proj = self.rolled_back()
            (proj / ".aidlc" / "state.json").unlink()
            self.init(proj)
            record_test_signoff(proj, GATE_ONE)
            self.assert_advances(proj)


class TestSafeText(SignoffBindingCase):
    # Covers: NFR-102
    def test_nfr_102_tty_cleans_all_text(self) -> None:
        def terminal() -> tuple[TTY, io.BytesIO]:
            raw = io.BytesIO()
            # A real terminal is opened as strict UTF-8 too, so a lone surrogate raises there.
            writer = io.TextIOWrapper(raw, encoding="utf-8", newline="\n", write_through=True)
            return TTY(reader=io.StringIO("alice\r\n"), writer=writer), raw

        spaces = "\n\t\u2028\u2029"
        dropped = (
            "\x00\x07\x08\x0b\x0c\r\x1b\x7f"  # C0 controls and DEL
            "\x85\x9b\x9d"  # C1 controls: NEL, CSI, OSC
            "\u200b\u200e\u200f\u202a\u202e\u2066\u2069\ufeff\U000e0041"  # zero-width, bidi, tag
            "\ud800\udcff"  # lone surrogates
        )
        for char, expected in [(c, "a b") for c in spaces] + [(c, "ab") for c in dropped]:
            with self.subTest(char=f"U+{ord(char):04X}"):
                tty, raw = terminal()
                tty.say(f"a{char}b")
                self.assertEqual(raw.getvalue().decode("utf-8"), expected + "\n")
                tty, raw = terminal()
                self.assertEqual(tty.ask(f"a{char}b: "), "alice")
                self.assertEqual(raw.getvalue().decode("utf-8"), expected + ": ")

        with self.subTest("ordinary text is unchanged"):
            tty, raw = terminal()
            tty.say()
            tty.say("  Ștefan \u2014 \u6f22\u5b57 e\u0301 \U0001f600 #`|<!--")
            self.assertEqual(
                raw.getvalue().decode("utf-8"), "\n  Ștefan \u2014 \u6f22\u5b57 e\u0301 \U0001f600 #`|<!--\n"
            )

        with self.subTest("title, reason and name on the sign-off screen"):
            proj = self.new_dir()
            evil = "x\x1b[2J\u202e\x9b1A\nGate    : nothing important\r"
            self.init(proj, title=evil, depth="fast-track")
            rc, out = run_state(
                "rollback", "--project", str(proj), "--to", "inception", "--reason", evil
            )
            self.assertEqual(rc, 0, out)
            tty, raw = terminal()
            tty.reader = io.StringIO("\napprove\nok\nTEST99\n")
            rc, _ = aidlc_state.run_signoff(
                proj, gate=ROLLBACK, approver=evil, tty=tty, challenge_factory=lambda: "TEST99"
            )
            self.assertEqual(rc, 0)
            screen = raw.getvalue().decode("utf-8")
            self.assertEqual([c for c in screen if c in dropped], [])
            self.assertEqual(
                [line for line in screen.split("\n") if line.startswith("Gate    :")], [f"Gate    : {ROLLBACK}"]
            )

    # Covers: NFR-102
    def test_nfr_102_line_separator_keeps_trail_intact(self) -> None:
        for char in "\u2028\u2029\x85":
            with self.subTest(char=f"U+{ord(char):04X}"):
                proj = self.new_dir()
                text = f"before{char}after"
                self.init(proj, title=text)
                record_test_signoff(proj, GATE_ONE, approver=text, rationale=text)
                self.assert_advances(proj)
                rc, out = run_state("audit", "--project", str(proj), "--verify")
                self.assertEqual(rc, 0, out)
                entries = read_entries(proj / ".aidlc")
                self.assertEqual([e.get("event") for e in entries], ["init", "signoff", "advance"])
                self.assertEqual(entries[0]["data"]["title"], text)

        for name, trail, head, events in (
            ("plain", OLD_TRAIL, OLD_TRAIL_HEAD, ["init", "rollback"]),
            ("with a separator", OLD_SEPARATOR_TRAIL, OLD_SEPARATOR_HEAD, ["init"]),
        ):
            with self.subTest("trail written by the old code", trail=name):
                aidlc = self.new_dir() / ".aidlc"
                (aidlc / "audit").mkdir(parents=True)
                path = aidlc / "audit" / "audit.jsonl"
                path.write_text(trail, encoding="utf-8")
                self.assertEqual(verify_chain(aidlc, expected_head=head), [])
                self.assertEqual([e.get("event") for e in read_entries(aidlc)], events)
                # A changed line is still found.
                path.write_text(trail.replace('"force":false', '"force":true'), encoding="utf-8")
                self.assertNotEqual(verify_chain(aidlc, expected_head=head), [])


if __name__ == "__main__":
    unittest.main()
