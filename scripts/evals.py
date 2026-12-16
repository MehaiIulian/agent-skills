#!/usr/bin/env python3
"""Skill behavioral eval validator and runner for AI-DLC Agent Skills.

Supports:
  - `validate`: schema, regex, fixture, and coverage checks across all skills/*/evals/evals.json
  - `list`: inspect skills and eval case counts
  - `run`: execute trigger and output evals via `--runner-cmd` (and optional `--judge-cmd`),
           or run offline `--mode dry-run` / `--mode lexical` routing checks with no API key.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT_DEFAULT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _frontmatter import KEBAB_CASE_RE, discover_skills, parse_frontmatter

ALLOWED_ASSERTION_TYPES = {
    "output_contains": {"required": {"type", "value"}, "optional": {"ignore_case"}},
    "output_not_contains": {"required": {"type", "value"}, "optional": {"ignore_case"}},
    "output_matches": {"required": {"type", "pattern"}, "optional": set()},
    "file_exists": {"required": {"type", "path"}, "optional": set()},
    "file_contains": {"required": {"type", "path", "value"}, "optional": {"ignore_case"}},
    "command_succeeds": {"required": {"type", "command"}, "optional": {"timeout"}},
    "rubric": {"required": {"type", "criteria"}, "optional": set()},
}

MIN_POSITIVE_TRIGGERS = 2
MIN_NEGATIVE_TRIGGERS = 2
MIN_OUTPUT_CASES = 2

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "for", "from",
    "have", "how", "i", "in", "into", "is", "it", "its", "me", "my", "of", "on",
    "or", "our", "please", "should", "that", "the", "their", "them", "there",
    "this", "to", "us", "use", "using", "want", "we", "what", "when", "with",
    "would", "you", "your",
}


def _stem(token: str) -> str:
    """Lightweight deterministic suffix normalizer for offline lexical matching."""
    if len(token) <= 3 or token.isdigit():
        return token
    for suffix, repl in (
        ("ational", "ate"),
        ("ization", "ize"),
        ("ation", ""),
        ("tion", ""),
        ("ies", "y"),
        ("ied", "y"),
        ("ally", "al"),
        ("ly", ""),
    ):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            token = token[: -len(suffix)] + repl
            break
    if token.endswith(("sses", "xes", "zes", "ches", "shes")) and len(token) > 4:
        token = token[:-2]
    elif token.endswith("s") and not token.endswith(("ss", "us", "is")) and len(token) > 3:
        token = token[:-1]
    if token.endswith("ing") and len(token) > 5:
        token = token[:-3]
        if len(token) >= 3 and token[-1] == token[-2] and token[-1] not in ("l", "s", "z"):
            token = token[:-1]
    elif token.endswith("ed") and len(token) > 4:
        token = token[:-2]
        if len(token) >= 3 and token[-1] == token[-2] and token[-1] not in ("l", "s", "z"):
            token = token[:-1]
    if token.endswith("e") and len(token) > 3 and not token.endswith(("ee", "ie", "ye")):
        token = token[:-1]
    return token


def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return [_stem(t) for t in tokens if len(t) > 1 and t not in _STOPWORDS]


def load_skill_catalog(repo_root: Path) -> list[dict[str, str]]:
    catalog: list[dict[str, str]] = []
    for name in sorted(discover_skills(repo_root)):
        skill_md = repo_root / "skills" / name / "SKILL.md"
        fm, _ = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
        desc = str((fm or {}).get("description", "")).strip()
        catalog.append({"name": name, "description": desc, "path": str(skill_md)})
    return catalog


def discover_eval_files(repo_root: Path, skill_filter: str | None = None) -> dict[str, Path]:
    skills_dir = repo_root / "skills"
    found: dict[str, Path] = {}
    if not skills_dir.is_dir():
        return found
    for entry in sorted(skills_dir.iterdir()):
        if not entry.is_dir():
            continue
        if skill_filter and entry.name != skill_filter:
            continue
        eval_file = entry / "evals" / "evals.json"
        if eval_file.is_file():
            found[entry.name] = eval_file
    return found


def validate_eval_file(skill_name: str, eval_file: Path) -> list[str]:
    """Validate a single skills/<name>/evals/evals.json file. Returns error strings."""
    errors: list[str] = []
    rel = f"skills/{skill_name}/evals/evals.json"
    try:
        data = json.loads(eval_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"{rel}: invalid JSON: {exc}"]

    if not isinstance(data, dict):
        return [f"{rel}: root must be a JSON object"]

    if data.get("skill") != skill_name:
        errors.append(f"{rel}: 'skill' must equal folder name '{skill_name}', got {data.get('skill')!r}")
    if data.get("version") != 1:
        errors.append(f"{rel}: 'version' must be integer 1, got {data.get('version')!r}")

    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        errors.append(f"{rel}: 'cases' must be a non-empty array")
        return errors

    seen_ids: set[str] = set()
    pos_triggers = 0
    neg_triggers = 0
    output_cases = 0

    for idx, case in enumerate(cases):
        prefix = f"{rel}[{idx}]"
        if not isinstance(case, dict):
            errors.append(f"{prefix}: case must be a JSON object")
            continue
        cid = case.get("id")
        if not isinstance(cid, str) or not KEBAB_CASE_RE.match(cid):
            errors.append(f"{prefix}: 'id' must be lowercase kebab-case, got {cid!r}")
        elif cid in seen_ids:
            errors.append(f"{prefix}: duplicate case id '{cid}'")
        else:
            seen_ids.add(cid)
            prefix = f"{rel}:{cid}"

        kind = case.get("kind")
        prompt = case.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            errors.append(f"{prefix}: 'prompt' must be a non-empty string")

        if kind == "trigger":
            st = case.get("should_trigger")
            if not isinstance(st, bool):
                errors.append(f"{prefix}: trigger case requires boolean 'should_trigger'")
            else:
                if st:
                    pos_triggers += 1
                else:
                    neg_triggers += 1
            extra = set(case.keys()) - {"id", "kind", "prompt", "should_trigger"}
            if extra:
                errors.append(f"{prefix}: unexpected keys for trigger case: {sorted(extra)}")
        elif kind == "output":
            output_cases += 1
            extra = set(case.keys()) - {"id", "kind", "prompt", "fixtures", "assertions"}
            if extra:
                errors.append(f"{prefix}: unexpected keys for output case: {sorted(extra)}")

            fixtures = case.get("fixtures")
            if fixtures is not None:
                if not isinstance(fixtures, str) or not fixtures.strip() or Path(fixtures).is_absolute():
                    errors.append(f"{prefix}: 'fixtures' must be a relative path string")
                else:
                    evals_root = eval_file.parent.resolve()
                    fix_dir = (evals_root / fixtures).resolve()
                    try:
                        fix_dir.relative_to(evals_root)
                    except ValueError:
                        errors.append(f"{prefix}: 'fixtures' escapes evals/ directory: {fixtures}")
                    else:
                        if not fix_dir.is_dir():
                            errors.append(f"{prefix}: fixtures directory does not exist: {fixtures}")

            assertions = case.get("assertions")
            if not isinstance(assertions, list) or len(assertions) < 2:
                errors.append(f"{prefix}: output case must have at least 2 assertions")
            else:
                det_count = 0
                for a_idx, assertion in enumerate(assertions):
                    aprefix = f"{prefix}.assertions[{a_idx}]"
                    if not isinstance(assertion, dict):
                        errors.append(f"{aprefix}: assertion must be an object")
                        continue
                    a_type = assertion.get("type")
                    spec = ALLOWED_ASSERTION_TYPES.get(a_type)  # type: ignore[arg-type]
                    if spec is None:
                        errors.append(f"{aprefix}: unsupported assertion type {a_type!r}")
                        continue
                    keys = set(assertion.keys())
                    missing = spec["required"] - keys
                    unknown = keys - (spec["required"] | spec["optional"])
                    if missing:
                        errors.append(f"{aprefix}: missing required keys {sorted(missing)}")
                    if unknown:
                        errors.append(f"{aprefix}: unknown keys {sorted(unknown)}")
                    if a_type != "rubric":
                        det_count += 1
                    if a_type in ("output_contains", "output_not_contains", "file_contains"):
                        if not isinstance(assertion.get("value"), str) or not assertion["value"]:
                            errors.append(f"{aprefix}: 'value' must be a non-empty string")
                        if "ignore_case" in assertion and not isinstance(assertion["ignore_case"], bool):
                            errors.append(f"{aprefix}: 'ignore_case' must be boolean")
                    if a_type in ("file_exists", "file_contains"):
                        if not isinstance(assertion.get("path"), str) or not assertion["path"].strip():
                            errors.append(f"{aprefix}: 'path' must be a non-empty string")
                    if a_type == "output_matches":
                        pat = assertion.get("pattern")
                        if not isinstance(pat, str) or not pat:
                            errors.append(f"{aprefix}: 'pattern' must be a non-empty regex string")
                        else:
                            try:
                                re.compile(pat, re.MULTILINE | re.IGNORECASE)
                            except re.error as exc:
                                errors.append(f"{aprefix}: invalid regex {pat!r}: {exc}")
                    if a_type == "command_succeeds":
                        cmd = assertion.get("command")
                        if (
                            not isinstance(cmd, list)
                            or not cmd
                            or not all(isinstance(c, str) and c for c in cmd)
                        ):
                            errors.append(f"{aprefix}: 'command' must be a non-empty list of strings")
                        if "timeout" in assertion and (
                            not isinstance(assertion["timeout"], (int, float)) or assertion["timeout"] <= 0
                        ):
                            errors.append(f"{aprefix}: 'timeout' must be a positive number")
                    if a_type == "rubric":
                        if not isinstance(assertion.get("criteria"), str) or not assertion["criteria"].strip():
                            errors.append(f"{aprefix}: 'criteria' must be a non-empty string")
                if det_count < 1:
                    errors.append(f"{prefix}: output case must have at least 1 deterministic (non-rubric) assertion")
        else:
            errors.append(f"{prefix}: 'kind' must be 'trigger' or 'output', got {kind!r}")

    if pos_triggers < MIN_POSITIVE_TRIGGERS:
        errors.append(f"{rel}: needs >= {MIN_POSITIVE_TRIGGERS} positive trigger cases, found {pos_triggers}")
    if neg_triggers < MIN_NEGATIVE_TRIGGERS:
        errors.append(f"{rel}: needs >= {MIN_NEGATIVE_TRIGGERS} negative trigger cases, found {neg_triggers}")
    if output_cases < MIN_OUTPUT_CASES:
        errors.append(f"{rel}: needs >= {MIN_OUTPUT_CASES} output cases, found {output_cases}")

    return errors


def validate_all_evals(repo_root: Path, skill_filter: str | None = None) -> tuple[int, list[str], dict[str, int]]:
    skills = sorted(discover_skills(repo_root))
    if skill_filter:
        skills = [k for k in skills if k == skill_filter]

    errors: list[str] = []
    counts: dict[str, int] = {}

    for skill_name in sorted(skills):
        eval_file = repo_root / "skills" / skill_name / "evals" / "evals.json"
        if not eval_file.is_file():
            errors.append(f"skills/{skill_name}: missing evals/evals.json")
            counts[skill_name] = 0
            continue
        file_errors = validate_eval_file(skill_name, eval_file)
        errors.extend(file_errors)
        try:
            data = json.loads(eval_file.read_text(encoding="utf-8"))
            counts[skill_name] = len(data.get("cases", [])) if isinstance(data, dict) else 0
        except (OSError, json.JSONDecodeError):
            counts[skill_name] = 0

    return len(skills), errors, counts


def _lexical_rank_skills(prompt: str, catalog: list[dict[str, str]], top_k: int = 2) -> list[str]:
    """Offline TF-IDF cosine baseline for trigger routing when no LLM runner is provided."""
    docs = {
        item["name"]: _tokenize(
            (item["name"].replace("-", " ") + " ") * 2 + item["description"]
        )
        for item in catalog
    }
    n_docs = max(len(docs), 1)
    df: Counter[str] = Counter()
    for toks in docs.values():
        for t in set(toks):
            df[t] += 1

    q_toks = _tokenize(prompt)
    if not q_toks:
        return []
    q_tf = Counter(q_toks)

    scores: list[tuple[float, str]] = []
    for name, toks in docs.items():
        if not toks:
            continue
        d_tf = Counter(toks)
        dot = 0.0
        q_norm = 0.0
        d_norm = 0.0
        for tok, cnt in q_tf.items():
            idf = math.log((n_docs + 1) / (df.get(tok, 0) + 1)) + 1.0
            w_q = cnt * idf
            q_norm += w_q * w_q
            if tok in d_tf:
                dot += w_q * (d_tf[tok] * idf)
        for tok, cnt in d_tf.items():
            idf = math.log((n_docs + 1) / (df.get(tok, 0) + 1)) + 1.0
            w_d = cnt * idf
            d_norm += w_d * w_d
        sim = dot / (math.sqrt(q_norm) * math.sqrt(d_norm)) if q_norm > 0 and d_norm > 0 else 0.0
        if sim > 0:
            scores.append((sim, name))

    scores.sort(key=lambda pair: (-pair[0], pair[1]))
    if not scores:
        return []
    best = scores[0][0]
    selected = [name for score, name in scores[:top_k] if score >= max(0.08, best * 0.65)]
    return selected


def _invoke_external_cmd(cmd_str: str, payload: dict[str, Any], cwd: Path, timeout: float = 180.0) -> tuple[int, str, str]:
    argv = shlex.split(cmd_str)
    proc = subprocess.run(
        argv,
        cwd=str(cwd),
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def evaluate_assertion(
    assertion: dict[str, Any],
    *,
    output: str,
    workspace: Path,
    prompt: str = "",
    judge_cmd: str | None = None,
) -> dict[str, Any]:
    """Evaluate a single output assertion. Returns {type, status, detail}."""
    a_type = assertion["type"]

    if a_type == "output_contains":
        val = assertion["value"]
        ignore_case = assertion.get("ignore_case", True)
        hay = output.lower() if ignore_case else output
        needle = val.lower() if ignore_case else val
        ok = needle in hay
        return {
            "type": a_type,
            "status": "pass" if ok else "fail",
            "detail": f"contains {val!r}" if ok else f"missing {val!r}",
        }

    if a_type == "output_not_contains":
        val = assertion["value"]
        ignore_case = assertion.get("ignore_case", True)
        hay = output.lower() if ignore_case else output
        needle = val.lower() if ignore_case else val
        ok = needle not in hay
        return {
            "type": a_type,
            "status": "pass" if ok else "fail",
            "detail": f"absent {val!r}" if ok else f"unexpectedly contains {val!r}",
        }

    if a_type == "output_matches":
        pat = assertion["pattern"]
        ok = bool(re.search(pat, output, re.MULTILINE | re.IGNORECASE))
        return {
            "type": a_type,
            "status": "pass" if ok else "fail",
            "detail": f"matched /{pat}/" if ok else f"did not match /{pat}/",
        }

    if a_type == "file_exists":
        target = (workspace / assertion["path"]).resolve()
        try:
            target.relative_to(workspace.resolve())
        except ValueError:
            return {"type": a_type, "status": "fail", "detail": f"path escapes workspace: {assertion['path']}"}
        ok = target.is_file()
        return {
            "type": a_type,
            "status": "pass" if ok else "fail",
            "detail": f"exists: {assertion['path']}" if ok else f"missing file: {assertion['path']}",
        }

    if a_type == "file_contains":
        target = (workspace / assertion["path"]).resolve()
        try:
            target.relative_to(workspace.resolve())
        except ValueError:
            return {"type": a_type, "status": "fail", "detail": f"path escapes workspace: {assertion['path']}"}
        if not target.is_file():
            return {"type": a_type, "status": "fail", "detail": f"missing file: {assertion['path']}"}
        content = target.read_text(encoding="utf-8", errors="replace")
        val = assertion["value"]
        ignore_case = assertion.get("ignore_case", True)
        ok = (val.lower() in content.lower()) if ignore_case else (val in content)
        return {
            "type": a_type,
            "status": "pass" if ok else "fail",
            "detail": f"{assertion['path']} contains {val!r}" if ok else f"{assertion['path']} missing {val!r}",
        }

    if a_type == "command_succeeds":
        cmd = assertion["command"]
        timeout = float(assertion.get("timeout", 120))
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(workspace),
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
            ok = proc.returncode == 0
            detail = f"exit 0 ({' '.join(cmd)})" if ok else f"exit {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:200]}"
            return {"type": a_type, "status": "pass" if ok else "fail", "detail": detail}
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"type": a_type, "status": "fail", "detail": f"command error: {exc}"}

    if a_type == "rubric":
        if not judge_cmd:
            return {"type": a_type, "status": "skipped", "detail": "no --judge-cmd configured"}
        rc, stdout, stderr = _invoke_external_cmd(
            judge_cmd,
            {
                "prompt": prompt,
                "output": output,
                "criteria": assertion["criteria"],
                "workspace": str(workspace),
            },
            cwd=workspace,
        )
        if rc != 0:
            return {"type": a_type, "status": "fail", "detail": f"judge exited {rc}: {stderr.strip()[:200]}"}
        try:
            verdict = json.loads(stdout)
            ok = bool(verdict.get("pass"))
            reason = str(verdict.get("reason", ""))
            return {"type": a_type, "status": "pass" if ok else "fail", "detail": reason or ("pass" if ok else "fail")}
        except json.JSONDecodeError:
            return {"type": a_type, "status": "fail", "detail": f"judge returned invalid JSON: {stdout.strip()[:120]}"}

    return {"type": a_type, "status": "fail", "detail": f"unknown assertion type: {a_type}"}


def run_evals(
    repo_root: Path,
    *,
    skill_filter: str | None = None,
    kind_filter: str = "all",
    case_filter: str | None = None,
    mode: str = "dry-run",
    runner_cmd: str | None = None,
    judge_cmd: str | None = None,
) -> dict[str, Any]:
    if runner_cmd:
        mode = "exec"

    catalog = load_skill_catalog(repo_root)
    eval_files = discover_eval_files(repo_root, skill_filter=skill_filter)
    results: list[dict[str, Any]] = []

    for skill_name, eval_file in sorted(eval_files.items()):
        data = json.loads(eval_file.read_text(encoding="utf-8"))
        skill_md = repo_root / "skills" / skill_name / "SKILL.md"
        for case in data.get("cases", []):
            cid = case["id"]
            kind = case["kind"]
            if kind_filter != "all" and kind != kind_filter:
                continue
            if case_filter and cid != case_filter:
                continue

            if kind == "trigger":
                expected = bool(case["should_trigger"])
                if mode == "exec" and runner_cmd:
                    with tempfile.TemporaryDirectory(prefix="aidlc-eval-") as tmp:
                        rc, stdout, stderr = _invoke_external_cmd(
                            runner_cmd,
                            {
                                "kind": "trigger",
                                "skill": skill_name,
                                "case_id": cid,
                                "prompt": case["prompt"],
                                "available_skills": [
                                    {"name": c["name"], "description": c["description"]} for c in catalog
                                ],
                            },
                            cwd=Path(tmp),
                        )
                    if rc != 0:
                        results.append({
                            "skill": skill_name,
                            "id": cid,
                            "kind": kind,
                            "status": "fail",
                            "detail": f"runner exited {rc}: {stderr.strip()[:200]}",
                        })
                        continue
                    try:
                        resp = json.loads(stdout)
                        selected = [str(s) for s in resp.get("selected_skills", [])]
                    except json.JSONDecodeError:
                        selected = [tok.strip() for tok in stdout.splitlines() if tok.strip()]
                    triggered = skill_name in selected
                    ok = triggered == expected
                    results.append({
                        "skill": skill_name,
                        "id": cid,
                        "kind": kind,
                        "status": "pass" if ok else "fail",
                        "expected": expected,
                        "triggered": triggered,
                        "selected_skills": selected,
                    })
                elif mode == "lexical":
                    selected = _lexical_rank_skills(case["prompt"], catalog)
                    triggered = skill_name in selected
                    ok = triggered == expected
                    results.append({
                        "skill": skill_name,
                        "id": cid,
                        "kind": kind,
                        "status": "pass" if ok else "fail",
                        "expected": expected,
                        "triggered": triggered,
                        "selected_skills": selected,
                    })
                else:
                    results.append({
                        "skill": skill_name,
                        "id": cid,
                        "kind": kind,
                        "status": "skipped",
                        "detail": "dry-run (pass --mode lexical or --runner-cmd to grade)",
                    })

            elif kind == "output":
                with tempfile.TemporaryDirectory(prefix="aidlc-eval-") as tmp:
                    ws = Path(tmp) / "workspace"
                    fixtures = case.get("fixtures")
                    if fixtures:
                        shutil.copytree(eval_file.parent / fixtures, ws)
                    else:
                        ws.mkdir(parents=True, exist_ok=True)

                    if mode != "exec" or not runner_cmd:
                        results.append({
                            "skill": skill_name,
                            "id": cid,
                            "kind": kind,
                            "status": "skipped",
                            "detail": f"dry-run ok (fixture={'yes' if fixtures else 'no'}, assertions={len(case['assertions'])})",
                        })
                        continue

                    rc, stdout, stderr = _invoke_external_cmd(
                        runner_cmd,
                        {
                            "kind": "output",
                            "skill": skill_name,
                            "skill_md_path": str(skill_md),
                            "case_id": cid,
                            "prompt": case["prompt"],
                            "workspace": str(ws),
                        },
                        cwd=ws,
                    )
                    if rc != 0:
                        results.append({
                            "skill": skill_name,
                            "id": cid,
                            "kind": kind,
                            "status": "fail",
                            "detail": f"runner exited {rc}: {stderr.strip()[:200]}",
                        })
                        continue

                    output_text = stdout
                    try:
                        parsed = json.loads(stdout)
                        if isinstance(parsed, dict) and "output" in parsed:
                            output_text = str(parsed["output"])
                    except json.JSONDecodeError:
                        pass

                    assertion_results = [
                        evaluate_assertion(
                            a,
                            output=output_text,
                            workspace=ws,
                            prompt=case["prompt"],
                            judge_cmd=judge_cmd,
                        )
                        for a in case["assertions"]
                    ]
                    failed = [r for r in assertion_results if r["status"] == "fail"]
                    results.append({
                        "skill": skill_name,
                        "id": cid,
                        "kind": kind,
                        "status": "fail" if failed else "pass",
                        "assertions": assertion_results,
                    })

    passed = sum(1 for r in results if r["status"] == "pass")
    failed = sum(1 for r in results if r["status"] == "fail")
    skipped = sum(1 for r in results if r["status"] == "skipped")
    return {
        "mode": mode,
        "total": len(results),
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "results": results,
    }


def cmd_validate(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    skill_count, errors, counts = validate_all_evals(repo_root, skill_filter=args.skill)
    total_cases = sum(counts.values())
    if args.json:
        print(json.dumps({
            "skills": skill_count,
            "total_cases": total_cases,
            "cases_per_skill": counts,
            "errors": errors,
        }, indent=2))
    else:
        for err in errors:
            print(f"[ERROR] {err}", file=sys.stderr)
        print(f"Eval validation: {skill_count} skill(s), {total_cases} case(s) | {len(errors)} error(s)")
    return 1 if errors else 0


def cmd_list(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    eval_files = discover_eval_files(repo_root, skill_filter=args.skill)
    summary: dict[str, Any] = {}
    for skill_name, eval_file in sorted(eval_files.items()):
        data = json.loads(eval_file.read_text(encoding="utf-8"))
        cases = data.get("cases", [])
        if args.kind != "all":
            cases = [c for c in cases if c.get("kind") == args.kind]
        summary[skill_name] = {
            "total": len(cases),
            "trigger_pos": sum(1 for c in cases if c.get("kind") == "trigger" and c.get("should_trigger") is True),
            "trigger_neg": sum(1 for c in cases if c.get("kind") == "trigger" and c.get("should_trigger") is False),
            "output": sum(1 for c in cases if c.get("kind") == "output"),
            "ids": [c.get("id") for c in cases],
        }
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        for skill_name, info in summary.items():
            print(
                f"{skill_name:26s} total={info['total']:2d} "
                f"(trigger +{info['trigger_pos']}/-{info['trigger_neg']}, output={info['output']})"
            )
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    _, errors, _ = validate_all_evals(repo_root, skill_filter=args.skill)
    if errors:
        for err in errors:
            print(f"[ERROR] {err}", file=sys.stderr)
        return 1

    report = run_evals(
        repo_root,
        skill_filter=args.skill,
        kind_filter=args.kind,
        case_filter=args.case,
        mode=args.mode,
        runner_cmd=args.runner_cmd,
        judge_cmd=args.judge_cmd,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for r in report["results"]:
            tag = r["status"].upper()
            extra = ""
            if r["kind"] == "trigger" and "selected_skills" in r:
                extra = f" expected={r['expected']} selected={r['selected_skills']}"
            elif r.get("detail"):
                extra = f" — {r['detail']}"
            elif r.get("assertions"):
                fails = [a["detail"] for a in r["assertions"] if a["status"] == "fail"]
                if fails:
                    extra = f" — {'; '.join(fails)}"
            print(f"[{tag:7s}] {r['skill']}/{r['id']} ({r['kind']}){extra}")
        print(
            f"\nSummary (mode={report['mode']}): "
            f"{report['passed']} passed, {report['failed']} failed, {report['skipped']} skipped "
            f"(total {report['total']})"
        )
    return 1 if report["failed"] > 0 else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate and run AI-DLC skill behavioral evals.")
    parser.add_argument("--repo-root", default=str(REPO_ROOT_DEFAULT))
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate all skills/*/evals/evals.json files.")
    p_val.add_argument("--skill", default=None)
    p_val.add_argument("--json", action="store_true")

    p_list = sub.add_parser("list", help="List available skill eval cases.")
    p_list.add_argument("--skill", default=None)
    p_list.add_argument("--kind", choices=["all", "trigger", "output"], default="all")
    p_list.add_argument("--json", action="store_true")

    p_run = sub.add_parser("run", help="Run skill evals.")
    p_run.add_argument("--skill", default=None)
    p_run.add_argument("--kind", choices=["all", "trigger", "output"], default="all")
    p_run.add_argument("--case", default=None)
    p_run.add_argument("--mode", choices=["dry-run", "lexical", "exec"], default="dry-run")
    p_run.add_argument("--runner-cmd", default=None, help="External agent runner command (implies --mode exec).")
    p_run.add_argument("--judge-cmd", default=None, help="Optional LLM judge command for rubric assertions.")
    p_run.add_argument("--json", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "validate": cmd_validate,
        "list": cmd_list,
        "run": cmd_run,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
