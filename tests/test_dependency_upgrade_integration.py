#!/usr/bin/env python3
"""Integration tests for the dependency-upgrade skill (unit U2).

# Covers: FR-12
Bindings, generated agent files, install goldens, docs counts and CI-parity
checks. Every test cites the requirement IDs it verifies (`# Covers:` comments
and/or `test_<br|fr|nfr>_<n>_...` names) so `scripts/state.py trace` maps them.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from _frontmatter import parse_frontmatter  # noqa: E402

SKILL = "dependency-upgrade"
SKILL_REF = f"skills/{SKILL}/SKILL.md"
DEV_FILES = (
    REPO_ROOT / "agents" / "developer.md",
    REPO_ROOT / "harnesses" / "antigravity" / "agents" / "developer.md",
)
GOLDENS = (
    REPO_ROOT / "harnesses" / "antigravity" / "install-golden.json",
    REPO_ROOT / "harnesses" / "claude-code" / "install-golden.json",
)
TUNING_START = "<!-- AIDLC:TUNING:START -->"


def run_script(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False, env=env
    )


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class DependencyUpgradeIntegrationTests(unittest.TestCase):
    # Covers: FR-6, BR-7
    def test_fr_6_developer_binding_config_and_defaults(self) -> None:
        for name in ("config.json", "defaults.json"):
            with self.subTest(file=name):
                skills = load_json(REPO_ROOT / "config" / name)["agents"]["developer"]["skills"]
                self.assertEqual(skills[-1], SKILL)
                self.assertEqual(skills.count(SKILL), 1)
        cfg = load_json(REPO_ROOT / "config" / "config.json")["agents"]["developer"]["skills"]
        dfl = load_json(REPO_ROOT / "config" / "defaults.json")["agents"]["developer"]["skills"]
        self.assertEqual(cfg, dfl)
        for path in DEV_FILES:
            with self.subTest(file=str(path.relative_to(REPO_ROOT))):
                text = path.read_text(encoding="utf-8")
                fm, _ = parse_frontmatter(text)
                self.assertIn(f"skills/{SKILL}", fm["skills"])
                block = text[text.index(TUNING_START):]
                self.assertIn(f"`{SKILL_REF}`", block)

    # Covers: BR-6
    def test_br_6_security_not_bound(self) -> None:
        for name in ("config.json", "defaults.json"):
            with self.subTest(file=name):
                agents = load_json(REPO_ROOT / "config" / name)["agents"]
                self.assertEqual(agents["security"]["skills"], ["security-audit", "code-review"])
                bound = [a for a, spec in agents.items() if SKILL in spec.get("skills", [])]
                self.assertEqual(bound, ["developer"])
        self.assertNotIn(SKILL, (REPO_ROOT / "agents" / "security.md").read_text(encoding="utf-8"))

    # Covers: FR-7
    def test_fr_7_developer_prose_references_skill(self) -> None:
        bodies = []
        for path in DEV_FILES:
            text = path.read_text(encoding="utf-8")
            _, body = parse_frontmatter(text)
            prose = body.split(TUNING_START)[0]
            with self.subTest(file=str(path.relative_to(REPO_ROOT))):
                self.assertIn(f"`{SKILL_REF}`", prose)
            bodies.append(prose)
        self.assertEqual(bodies[0], bodies[1])

    # Covers: FR-8, BR-7
    def test_fr_8_goldens_list_skill(self) -> None:
        for path in GOLDENS:
            with self.subTest(golden=str(path.relative_to(REPO_ROOT))):
                text = path.read_text(encoding="utf-8")
                self.assertIn(SKILL_REF, text)
        proc = run_script("scripts/check_install_parity.py", "golden", "--check")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)

    # Covers: FR-9, BR-7
    def test_fr_9_docs_counts_and_catalog(self) -> None:
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        arch = (REPO_ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
        self.assertIn("## 20-Skill Catalog (`skills/`)", readme)
        self.assertIn("(#20-skill-catalog-skills)", readme)
        self.assertIn("20 skills with 159 behavioral evals", readme)
        self.assertIn("20 portable `SKILL.md` runbooks", readme)
        self.assertIn("20 short how-to guides", readme)
        self.assertIn("all 113 trigger cases", readme)
        self.assertIn(f"]({SKILL_REF})", readme)
        roster = [ln for ln in readme.splitlines() if ln.startswith("| [developer](agents/developer.md)")]
        self.assertEqual(len(roster), 1)
        self.assertIn(f"`{SKILL}`", roster[0])
        set_skills = re.search(r"set-skills --project /path/to/project \\\n\s+--skills (\S+)", readme)
        self.assertIsNotNone(set_skills)
        self.assertIn(SKILL, set_skills.group(1).split(","))
        self.assertIn("20 self-contained", arch)
        for stale in ("19-Skill", "19-skill", "19 skills", "19 short", "19 portable", "149 behavioral", "106 trigger"):
            with self.subTest(stale=stale):
                self.assertNotIn(stale, readme)
        self.assertNotIn("19 self-contained", arch)

    # Covers: FR-10, BR-7
    def test_fr_10_skill_count_is_20(self) -> None:
        proc = run_script("scripts/evals.py", "validate", "--json")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["skills"], 20)
        self.assertEqual(data["total_cases"], 159)
        self.assertEqual(data["errors"], [])

    # Covers: NFR-3
    def test_nfr_3_full_lexical_suite_passes(self) -> None:
        proc = run_script("scripts/evals.py", "run", "--mode", "lexical", "--kind", "trigger")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout[-2000:] + proc.stderr)
        self.assertIn("113 passed, 0 failed", proc.stdout)

    # Covers: NFR-5
    def test_nfr_5_tune_apply_check_in_sync(self) -> None:
        proc = run_script("scripts/tune.py", "apply", "--check")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
