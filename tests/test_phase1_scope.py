"""NFR-7: Phase 1 acceptance check for the governance-content scope.

Phase 1 (the harness core/adapter split) changes nothing under `skills/` or `rules/` (installed
content) and does not touch `scripts/state.py` or `scripts/hooks/`. The check is the requirement's
verification criterion run as a test:
`git diff --stat PHASE1_BASE..HEAD -- skills rules scripts/state.py scripts/hooks` is empty.

It is pinned to PHASE1_BASE, like the OC-1 goldens and `check_install_parity.py compare-rev`. A later
core PR that intentionally changes these paths must update or retire this test in the same commit.

Git runs as a list-argument subprocess (no shell), with inherited `GIT_*` variables stripped,
repository hooks disabled and the revision range after `--end-of-options`. When the tree is not a
git checkout, git is missing, or PHASE1_BASE is absent (shallow clone), the test is skipped with a
visible reason instead of passing silently. No harness adapter is imported.

Covers: NFR-7.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# Same commit as the PHASE1_BASE literals in the harness and core tests (5e3f338).
PHASE1_BASE = "5e3f3386675c5f232d5f78b95ddbf91105f893f1"
GOVERNANCE_PATHS = ("skills", "rules", "scripts/state.py", "scripts/hooks")


def _git_env() -> dict[str, str]:
    """`os.environ` without inherited `GIT_*` variables (repo, index, object dirs, config)."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(git: str, *args: str) -> subprocess.CompletedProcess:
    """Run git on REPO only: no shell, inherited GIT_* env stripped, repository hooks disabled."""
    return subprocess.run(
        [git, "-c", "core.hooksPath=/dev/null", "-C", str(REPO), *args],
        capture_output=True,
        check=False,
        shell=False,
        env=_git_env(),
    )


class Phase1ScopeTests(unittest.TestCase):
    def _require_phase1_base(self) -> str:
        git = shutil.which("git")
        if not git:
            self.skipTest("git not installed: NFR-7 scope not checked")
        inside = _git(git, "rev-parse", "--is-inside-work-tree")
        if inside.returncode != 0 or inside.stdout.strip() != b"true":
            self.skipTest("not a git checkout: NFR-7 scope not checked")
        base = _git(git, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{PHASE1_BASE}^{{commit}}")
        if base.returncode != 0 or base.stdout.decode("ascii", "replace").strip() != PHASE1_BASE:
            self.skipTest("PHASE1_BASE absent (shallow clone): NFR-7 scope not checked")
        return git

    def test_nfr_7_phase1_leaves_governance_content_untouched(self) -> None:
        git = self._require_phase1_base()
        proc = _git(git, "diff", "--stat", "--no-renames", "--no-ext-diff", "--no-color",
                    "--end-of-options", f"{PHASE1_BASE}..HEAD", "--", *GOVERNANCE_PATHS)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        self.assertEqual(
            proc.stdout.decode("utf-8", "replace"), "",
            "NFR-7: Phase 1 must not change skills/, rules/, scripts/state.py or scripts/hooks/ "
            "since PHASE1_BASE; a later PR that changes them on purpose must update or retire this test",
        )


if __name__ == "__main__":
    unittest.main()
