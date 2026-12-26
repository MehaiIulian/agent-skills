#!/usr/bin/env python3
"""Manage .aidlc/ project workflow state, gates, work units, and handoff ledger."""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _audit import (
    GENESIS_HASH,
    append_event,
    audit_path,
    last_hash,
    open_rollback,
    open_rollback_data,
    os_user,
    read_entries,
    run_entries,
    verify_chain,
)
from _signoff import (
    DEFAULT_APPROVALS,
    DIGEST_NEUTRAL_EVENTS,
    GATE_SOURCE_PHASE,
    SIGNOFF_BOUND_FIELDS,
    SIGNOFF_GATES,
    TTY,
    TTYUnavailable,
    collect_interactive_signoff,
    new_challenge,
    open_tty,
    safe_value,
    signing_payload,
    ssh_sign,
    ssh_verify,
    state_digest,
    tty_name,
)
from _statelock import (
    DEFAULT_TIMEOUT_SECONDS,
    StateLockTimeout,
    atomic_write_json,
    atomic_write_text,
    state_lock,
)
from _volume import (
    VOLUME_MAX,
    VOLUME_MIN,
    ProfileError,
    describe as describe_volume,
    describe_profile_change,
    describe_run,
    effective_settings,
    relaxes_global,
    resolve_volume,
    volume_levels,
    write_profile,
)
from _traceability import (
    build_traceability_report,
    parse_req_ids_csv,
    render_traceability_markdown,
)
from _tuning import TuningError, describe_tuning, load_effective, tuning_digest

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
    "designer",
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


def lock_timeout_seconds() -> float:
    cfg = load_plugin_defaults()
    raw = cfg.get("orchestration", {}).get("state_lock_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        return max(1.0, float(raw))
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS


RUN_SUBDIRS = ("inception", "construction", "operation", "handoffs", "rollbacks", "audit", "approvals")


def approvals_policy(state: dict[str, Any] | None = None) -> dict[str, Any]:
    _ = state  # Project-writable state.json must never weaken trusted approval policy.
    policy = dict(DEFAULT_APPROVALS)
    cfg = load_plugin_defaults()
    cfg_approvals = cfg.get("governance", {}).get("approvals", {})
    if isinstance(cfg_approvals, dict):
        policy.update(cfg_approvals)
    return policy


def _verify_audit_integrity(project: Path, state: dict[str, Any]) -> str | None:
    base = aidlc_dir(project)
    entries = read_entries(base)
    expected_head = state.get("audit_head")
    if entries and not (isinstance(expected_head, str) and expected_head.strip()):
        return "audit trail integrity check failed: state.json is missing audit_head while audit.jsonl has entries"
    head_arg = expected_head if isinstance(expected_head, str) and expected_head.strip() else GENESIS_HASH
    chain_errors = verify_chain(base, expected_head=head_arg)
    if chain_errors:
        return f"audit trail integrity check failed: {chain_errors[0]}"
    rollback_id = open_rollback(entries)
    lock = state.get("pending_rollback_review")
    if rollback_id is not None and not (isinstance(lock, dict) and lock.get("id") == rollback_id):
        return (
            f"rollback {rollback_id} was never acknowledged, but state.json no longer holds its lock "
            f"(put 'pending_rollback_review' back from .aidlc/rollbacks/{rollback_id}-*.json and complete "
            "the review, or archive this run with 'state.py init --force')"
        )
    return None


def require_traceability_for_operation() -> bool:
    cfg = load_plugin_defaults()
    return bool(cfg.get("orchestration", {}).get("require_traceability_for_operation", True))


def save_state(project: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = utc_now()
    p = state_path(project)
    with state_lock(aidlc_dir(project), timeout=lock_timeout_seconds()):
        atomic_write_json(p, state)


def _record_audit(
    project: Path,
    state: dict[str, Any],
    event: str,
    data: dict[str, Any] | None = None,
    *,
    actor: str = "cli",
) -> dict[str, Any]:
    entry = append_event(
        aidlc_dir(project),
        event,
        data or {},
        actor=actor,
        phase=state.get("phase"),
    )
    state["audit_head"] = entry["hash"]
    return entry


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


def _tuning_record(project: Path, cfg: dict[str, Any], level_settings: dict[str, Any]) -> dict[str, Any] | None:
    """Snapshot of the project's tuning.json for a new run (None when untuned).

    Raises TuningError when the file is malformed or invalid. The recorded subagent cap follows
    BR-7: a tuning override wins over the volume level, which wins over the global config.
    """
    effective, tuning = load_effective(project, cfg, PLUGIN_ROOT)
    if tuning is None:
        return None
    orch = tuning.get("orchestration") or {}
    if "max_parallel_subagents" in orch or "max_parallel_subagents" not in level_settings:
        cap = effective.get("orchestration", {}).get("max_parallel_subagents")
    else:
        cap = level_settings["max_parallel_subagents"]
    return {"digest": tuning_digest(tuning), "summary": describe_tuning(tuning), "max_parallel_subagents": cap}


def cmd_init(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    base = aidlc_dir(project)
    with state_lock(base, timeout=lock_timeout_seconds()):
        if state_path(project).is_file() and not args.force:
            print(
                f"Error: {state_path(project)} already exists. Pass --force to reinitialize.",
                file=sys.stderr,
            )
            return 1

        cfg = load_plugin_defaults()
        gov = cfg.get("governance", {})
        try:
            vol = resolve_volume(project, cfg)
        except ProfileError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        level_settings: dict[str, Any] = {}
        if vol is not None:
            level_settings = effective_settings(vol[1], cfg)
            if not level_settings["enabled"]:
                print(
                    f"Error: AI-DLC is off for {project} (volume {vol[0]}). Raise it first: "
                    f"state.py volume --project {project} <1-{VOLUME_MAX}>",
                    file=sys.stderr,
                )
                return 1
        headless = bool(getattr(args, "headless", False))
        if headless:
            if args.mode and args.mode != "autonomous":
                print(
                    f"Error: --headless cannot be combined with --mode '{args.mode}'; "
                    "headless VM mode uses mode='autonomous' (with GitHub PR review as the human gate).",
                    file=sys.stderr,
                )
                return 1
            mode = "autonomous"
        else:
            mode = args.mode or level_settings.get("mode") or gov.get("mode", "balanced")
        depth = args.depth or level_settings.get("default_depth") or gov.get("default_depth", "auto")
        try:
            tuning_record = _tuning_record(project, cfg, level_settings)
        except (TuningError, OSError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        if args.force:
            has_existing = state_path(project).is_file() or any(
                (base / sub).is_dir() and any((base / sub).iterdir()) for sub in RUN_SUBDIRS
            )
            if has_existing:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                arch_root = base / "archive"
                arch_dir = arch_root / stamp
                idx = 1
                while arch_dir.exists():
                    idx += 1
                    arch_dir = arch_root / f"{stamp}-{idx}"
                arch_dir.mkdir(parents=True, exist_ok=True)
                if state_path(project).is_file():
                    shutil.move(str(state_path(project)), str(arch_dir / "state.json"))
                for sub in RUN_SUBDIRS:
                    sub_path = base / sub
                    if sub_path.is_dir() and any(sub_path.iterdir()):
                        shutil.move(str(sub_path), str(arch_dir / sub))

        for sub in RUN_SUBDIRS:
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
            "audit_head": GENESIS_HASH,
            "gates": {
                "inception_to_construction": {"status": "pending", "approved_by": None, "at": None, "notes": ""},
                "construction_to_operation": {"status": "pending", "approved_by": None, "at": None, "notes": ""},
                "operation_to_completed": {"status": "pending", "approved_by": None, "at": None, "notes": ""},
            },
            "units": {},
            "handoffs": [],
            "rollbacks": [],
            "signoffs": [],
            "pending_rollback_review": None,
        }
        init_data: dict[str, Any] = {
            "title": args.title,
            "mode": mode,
            "depth": depth,
            "phase": initial_phase,
            "force": bool(args.force),
        }
        if vol is not None:
            # Freeze the level's settings for this run: lowering the profile later must not
            # change what the active run advertises (subagent cap, security-audit scope).
            state["volume"] = vol[0]
            state["volume_settings"] = level_settings
            init_data["volume"] = vol[0]
        if headless:
            state["headless"] = True
            state["human_gate"] = "github_pr"
            init_data["headless"] = True
            init_data["human_gate"] = "github_pr"
        if tuning_record is not None:
            state["tuning"] = tuning_record
            init_data["tuning"] = tuning_record["digest"]
        _record_audit(project, state, "init", init_data)
        save_state(project, state)
    extra = ", headless=true, human_gate=github_pr" if headless else ""
    print(
        f"Initialized AI-DLC workspace at {base} "
        f"(mode={mode}, depth={depth}, phase={initial_phase}{extra})."
    )
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    with state_lock(aidlc_dir(project), timeout=lock_timeout_seconds()):
        state = load_state(project)
        pending_rb = state.get("pending_rollback_review")
        if isinstance(pending_rb, dict) and pending_rb:
            print(
                f"Error: triage blocked by unacknowledged rollback {pending_rb.get('id', 'rollback')} "
                f"({pending_rb.get('from_phase')} -> {pending_rb.get('to_phase')}). "
                "Complete rollback review and run 'state.py ack-rollback' first.",
                file=sys.stderr,
            )
            return 1
        cur = state.get("phase")
        if cur != "triage":
            print(
                f"Error: cannot run triage from phase '{cur}' "
                "(triage is only allowed in phase 'triage'; use 'state.py rollback' to return to an earlier phase).",
                file=sys.stderr,
            )
            return 1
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

        _record_audit(
            project,
            state,
            "triage",
            {"depth": state["depth"], "rationale": args.rationale, "phase": state["phase"]},
        )
        save_state(project, state)
    print(
        f"Triage complete: depth={state['depth']}, mode={state['mode']}, "
        f"phase={state['phase']}."
    )
    return 0


def _print_run_volume(project: Path, state: dict[str, Any]) -> None:
    """Show the volume recorded for this run and, if it changed since, the profile's new level."""
    cfg = load_plugin_defaults()
    try:
        current = resolve_volume(project, cfg)
    except ProfileError as exc:
        current = None
        print(f"Volume : profile unreadable ({exc})")
    run_level = state.get("volume")
    settings = state.get("volume_settings")
    if run_level is not None and isinstance(settings, dict):
        print(f"Volume : {describe_run(run_level, settings)}")
    elif run_level is not None:
        print(f"Volume : {run_level}/{VOLUME_MAX} (set when this run started)")
    change = describe_profile_change(run_level, current)
    if change:
        print(f"Profile: {change}")


def _print_run_tuning(project: Path, state: dict[str, Any]) -> None:
    """Show the tuning recorded for this run and whether tuning.json changed since (BR-8).

    The current file is loaded and validated like `init` and the hook do (BR-6): a file that
    parses but has invalid contents is reported as invalid, not as a change.
    """
    run = state.get("tuning") if isinstance(state.get("tuning"), dict) else None
    try:
        current = load_effective(project, load_plugin_defaults(), PLUGIN_ROOT)[1]
    except (TuningError, OSError) as exc:
        if run is not None:
            print(f"Tuning : {run.get('summary', '')}")
        errors = getattr(exc, "errors", None)
        if errors:
            print(f"Tuning : invalid ({'; '.join(errors)})")
        else:
            print(f"Tuning : unreadable ({exc})")
        return
    if run is None and current is None:
        return
    summary = run.get("summary", "") if run is not None else "none when this run started"
    changed = tuning_digest(current) != (run.get("digest") if run is not None else None)
    note = " (changed since run start; applies to next run)" if changed else ""
    print(f"Tuning : {summary}{note}")


def cmd_status(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    state = load_state(project)
    if args.json:
        print(json.dumps(state, indent=2))
        return 0

    print(f"Title  : {state['title']}")
    print(f"Phase  : {state['phase']} (mode={state['mode']}, depth={state['depth']})")
    if state.get("headless"):
        print(
            f"Headless: yes (no local /dev/tty; human_gate={state.get('human_gate', 'github_pr')} "
            "— deliver via feature branch + PR, never push/merge directly to main)"
        )
    _print_run_volume(project, state)
    _print_run_tuning(project, state)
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
        req_str = f" reqs={','.join(unit['requirements'])}" if unit.get("requirements") else ""
        print(
            f"  - [{uid}] {unit['title']} ({unit['status']}) "
            f"owner={unit['owner']} files={','.join(unit['files']) or '-'}{req_str}"
        )
    print(f"Handoffs: {len(state['handoffs'])}")
    for h in state["handoffs"][-5:]:
        print(
            f"  - {h['id']} {h['from']} -> {h['to']} [{h['status']}] "
            f"{h['summary']}"
        )
    rollbacks = state.get("rollbacks", [])
    print(f"Rollbacks: {len(rollbacks)}")
    signoffs = state.get("signoffs", [])
    print(f"Sign-offs: {len(signoffs)}")
    if state.get("audit_head"):
        print(f"Audit  : head={state['audit_head'][:12]}...")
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
    files = [_norm_file(f) for f in args.files.split(",") if _norm_file(f)]
    skills = [s.strip() for s in args.skills.split(",") if s.strip()] if args.skills else []
    depends_on = (
        [d.strip() for d in args.depends_on.split(",") if d.strip()]
        if getattr(args, "depends_on", "")
        else []
    )
    requirements = parse_req_ids_csv(getattr(args, "requirements", "") or "")
    tests = (
        [_norm_file(t) for t in getattr(args, "tests", "").split(",") if _norm_file(t)]
        if getattr(args, "tests", "")
        else []
    )
    wave = getattr(args, "wave", None)

    with state_lock(aidlc_dir(project), timeout=lock_timeout_seconds()):
        state = load_state(project)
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
            "requirements": requirements,
            "tests": tests,
            "status": "pending",
            "notes": args.notes or "",
            "updated_at": utc_now(),
        }
        if wave is not None:
            unit_record["wave"] = wave
        state["units"][args.id] = unit_record
        _record_audit(
            project,
            state,
            "register_unit",
            {"id": args.id, "owner": args.owner, "files": files, "requirements": requirements},
            actor=args.owner,
        )
        save_state(project, state)
    print(f"Registered unit '{args.id}' owned by '{args.owner}' ({len(files)} file(s)).")
    return 0


def cmd_update_unit(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    with state_lock(aidlc_dir(project), timeout=lock_timeout_seconds()):
        state = load_state(project)
        if args.id not in state["units"]:
            print(f"Error: unknown unit '{args.id}'.", file=sys.stderr)
            return 1
        unit = state["units"][args.id]
        unit["status"] = args.status
        if args.notes is not None:
            unit["notes"] = args.notes
        if getattr(args, "requirements", None) is not None:
            unit["requirements"] = parse_req_ids_csv(args.requirements)
        if getattr(args, "tests", None) is not None:
            unit["tests"] = [_norm_file(t) for t in args.tests.split(",") if _norm_file(t)]
        unit["updated_at"] = utc_now()
        _record_audit(
            project,
            state,
            "update_unit",
            {"id": args.id, "status": args.status, "requirements": unit.get("requirements", [])},
            actor=unit.get("owner", "cli"),
        )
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
    atomic_write_json(handoffs_dir / f"{slug}.json", payload)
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
    atomic_write_text(handoffs_dir / f"{slug}.md", md)

    handoffs.append(payload)
    return payload


def cmd_record_handoff(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    skills = [s.strip() for s in args.skills.split(",") if s.strip()] if args.skills else []
    artifacts = (
        [a.strip() for a in args.artifacts.split(",") if a.strip()]
        if args.artifacts
        else []
    )
    with state_lock(aidlc_dir(project), timeout=lock_timeout_seconds()):
        state = load_state(project)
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
        _record_audit(
            project,
            state,
            "record_handoff",
            {
                "id": payload["id"],
                "from": args.from_agent,
                "to": args.to_agent,
                "phase": args.phase,
                "status": args.status,
                "unit": args.unit or "",
            },
            actor=args.from_agent,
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


def _has_verifier_construction_approval(state: dict[str, Any]) -> tuple[bool, list[str]]:
    """Return True if construction has an active verifier APPROVED handoff after the latest rollback."""
    handoffs = state.get("handoffs", [])
    start_idx = 0
    for idx, h in enumerate(handoffs):
        summary = str(h.get("summary", ""))
        if h.get("to") == "human" and summary.startswith("Rollback "):
            start_idx = idx + 1
    matching = [
        h
        for h in handoffs[start_idx:]
        if h.get("phase") == "construction"
        and h.get("from") == "verifier"
        and h.get("status") == "APPROVED"
    ]
    if any(not h.get("unit") for h in matching):
        return True, []
    approved_units = {str(h.get("unit")) for h in matching if h.get("unit")}
    required_units = sorted(state.get("units", {}).keys())
    missing = [uid for uid in required_units if uid not in approved_units]
    return bool(required_units) and not missing, missing


def _build_signoff_summary(project: Path, state: dict[str, Any], gate: str) -> list[str]:
    phase, mode, depth = (safe_value(state.get(key)) for key in ("phase", "mode", "depth"))
    lines = [
        f"Project : {safe_value(state.get('title', 'Untitled'))} ({safe_value(project)})",
        f"Phase   : {phase} (mode={mode}, depth={depth})",
        f"Gate    : {gate}",
        f"Digest  : {state_digest(state)[:16]}",
    ]
    units = state.get("units", {})
    if units:
        summary_units = ", ".join(f"{safe_value(uid)}:{safe_value(u.get('status'))}" for uid, u in units.items())
        lines.append(f"Units   : {summary_units}")
    if gate == "rollback_review":
        # The lock in state.json can be edited, so it is shown only if the trail has no such rollback.
        rollback = open_rollback_data(read_entries(aidlc_dir(project)))
        if not rollback:
            rollback = state["pending_rollback_review"]
            lines.append("Warning : this rollback is not in the audit trail; state.json alone says:")
        rb_id, source, target, reason = (
            safe_value(rollback.get(key, "")) for key in ("id", "from_phase", "to_phase", "reason")
        )
        lines.append(f"Rollback: {rb_id} ({source} -> {target}) — {reason}")
        lines.append(f"Artifact: .aidlc/rollbacks/{rb_id}-{source}-to-{target}.md")
    req_file = aidlc_dir(project) / "inception" / "requirements.md"
    if req_file.is_file():
        tr = build_traceability_report(project, state, requirements_file=req_file)
        if tr["total"] > 0:
            lines.append(
                f"Trace   : {tr['covered']}/{tr['total']} requirements covered ({tr['coverage_pct']}%)"
                + (f"; uncovered Must: {', '.join(tr['must_uncovered'])}" if tr["must_uncovered"] else "")
            )
    return lines


def run_signoff(
    project: Path,
    *,
    gate: str,
    approver: str | None = None,
    ssh_key: str | None = None,
    tty: TTY | None = None,
    challenge_factory: Callable[[], str] = new_challenge,
) -> tuple[int, dict[str, Any] | None]:
    """Run interactive human sign-off for `gate` and persist to audit trail + state.json."""
    if gate not in SIGNOFF_GATES:
        print(f"Error: unknown gate '{gate}'. Valid: {', '.join(SIGNOFF_GATES)}.", file=sys.stderr)
        return 1, None

    with state_lock(aidlc_dir(project), timeout=lock_timeout_seconds()):
        state = load_state(project)
        policy = approvals_policy(state)
        if gate == "rollback_review":
            if not isinstance(state.get("pending_rollback_review"), dict) or not state["pending_rollback_review"]:
                print("Error: no pending rollback review to sign off.", file=sys.stderr)
                return 1, None
        else:
            expected_phase = GATE_SOURCE_PHASE[gate]
            if state.get("phase") != expected_phase:
                print(
                    f"Error: cannot sign off '{gate}' while workflow is in phase '{safe_value(state.get('phase'))}' "
                    f"(expected '{expected_phase}').",
                    file=sys.stderr,
                )
                return 1, None
        digest_before = state_digest(state)
        trail_before = last_hash(aidlc_dir(project))
        summary_lines = _build_signoff_summary(project, state, gate)
        default_name = safe_value(approver or "") or safe_value(os_user())

    signing_mode = "ssh" if (ssh_key or policy.get("signing") == "ssh") else "none"
    if signing_mode == "ssh":
        if not ssh_key:
            print(
                "Error: governance.approvals.signing is 'ssh'; pass --ssh-key <path> to sign.",
                file=sys.stderr,
            )
            return 1, None
        resolved_key = Path(os.path.expandvars(os.path.expanduser(ssh_key)))
        if not resolved_key.is_file():
            print(f"Error: signing key not found: {resolved_key}", file=sys.stderr)
            return 1, None

    # Interactive prompt runs WITHOUT holding the state lock so other readers/writers don't stall.
    owned_tty = tty is None
    active_tty = tty or open_tty()
    try:
        answers = collect_interactive_signoff(
            active_tty,
            gate=gate,
            summary_lines=summary_lines,
            default_name=default_name,
            challenge_factory=challenge_factory,
        )
    finally:
        if owned_tty:
            active_tty.close()

    if answers is None:
        return 1, None

    now_dt = datetime.now(timezone.utc)
    ts = now_dt.isoformat(timespec="seconds")
    ttl_min = int(policy.get("signoff_ttl_minutes", 60))
    expires_at = (now_dt + timedelta(minutes=ttl_min)).isoformat(timespec="seconds")

    with state_lock(aidlc_dir(project), timeout=lock_timeout_seconds()):
        state = load_state(project)
        # The trail is compared too: the digest misses a change that was undone in state.json by hand.
        if state_digest(state) != digest_before or last_hash(aidlc_dir(project)) != trail_before:
            print(
                "Error: workflow state changed while waiting for sign-off. "
                "Review the updated state and run signoff again.",
                file=sys.stderr,
            )
            return 1, None

        signoffs = state.setdefault("signoffs", [])
        signoff_id = f"S{len(signoffs) + 1:03d}"
        record: dict[str, Any] = {
            "id": signoff_id,
            "gate": gate,
            "decision": answers["decision"],
            "approver": answers["approver"],
            "os_user": os_user(),
            "tty": tty_name() if owned_tty else "injected-tty",
            "rationale": answers["rationale"],
            "state_digest": digest_before,
            "at": ts,
            "expires_at": expires_at,
            "signing": signing_mode,
            "signature": None,
            "consumed": False,
            "consumed_at": None,
            "consumed_by": None,
        }

        if signing_mode == "ssh":
            assert ssh_key is not None
            namespace = str(policy.get("ssh_namespace", "aidlc-signoff"))
            record["signature"] = ssh_sign(signing_payload(record), ssh_key, namespace)

        audit_entry = _record_audit(
            project,
            state,
            "signoff",
            {
                "id": signoff_id,
                "gate": gate,
                "decision": record["decision"],
                "approver": record["approver"],
                "rationale": record["rationale"],
                "state_digest": digest_before,
                "signing": signing_mode,
                "expires_at": expires_at,
            },
            actor=f"human:{record['approver']}",
        )
        record["audit_seq"] = audit_entry["seq"]
        record["audit_hash"] = audit_entry["hash"]

        approvals_dir = aidlc_dir(project) / "approvals"
        approvals_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(approvals_dir / f"{signoff_id}-{gate}.json", record)

        signoffs.append(record)
        save_state(project, state)

    return 0, record


def _find_valid_signoff(
    project: Path, state: dict[str, Any], gate: str
) -> tuple[dict[str, Any] | None, str]:
    """Verify and return the latest unconsumed, unexpired, approved sign-off for `gate`."""
    policy = approvals_policy(state)
    current_digest = state_digest(state)
    now = datetime.now(timezone.utc)

    # First verify the audit chain itself has not been tampered with.
    audit_err = _verify_audit_integrity(project, state)
    if audit_err:
        return None, audit_err

    # The trail decides which sign-off is the latest and whether it still holds; state.json is only
    # its copy. The first later event that can change the signed state ends it for good, so putting
    # an old state.json back does not revive it.
    signed: dict[str, Any] | None = None
    audit_hash: str | None = None
    ended_by: dict[str, Any] | None = None
    for entry in run_entries(read_entries(aidlc_dir(project))):
        event, data = entry.get("event"), entry.get("data") or {}
        if event == "signoff" and data.get("gate") == gate:
            signed, audit_hash, ended_by = data, entry.get("hash"), None
        elif ended_by is None and event not in DIGEST_NEUTRAL_EVENTS:
            ended_by = data
    if signed is None:
        return None, f"no human sign-off recorded for '{gate}'"

    rec = next((s for s in state.get("signoffs", []) if s.get("audit_hash") == audit_hash), None)
    if rec is None:
        return None, f"latest sign-off {signed.get('id')} has no record in state.json"
    absent = object()
    for field in SIGNOFF_BOUND_FIELDS:
        if rec.get(field, absent) != signed.get(field, absent):
            return None, f"sign-off {signed.get('id')} does not match its audit entry ({field} differs)"
    if rec.get("consumed") or (ended_by is not None and ended_by.get("signoff_id") == signed.get("id")):
        return None, f"latest sign-off {rec.get('id')} was already consumed"
    if rec.get("decision") != "approve":
        return None, f"latest human sign-off {rec.get('id')} rejected '{gate}' ({rec.get('rationale', '')})"
    exp_raw = rec.get("expires_at")
    if exp_raw:
        try:
            exp_dt = datetime.fromisoformat(exp_raw)
            if now > exp_dt:
                return None, f"sign-off {rec.get('id')} expired at {exp_raw}"
        except ValueError:
            return None, f"sign-off {rec.get('id')} has invalid expires_at"
    if ended_by is not None or rec.get("state_digest") != current_digest:
        return None, (
            f"sign-off {rec.get('id')} does not match current workflow state "
            "(state changed after approval; re-sign required)"
        )
    require_ssh = policy.get("signing") == "ssh" or rec.get("signing") == "ssh"
    if require_ssh:
        sig = rec.get("signature")
        if not isinstance(sig, str) or not sig.strip():
            return None, f"sign-off {rec.get('id')} is missing required SSH signature"
        ok, detail = ssh_verify(
            signing_payload(rec),
            sig,
            str(rec.get("approver", "")),
            str(policy.get("ssh_allowed_signers", DEFAULT_APPROVALS["ssh_allowed_signers"])),
            str(policy.get("ssh_namespace", DEFAULT_APPROVALS["ssh_namespace"])),
        )
        if not ok:
            return None, f"SSH signature verification failed for {rec.get('id')}: {detail}"
    return rec, ""


def _consume_signoff(project: Path, state: dict[str, Any], signoff: dict[str, Any], consumed_by: str) -> None:
    signoff["consumed"] = True
    signoff["consumed_at"] = utc_now()
    signoff["consumed_by"] = consumed_by
    approvals_dir = aidlc_dir(project) / "approvals"
    artifact = approvals_dir / f"{signoff['id']}-{signoff['gate']}.json"
    if approvals_dir.is_dir():
        atomic_write_json(artifact, signoff)


def cmd_signoff(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    try:
        rc, record = run_signoff(
            project,
            gate=args.gate,
            approver=args.approver,
            ssh_key=args.ssh_key,
        )
    except TTYUnavailable as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if rc != 0 or record is None:
        return rc or 1
    if args.json:
        print(json.dumps(record, indent=2))
    else:
        print(
            f"Recorded sign-off {record['id']} for '{record['gate']}': "
            f"decision={record['decision']}, approver={record['approver']}, "
            f"audit_seq={record['audit_seq']}."
        )
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    base = aidlc_dir(project)
    if not base.is_dir():
        print(f"Error: no .aidlc/ directory found in {project}.", file=sys.stderr)
        return 1
    state = load_state(project) if state_path(project).is_file() else {}
    entries = read_entries(base)
    expected_head = state.get("audit_head")
    errors = verify_chain(base, expected_head=expected_head)

    if args.verify:
        if args.json:
            print(json.dumps({"ok": not errors, "entries": len(entries), "errors": errors}, indent=2))
        elif errors:
            for err in errors:
                print(f"[TAMPER] {err}", file=sys.stderr)
            print(f"Audit verification FAILED ({len(errors)} error(s)).", file=sys.stderr)
        else:
            print(f"Audit chain verified OK ({len(entries)} entry/entries, head={expected_head or GENESIS_HASH}).")
        return 1 if errors else 0

    shown = entries[-args.tail :] if args.tail and args.tail > 0 else entries
    if args.json:
        print(json.dumps({"ok": not errors, "entries": shown, "errors": errors}, indent=2))
        return 0

    print(f"Audit log: {len(entries)} entry/entries | chain={'OK' if not errors else 'BROKEN'}")
    for e in shown:
        if e.get("_corrupt"):
            print(f"  [CORRUPT line {e['_line']}] {e['_error']}")
            continue
        print(
            f"  #{str(e.get('seq')).zfill(3)} {e.get('ts')} [{e.get('event')}] actor={e.get('actor')} "
            f"phase={e.get('phase') or '-'} hash={str(e.get('hash', ''))[:12]}"
        )
    return 0


def cmd_trace(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    req_file = Path(args.requirements_file).resolve() if args.requirements_file else None
    test_paths = (
        [p.strip() for p in args.test_paths.split(",") if p.strip()]
        if args.test_paths
        else None
    )
    state = load_state(project) if state_path(project).is_file() else None
    report = build_traceability_report(
        project,
        state,
        requirements_file=req_file,
        test_paths=test_paths,
    )

    if args.write:
        md = render_traceability_markdown(report)
        out_path = aidlc_dir(project) / "construction" / "traceability-matrix.md"
        with state_lock(aidlc_dir(project), timeout=lock_timeout_seconds()):
            atomic_write_text(out_path, md)
            if state_path(project).is_file():
                fresh = load_state(project)
                fresh["traceability"] = {
                    "checked_at": utc_now(),
                    "total": report["total"],
                    "covered": report["covered"],
                    "coverage_pct": report["coverage_pct"],
                    "uncovered": report["uncovered"],
                    "must_uncovered": report["must_uncovered"],
                    "orphan_test_refs": sorted(report["orphan_test_refs"].keys()),
                    "artifact": ".aidlc/construction/traceability-matrix.md",
                }
                _record_audit(
                    project,
                    fresh,
                    "trace_checked",
                    {
                        "total": report["total"],
                        "covered": report["covered"],
                        "coverage_pct": report["coverage_pct"],
                        "uncovered": report["uncovered"],
                    },
                )
                save_state(project, fresh)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"Traceability: {report['covered']}/{report['total']} covered "
            f"({report['coverage_pct']}%) across {report['test_files_scanned']} test file(s)."
        )
        for row in report["matrix"]:
            tag = "OK  " if row["status"] == "covered" else "MISS"
            t_count = len(row["tests"])
            u_str = ",".join(row["units"]) or "-"
            print(f"  [{tag}] {row['id']:6s} ({row['priority']:6s}) units={u_str} tests={t_count}")
        if report["orphan_test_refs"]:
            print(f"Orphan test refs: {', '.join(sorted(report['orphan_test_refs'].keys()))}")
        if args.write:
            print("Wrote .aidlc/construction/traceability-matrix.md")

    if args.strict and (report["total"] == 0 or report["uncovered"] or report["orphan_test_refs"]):
        return 1
    return 0


def cmd_advance(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()

    # If --interactive is requested and we are advancing via human approval, collect sign-off first.
    if getattr(args, "interactive", False) and args.approved_by == "human":
        cur_snapshot = load_state(project)
        gate_candidate = f"{cur_snapshot['phase']}_to_{args.to_phase}"
        if gate_candidate in SIGNOFF_GATES:
            try:
                rc, _ = run_signoff(project, gate=gate_candidate)
            except (TTYUnavailable, RuntimeError) as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            if rc != 0:
                return rc

    with state_lock(aidlc_dir(project), timeout=lock_timeout_seconds()):
        state = load_state(project)
        audit_err = _verify_audit_integrity(project, state)
        if audit_err:
            print(f"Gate blocked: {audit_err}.", file=sys.stderr)
            return 1

        pending_rb = state.get("pending_rollback_review")
        if isinstance(pending_rb, dict) and pending_rb:
            print(
                f"Gate blocked: unacknowledged rollback {pending_rb.get('id', 'rollback')} "
                f"({pending_rb.get('from_phase')} -> {pending_rb.get('to_phase')}). "
                f"Notify the user, present {pending_rb.get('artifact', '.aidlc/rollbacks/')} via ask_question / AskUserQuestion "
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
            _record_audit(project, state, "advance", {"from": cur, "to": target, "approved_by": "auto", "fast_track": True})
            save_state(project, state)
            print("Advanced triage -> construction (fast-track).")
            return 0

        if cur == "triage" and target == "inception":
            state["phase"] = "inception"
            _record_audit(project, state, "advance", {"from": cur, "to": target, "approved_by": args.approved_by})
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
            orch = load_plugin_defaults().get("orchestration", {})
            require_verifier = bool(
                orch.get("require_verifier_for_code_changes", orch.get("require_verifier_approval", True))
            )
            if require_verifier and args.approved_by != "human":
                ok_verifier, missing_verifier = _has_verifier_construction_approval(state)
                if not ok_verifier:
                    print(
                        "Gate blocked (construction_to_operation): missing verifier APPROVED handoff for construction "
                        f"(missing: {', '.join(missing_verifier) or 'all'}). "
                        "Record verifier approval via 'state.py record-handoff --from verifier --phase construction --status APPROVED ...' "
                        "or obtain explicit human override.",
                        file=sys.stderr,
                    )
                    return 1
            if require_traceability_for_operation() and args.approved_by != "human":
                req_file = aidlc_dir(project) / "inception" / "requirements.md"
                if req_file.is_file():
                    tr = build_traceability_report(project, state, requirements_file=req_file)
                    if tr["total"] > 0 and tr["must_uncovered"]:
                        print(
                            "Gate blocked (construction_to_operation): uncovered Must requirement(s) "
                            f"without linked tests: {', '.join(tr['must_uncovered'])}. "
                            "Add tests referencing these IDs (e.g. '# Covers: FR-1') and run 'state.py trace'.",
                            file=sys.stderr,
                        )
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

        consumed_signoff: dict[str, Any] | None = None
        if args.approved_by == "human" and approvals_policy(state).get("require_signoff", True):
            consumed_signoff, reason = _find_valid_signoff(project, state, gate_key)
            if consumed_signoff is None:
                print(
                    f"Gate blocked ({gate_key}): interactive human sign-off required ({reason}). "
                    f"Have the human run 'python3 scripts/state.py signoff --project {project} --gate {gate_key}' "
                    "in their own terminal (or pass --interactive).",
                    file=sys.stderr,
                )
                return 1

        gate_record: dict[str, Any] = {
            "status": "approved",
            "approved_by": args.approved_by,
            "at": utc_now(),
            "notes": args.notes or "",
        }
        if consumed_signoff is not None:
            _consume_signoff(project, state, consumed_signoff, f"advance:{gate_key}")
            gate_record["signoff_id"] = consumed_signoff["id"]
            gate_record["approver"] = consumed_signoff["approver"]
            gate_record["signoff_audit_hash"] = consumed_signoff.get("audit_hash")

        state["gates"][gate_key] = gate_record
        state["phase"] = target
        _record_audit(
            project,
            state,
            "advance",
            {
                "from": cur,
                "to": target,
                "gate": gate_key,
                "approved_by": args.approved_by,
                "signoff_id": consumed_signoff["id"] if consumed_signoff else None,
                "notes": args.notes or "",
            },
            actor=f"human:{consumed_signoff['approver']}" if consumed_signoff else args.approved_by,
        )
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

    reason = args.reason.strip()
    if not reason:
        print("Error: --reason must be non-empty.", file=sys.stderr)
        return 1

    with state_lock(aidlc_dir(project), timeout=lock_timeout_seconds()):
        state = load_state(project)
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
        atomic_write_json(rollbacks_dir / f"{slug}.json", record)

        md_body = (
            f"## Rollback {rollback_id}: `{cur}` -> `{target}`\n\n"
            f"- **Timestamp**: `{ts}`\n"
            f"- **Triggered By**: `{args.triggered_by}`\n"
            f"- **Reason**: {reason}\n"
            f"- **Reopened Units**: {', '.join(affected_units) or 'none'}\n\n"
            f"{git_md}\n\n"
            "### Mandatory User Notification & Review Action\n\n"
            "1. Notify the user immediately about this rollback and present all changed files, reverted commits, and diffs above for full review.\n"
            "2. Call `ask_question` (or `AskUserQuestion` in Claude Code) so the user can review all changes, ask or answer clarifying questions, and choose the recovery path.\n"
            f"3. Run `python3 scripts/state.py signoff --project <dir> --gate rollback_review` then `python3 scripts/state.py ack-rollback --project <dir> --approved-by human --decision \"<user answer>\"` to unlock progression.\n"
        )
        atomic_write_text(rollbacks_dir / f"{slug}.md", md_body)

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
        _record_audit(
            project,
            state,
            "rollback",
            {
                "id": rollback_id,
                "from_phase": cur,
                "to_phase": target,
                "reason": reason,
                "affected_units": affected_units,
                "git_revert_status": git_meta["git_revert_status"],
            },
            actor=args.triggered_by,
        )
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
    decision = args.decision.strip()
    if not decision:
        print("Error: --decision must be non-empty.", file=sys.stderr)
        return 1

    if getattr(args, "interactive", False):
        try:
            rc, _ = run_signoff(project, gate="rollback_review")
        except (TTYUnavailable, RuntimeError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if rc != 0:
            return rc

    with state_lock(aidlc_dir(project), timeout=lock_timeout_seconds()):
        state = load_state(project)
        audit_err = _verify_audit_integrity(project, state)
        if audit_err:
            print(f"Gate blocked: {audit_err}.", file=sys.stderr)
            return 1

        pending_rb = state.get("pending_rollback_review")
        if not isinstance(pending_rb, dict) or not pending_rb:
            print("Error: no pending rollback review to acknowledge.", file=sys.stderr)
            return 1

        consumed_signoff: dict[str, Any] | None = None
        if approvals_policy(state).get("require_signoff", True):
            consumed_signoff, reason = _find_valid_signoff(project, state, "rollback_review")
            if consumed_signoff is None:
                print(
                    f"Gate blocked (rollback_review): interactive human sign-off required ({reason}). "
                    f"Have the human run 'python3 scripts/state.py signoff --project {project} --gate rollback_review' "
                    "in their own terminal (or pass --interactive).",
                    file=sys.stderr,
                )
                return 1

        ts = utc_now()
        rb_id = pending_rb.get("id", "")
        slug = ""
        for item in state.get("rollbacks", []):
            if item.get("id") == rb_id:
                item["acknowledged_by"] = args.approved_by
                item["acknowledged_at"] = ts
                item["user_decision"] = decision
                if consumed_signoff is not None:
                    item["signoff_id"] = consumed_signoff["id"]
                    item["approver"] = consumed_signoff["approver"]
                slug = item.get("slug", "")
                rollbacks_dir = aidlc_dir(project) / "rollbacks"
                rollbacks_dir.mkdir(parents=True, exist_ok=True)
                if slug:
                    atomic_write_json(rollbacks_dir / f"{slug}.json", item)
                    md_file = rollbacks_dir / f"{slug}.md"
                    if md_file.is_file():
                        existing_md = md_file.read_text(encoding="utf-8")
                        decision_section = (
                            "\n### User Review Decision\n\n"
                            f"- **Timestamp**: `{ts}`\n"
                            f"- **Approved By**: `{args.approved_by}`\n"
                            f"- **Decision**: {decision}\n"
                        )
                        atomic_write_text(md_file, existing_md + decision_section)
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
        if consumed_signoff is not None:
            _consume_signoff(project, state, consumed_signoff, f"ack-rollback:{rb_id}")
        state["pending_rollback_review"] = None
        _record_audit(
            project,
            state,
            "ack_rollback",
            {
                "id": rb_id,
                "approved_by": args.approved_by,
                "signoff_id": consumed_signoff["id"] if consumed_signoff else None,
                "decision": decision,
            },
            actor=f"human:{consumed_signoff['approver']}" if consumed_signoff else args.approved_by,
        )
        save_state(project, state)
    print(f"Rollback {rb_id} acknowledged by '{args.approved_by}'. Workflow unlocked.")
    return 0


def cmd_volume(args: argparse.Namespace) -> int:
    """Show or set the project's AI-DLC volume (0 off .. 4 max)."""
    project = Path(args.project).resolve()
    cfg = load_plugin_defaults()
    levels = volume_levels(cfg)
    if not levels:
        print("Error: config/config.json has no volume.levels section.", file=sys.stderr)
        return 1

    if args.level is None:
        try:
            vol = resolve_volume(project, cfg)
        except ProfileError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if vol is None:
            gov = cfg.get("governance", {})
            print(
                f"Volume : not set for {project} (follows global config: mode="
                f"{gov.get('mode', 'balanced')}, default depth={gov.get('default_depth', 'auto')})."
            )
        else:
            print(f"Volume : {describe_volume(vol[0], vol[1], cfg)}")
        if args.list or vol is None:
            print("Levels :")
            for lvl in sorted(levels):
                spec = levels[lvl]
                print(f"  {lvl} {spec.get('name', ''):<9} {spec.get('description', '')}")
        return 0

    if not VOLUME_MIN <= args.level <= VOLUME_MAX:
        print(f"Error: level must be {VOLUME_MIN}-{VOLUME_MAX}.", file=sys.stderr)
        return 1
    spec = levels.get(args.level)
    if spec is None:
        print(f"Error: level {args.level} is not defined in config volume.levels.", file=sys.stderr)
        return 1

    try:
        current = resolve_volume(project, cfg)
    except ProfileError:
        current = None
    current_level = current[0] if current else None
    if relaxes_global(spec, cfg, args.level, current_level):
        gov_mode = cfg.get("governance", {}).get("mode", "balanced")
        if not spec.get("enabled", True):
            what = "turns AI-DLC off for this project"
        elif relaxes_global(spec, cfg):
            what = f"runs mode={effective_settings(spec, cfg)['mode']}, less strict than the global mode={gov_mode}"
        else:
            what = f"is lower than the current volume {current_level}"
        print(
            f"Warning: volume {args.level} ({spec.get('name', '')}) {what}. "
            "Agents change a project's volume only when the user asks.",
            file=sys.stderr,
        )
        if not args.yes:
            print("Error: re-run with --yes to confirm lowering the volume (nothing was written).", file=sys.stderr)
            return 1

    base = aidlc_dir(project)
    with state_lock(base, timeout=lock_timeout_seconds()):
        try:
            previous = resolve_volume(project, cfg)
        except ProfileError:
            previous = None
        write_profile(project, args.level, args.set_by)
        state = load_state(project) if state_path(project).is_file() else None
        if state is not None:
            _record_audit(
                project,
                state,
                "volume",
                {"from": previous[0] if previous else None, "to": args.level},
                actor=args.set_by,
            )
            save_state(project, state)

    active = state is not None and state.get("phase") != "completed"
    if active and not spec.get("enabled", True):
        print(f"Volume : {args.level}/{VOLUME_MAX} ({spec.get('name', '')}) for new runs: none can start.")
    else:
        print(f"Volume : {describe_volume(args.level, spec, cfg)}")
    if active:
        keeps = f"Note   : the active run '{state.get('title', '')}' keeps mode={state['mode']} and its gates"
        if not spec.get("enabled", True):
            print(f"{keeps} until completed; state.py init is blocked at volume 0.")
        else:
            new_mode = effective_settings(spec, cfg)["mode"]
            print(
                f"{keeps}; the new volume applies to the next 'state.py init'"
                + (f" (mode={new_mode})." if new_mode != state["mode"] else ".")
            )
    elif not spec.get("enabled", True):
        print("Note   : state.py init is blocked at volume 0.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage .aidlc/ workflow state, locks, audit trail, sign-offs, traceability, units, handoffs, and rollbacks."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize .aidlc/ in a target project.")
    p_init.add_argument("--project", required=True)
    p_init.add_argument("--title", required=True)
    p_init.add_argument("--intent", default="")
    p_init.add_argument("--depth", choices=list(VALID_DEPTHS))
    p_init.add_argument("--mode", choices=list(VALID_MODES))
    p_init.add_argument("--force", action="store_true")
    p_init.add_argument(
        "--headless",
        action="store_true",
        help=(
            "Headless VM mode (no local /dev/tty): uses autonomous phase gates while preserving "
            "full depth and verifier/traceability rigor, with GitHub PR review as the human gate."
        ),
    )

    p_vol = sub.add_parser(
        "volume",
        help="Show or set the project's AI-DLC volume (0 off, 1 light, 2 balanced, 3 strict, 4 max).",
    )
    p_vol.add_argument("--project", required=True)
    p_vol.add_argument("level", nargs="?", type=int, help="New level 0-4; omit to show the current level.")
    p_vol.add_argument("--set-by", default="cli", help="Who set the level (recorded in the profile and audit trail).")
    p_vol.add_argument("--list", action="store_true", help="Also list all levels.")
    p_vol.add_argument(
        "--yes",
        action="store_true",
        help="Confirm a level that turns AI-DLC off or is less strict than the global mode.",
    )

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
    p_reg.add_argument("--requirements", default="", help="Comma-separated requirement IDs (e.g. BR-1,FR-1,NFR-1).")
    p_reg.add_argument("--tests", default="", help="Comma-separated test file paths covering this unit.")
    p_reg.add_argument("--wave", type=int, default=None)
    p_reg.add_argument("--notes", default="")
    p_reg.add_argument("--allow-overlap", action="store_true")

    p_upd = sub.add_parser("update-unit", help="Update a work unit status.")
    p_upd.add_argument("--project", required=True)
    p_upd.add_argument("--id", required=True)
    p_upd.add_argument("--status", required=True, choices=list(VALID_UNIT_STATUSES))
    p_upd.add_argument("--notes")
    p_upd.add_argument("--requirements", default=None)
    p_upd.add_argument("--tests", default=None)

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

    p_sign = sub.add_parser("signoff", help="Record interactive human sign-off (via /dev/tty) for a gate.")
    p_sign.add_argument("--project", required=True)
    p_sign.add_argument("--gate", required=True, choices=list(SIGNOFF_GATES))
    p_sign.add_argument("--approver", default=None, help="Default approver name for prompt.")
    p_sign.add_argument("--ssh-key", dest="ssh_key", default=None, help="Path to SSH key for cryptographic signing.")
    p_sign.add_argument("--json", action="store_true")

    p_aud = sub.add_parser("audit", help="Inspect or verify the hash-chained .aidlc/audit/audit.jsonl trail.")
    p_aud.add_argument("--project", required=True)
    p_aud.add_argument("--verify", action="store_true", help="Verify hash chain integrity and exit 1 on tampering.")
    p_aud.add_argument("--tail", type=int, default=0, help="Show only the last N entries.")
    p_aud.add_argument("--json", action="store_true")

    p_tr = sub.add_parser("trace", help="Compute requirements-to-tests traceability matrix.")
    p_tr.add_argument("--project", required=True)
    p_tr.add_argument("--requirements-file", dest="requirements_file", default=None)
    p_tr.add_argument("--test-paths", dest="test_paths", default="", help="Comma-separated test files or dirs.")
    p_tr.add_argument("--strict", action="store_true", help="Exit 1 if any requirement is uncovered or orphan refs exist.")
    p_tr.add_argument("--write", action="store_true", help="Write .aidlc/construction/traceability-matrix.md and record in state.")
    p_tr.add_argument("--json", action="store_true")

    p_adv = sub.add_parser("advance", help="Enforce gate policy and advance phase.")
    p_adv.add_argument("--project", required=True)
    p_adv.add_argument(
        "--to",
        dest="to_phase",
        required=True,
        choices=["inception", "construction", "operation", "completed"],
    )
    p_adv.add_argument("--approved-by", required=True, choices=list(VALID_APPROVERS))
    p_adv.add_argument("--interactive", action="store_true", help="Run interactive /dev/tty sign-off before advancing.")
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
    p_ack.add_argument("--interactive", action="store_true", help="Run interactive /dev/tty sign-off before unlocking.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "init": cmd_init,
        "volume": cmd_volume,
        "triage": cmd_triage,
        "status": cmd_status,
        "register-unit": cmd_register_unit,
        "update-unit": cmd_update_unit,
        "record-handoff": cmd_record_handoff,
        "signoff": cmd_signoff,
        "audit": cmd_audit,
        "trace": cmd_trace,
        "advance": cmd_advance,
        "rollback": cmd_rollback,
        "ack-rollback": cmd_ack_rollback,
    }
    try:
        return handlers[args.command](args)
    except StateLockTimeout as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
