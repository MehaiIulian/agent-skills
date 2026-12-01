#!/usr/bin/env python3
"""Requirements-to-tests traceability scanner and matrix generator for AI-DLC.

Parses requirement IDs (`BR-n`, `FR-n`, `NFR-n`) from `.aidlc/inception/requirements.md`,
cross-references them against registered work units in `.aidlc/state.json` and test
files in the target repository, and reports coverage, gaps, and orphan references.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

REQ_ID_RE = re.compile(r"\b((?:BR|FR|NFR)-\d+)\b")
# Matches normalized identifiers in test names like test_fr_1_login or test_nfr_2_latency
TEST_NAME_REQ_RE = re.compile(
    r"(?:^|[^a-zA-Z0-9])(?:test[_-])?(br|fr|nfr)[_-](\d+)(?:$|[^0-9])",
    re.IGNORECASE,
)
TABLE_ROW_RE = re.compile(r"^\s*\|\s*`?((?:BR|FR|NFR)-\d+)`?\s*\|(.*)$")
HEADING_OR_BULLET_REQ_RE = re.compile(
    r"^\s*(?:#{1,6}\s+|[-*]\s+)(?:\*\*|`)?((?:BR|FR|NFR)-\d+)(?:\*\*|`)?\s*[:\-–—]\s*(.+)$"
)
DEF_SYMBOL_RE = re.compile(
    r"^\s*(?:async\s+)?(?:def\s+(test_[A-Za-z0-9_]+)|func\s+(Test[A-Za-z0-9_]+)|"
    r"(?:it|test)\s*\(\s*['\"]([^'\"]+)['\"]|fn\s+(test_[A-Za-z0-9_]+))"
)

SKIP_DIRS = {
    ".git",
    ".aidlc",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    "target",
}

TEST_FILE_PATTERNS = (
    re.compile(r"^test_.*\.py$"),
    re.compile(r".*_test\.py$"),
    re.compile(r".*\.(?:test|spec)\.[jt]sx?$"),
    re.compile(r".*_test\.go$"),
    re.compile(r".*Test\.java$"),
    re.compile(r".*Tests?\.cs$"),
    re.compile(r".*_test\.rs$"),
    re.compile(r".*_spec\.rb$"),
)


def parse_req_ids_csv(raw: str) -> list[str]:
    """Parse a comma-separated list of requirement IDs into normalized unique IDs."""
    if not raw:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for token in raw.split(","):
        cleaned = token.strip().upper()
        if not cleaned:
            continue
        if cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def parse_requirements_file(req_path: Path) -> list[dict[str, Any]]:
    """Extract BR-*, FR-*, and NFR-* definitions from requirements.md."""
    if not req_path.is_file():
        return []

    found: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    for lineno, line in enumerate(req_path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
        req_id = ""
        summary = ""
        priority = "Must"
        linked_rules: list[str] = []

        m_table = TABLE_ROW_RE.match(line)
        if m_table:
            req_id = m_table.group(1).upper()
            cells = [c.strip() for c in m_table.group(2).strip().rstrip("|").split("|")]
            # Clean placeholder rows like `<capability>` or `...`
            if req_id.startswith("BR-") and len(cells) >= 2:
                summary = cells[1]
            elif cells:
                summary = cells[0]
            for cell in cells:
                low = cell.lower().strip("`* ")
                if low in ("must", "should", "could", "won't", "wont"):
                    priority = low.capitalize()
            # Linked rules in other cells (exclude self)
            for cell in cells:
                for ref in REQ_ID_RE.findall(cell):
                    if ref != req_id and ref not in linked_rules:
                        linked_rules.append(ref)
        else:
            m_hb = HEADING_OR_BULLET_REQ_RE.match(line)
            if m_hb:
                req_id = m_hb.group(1).upper()
                summary = m_hb.group(2).strip()
                for ref in REQ_ID_RE.findall(summary):
                    if ref != req_id and ref not in linked_rules:
                        linked_rules.append(ref)

        if not req_id:
            continue

        if req_id not in found:
            order.append(req_id)
            found[req_id] = {
                "id": req_id,
                "kind": req_id.split("-", 1)[0],
                "summary": summary,
                "priority": priority,
                "linked_rules": linked_rules,
                "line": lineno,
            }

    return [found[rid] for rid in order]


def _is_test_file(path: Path, project_root: Path) -> bool:
    name = path.name
    if any(pat.match(name) for pat in TEST_FILE_PATTERNS):
        return True
    try:
        rel_parts = [p.lower() for p in path.relative_to(project_root).parts[:-1]]
    except ValueError:
        rel_parts = [p.lower() for p in path.parts[:-1]]
    if any(part in ("tests", "test", "__tests__", "spec") for part in rel_parts):
        return path.suffix.lower() in (".py", ".js", ".ts", ".jsx", ".tsx", ".go", ".java", ".rs", ".rb", ".cs")
    return False


def discover_test_files(project_root: Path, explicit_paths: list[str] | None = None) -> list[Path]:
    """Find test files under project_root or explicit relative paths."""
    files: list[Path] = []
    seen: set[Path] = set()

    if explicit_paths:
        for raw in explicit_paths:
            p = Path(raw)
            target = (p if p.is_absolute() else (project_root / p)).resolve()
            if target.is_file() and target not in seen:
                seen.add(target)
                files.append(target)
            elif target.is_dir():
                for root, dirs, filenames in os.walk(target):
                    dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
                    for fn in sorted(filenames):
                        candidate = (Path(root) / fn).resolve()
                        if candidate not in seen and _is_test_file(candidate, project_root):
                            seen.add(candidate)
                            files.append(candidate)
        return files

    for root, dirs, filenames in os.walk(project_root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for fn in sorted(filenames):
            candidate = (Path(root) / fn).resolve()
            if candidate not in seen and _is_test_file(candidate, project_root):
                seen.add(candidate)
                files.append(candidate)
    return files


def scan_test_file(test_file: Path, project_root: Path) -> list[dict[str, Any]]:
    """Scan a single test file for requirement ID references (explicit tags or test names)."""
    try:
        rel = test_file.relative_to(project_root).as_posix()
    except ValueError:
        rel = test_file.as_posix()

    hits: list[dict[str, Any]] = []
    seen_line_req: set[tuple[int, str]] = set()
    current_symbol = ""

    for lineno, line in enumerate(test_file.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
        m_sym = DEF_SYMBOL_RE.match(line)
        if m_sym:
            current_symbol = next(g for g in m_sym.groups() if g)

        for rid in REQ_ID_RE.findall(line):
            key = (lineno, rid)
            if key not in seen_line_req:
                seen_line_req.add(key)
                hits.append({
                    "req_id": rid,
                    "file": rel,
                    "line": lineno,
                    "symbol": current_symbol,
                    "match": rid,
                })

        for prefix, num in TEST_NAME_REQ_RE.findall(line):
            rid = f"{prefix.upper()}-{num}"
            key = (lineno, rid)
            if key not in seen_line_req:
                seen_line_req.add(key)
                hits.append({
                    "req_id": rid,
                    "file": rel,
                    "line": lineno,
                    "symbol": current_symbol,
                    "match": f"{prefix}_{num}",
                })

    return hits


def build_traceability_report(
    project_root: Path,
    state: dict[str, Any] | None = None,
    *,
    requirements_file: Path | None = None,
    test_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Compute a complete requirements-to-units-to-tests traceability report."""
    req_path = requirements_file or (project_root / ".aidlc" / "inception" / "requirements.md")
    requirements = parse_requirements_file(req_path)
    req_ids = {r["id"] for r in requirements}

    # Map requirement ID -> units claiming it
    req_to_units: dict[str, list[str]] = {r["id"]: [] for r in requirements}
    units = (state or {}).get("units", {})
    orphan_unit_refs: dict[str, list[str]] = {}
    for uid, unit in units.items():
        for rid in unit.get("requirements", []) or []:
            norm = str(rid).strip().upper()
            if norm in req_to_units:
                if uid not in req_to_units[norm]:
                    req_to_units[norm].append(uid)
            elif norm:
                orphan_unit_refs.setdefault(norm, []).append(uid)

    # Scan test files
    test_files = discover_test_files(project_root, explicit_paths=test_paths)
    req_to_tests: dict[str, list[dict[str, Any]]] = {r["id"]: [] for r in requirements}
    orphan_test_refs: dict[str, list[dict[str, Any]]] = {}

    for tf in test_files:
        for hit in scan_test_file(tf, project_root):
            rid = hit["req_id"]
            entry = {
                "file": hit["file"],
                "line": hit["line"],
                "symbol": hit["symbol"],
            }
            if rid in req_to_tests:
                req_to_tests[rid].append(entry)
            else:
                orphan_test_refs.setdefault(rid, []).append(entry)

    matrix: list[dict[str, Any]] = []
    covered_count = 0
    uncovered: list[str] = []
    must_uncovered: list[str] = []
    unassigned: list[str] = []

    for req in requirements:
        rid = req["id"]
        tests = req_to_tests.get(rid, [])
        linked_units = req_to_units.get(rid, [])
        is_covered = len(tests) > 0
        if is_covered:
            covered_count += 1
        else:
            uncovered.append(rid)
            if req["priority"].lower() == "must":
                must_uncovered.append(rid)
        if units and not linked_units:
            unassigned.append(rid)

        matrix.append({
            "id": rid,
            "kind": req["kind"],
            "priority": req["priority"],
            "summary": req["summary"],
            "line": req["line"],
            "linked_rules": req["linked_rules"],
            "units": linked_units,
            "tests": tests,
            "status": "covered" if is_covered else "uncovered",
        })

    total = len(requirements)
    coverage_pct = round((covered_count / total) * 100.0, 1) if total else 100.0

    try:
        req_rel = req_path.relative_to(project_root).as_posix()
    except ValueError:
        req_rel = req_path.as_posix()

    return {
        "requirements_file": req_rel,
        "requirements_file_exists": req_path.is_file(),
        "test_files_scanned": len(test_files),
        "total": total,
        "covered": covered_count,
        "uncovered": uncovered,
        "must_uncovered": must_uncovered,
        "unassigned": unassigned,
        "orphan_test_refs": orphan_test_refs,
        "orphan_unit_refs": orphan_unit_refs,
        "coverage_pct": coverage_pct,
        "matrix": matrix,
    }


def render_traceability_markdown(report: dict[str, Any]) -> str:
    """Render a traceability report as Markdown for `.aidlc/construction/traceability-matrix.md`."""
    lines = [
        "# Requirements-to-Tests Traceability Matrix",
        "",
        f"- **Requirements File**: `{report['requirements_file']}`",
        f"- **Test Files Scanned**: `{report['test_files_scanned']}`",
        f"- **Coverage**: `{report['covered']}/{report['total']}` (`{report['coverage_pct']}%`)",
        f"- **Uncovered Requirements**: {', '.join(f'`{r}`' for r in report['uncovered']) or 'none'}",
        f"- **Uncovered Must Requirements**: {', '.join(f'`{r}`' for r in report['must_uncovered']) or 'none'}",
        "",
        "| Requirement | Priority | Units | Linked Tests | Status |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for row in report["matrix"]:
        unit_str = ", ".join(f"`{u}`" for u in row["units"]) or "-"
        if row["tests"]:
            test_labels = [
                f"`{t['file']}:{t['line']}`" + (f" ({t['symbol']})" if t["symbol"] else "")
                for t in row["tests"][:5]
            ]
            if len(row["tests"]) > 5:
                test_labels.append(f"+{len(row['tests']) - 5} more")
            test_str = ", ".join(test_labels)
        else:
            test_str = "_none_"
        status_badge = "COVERED" if row["status"] == "covered" else "UNCOVERED"
        lines.append(
            f"| `{row['id']}` | {row['priority']} | {unit_str} | {test_str} | {status_badge} |"
        )

    if report["orphan_test_refs"]:
        lines.extend(["", "## Orphan Test References (Not Defined in Requirements)", ""])
        for rid, hits in sorted(report["orphan_test_refs"].items()):
            locs = ", ".join(f"`{h['file']}:{h['line']}`" for h in hits[:5])
            lines.append(f"- `{rid}`: {locs}")

    if report["unassigned"]:
        lines.extend(["", "## Requirements Not Assigned to Any Work Unit", ""])
        lines.append("- " + ", ".join(f"`{r}`" for r in report["unassigned"]))

    lines.append("")
    return "\n".join(lines)
