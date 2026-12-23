#!/usr/bin/env python3
"""Content tests for the dependency-upgrade skill (unit U1).

# Covers: FR-12
Every test cites the requirement IDs it verifies (`# Covers:` comments and/or
`test_<br|fr|nfr>_<n>_...` names) so `scripts/state.py trace` can map them.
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

SKILL_DIR = REPO_ROOT / "skills" / "dependency-upgrade"
SKILL_MD = SKILL_DIR / "SKILL.md"
PLAYBOOK_MD = SKILL_DIR / "references" / "upgrade-playbook.md"
TEMPLATE_MD = SKILL_DIR / "assets" / "upgrade-plan-template.md"
EVALS_JSON = SKILL_DIR / "evals" / "evals.json"

SECTION_HEADINGS = (
    "## 1. Assess scope & inventory",
    "## 2. Read changelogs & breaking changes",
    "## 3. Characterize behavior before upgrading",
    "## 4. Upgrade in small batches",
    "## 5. Lockfile hygiene",
    "## 6. Security advisories",
    "## 7. Verify & roll back",
    "## 8. Handoff",
)

ECOSYSTEMS = (
    "npm",
    "pnpm",
    "yarn",
    "pip-tools",
    "uv",
    "poetry",
    "cargo",
    "Go modules",
    "Maven",
    "Gradle",
    "Bundler",
)

FORBIDDEN_COMMANDS = (
    "--force",
    "reset --hard",
    "push --force",
    "audit fix --force",
    "rm -rf node_modules package-lock.json",
    "--legacy-peer-deps",
)
NEGATION_RE = re.compile(r"(?i)\b(never|do not|don't|must not|forbidden)\b")
REAL_CVE_RE = re.compile(r"CVE-\d{4}-\d{4,}")
# Real GHSA IDs use this restricted alphabet in every segment; fictional IDs must not.
REAL_GHSA_RE = re.compile(r"GHSA(-[23456789cfghjmpqrvwx]{4}){3}")


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env=_env(),
        check=False,
    )


def _skill_text() -> str:
    return SKILL_MD.read_text(encoding="utf-8")


def _skill_parts() -> tuple[dict, str]:
    fm, body = parse_frontmatter(_skill_text())
    return fm or {}, body


def _section(body: str, heading: str) -> str:
    start = body.index(heading)
    nxt = body.find("\n## ", start + len(heading))
    return body[start : nxt if nxt != -1 else len(body)]


def _hard_rules(body: str) -> str:
    return _section(body, "## Hard rules")


class DependencyUpgradeSkillTests(unittest.TestCase):
    # Covers: FR-1, NFR-2
    def test_fr_1_frontmatter_valid(self) -> None:
        self.assertTrue(SKILL_MD.is_file(), "skills/dependency-upgrade/SKILL.md missing")
        fm, _ = _skill_parts()
        self.assertEqual(fm.get("name"), "dependency-upgrade")
        self.assertEqual(fm.get("license"), "MIT")
        desc = fm.get("description")
        self.assertIsInstance(desc, str)
        self.assertLessEqual(len(desc), 1024)
        self.assertRegex(desc, r"(?i)\bUse when\b", "description must state when to use it")
        self.assertNotRegex(desc, r"(?i)\b(I|we|you)\b", "description must be third-person")
        meta = fm.get("metadata") or {}
        self.assertEqual(meta.get("phase"), "construction")
        self.assertEqual(meta.get("category"), "construction")
        self.assertEqual(str(meta.get("version")), "1.0.0")
        for anchor in ("debug", "root cause", "threat", "stride", "owasp", "release checklist", "postmortem"):
            self.assertNotIn(anchor, desc.lower(), f"description must not use near-miss anchor {anchor!r}")

    # Covers: FR-1
    def test_fr_1_validate_py_reports_no_issue_for_skill(self) -> None:
        proc = _run("scripts/validate.py")
        issues = [ln for ln in proc.stdout.splitlines() + proc.stderr.splitlines() if "dependency-upgrade" in ln]
        self.assertEqual(issues, [], f"validate.py issues for dependency-upgrade: {issues}")

    # Covers: FR-2
    def test_fr_2_sections_in_order_and_keywords(self) -> None:
        _, body = _skill_parts()
        positions = []
        for heading in ("## Hard rules", *SECTION_HEADINGS):
            self.assertIn(heading, body, f"missing heading {heading!r}")
            positions.append(body.index(heading))
        self.assertEqual(positions, sorted(positions), "sections must appear in the specified order")
        low = body.lower()
        for kw in ("lockfile", "changelog", "breaking", "batch", "characteriz", "advisor", "revert"):
            self.assertIn(kw, low, f"keyword {kw!r} missing")

    # Covers: BR-1
    def test_br_1_isolation_rule_present(self) -> None:
        rules = _hard_rules(_skill_parts()[1]).lower()
        self.assertRegex(rules, r"never mix")
        self.assertIn("feature", rules)
        self.assertIn("breaking change", rules)

    # Covers: BR-2
    def test_br_2_lockfile_rules(self) -> None:
        body = _skill_parts()[1]
        rules = _hard_rules(body).lower()
        self.assertIn("lockfile", rules)
        self.assertRegex(rules, r"same commit")
        self.assertRegex(rules, r"never hand-edit")
        section = _section(body, "## 5. Lockfile hygiene").lower()
        self.assertIn("frozen", section)
        self.assertIn("package manager", section)

    # Covers: BR-3
    def test_br_3_small_batches_one_major(self) -> None:
        body = _skill_parts()[1]
        rules = _hard_rules(body).lower()
        self.assertRegex(rules, r"at most one major")
        self.assertRegex(rules, r"green")
        section = _section(body, "## 4. Upgrade in small batches").lower()
        self.assertIn("one commit per batch", section)
        self.assertIn("full test suite", section)

    # Covers: BR-4
    def test_br_4_changelog_before_major_and_characterize(self) -> None:
        body = _skill_parts()[1]
        rules = _hard_rules(body).lower()
        self.assertIn("changelog", rules)
        self.assertIn("major", rules)
        section = _section(body, "## 3. Characterize behavior before upgrading").lower()
        self.assertIn("characterization test", section)

    # Covers: BR-5
    def test_br_5_revertible_and_no_forced_shortcuts(self) -> None:
        body = _skill_parts()[1]
        rules = _hard_rules(body).lower()
        self.assertIn("revert", rules)
        section = _section(body, "## 7. Verify & roll back")
        self.assertIn("git revert --no-edit", section)
        self.assertIn("frozen", section.lower())

    # Covers: BR-6, FR-11
    def test_br_6_security_escalation_stays_with_security_role(self) -> None:
        body = _skill_parts()[1]
        section = _section(body, "## 6. Security advisories")
        self.assertIn("`security`", section)
        self.assertIn("skills/security-audit/SKILL.md", section)
        self.assertRegex(section.lower(), r"read-only")

    # Covers: FR-3
    def test_fr_3_playbook_names_ecosystems_and_is_linked(self) -> None:
        self.assertTrue(PLAYBOOK_MD.is_file())
        text = PLAYBOOK_MD.read_text(encoding="utf-8")
        for eco in ECOSYSTEMS:
            self.assertIn(eco, text, f"playbook must name {eco}")
        low = text.lower()
        for col in ("list outdated", "upgrade one", "frozen install", "read-only audit"):
            self.assertIn(col, low)
        for term in ("overrides", "resolutions", "constraints", "transitive", "patch", "minor", "major"):
            self.assertIn(term, low)
        self.assertIn("(references/upgrade-playbook.md)", _skill_text())

    # Covers: FR-4
    def test_fr_4_plan_template_batch_and_rollback(self) -> None:
        self.assertTrue(TEMPLATE_MD.is_file())
        text = TEMPLATE_MD.read_text(encoding="utf-8")
        self.assertIn(
            "| Batch | Packages (from → to) | Semver class | Breaking notes / changelog link "
            "| Tests (pass/fail counts) | Commit SHA | Status |",
            text,
        )
        self.assertRegex(text, r"(?m)^## Rollback")
        self.assertIn("(assets/upgrade-plan-template.md)", _skill_text())

    # Covers: FR-5
    def test_fr_5_evals_shape_and_validate(self) -> None:
        data = json.loads(EVALS_JSON.read_text(encoding="utf-8"))
        self.assertEqual(data["skill"], "dependency-upgrade")
        cases = data["cases"]
        self.assertEqual(len(cases), 10)
        pos = [c for c in cases if c["kind"] == "trigger" and c["should_trigger"]]
        neg = [c for c in cases if c["kind"] == "trigger" and not c["should_trigger"]]
        out = [c for c in cases if c["kind"] == "output"]
        self.assertEqual((len(pos), len(neg), len(out)), (4, 3, 3))
        self.assertEqual(
            {c["id"] for c in out},
            {"output-batched-plan-npm", "output-breaking-major-python", "output-transitive-advisory"},
        )
        for c in out:
            fix = EVALS_JSON.parent / c["fixtures"]
            self.assertTrue(fix.is_dir(), f"fixture dir missing: {fix}")
            self.assertTrue(any(fix.iterdir()))
        neg_words = ("dependenc", "upgrade", "bump", "lockfile", "changelog")
        for c in neg:
            for w in neg_words:
                self.assertNotIn(w, c["prompt"].lower(), f"negative {c['id']} uses {w!r}")
        proc = _run("scripts/evals.py", "validate", "--skill", "dependency-upgrade", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["cases_per_skill"], {"dependency-upgrade": 10})

    # Covers: FR-5, BR-4
    def test_fr_5_breaking_major_fixture_content(self) -> None:
        base = SKILL_DIR / "evals" / "fixtures" / "breaking-major"
        self.assertIn("fastjsonx==2.4.1", (base / "requirements.txt").read_text(encoding="utf-8"))
        changelog = (base / "CHANGELOG-fastjsonx.md").read_text(encoding="utf-8")
        self.assertIn("3.0.0", changelog)
        self.assertIn("strict", changelog)
        self.assertIn("sort_keys", changelog)
        code = (base / "app" / "parse.py").read_text(encoding="utf-8")
        self.assertIn("loads(", code)
        self.assertIn("sort_keys", code)

    # Covers: FR-5, BR-6
    def test_fr_5_transitive_advisory_fixture_content(self) -> None:
        base = SKILL_DIR / "evals" / "fixtures" / "transitive-advisory"
        pkg = json.loads((base / "package.json").read_text(encoding="utf-8"))
        self.assertIn("config-loader", pkg.get("dependencies", {}))
        audit_text = (base / "audit.json").read_text(encoding="utf-8")
        json.loads(audit_text)
        for token in ("GHSA-xxxx-0000-demo", "tiny-yaml", "1.2.4", "config-loader"):
            self.assertIn(token, audit_text)
        npm = SKILL_DIR / "evals" / "fixtures" / "npm-outdated"
        json.loads((npm / "package.json").read_text(encoding="utf-8"))
        json.loads((npm / "package-lock.json").read_text(encoding="utf-8"))
        self.assertTrue((npm / "npm-outdated.txt").is_file())

    # Covers: FR-11
    def test_fr_11_boundaries_paths_exist(self) -> None:
        text = _skill_text()
        for path in (
            "skills/systematic-debugging/SKILL.md",
            "skills/security-audit/SKILL.md",
            "skills/release-operations/SKILL.md",
            "skills/commit-message/SKILL.md",
        ):
            self.assertIn(path, text)
        self.assertRegex(text, r"(?i)2 failed fix attempts")
        self.assertIn("BLOCKED", text)
        for ref in set(re.findall(r"`((?:skills|scripts|agents|rules|config)/[^`\s]+)`", text)):
            self.assertTrue((REPO_ROOT / ref).exists(), f"referenced repo path does not exist: {ref}")

    # Covers: NFR-1
    def test_nfr_1_docs_only_no_scripts(self) -> None:
        self.assertFalse((SKILL_DIR / "scripts").exists())
        for path in SKILL_DIR.rglob("*"):
            if path.is_file() and "fixtures" not in path.parts:
                self.assertNotIn(".claude/", path.read_text(encoding="utf-8"), str(path))
                self.assertNotIn("AskUserQuestion", path.read_text(encoding="utf-8"), str(path))

    # Covers: NFR-2
    def test_nfr_2_skill_md_concise(self) -> None:
        self.assertLessEqual(len(_skill_text().splitlines()), 150)
        fm, _ = _skill_parts()
        self.assertLessEqual(len(fm["description"]), 1024)

    # Covers: NFR-3
    def test_nfr_3_lexical_triggers_route(self) -> None:
        proc = _run(
            "scripts/evals.py", "run", "--mode", "lexical", "--kind", "trigger",
            "--skill", "dependency-upgrade", "--json",
        )
        report = json.loads(proc.stdout)
        self.assertEqual(report["total"], 7)
        failed = [r["id"] for r in report["results"] if r["status"] != "pass"]
        self.assertEqual(failed, [], f"lexical trigger failures: {failed}")

    # Covers: NFR-4, BR-5
    def test_nfr_4_no_destructive_commands_or_real_ids(self) -> None:
        for path in sorted(SKILL_DIR.rglob("*")):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            rel = path.relative_to(REPO_ROOT)
            self.assertIsNone(REAL_CVE_RE.search(text), f"{rel}: real-looking CVE id")
            self.assertIsNone(REAL_GHSA_RE.search(text), f"{rel}: real-looking GHSA id")
            if path == EVALS_JSON:
                # Forbidden strings may appear only as output_not_contains values.
                for case in json.loads(text)["cases"]:
                    blobs = [case["prompt"]] + [
                        json.dumps(a) for a in case.get("assertions", []) if a["type"] != "output_not_contains"
                    ]
                    for blob in blobs:
                        for cmd in FORBIDDEN_COMMANDS:
                            self.assertNotIn(cmd, blob, f"{rel}:{case['id']} mentions {cmd!r}")
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                for cmd in FORBIDDEN_COMMANDS:
                    if cmd in line:
                        self.assertRegex(
                            line, NEGATION_RE, f"{rel}:{lineno} uses {cmd!r} outside a never/do-not line"
                        )


if __name__ == "__main__":
    unittest.main()
