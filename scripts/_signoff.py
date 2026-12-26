#!/usr/bin/env python3
"""Interactive human sign-off for AI-DLC gates (terminal challenge + optional SSH signature).

Threat model (be honest about it):
* The terminal challenge reads from the controlling terminal (`/dev/tty`), not stdin,
  so piping `yes |` or running non-interactively cannot produce a sign-off, and the
  random challenge code defeats canned answers. It protects against accidental or
  silent auto-approval by an agent; it does NOT prove identity on its own.
* With `governance.approvals.signing = "ssh"` every sign-off is signed with
  `ssh-keygen -Y sign` and verified against an allowed_signers file kept outside the
  project. Use a FIDO key (`ssh-keygen -t ed25519-sk`) so each approval needs a
  physical touch: that is real proof of human presence.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, TextIO

SIGNOFF_GATES = (
    "inception_to_construction",
    "construction_to_operation",
    "operation_to_completed",
    "rollback_review",
)
GATE_SOURCE_PHASE = {
    "inception_to_construction": "inception",
    "construction_to_operation": "construction",
    "operation_to_completed": "operation",
}
DEFAULT_APPROVALS: dict[str, Any] = {
    "require_signoff": True,
    "signoff_ttl_minutes": 60,
    "signing": "none",
    "ssh_allowed_signers": "~/.config/aidlc/allowed_signers",
    "ssh_namespace": "aidlc-signoff",
}
# A state.json record counts only if these equal its own `signoff` audit entry. The last four are
# not written yet; until they are, a record that has one was edited by hand.
SIGNOFF_BOUND_FIELDS = (
    "id",
    "gate",
    "decision",
    "approver",
    "rationale",
    "state_digest",
    "signing",
    "expires_at",
    "decision_id",
    "decision_sha256",
    "plan_sha256",
    "must_ids",
)
_CHALLENGE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I
_VOLATILE_STATE_KEYS = {"updated_at", "audit_head", "signoffs"}
# Audit events that never change `state_digest`: a sign-off only adds to `signoffs`, a volume change
# only writes profile.json. Any other event, also an unknown one, ends the sign-offs before it, so an
# event may join only if its command leaves the digest as it was.
DIGEST_NEUTRAL_EVENTS = ("signoff", "volume")
_MAX_SHOWN = 500
_BLANK_LETTERS = dict.fromkeys(map(ord, "\u115f\u1160\u2800\u3164\uffa0"), " ")  # printed as blanks


class TTYUnavailable(RuntimeError):
    """Raised when no interactive controlling terminal is available."""


def safe_text(text: str) -> str:
    """`text` as one harmless line: line breaks and tabs become spaces; control, format
    (bidi, zero-width) and surrogate characters are removed."""
    spaced = text.translate(dict.fromkeys(map(ord, "\n\t\u2028\u2029"), " "))
    return "".join(ch for ch in spaced if unicodedata.category(ch) not in ("Cc", "Cf", "Cs"))


def safe_value(value: object) -> str:
    """An untrusted value for a screen: `safe_text` without runs of blanks, which could push a fake
    line to the left edge of the terminal, and cut with a note when it is very long."""
    text = " ".join(safe_text(str(value)).translate(_BLANK_LETTERS).split())
    return text if len(text) <= _MAX_SHOWN else f"{text[:_MAX_SHOWN]}... (shortened)"


@dataclass
class TTY:
    reader: TextIO
    writer: TextIO

    def say(self, text: str = "") -> None:
        self.writer.write(safe_text(text) + "\n")
        self.writer.flush()

    def ask(self, prompt: str) -> str:
        self.writer.write(safe_text(prompt))
        self.writer.flush()
        line = self.reader.readline()
        if line == "":
            raise TTYUnavailable("Terminal closed before sign-off was completed.")
        return safe_text(line.rstrip("\r\n"))

    def close(self) -> None:
        for stream in {id(self.reader): self.reader, id(self.writer): self.writer}.values():
            try:
                stream.close()
            except OSError:
                pass


def open_tty() -> TTY:
    """Open the controlling terminal directly (never stdin/stdout)."""
    try:
        if os.name == "nt":  # pragma: no cover - Windows only
            reader = open("CONIN$", "r", encoding="utf-8")
            writer = open("CONOUT$", "w", encoding="utf-8")
            return TTY(reader, writer)
        reader = open("/dev/tty", "r", encoding="utf-8")
        try:
            writer = open("/dev/tty", "w", encoding="utf-8")
        except BaseException:
            reader.close()
            raise
        return TTY(reader, writer)
    except OSError as exc:
        raise TTYUnavailable(
            "Human sign-off requires an interactive terminal (no controlling TTY available). "
            "Ask the user to run this command themselves in their own terminal, or for headless VMs "
            "without a local TTY start the run with 'state.py init --headless' (autonomous phase gates "
            "+ GitHub PR review as the human gate)."
        ) from exc


def tty_name() -> str:
    try:
        with open("/dev/tty", "rb") as fh:
            return os.ttyname(fh.fileno())
    except OSError:
        return "tty"


def new_challenge(length: int = 6) -> str:
    return "".join(secrets.choice(_CHALLENGE_ALPHABET) for _ in range(length))


def state_digest(state: dict[str, Any]) -> str:
    """Digest of the reviewed workflow state (ignores bookkeeping-only keys)."""
    body = {k: v for k, v in state.items() if k not in _VOLATILE_STATE_KEYS}
    canon = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def signing_payload(record: dict[str, Any]) -> bytes:
    excluded = ("signature", "consumed", "consumed_at", "consumed_by", "audit_seq", "audit_hash")
    body = {k: v for k, v in record.items() if k not in excluded}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def collect_interactive_signoff(
    tty: TTY,
    *,
    gate: str,
    summary_lines: list[str],
    default_name: str,
    challenge_factory: Callable[[], str] = new_challenge,
    max_attempts: int = 3,
) -> dict[str, str] | None:
    """Show the review summary and run the challenge. Returns answers or None if aborted."""
    tty.say("")
    tty.say("=" * 64)
    tty.say(f" AI-DLC HUMAN SIGN-OFF REQUIRED: {gate}")
    tty.say("=" * 64)
    for line in summary_lines:
        tty.say(line)
    tty.say("-" * 64)
    tty.say("Only a human may answer these prompts. Agents must never type here.")
    name = tty.ask(f"Approver name [{default_name}]: ").strip() or default_name
    decision = ""
    while decision not in ("approve", "reject"):
        decision = tty.ask("Decision (approve/reject): ").strip().lower()
        if decision in ("", "q", "quit", "abort"):
            tty.say("Sign-off aborted. Nothing was recorded.")
            return None
    rationale = ""
    while not rationale:
        rationale = tty.ask("Rationale (required): ").strip()
    challenge = challenge_factory()
    for attempt in range(1, max_attempts + 1):
        tty.say(f"Challenge code: {challenge}")
        typed = tty.ask("Type the challenge code to confirm: ").strip().upper()
        if secrets.compare_digest(typed, challenge):
            return {"approver": name, "decision": decision, "rationale": rationale}
        tty.say(f"Code mismatch ({attempt}/{max_attempts}).")
        challenge = challenge_factory()
    tty.say("Too many failed attempts. Nothing was recorded.")
    return None


def _resolve(path_text: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(path_text)))


def ssh_sign(payload: bytes, key_path: str, namespace: str) -> str:
    """Sign payload with `ssh-keygen -Y sign`. Passphrase/FIDO touch prompts go to the TTY."""
    if not shutil.which("ssh-keygen"):
        raise RuntimeError("ssh-keygen not found on PATH; cannot sign the approval.")
    key = _resolve(key_path)
    if not key.is_file():
        raise RuntimeError(f"Signing key not found: {key}")
    with tempfile.TemporaryDirectory(prefix="aidlc-sign-") as tmp:
        msg = Path(tmp) / "signoff.json"
        msg.write_bytes(payload)
        proc = subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", namespace, str(msg)],
            capture_output=True,
            text=True,
            check=False,
        )
        sig = Path(str(msg) + ".sig")
        if proc.returncode != 0 or not sig.is_file():
            raise RuntimeError(f"ssh-keygen sign failed: {proc.stderr.strip() or proc.stdout.strip()}")
        return sig.read_text(encoding="utf-8")


def ssh_verify(
    payload: bytes, signature: str, principal: str, allowed_signers: str, namespace: str
) -> tuple[bool, str]:
    if not shutil.which("ssh-keygen"):
        return False, "ssh-keygen not found on PATH"
    signers = _resolve(allowed_signers)
    if not signers.is_file():
        return False, f"allowed_signers file not found: {signers}"
    with tempfile.TemporaryDirectory(prefix="aidlc-verify-") as tmp:
        sig = Path(tmp) / "signoff.sig"
        sig.write_text(signature, encoding="utf-8")
        proc = subprocess.run(
            [
                "ssh-keygen", "-Y", "verify",
                "-f", str(signers), "-I", principal, "-n", namespace, "-s", str(sig),
            ],
            input=payload,
            capture_output=True,
            check=False,
        )
        out = (proc.stdout or b"").decode("utf-8", "replace").strip()
        err = (proc.stderr or b"").decode("utf-8", "replace").strip()
        return proc.returncode == 0, out or err
