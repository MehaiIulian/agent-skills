#!/usr/bin/env python3
"""Manage .aidlc/ project workflow state, gates, work units, and handoff ledger."""

from __future__ import annotations

import argparse
import json
import posixpath
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPT_DIR.parent

VALID_PHASES = ("triage", "inception", "construction", "operation", "completed")
VALID_MODES = ("strict", "balanced", "autonomous")
VALID_DEPTHS = ("auto", "fast-track", "standard", "deep")
VALID_UNIT_STATUSES = ("pending", "in_progress", "in_review", "approved", "blocked")
VALID_HANDOFF_STATUSES = (
    "READY",
    "BLOCKED",
    "NEEDS_REVIEW",
    "APPROVED",
    "CHANGES_REQUESTED",
)
VALID_APPROVERS = ("human", "verifier", "auto")
ALLOWED_ROLLBACK_TRANSITIONS: dict[str, set[str]] = {
    "construction": {"inception"},
    "operation": {"construction", "inception"},
}
VALID_ROLLBACK_TRIGGERS = (
    "orchestrator",
    "verifier",
    "security",
    "operator",
    "developer",
    "architect",
    "human",
)

DEFAULT_GATE_MATRIX: dict[str, dict[str, str]] = {
    "strict": {
        "inception_to_construction": "human",
        "construction_to_operation": "human",
        "operation_to_completed": "human",
    },
    "balanced": {
        "inception_to_construction": "human",
        "construction_to_operation": "verifier",
        "operation_to_completed": "human",
    },
    "autonomous": {
        "inception_to_construction": "auto",
        "construction_to_operation": "verifier",
        "operation_to_completed": "auto",
    },
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_plugin_defaults() -> dict[str, Any]:
    cfg_path = PLUGIN_ROOT / "config" / "config.json"
    if cfg_path.is_file():
        return json.loads(cfg_path.read_text(encoding="utf-8"))
    return {}


def aidlc_dir(project: Path) -> Path:
    return project / ".aidlc"


def state_path(project: Path) -> Path:
    return aidlc_dir(project) / "state.json"


def load_state(project: Path) -> dict[str, Any]:
    p = state_path(project)
    if not p.is_file():
        raise FileNotFoundError(
            f"No .aidlc/state.json found in {project}. Run 'state.py init' first."
        )
    return json.loads(p.read_text(encoding="utf-8"))


def save_state(project: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = utc_now()
    p = state_path(project)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def gate_policy(mode: str, transition_key: str) -> str:
    cfg = load_plugin_defaults()
    modes = cfg.get("governance", {}).get("modes", {})
    if mode in modes and transition_key in modes[mode].get("gates", {}):
        return modes[mode]["gates"][transition_key]
    return DEFAULT_GATE_MATRIX[mode][transition_key]


def allow_fast_track_skip_inception(mode: str) -> bool:
    cfg = load_plugin_defaults()
    modes = cfg.get("governance", {}).get("modes", {})
    if mode in modes and "allow_fast_track_skip_inception" in modes[mode]:
        return bool(modes[mode]["allow_fast_track_skip_inception"])
    return mode != "strict"


def cmd_init(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    base = aidlc_dir(project)
    if state_path(project).is_file() and not args.force:
        print(
            f"Error: {state_path(project)} already exists. Pass --force to reinitialize.",
            file=sys.stderr,
        )
        return 1

    cfg = load_plugin_defaults()
    gov = cfg.get("governance", {})
    mode = args.mode or gov.get("mode", "balanced")
    depth = args.depth or gov.get("default_depth", "auto")

    for sub in ("inception", "construction", "operation", "handoffs", "rollbacks"):
        (base / sub).mkdir(parents=True, exist_ok=True)

    initial_phase = "triage" if depth == "auto" else "inception"
    if depth == "fast-track" and allow_fast_track_skip_inception(mode):
        initial_phase = "construction"

    now = utc_now()
    state: dict[str, Any] = {
        "version": "1.0.0",
        "title": args.title,
        "intent": args.intent or "",
        "mode": mode,
        "depth": depth,
        "triage_rationale": "",
        "phase": initial_phase,
        "created_at": now,
        "updated_at": now,
        "gates": {
            "inception_to_construction": {"status": "pending", "approved_by": None, "at": None, "notes": ""},
            "construction_to_operation": {"status": "pending", "approved_by": None, "at": None, "notes": ""},
            "operation_to_completed": {"status": "pending", "approved_by": None, "at": None, "notes": ""},
        },
        "units": {},
        "handoffs": [],
        "rollbacks": [],
        "pending_rollback_review": None,
    }
    save_state(project, state)
    print(
        f"Initialized AI-DLC workspace at {base} "
        f"(mode={mode}, depth={depth}, phase={initial_phase})."
    )
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    state = load_state(project)
    state["depth"] = args.depth
    state["triage_rationale"] = args.rationale

    if args.depth == "fast-track" and allow_fast_track_skip_inception(state["mode"]):
        state["phase"] = "construction"
        state["gates"]["inception_to_construction"] = {
            "status": "skipped_fast_track",
            "approved_by": "auto",
            "at": utc_now(),
            "notes": f"Fast-track triage: {args.rationale}",
        }
    else:
        state["phase"] = "inception"

    save_state(project, state)
    print(
        f"Triage complete: depth={state['depth']}, mode={state['mode']}, "
        f"phase={state['phase']}."
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    state = load_state(project)
    if args.json:
        print(json.dumps(state, indent=2))
        return 0

    print(f"Title  : {state['title']}")
    print(f"Phase  : {state['phase']} (mode={state['mode']}, depth={state['depth']})")
    if state.get("triage_rationale"):
        print(f"Triage : {state['triage_rationale']}")
    print("Gates  :")
    for g_name, g_info in state["gates"].items():
        print(
            f"  - {g_name}: {g_info['status']} "
            f"(by={g_info.get('approved_by') or '-'}, at={g_info.get('at') or '-'})"
        )
    print(f"Units  : {len(state['units'])}")
    for uid, unit in state["units"].items():
        print(
            f"  - [{uid}] {unit['title']} ({unit['status']}) "
            f"owner={unit['owner']} files={','.join(unit['files']) or '-'}"
        )
    print(f"Handoffs: {len(state['handoffs'])}")
    for h in state["handoffs"][-5:]:
        print(
            f"  - {h['id']} {h['from']} -> {h['to']} [{h['status']}] "
            f"{h['summary']}"
        )
    rollbacks = state.get("rollbacks", [])
    print(f"Rollbacks: {len(rollbacks)}")
    pending_rb = state.get("pending_rollback_review")
    if isinstance(pending_rb, dict):
        print(
            f"Pending Rollback Review: {pending_rb.get('id', 'rollback')} "
            f"({pending_rb.get('from_phase')} -> {pending_rb.get('to_phase')}) — "
            f"{pending_rb.get('reason', '')} [artifact: {pending_rb.get('artifact', '')}]"
        )
    return 0


def _norm_file(path_str: str) -> str:
    cleaned = path_str.strip().replace("\\", "/")
    if not cleaned:
        return ""
    normed = posixpath.normpath(cleaned)
    if normed == ".":
        return ""
    while normed.startswith("./"):
        normed = normed[2:]
    return normed.lstrip("/")


def _is_transitive_dep(
    units: dict[str, dict[str, Any]], start_deps: list[str], target_id: str
) -> bool:
    visited: set[str] = set()
    stack = list(start_deps)
    while stack:
        cur = stack.pop()
        if cur == target_id:
            return True
        if cur in visited:
            continue
        visited.add(cur)
        other = units.get(cur)
        if other:
            stack.extend(other.get("depends_on", []))
    return False


def _units_are_serialized(
    units: dict[str, dict[str, Any]],
    unit_id: str,
    unit_deps: list[str],
    unit_wave: int | None,
    other_id: str,
    other: dict[str, Any],
) -> bool:
    if _is_transitive_dep(units, unit_deps, other_id):
        return True
    if _is_transitive_dep(units, other.get("depends_on", []), unit_id):
        return True
    other_wave = other.get("wave")
    if unit_wave is not None and other_wave is not None and unit_wave != other_wave:
        return True
    return False


def cmd_register_unit(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    state = load_state(project)
    files = [_norm_file(f) for f in args.files.split(",") if _norm_file(f)]
    skills = [s.strip() for s in args.skills.split(",") if s.strip()] if args.skills else []
    depends_on = (
        [d.strip() for d in args.depends_on.split(",") if d.strip()]
        if getattr(args, "depends_on", "")
        else []
    )
    wave = getattr(args, "wave", None)

    if not args.allow_overlap and files:
        new_set = set(files)
        for other_id, other in state["units"].items():
            if other_id == args.id or other["status"] == "approved":
                continue
            if _units_are_serialized(state["units"], args.id, depends_on, wave, other_id, other):
                continue
            overlap = sorted(new_set & set(other.get("files", [])))
            if overlap:
                print(
                    f"Error: file ownership collision between unit '{args.id}' and "
                    f"active unit '{other_id}' on: {', '.join(overlap)}. "
                    f"Assign disjoint files, declare --depends-on/--wave ordering, or pass --allow-overlap explicitly.",
                    file=sys.stderr,
                )
                return 1

    unit_record: dict[str, Any] = {
        "id": args.id,
        "title": args.title,
        "owner": args.owner,
        "files": files,
        "skills": skills,
        "depends_on": depends_on,
        "status": "pending",
        "notes": args.notes or "",
        "updated_at": utc_now(),
    }
    if wave is not None:
        unit_record["wave"] = wave
    state["units"][args.id] = unit_record
    save_state(project, state)
    print(f"Registered unit '{args.id}' owned by '{args.owner}' ({len(files)} file(s)).")
    return 0


def cmd_update_unit(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    state = load_state(project)
    if args.id not in state["units"]:
        print(f"Error: unknown unit '{args.id}'.", file=sys.stderr)
        return 1
    unit = state["units"][args.id]
    unit["status"] = args.status
    if args.notes is not None:
        unit["notes"] = args.notes
    unit["updated_at"] = utc_now()
    save_state(project, state)
    print(f"Updated unit '{args.id}' -> status={args.status}.")
    return 0


def _append_handoff_record(
    project: Path,
    state: dict[str, Any],
    *,
    from_agent: str,
    to_agent: str,
    phase: str,
    status: str,
    summary: str,
    unit: str = "",
    skills: list[str] | None = None,
    artifacts: list[str] | None = None,
) -> dict[str, Any]:
    handoffs = state.setdefault("handoffs", [])
    seq = len(handoffs) + 1
    handoff_id = f"H{seq:03d}"
    ts = utc_now()
    skill_list = skills or []
    artifact_list = artifacts or []

    payload = {
        "id": handoff_id,
        "timestamp": ts,
        "from": from_agent,
        "to": to_agent,
        "phase": phase,
        "unit": unit,
        "status": status,
        "skills_used": skill_list,
        "artifacts": artifact_list,
        "summary": summary,
    }
    handoffs_dir = aidlc_dir(project) / "handoffs"
    handoffs_dir.mkdir(parents=True, exist_ok=True)
    slug = f"{handoff_id}-{from_agent}-to-{to_agent}".replace("/", "-")
    (handoffs_dir / f"{slug}.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )
    md = (
        f"## Handoff {handoff_id}: `{from_agent}` -> `{to_agent}`\n\n"
        f"- **Timestamp**: `{ts}`\n"
        f"- **Phase**: `{phase}`\n"
        f"- **Unit**: `{unit or 'N/A'}`\n"
        f"- **Status**: `{status}`\n"
        f"- **Skills Used**: {', '.join(skill_list) or 'N/A'}\n"
        f"- **Artifacts**: {', '.join(artifact_list) or 'N/A'}\n\n"
        f"### Summary\n\n{summary}\n"
    )
    (handoffs_dir / f"{slug}.md").write_text(md, encoding="utf-8")

    handoffs.append(payload)
    return payload


def cmd_record_handoff(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    state = load_state(project)
    skills = [s.strip() for s in args.skills.split(",") if s.strip()] if args.skills else []
    artifacts = (
        [a.strip() for a in args.artifacts.split(",") if a.strip()]
        if args.artifacts
        else []
    )
    payload = _append_handoff_record(
        project,
        state,
        from_agent=args.from_agent,
        to_agent=args.to_agent,
        phase=args.phase,
        status=args.status,
        summary=args.summary,
        unit=args.unit or "",
        skills=skills,
        artifacts=artifacts,
    )
    save_state(project, state)
    print(f"Recorded handoff {payload['id']}: {args.from_agent} -> {args.to_agent} [{args.status}].")
    return 0


def _required_approvers(policy: str) -> set[str]:
    if policy == "human":
        return {"human"}
    if policy == "verifier":
        return {"verifier", "human"}
    return {"auto", "verifier", "human"}


def _unresolved_reviewer_handoffs(
    state: dict[str, Any], phase: str, reviewers: tuple[str, ...]
) -> dict[tuple[str, str], dict[str, Any]]:
    unresolved: dict[tuple[str, str], dict[str, Any]] = {}
    for h in state.get("handoffs", []):
        if h.get("phase") != phase:
            continue
        reviewer = h.get("from", "")
        if reviewer not in reviewers:
            continue
        unit_key = h.get("unit", "")
        h_status = h.get("status", "")
        if h_status in ("CHANGES_REQUESTED", "BLOCKED"):
            unresolved[(reviewer, unit_key)] = h
        elif h_status == "APPROVED":
            if unit_key:
                unresolved.pop((reviewer, unit_key), None)
            else:
                for key in [k for k in unresolved if k[0] == reviewer]:
                    unresolved.pop(key, None)
    return unresolved


def _check_unresolved_reviewer_handoffs(
    state: dict[str, Any],
    phase: str,
    gate_key: str,
    reviewers: tuple[str, ...],
    approved_by: str,
) -> bool:
    unresolved = _unresolved_reviewer_handoffs(state, phase, reviewers)
    if not unresolved or approved_by == "human":
        return True
    details = "; ".join(
        f"{rev}[{unit or 'all'}]={h.get('id', '?')}:{h.get('status')}"
        for (rev, unit), h in unresolved.items()
    )
    print(
        f"Gate blocked ({gate_key}): unresolved reviewer handoff(s): {details}. "
        "Resolve findings and record APPROVED handoff(s) or obtain explicit human override.",
        file=sys.stderr,
    )
    return False


def cmd_advance(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    state = load_state(project)
    pending_rb = state.get("pending_rollback_review")
    if isinstance(pending_rb, dict) and pending_rb:
        print(
            f"Gate blocked: unacknowledged rollback {pending_rb.get('id', 'rollback')} "
            f"({pending_rb.get('from_phase')} -> {pending_rb.get('to_phase')}). "
            f"Notify the user, present {pending_rb.get('artifact', '.aidlc/rollbacks/')} via ask_question "
            f"for full change review, and run 'state.py ack-rollback --approved-by human --decision ...' first.",
            file=sys.stderr,
        )
        return 1

    cur = state["phase"]
    target = args.to_phase
    mode = state["mode"]

    allowed_transitions = {
        "triage": {"inception", "construction"},
        "inception": {"construction"},
        "construction": {"operation"},
        "operation": {"completed"},
    }
    if cur not in allowed_transitions or target not in allowed_transitions[cur]:
        hint = ""
        if target in ALLOWED_ROLLBACK_TRANSITIONS.get(cur, set()):
            hint = f" Use 'state.py rollback --to {target} --reason ...' to roll back cleanly."
        print(
            f"Error: invalid phase transition '{cur} -> {target}'. "
            f"Allowed from '{cur}': {sorted(allowed_transitions.get(cur, set())) or 'none'}.{hint}",
            file=sys.stderr,
        )
        return 1

    if cur == "triage" and target == "construction":
        if state["depth"] != "fast-track" or not allow_fast_track_skip_inception(mode):
            print(
                f"Error: cannot skip Inception from triage in mode='{mode}', depth='{state['depth']}'.",
                file=sys.stderr,
            )
            return 1
        state["phase"] = "construction"
        save_state(project, state)
        print("Advanced triage -> construction (fast-track).")
        return 0

    if cur == "triage" and target == "inception":
        state["phase"] = "inception"
        save_state(project, state)
        print("Advanced triage -> inception.")
        return 0

    gate_key = f"{cur}_to_{target}"
    policy = gate_policy(mode, gate_key)
    allowed_approvers = _required_approvers(policy)
    if args.approved_by not in allowed_approvers:
        print(
            f"Gate blocked ({gate_key}): mode '{mode}' requires approval by "
            f"{sorted(allowed_approvers)}, got '{args.approved_by}'.",
            file=sys.stderr,
        )
        return 1

    if cur == "inception":
        if not _check_unresolved_reviewer_handoffs(
            state, "inception", "inception_to_construction", ("security",), args.approved_by
        ):
            return 1

    if cur == "construction":
        blocked_units = [
            uid for uid, u in state["units"].items() if u["status"] == "blocked"
        ]
        if blocked_units:
            print(
                f"Gate blocked (construction_to_operation): blocked units remain: {', '.join(blocked_units)}.",
                file=sys.stderr,
            )
            return 1
        if not state["units"] and args.approved_by != "human":
            print(
                f"Gate blocked (construction_to_operation): no work units registered in .aidlc/state.json "
                f"(depth='{state.get('depth', 'standard')}'). Register and approve units first or obtain explicit human override.",
                file=sys.stderr,
            )
            return 1
        incomplete_units = [
            uid for uid, u in state["units"].items() if u["status"] != "approved"
        ]
        if incomplete_units and args.approved_by != "human":
            print(
                "Gate blocked (construction_to_operation): units not yet approved: "
                f"{', '.join(incomplete_units)}.",
                file=sys.stderr,
            )
            return 1
        if not _check_unresolved_reviewer_handoffs(
            state,
            "construction",
            "construction_to_operation",
            ("verifier", "security"),
            args.approved_by,
        ):
            return 1

    if cur == "operation":
        blocked_units = [
            uid for uid, u in state["units"].items() if u["status"] == "blocked"
        ]
        if blocked_units:
            print(
                f"Gate blocked (operation_to_completed): blocked units remain: {', '.join(blocked_units)}.",
                file=sys.stderr,
            )
            return 1
        op_handoffs = [h for h in state.get("handoffs", []) if h.get("phase") == "operation"]
        if op_handoffs and op_handoffs[-1].get("status") == "BLOCKED" and args.approved_by != "human":
            last_h = op_handoffs[-1]
            print(
                f"Gate blocked (operation_to_completed): latest operation handoff {last_h['id']} "
                f"is BLOCKED ({last_h.get('summary', '')}). Resolve blockers or obtain explicit human override.",
                file=sys.stderr,
            )
            return 1
        if not _check_unresolved_reviewer_handoffs(
            state, "operation", "operation_to_completed", ("security",), args.approved_by
        ):
            return 1

    state["gates"][gate_key] = {
        "status": "approved",
        "approved_by": args.approved_by,
        "at": utc_now(),
        "notes": args.notes or "",
    }
    state["phase"] = target
    save_state(project, state)
    print(f"Gate '{gate_key}' approved by '{args.approved_by}'. Phase is now '{target}'.")
    return 0


def _run_git(project: Path, *git_args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *git_args],
        cwd=str(project),
        text=True,
        capture_output=True,
        check=False,
    )


def _is_git_worktree(project: Path) -> bool:
    proc = _run_git(project, "rev-parse", "--is-inside-work-tree")
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def _is_aidlc_porcelain_path(path_text: str) -> bool:
    cleaned = path_text.strip().strip('"').replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.rstrip("/")
    return (
        cleaned == ".aidlc"
        or cleaned.startswith(".aidlc/")
        or "/.aidlc/" in cleaned
        or cleaned.endswith("/.aidlc")
    )


def _non_aidlc_porcelain_lines(project: Path) -> list[str]:
    proc = _run_git(project, "-c", "core.quotePath=false", "status", "--porcelain", "--untracked-files=all")
    if proc.returncode != 0:
        return []
    dirty: list[str] = []
    for raw_line in proc.stdout.splitlines():
        if len(raw_line) < 4:
            continue
        path_part = raw_line[3:].strip()
        segments = [seg.strip() for seg in path_part.split(" -> ")] if " -> " in path_part else [path_part]
        if all(_is_aidlc_porcelain_path(seg) for seg in segments):
            continue
        dirty.append(raw_line)
    return dirty


def _is_merge_commit(project: Path, sha: str) -> bool:
    proc = _run_git(project, "rev-list", "--parents", "-n", "1", sha)
    if proc.returncode != 0:
        return False
    return len(proc.stdout.strip().split()) > 2


def _capture_git_snapshot_and_revert(
    project: Path, revert_refs: list[str]
) -> tuple[int, dict[str, Any], str]:
    meta: dict[str, Any] = {
        "git_revert_status": "not_requested",
        "reverted_commits": [],
        "revert_head": "",
        "changed_files": [],
        "conflict_details": "",
    }
    if revert_refs:
        if not _is_git_worktree(project):
            print(
                f"Error: --git-revert requested but {project} is not inside a git work tree.",
                file=sys.stderr,
            )
            return 1, meta, ""
        dirty = _non_aidlc_porcelain_lines(project)
        if dirty:
            print(
                "Error: working tree has uncommitted changes outside .aidlc/; "
                "commit or stash before --git-revert so no work is lost.",
                file=sys.stderr,
            )
            return 1, meta, ""

        resolved_shas: list[str] = []
        stat_blocks: list[str] = []
        changed_files: list[str] = []
        seen_files: set[str] = set()
        merge_flags: dict[str, bool] = {}
        for ref in revert_refs:
            verify = _run_git(project, "rev-parse", "--verify", f"{ref}^{{commit}}")
            if verify.returncode != 0:
                print(
                    f"Error: unknown commit ref '{ref}': {verify.stderr.strip()}",
                    file=sys.stderr,
                )
                return 1, meta, ""
            sha = verify.stdout.strip()
            resolved_shas.append(sha)
            is_merge = _is_merge_commit(project, sha)
            merge_flags[sha] = is_merge

            show_args = ["show", "--stat", "--oneline"]
            if is_merge:
                show_args.extend(["-m", "--first-parent"])
            show_args.append(sha)
            show_proc = _run_git(project, *show_args)
            if show_proc.returncode == 0 and show_proc.stdout.strip():
                stat_blocks.append(show_proc.stdout.strip())

            tree_args = ["diff-tree", "--no-commit-id", "--name-only", "-r"]
            if is_merge:
                tree_args.extend(["-m", "--first-parent"])
            tree_args.append(sha)
            files_proc = _run_git(project, *tree_args)
            if files_proc.returncode == 0:
                for line in files_proc.stdout.splitlines():
                    f = line.strip()
                    if f and f not in seen_files:
                        seen_files.add(f)
                        changed_files.append(f)

        # Unwind commits newest-to-oldest (deduplicated, preserving last occurrence).
        revert_order: list[str] = []
        seen_shas: set[str] = set()
        for sha in reversed(resolved_shas):
            if sha not in seen_shas:
                seen_shas.add(sha)
                revert_order.append(sha)

        meta["reverted_commits"] = resolved_shas
        meta["changed_files"] = changed_files

        conflict_msg = ""
        for sha in revert_order:
            rev_args = ["revert", "--no-commit"]
            if merge_flags.get(sha):
                rev_args.extend(["-m", "1"])
            rev_args.append(sha)
            rev_proc = _run_git(project, *rev_args)
            if rev_proc.returncode != 0:
                conflict_msg = (rev_proc.stderr or rev_proc.stdout or "git revert failed").strip()
                _run_git(project, "revert", "--abort")
                _run_git(project, "reset", "--merge", "HEAD")
                break

        if not conflict_msg:
            cached_diff = _run_git(project, "diff", "--cached", "--quiet")
            if cached_diff.returncode != 0:
                commit_proc = _run_git(
                    project,
                    "commit",
                    "--no-edit",
                    "-m",
                    f"revert: roll back {len(revert_order)} commit(s) for AI-DLC review",
                )
                if commit_proc.returncode != 0:
                    conflict_msg = (commit_proc.stderr or commit_proc.stdout or "git commit failed").strip()
                    _run_git(project, "reset", "--merge", "HEAD")

        if not conflict_msg:
            head_proc = _run_git(project, "rev-parse", "--short", "HEAD")
            meta["revert_head"] = head_proc.stdout.strip() if head_proc.returncode == 0 else ""
            meta["git_revert_status"] = "reverted"
            md_lines = [
                "### Git Revert & Changed Files",
                "",
                f"- **Git Revert Status**: `reverted` (new HEAD: `{meta['revert_head'] or 'N/A'}`)",
                f"- **Reverted Commits**: {', '.join(f'`{s[:12]}`' for s in resolved_shas)}",
                f"- **Changed Files**: {', '.join(f'`{f}`' for f in changed_files) or 'none'}",
            ]
            if stat_blocks:
                md_lines.extend(["", "```text", *stat_blocks, "```"])
            return 0, meta, "\n".join(md_lines)

        meta["git_revert_status"] = "conflict_aborted"
        meta["conflict_details"] = conflict_msg
        md_lines = [
            "### Git Revert & Changed Files",
            "",
            "- **Git Revert Status**: `conflict_aborted` (ran `git revert --abort` to keep working tree clean)",
            f"- **Target Commits**: {', '.join(f'`{s[:12]}`' for s in resolved_shas)}",
            f"- **Affected Files**: {', '.join(f'`{f}`' for f in changed_files) or 'none'}",
            "",
            f"**Conflict Details**: `{conflict_msg}`",
        ]
        if stat_blocks:
            md_lines.extend(["", "```text", *stat_blocks, "```"])
        return 0, meta, "\n".join(md_lines)

    if _is_git_worktree(project):
        dirty = _non_aidlc_porcelain_lines(project)
        diff_proc = _run_git(project, "diff", "--stat", "HEAD", "--", ".", ":(exclude).aidlc")
        diff_stat = diff_proc.stdout.strip() if diff_proc.returncode == 0 else ""
        meta["git_revert_status"] = "not_requested"
        changed_from_dirty: list[str] = []
        for d in dirty:
            path_part = d[3:].strip().split(" -> ")[-1].strip().strip('"')
            if path_part and path_part not in changed_from_dirty:
                changed_from_dirty.append(path_part)
        meta["changed_files"] = changed_from_dirty
        md_lines = [
            "### Workspace Change Snapshot",
            "",
            "- **Git Revert Status**: `not_requested`",
            f"- **Uncommitted Non-`.aidlc/` Changes**: {len(dirty)} path(s)",
        ]
        if dirty:
            md_lines.extend(["", "```text", *dirty, "```"])
        if diff_stat:
            md_lines.extend(["", "```text", diff_stat, "```"])
        return 0, meta, "\n".join(md_lines)

    meta["git_revert_status"] = "no_git_repo"
    return (
        0,
        meta,
        "### Workspace Change Snapshot\n\n- **Git Revert Status**: `no_git_repo`",
    )


def cmd_rollback(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    state = load_state(project)

    reason = args.reason.strip()
    if not reason:
        print("Error: --reason must be non-empty.", file=sys.stderr)
        return 1

    cur = state["phase"]
    target = args.to_phase
    if target not in ALLOWED_ROLLBACK_TRANSITIONS.get(cur, set()):
        print(
            f"Error: invalid rollback transition '{cur} -> {target}'. "
            f"Allowed rollback targets from '{cur}': {sorted(ALLOWED_ROLLBACK_TRANSITIONS.get(cur, set())) or 'none'}.",
            file=sys.stderr,
        )
        return 1

    explicit_units = [u.strip() for u in args.unit.split(",") if u.strip()] if args.unit else []
    unknown_units = [u for u in explicit_units if u not in state["units"]]
    if unknown_units:
        print(f"Error: unknown unit(s) in --unit: {', '.join(unknown_units)}.", file=sys.stderr)
        return 1

    revert_refs = [r.strip() for r in args.git_revert.split(",") if r.strip()] if args.git_revert else []
    rc, git_meta, git_md = _capture_git_snapshot_and_revert(project, revert_refs)
    if rc != 0:
        return rc

    ts = utc_now()
    rollbacks = state.setdefault("rollbacks", [])
    rollback_id = f"R{len(rollbacks) + 1:03d}"

    affected_units: list[str] = []
    if explicit_units:
        target_unit_ids = explicit_units
    else:
        target_unit_ids = [
            uid
            for uid, u in state["units"].items()
            if u.get("status") in ("blocked", "in_review", "in_progress")
        ]

    for uid in target_unit_ids:
        unit = state["units"][uid]
        unit["status"] = "pending"
        unit["updated_at"] = ts
        prev_notes = unit.get("notes", "").strip()
        rb_note = f"Reopened by rollback {rollback_id} ({cur} -> {target}): {reason}"
        unit["notes"] = f"{prev_notes} | {rb_note}" if prev_notes else rb_note
        affected_units.append(uid)

    if target == "inception":
        state["gates"]["inception_to_construction"] = {
            "status": "pending",
            "approved_by": None,
            "at": None,
            "notes": f"Reset by rollback {rollback_id}: {reason}",
        }
        state["gates"]["construction_to_operation"] = {
            "status": "pending",
            "approved_by": None,
            "at": None,
            "notes": f"Reset by rollback {rollback_id}: {reason}",
        }
    elif target == "construction":
        state["gates"]["construction_to_operation"] = {
            "status": "pending",
            "approved_by": None,
            "at": None,
            "notes": f"Reset by rollback {rollback_id}: {reason}",
        }

    slug = f"{rollback_id}-{cur}-to-{target}"
    artifact_rel = f".aidlc/rollbacks/{slug}.md"
    rollbacks_dir = aidlc_dir(project) / "rollbacks"
    rollbacks_dir.mkdir(parents=True, exist_ok=True)

    record: dict[str, Any] = {
        "id": rollback_id,
        "slug": slug,
        "timestamp": ts,
        "from_phase": cur,
        "to_phase": target,
        "triggered_by": args.triggered_by,
        "reason": reason,
        "affected_units": affected_units,
        "git_revert_status": git_meta["git_revert_status"],
        "reverted_commits": git_meta["reverted_commits"],
        "revert_head": git_meta["revert_head"],
        "changed_files": git_meta["changed_files"],
        "conflict_details": git_meta["conflict_details"],
        "artifact": artifact_rel,
        "acknowledged_by": None,
        "acknowledged_at": None,
        "user_decision": "",
    }
    (rollbacks_dir / f"{slug}.json").write_text(
        json.dumps(record, indent=2) + "\n", encoding="utf-8"
    )

    md_body = (
        f"## Rollback {rollback_id}: `{cur}` -> `{target}`\n\n"
        f"- **Timestamp**: `{ts}`\n"
        f"- **Triggered By**: `{args.triggered_by}`\n"
        f"- **Reason**: {reason}\n"
        f"- **Reopened Units**: {', '.join(affected_units) or 'none'}\n\n"
        f"{git_md}\n\n"
        "### Mandatory User Notification & Review Action\n\n"
        "1. Notify the user immediately about this rollback and present all changed files, reverted commits, and diffs above for full review.\n"
        "2. Call `ask_question` so the user can review all changes, ask or answer clarifying questions, and choose the recovery path.\n"
        f"3. Run `python3 scripts/state.py ack-rollback --project <dir> --approved-by human --decision \"<user answer>\"` to unlock progression.\n"
    )
    (rollbacks_dir / f"{slug}.md").write_text(md_body, encoding="utf-8")

    pending_review = {
        "id": rollback_id,
        "from_phase": cur,
        "to_phase": target,
        "triggered_by": args.triggered_by,
        "reason": reason,
        "affected_units": affected_units,
        "git_revert_status": git_meta["git_revert_status"],
        "reverted_commits": git_meta["reverted_commits"],
        "revert_head": git_meta["revert_head"],
        "changed_files": git_meta["changed_files"],
        "artifact": artifact_rel,
        "at": ts,
    }
    state["pending_rollback_review"] = pending_review
    rollbacks.append(record)

    _append_handoff_record(
        project,
        state,
        from_agent=args.triggered_by,
        to_agent="human",
        phase=target,
        status="BLOCKED",
        unit=",".join(affected_units),
        artifacts=[artifact_rel],
        summary=(
            f"Rollback {rollback_id} ({cur} -> {target}): {reason}. "
            f"User notification, full change review, and ack-rollback required."
        ),
    )
    state["phase"] = target
    save_state(project, state)

    if git_meta["git_revert_status"] == "conflict_aborted":
        print(
            f"Warning: git revert conflicted and was aborted cleanly; manual review required ({artifact_rel}).",
            file=sys.stderr,
        )
    print(
        f"Rollback {rollback_id} complete: {cur} -> {target} "
        f"(git={git_meta['git_revert_status']}). "
        f"Workflow locked for mandatory user review at {artifact_rel}."
    )
    return 0


def cmd_ack_rollback(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    state = load_state(project)
    pending_rb = state.get("pending_rollback_review")
    if not isinstance(pending_rb, dict) or not pending_rb:
        print("Error: no pending rollback review to acknowledge.", file=sys.stderr)
        return 1

    decision = args.decision.strip()
    if not decision:
        print("Error: --decision must be non-empty.", file=sys.stderr)
        return 1

    ts = utc_now()
    rb_id = pending_rb.get("id", "")
    slug = ""
    for item in state.get("rollbacks", []):
        if item.get("id") == rb_id:
            item["acknowledged_by"] = args.approved_by
            item["acknowledged_at"] = ts
            item["user_decision"] = decision
            slug = item.get("slug", "")
            rollbacks_dir = aidlc_dir(project) / "rollbacks"
            rollbacks_dir.mkdir(parents=True, exist_ok=True)
            if slug:
                (rollbacks_dir / f"{slug}.json").write_text(
                    json.dumps(item, indent=2) + "\n", encoding="utf-8"
                )
                md_file = rollbacks_dir / f"{slug}.md"
                if md_file.is_file():
                    existing_md = md_file.read_text(encoding="utf-8")
                    decision_section = (
                        "\n### User Review Decision\n\n"
                        f"- **Timestamp**: `{ts}`\n"
                        f"- **Approved By**: `{args.approved_by}`\n"
                        f"- **Decision**: {decision}\n"
                    )
                    md_file.write_text(existing_md + decision_section, encoding="utf-8")
            break

    artifact = pending_rb.get("artifact", "")
    _append_handoff_record(
        project,
        state,
        from_agent=args.approved_by,
        to_agent="orchestrator",
        phase=state["phase"],
        status="READY",
        artifacts=[artifact] if artifact else [],
        summary=f"User reviewed rollback {rb_id} and approved continuation: {decision}",
    )
    state["pending_rollback_review"] = None
    save_state(project, state)
    print(f"Rollback {rb_id} acknowledged by '{args.approved_by}'. Workflow unlocked.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage .aidlc/ workflow state, gates, units, handoffs, and rollbacks."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize .aidlc/ in a target project.")
    p_init.add_argument("--project", required=True)
    p_init.add_argument("--title", required=True)
    p_init.add_argument("--intent", default="")
    p_init.add_argument("--depth", choices=list(VALID_DEPTHS))
    p_init.add_argument("--mode", choices=list(VALID_MODES))
    p_init.add_argument("--force", action="store_true")

    p_triage = sub.add_parser("triage", help="Record adaptive depth triage.")
    p_triage.add_argument("--project", required=True)
    p_triage.add_argument("--depth", required=True, choices=["fast-track", "standard", "deep"])
    p_triage.add_argument("--rationale", required=True)

    p_status = sub.add_parser("status", help="Show workflow status.")
    p_status.add_argument("--project", required=True)
    p_status.add_argument("--json", action="store_true")

    p_reg = sub.add_parser("register-unit", help="Register a work unit and check file collisions.")
    p_reg.add_argument("--project", required=True)
    p_reg.add_argument("--id", required=True)
    p_reg.add_argument("--title", required=True)
    p_reg.add_argument("--owner", required=True)
    p_reg.add_argument("--files", default="")
    p_reg.add_argument("--skills", default="")
    p_reg.add_argument("--depends-on", dest="depends_on", default="")
    p_reg.add_argument("--wave", type=int, default=None)
    p_reg.add_argument("--notes", default="")
    p_reg.add_argument("--allow-overlap", action="store_true")

    p_upd = sub.add_parser("update-unit", help="Update a work unit status.")
    p_upd.add_argument("--project", required=True)
    p_upd.add_argument("--id", required=True)
    p_upd.add_argument("--status", required=True, choices=list(VALID_UNIT_STATUSES))
    p_upd.add_argument("--notes")

    p_hand = sub.add_parser("record-handoff", help="Record an inter-agent handoff.")
    p_hand.add_argument("--project", required=True)
    p_hand.add_argument("--from", dest="from_agent", required=True)
    p_hand.add_argument("--to", dest="to_agent", required=True)
    p_hand.add_argument("--phase", required=True)
    p_hand.add_argument("--status", required=True, choices=list(VALID_HANDOFF_STATUSES))
    p_hand.add_argument("--summary", required=True)
    p_hand.add_argument("--unit", default="")
    p_hand.add_argument("--skills", default="")
    p_hand.add_argument("--artifacts", default="")

    p_adv = sub.add_parser("advance", help="Enforce gate policy and advance phase.")
    p_adv.add_argument("--project", required=True)
    p_adv.add_argument(
        "--to",
        dest="to_phase",
        required=True,
        choices=["inception", "construction", "operation", "completed"],
    )
    p_adv.add_argument("--approved-by", required=True, choices=list(VALID_APPROVERS))
    p_adv.add_argument("--notes", default="")

    p_rb = sub.add_parser(
        "rollback",
        help="Roll back phase/changes safely and lock for mandatory user review.",
    )
    p_rb.add_argument("--project", required=True)
    p_rb.add_argument("--to", dest="to_phase", required=True, choices=["inception", "construction"])
    p_rb.add_argument("--reason", required=True)
    p_rb.add_argument(
        "--triggered-by",
        dest="triggered_by",
        default="orchestrator",
        choices=list(VALID_ROLLBACK_TRIGGERS),
    )
    p_rb.add_argument("--unit", default="")
    p_rb.add_argument("--git-revert", dest="git_revert", default="")

    p_ack = sub.add_parser(
        "ack-rollback",
        help="Record human user review decision after a rollback to unlock workflow.",
    )
    p_ack.add_argument("--project", required=True)
    p_ack.add_argument("--approved-by", dest="approved_by", required=True, choices=["human"])
    p_ack.add_argument("--decision", required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "init": cmd_init,
        "triage": cmd_triage,
        "status": cmd_status,
        "register-unit": cmd_register_unit,
        "update-unit": cmd_update_unit,
        "record-handoff": cmd_record_handoff,
        "advance": cmd_advance,
        "rollback": cmd_rollback,
        "ack-rollback": cmd_ack_rollback,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
