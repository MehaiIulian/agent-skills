"""Shared test helper for recording an interactive human sign-off via injected TTY."""

from __future__ import annotations

import io
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import state as aidlc_state  # noqa: E402
from _signoff import TTY  # noqa: E402


def record_test_signoff(
    project: Path,
    gate: str,
    *,
    approver: str = "test-human",
    decision: str = "approve",
    rationale: str = "approved in test",
) -> dict[str, Any]:
    """Run real `state.run_signoff` against an in-memory TTY and assert success."""
    code = "TEST99"
    reader = io.StringIO(f"{approver}\n{decision}\n{rationale}\n{code}\n")
    writer = io.StringIO()
    rc, rec = aidlc_state.run_signoff(
        project,
        gate=gate,
        approver=approver,
        tty=TTY(reader=reader, writer=writer),
        challenge_factory=lambda: code,
    )
    assert rc == 0 and rec is not None, f"signoff failed for {gate} in {project}: {writer.getvalue()}"
    return rec
