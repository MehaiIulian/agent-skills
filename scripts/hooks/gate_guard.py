#!/usr/bin/env python3
"""Optional AI-DLC lifecycle hook guarding phases, injecting state, and enforcing 50% context rotation.

Works with two harnesses, detected from the payload shape:

* **Antigravity** (`hooks.json`): camelCase payload (`hookEventName`, `toolCall.args`,
  `workspacePaths`, `initialNumSteps`, `transcriptPath`). Replies with `injectSteps` /
  `{"decision": "ask"}`. Events: SessionStart, PreInvocation, PreToolUse.
* **Claude Code** (`.claude/settings.json`): snake_case payload (`hook_event_name`,
  `tool_name`, `tool_input`, `cwd`). Replies with `hookSpecificOutput`
  (`additionalContext` / `permissionDecision: "ask"`). Events: SessionStart, PreToolUse.
  Context rotation is left to Claude Code's own context management (no PreInvocation event).
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent.parent


def _load_context_policy() -> dict[str, int | bool]:
    defaults: dict[str, int | bool] = {
        "context_rotation_threshold_pct": 50,
        "max_steps_before_handoff": 25,
        "context_window_token_budget": 200000,
        "fresh_subagent_per_unit": True,
        "handoff_max_tokens": 1500,
    }
    cfg_file = PLUGIN_ROOT / "config" / "config.json"
    if not cfg_file.is_file():
        return defaults
    try:
        orch = json.loads(cfg_file.read_text(encoding="utf-8")).get("orchestration", {})
        for key in defaults:
            if key in orch:
                defaults[key] = orch[key]
    except (OSError, json.JSONDecodeError):
        pass
    return defaults


def _find_aidlc_state(payload: dict[str, Any]) -> tuple[Path, dict[str, Any]] | tuple[None, None]:
    """First candidate root (see `_candidate_roots`) holding a readable `.aidlc/state.json`."""
    for root in _candidate_roots(payload):
        state_file = root / ".aidlc" / "state.json"
        if state_file.is_file():
            try:
                data = json.loads(state_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(data, dict):
                return root, data
    return None, None


def _extract_target_path(payload: dict[str, Any]) -> str:
    sources: list[Any] = []
    tool_call = payload.get("toolCall")
    if isinstance(tool_call, dict):
        sources.append(tool_call.get("args"))
    sources.append(payload.get("toolInput"))
    sources.append(payload.get("tool_input"))
    sources.append(payload.get("args"))

    for src in sources:
        if not isinstance(src, dict):
            continue
        for key in ("Path", "path", "TargetFile", "targetFile", "file_path", "notebook_path"):
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _is_inside_aidlc(target_path: str, project_root: Path | None) -> bool:
    if not target_path:
        return False
    p = Path(target_path)
    if project_root is not None:
        try:
            resolved_target = (p if p.is_absolute() else (project_root / p)).resolve()
            resolved_target.relative_to((project_root / ".aidlc").resolve())
            return True
        except ValueError:
            return False
    parts: list[str] = []
    for part in p.parts:
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            else:
                return False
        else:
            parts.append(part)
    return ".aidlc" in parts


def _is_operation_doc_path(target_path: str, project_root: Path | None) -> bool:
    if not target_path:
        return False
    p = Path(target_path)
    if project_root is not None:
        try:
            rel = (p if p.is_absolute() else (project_root / p)).resolve().relative_to(project_root.resolve())
        except ValueError:
            rel = p
    else:
        rel = p
    parts = [part.lower() for part in rel.parts]
    name = rel.name.lower()
    suffix = rel.suffix.lower()
    if "docs" in parts:
        return True
    if suffix in (".md", ".mdx", ".rst", ".txt"):
        return True
    if name.startswith(("readme", "changelog", "license", "release")):
        return True
    return False


def detect_harness(payload: dict[str, Any]) -> str:
    """Return 'claude-code' for Claude Code hook payloads, else 'antigravity'."""
    if "hook_event_name" in payload or "tool_input" in payload or "tool_name" in payload:
        return "claude-code"
    return "antigravity"


HARNESS_TERMS: dict[str, dict[str, str]] = {
    "antigravity": {"ask": "ask_question"},
    "claude-code": {"ask": "AskUserQuestion"},
}


def _inception_requires_approval(mode: str) -> bool:
    cfg_file = PLUGIN_ROOT / "config" / "config.json"
    if cfg_file.is_file():
        try:
            modes = json.loads(cfg_file.read_text(encoding="utf-8")).get("governance", {}).get("modes", {})
            gate = modes.get(mode, {}).get("gates", {}).get("inception_to_construction")
            if isinstance(gate, str):
                return gate != "auto"
        except (OSError, json.JSONDecodeError):
            pass
    return mode in ("strict", "balanced")


def _check_context_rotation(payload: dict[str, Any]) -> dict[str, Any]:
    policy = _load_context_policy()
    threshold_pct = int(policy["context_rotation_threshold_pct"])
    max_steps = int(policy["max_steps_before_handoff"])
    token_budget = int(policy["context_window_token_budget"])
    handoff_cap = int(policy["handoff_max_tokens"])

    reasons: list[str] = []
    steps = payload.get("initialNumSteps")
    if isinstance(steps, int) and steps >= max_steps:
        reasons.append(f"steps={steps} >= {max_steps}")

    transcript_path = payload.get("transcriptPath")
    if isinstance(transcript_path, str) and transcript_path:
        tp = Path(transcript_path)
        if tp.is_file():
            try:
                size_bytes = tp.stat().st_size
                est_tokens = size_bytes // 4
                est_pct = int((est_tokens / max(token_budget, 1)) * 100)
                if est_pct >= threshold_pct:
                    reasons.append(
                        f"estimated context ~{est_pct}% (~{est_tokens} tokens >= {threshold_pct}% of {token_budget})"
                    )
            except OSError:
                pass

    if not reasons:
        return {}

    msg = (
        f"[CONTEXT ROTATION GUARD >= {threshold_pct}%] Triggered ({'; '.join(reasons)}). "
        f"To prevent Context Rot, pause deep work now: record a compact Context-Pointer Handoff "
        f"(<= {handoff_cap} tokens: file paths, commits, .aidlc/state.json, remaining steps — NO raw logs) "
        f"via scripts/state.py record-handoff (or write .aidlc/handoffs/ / send a Handoff Envelope to orchestrator "
        f"if you do not have run_command) and spawn a fresh replacement subagent via invoke_subagent "
        f"(or recommend /compact if you are the primary chat agent)."
    )
    return {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}


def handle_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Evaluate a hook payload and reply in the calling harness's output format."""
    harness = detect_harness(payload)
    event = payload.get("hookEventName") or payload.get("hook_event_name") or ""
    result = _evaluate(payload, event, HARNESS_TERMS[harness])
    if harness == "claude-code":
        return _to_claude_output(event, result)
    return result


def _to_claude_output(event: str, result: dict[str, Any]) -> dict[str, Any]:
    """Translate the Antigravity-shaped decision into Claude Code hook JSON."""
    if not result:
        return {}
    if result.get("decision") == "ask":
        return {
            "hookSpecificOutput": {
                "hookEventName": event or "PreToolUse",
                "permissionDecision": "ask",
                "permissionDecisionReason": result.get("reason", ""),
            }
        }
    texts: list[str] = []
    for step in result.get("injectSteps", []):
        if not isinstance(step, dict):
            continue
        if isinstance(step.get("userMessage"), str):
            texts.append(step["userMessage"])
        sys_msg = step.get("systemMessage")
        if isinstance(sys_msg, dict) and isinstance(sys_msg.get("systemMessage"), str):
            texts.append(sys_msg["systemMessage"])
    if texts:
        return {
            "hookSpecificOutput": {
                "hookEventName": event or "SessionStart",
                "additionalContext": "\n".join(texts),
            }
        }
    return {}


def _home_dir() -> Path | None:
    try:
        return Path.home().resolve()
    except (OSError, RuntimeError):
        return None


def _session_project(payload: dict[str, Any]) -> Path | None:
    """The session's own project dir: `$CLAUDE_PROJECT_DIR` if set, else the payload cwd (no walking)."""
    env_root = os.environ.get("CLAUDE_PROJECT_DIR")
    if env_root:
        return Path(env_root)
    cwd = payload.get("cwd")
    return Path(cwd) if isinstance(cwd, str) and cwd else None


def _project_root(payload: dict[str, Any]) -> Path | None:
    """`$CLAUDE_PROJECT_DIR` if set; else the nearest dir at or above cwd holding `.git`.

    The walk stops below `$HOME` (HOME itself and its ancestors are never used), and when no
    `.git` is found the cwd alone is the project, so a stray `.aidlc/` higher up never applies.
    """
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        return _session_project(payload)
    start = _session_project(payload)
    if start is None or not start.is_absolute():
        return start
    try:
        resolved = start.resolve()
    except OSError:
        return start
    home = _home_dir()
    for d in (resolved, *resolved.parents):
        if home is not None and (d == home or d in home.parents):
            break
        if (d / ".git").exists():
            return d
    return start


def _candidate_roots(payload: dict[str, Any]) -> list[Path]:
    """Roots searched for `.aidlc/` state and profile, in priority order.

    The project root (`_project_root`), then Antigravity `workspacePaths` as given (no ancestor
    walk). State and volume lookups share this list so they never disagree.
    """
    roots: list[Path] = []
    root = _project_root(payload)
    if root is not None:
        roots.append(root)
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list):
        roots.extend(Path(p) for p in ws_paths if isinstance(p, str) and p)
    unique: list[Path] = []
    for root in roots:
        if root not in unique:
            unique.append(root)
    return unique


VolumeInfo = tuple[int, dict[str, Any], dict[str, Any]]


def _project_volume(payload: dict[str, Any], state_root: Path | None = None) -> VolumeInfo | None:
    """(level, level spec, plugin config) for the project's profile.

    With `state_root` (where `.aidlc/state.json` was found) only that root's profile counts,
    so state and volume always describe the same project. Without state, the first candidate
    root with a valid profile is used.
    """
    scripts_dir = PLUGIN_ROOT / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    try:
        from _volume import ProfileError, resolve_volume

        cfg = json.loads((PLUGIN_ROOT / "config" / "config.json").read_text(encoding="utf-8"))
        for root in [state_root] if state_root is not None else _candidate_roots(payload):
            try:
                vol = resolve_volume(root, cfg)
            except ProfileError:
                continue
            if vol is not None:
                return vol[0], vol[1], cfg
    except Exception:
        return None
    return None


def _volume_line(vol: VolumeInfo | None) -> str:
    if vol is None:
        return ""
    from _volume import describe

    return f"[{describe(vol[0], vol[1], vol[2])}]"


def _run_volume_line(state: dict[str, Any], vol: VolumeInfo | None) -> str:
    """Volume text for an active run: its recorded settings, never the level-0 'off' text."""
    try:
        from _volume import VOLUME_MAX, describe_profile_change, describe_run
    except ImportError:
        return ""

    parts: list[str] = []
    run_level = state.get("volume")
    settings = state.get("volume_settings")
    if isinstance(run_level, int) and isinstance(settings, dict):
        parts.append(describe_run(run_level, settings))
    elif isinstance(run_level, int):
        parts.append(f"AI-DLC volume {run_level}/{VOLUME_MAX} recorded when this run started.")
    change = describe_profile_change(run_level if isinstance(run_level, int) else None, vol[:2] if vol else None)
    if change:
        parts.append(change)
    return f"[{' '.join(parts)}]" if parts else ""


def _tuning_line(root: Path | None, state: dict[str, Any] | None = None) -> str:
    """SessionStart text for `<root>/.aidlc/tuning.json` ('' when untuned); never raises.

    With `state` (an active run), a digest differing from the one recorded at init is flagged.
    """
    if root is None:
        return ""
    try:
        scripts_dir = PLUGIN_ROOT / "scripts"
        if str(scripts_dir) not in sys.path:
            sys.path.insert(0, str(scripts_dir))
        from _tuning import describe_tuning, load_effective, tuning_digest

        cfg = json.loads((PLUGIN_ROOT / "config" / "config.json").read_text(encoding="utf-8"))
        tuning = load_effective(root, cfg, PLUGIN_ROOT)[1]
        recorded = state.get("tuning") if isinstance(state, dict) else None
        run_digest = recorded.get("digest") if isinstance(recorded, dict) else None
        if state is None or tuning_digest(tuning) == run_digest:
            return f"[{describe_tuning(tuning)}]" if tuning is not None else ""
        text = describe_tuning(tuning) if tuning is not None else "Project tuning: none"
        return f"[{text} (changed since this run started; applies to next run)]"
    except Exception as exc:
        path = root / ".aidlc" / "tuning.json"
        try:
            from _tuning import path_present  # lstat-based: an untraversable .aidlc raises

            present = path_present(path)
        except Exception:
            present = True  # cannot stat it: report the load error rather than drop it
        return f"[Project tuning unreadable: {exc}]" if present else ""


_GUARDED_EVENTS = ("SessionStart", "PreToolUse")


def _hook_script_exists(command: str, root: Path) -> bool:
    """True when a hook command runs a gate_guard.py that exists.

    `$CLAUDE_PROJECT_DIR` resolves to `root` (the session project), then other `$VAR`s and `~` expand.
    """
    if "gate_guard.py" not in command or "--user-scope" in command:
        return False
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False
    for token in tokens:
        token = token.replace("${CLAUDE_PROJECT_DIR}", str(root)).replace("$CLAUDE_PROJECT_DIR", str(root))
        if not token.endswith("gate_guard.py"):
            continue
        script = Path(os.path.expandvars(token)).expanduser()
        if not script.is_absolute():
            script = root / script
        if script.is_file():
            return True
    return False


def _settings_wire_gate_guard(settings: dict[str, Any], root: Path, events: tuple[str, ...]) -> bool:
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return False
    for event in events:
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        for group in groups:
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list):
                continue
            for entry in entries:
                command = entry.get("command") if isinstance(entry, dict) else None
                if isinstance(command, str) and _hook_script_exists(command, root):
                    return True
    return False


def project_has_own_hook(payload: dict[str, Any]) -> bool:
    """True when the project's own Claude settings really run gate_guard for this event.

    Settings are parsed (a deny rule or comment naming gate_guard.py does not count), the
    command must be wired on the handled event (or SessionStart/PreToolUse when unknown), its
    script must exist, and `disableAllHooks: true` cancels the project's hooks. Only the session
    project (`$CLAUDE_PROJECT_DIR`, else the payload cwd; no ancestor walk) is inspected, and the
    user's home directory is skipped: `~/.claude/settings.json` holds the user-scope hook itself.
    """
    event = payload.get("hook_event_name") or payload.get("hookEventName")
    events = (event,) if isinstance(event, str) and event else _GUARDED_EVENTS
    root = _session_project(payload)
    if root is None:
        return False
    home = _home_dir()
    try:
        if home is not None and root.resolve() == home:
            return False
    except OSError:
        return False
    parsed: list[dict[str, Any]] = []
    for name in ("settings.json", "settings.local.json"):
        f = root / ".claude" / name
        try:
            if not f.is_file():
                continue
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            parsed.append(data)
    if any(d.get("disableAllHooks") is True for d in parsed):
        return False
    return any(_settings_wire_gate_guard(d, root, events) for d in parsed)


def _evaluate(payload: dict[str, Any], event: str, terms: dict[str, str]) -> dict[str, Any]:
    project_root, state = _find_aidlc_state(payload)
    vol = _project_volume(payload, project_root)
    volume_off = vol is not None and not vol[1].get("enabled", True)

    if event == "PreInvocation":
        if volume_off and (state is None or state.get("phase") == "completed"):
            return {}
        return _check_context_rotation(payload)

    if state is None:
        if event == "SessionStart":
            roots = _candidate_roots(payload)
            text = " ".join(t for t in (_volume_line(vol), _tuning_line(roots[0] if roots else None)) if t)
            if text:
                return {"injectSteps": [{"userMessage": text}]}
        return {}

    phase = state.get("phase", "")
    mode = state.get("mode", "balanced")
    depth = state.get("depth", "standard")
    pending_rb = state.get("pending_rollback_review")

    if event == "SessionStart":
        if phase == "completed":
            text = " ".join(t for t in (_volume_line(vol), _tuning_line(project_root)) if t)
            if text:
                return {"injectSteps": [{"userMessage": text}]}
            return {}
        units = state.get("units", {})
        active_units = [
            f"{uid}:{u.get('status', 'pending')}"
            for uid, u in units.items()
            if u.get("status") != "approved"
        ]
        summary = (
            f"[AI-DLC Active Session] Title: {state.get('title', 'Untitled')} | "
            f"Phase: {phase} | Mode: {mode} | Depth: {depth} | "
            f"Active units: {', '.join(active_units) if active_units else 'none'}. "
            f"Read .aidlc/state.json before making changes."
        )
        run_volume = _run_volume_line(state, vol)
        if run_volume:
            summary += " " + run_volume
        run_tuning = _tuning_line(project_root, state)
        if run_tuning:
            summary += " " + run_tuning
        if isinstance(pending_rb, dict) and pending_rb:
            summary += (
                f" [ROLLBACK REVIEW REQUIRED: {pending_rb.get('id', 'rollback')}] "
                f"({pending_rb.get('from_phase')} -> {pending_rb.get('to_phase')}: "
                f"{pending_rb.get('reason', '')}). Notify user, present "
                f"{pending_rb.get('artifact', '.aidlc/rollbacks/')}, call {terms['ask']}, "
                f"and run scripts/state.py signoff --gate rollback_review + ack-rollback --approved-by human."
            )
        if project_root is not None and state.get("audit_head"):
            scripts_dir = PLUGIN_ROOT / "scripts"
            if str(scripts_dir) not in sys.path:
                sys.path.insert(0, str(scripts_dir))
            try:
                from _audit import verify_chain

                audit_errs = verify_chain(project_root / ".aidlc", expected_head=state.get("audit_head"))
                if audit_errs:
                    summary += (
                        f" [AUDIT INTEGRITY WARNING] .aidlc/audit/audit.jsonl failed verification: "
                        f"{audit_errs[0]}. Stop and alert the user."
                    )
            except Exception:
                pass
        return {"injectSteps": [{"userMessage": summary}]}

    if event == "PreToolUse":
        if isinstance(pending_rb, dict) and pending_rb:
            target = _extract_target_path(payload)
            if target and not _is_inside_aidlc(target, project_root):
                return {
                    "decision": "ask",
                    "reason": (
                        f"AI-DLC Rollback Safeguard ({pending_rb.get('id', 'rollback')}): "
                        f"changes were rolled back ({pending_rb.get('from_phase')} -> {pending_rb.get('to_phase')}: "
                        f"{pending_rb.get('reason', '')}). Notify the user, review all changes via {terms['ask']}, "
                        "and run 'scripts/state.py ack-rollback --approved-by human' before modifying files outside .aidlc/."
                    ),
                }
        if phase == "inception" and _inception_requires_approval(mode):
            target = _extract_target_path(payload)
            if target and not _is_inside_aidlc(target, project_root):
                return {
                    "decision": "ask",
                    "reason": (
                        f"AI-DLC {mode} mode: workflow is still in Inception. "
                        "Confirm before modifying files outside .aidlc/ prior to Inception gate approval."
                    ),
                }
        if phase == "operation":
            target = _extract_target_path(payload)
            if (
                target
                and not _is_inside_aidlc(target, project_root)
                and not _is_operation_doc_path(target, project_root)
            ):
                return {
                    "decision": "ask",
                    "reason": (
                        f"AI-DLC {mode} mode: workflow is in Operation. "
                        "Confirm before modifying non-documentation files outside .aidlc/ during Operation "
                        "(production code and test fixes must return to Construction)."
                    ),
                }
        return {}

    return {}


def main() -> int:
    # `--user-scope` marks the copy installed in ~/.claude/settings.json; it stays silent in
    # projects whose own settings already run gate_guard, so the guard never fires twice.
    user_scope = "--user-scope" in sys.argv[1:]
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            print("{}")
            return 0
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            print("{}")
            return 0
        if user_scope and project_has_own_hook(payload):
            print("{}")
            return 0
        result = handle_payload(payload)
        print(json.dumps(result))
    except Exception:
        print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
