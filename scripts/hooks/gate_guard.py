#!/usr/bin/env python3
"""AI-DLC lifecycle hook guarding phases, injecting state, and enforcing 50% context rotation.

Silent (`{}`) in projects without `.aidlc/state.json` or a volume profile >= 1, so it is safe
to enable for every project (on by default in Antigravity `hooks.json`; opt-in for Claude Code).

Works with two harnesses, detected from the payload shape:

* **Antigravity** (`hooks.json`): camelCase payload (`hookEventName`, `toolCall.args`,
  `workspacePaths`, `initialNumSteps`, `transcriptPath`). Replies with `injectSteps` /
  `{"decision": "ask"}`. Events: SessionStart, PreInvocation, PreToolUse. Commands run with
  cwd = plugin root, hence the relative `./scripts/hooks/gate_guard.py`.
* **Claude Code** (`.claude/settings.json`): snake_case payload (`hook_event_name`,
  `tool_name`, `tool_input`, `cwd`). Replies with `hookSpecificOutput`
  (`additionalContext` / `permissionDecision: "ask"`). Events: SessionStart, PreToolUse.
  Context rotation is left to Claude Code's own context management (no PreInvocation event).
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import sys
import tempfile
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


def _safe_is_file(p: Path) -> bool:
    """`p.is_file()`, False on any OSError.

    Python <= 3.12 re-raises errors such as EACCES (e.g. an untraversable `.aidlc/`) where 3.14
    returns False; the hook treats such paths as absent on every version.
    """
    try:
        return p.is_file()
    except OSError:
        return False


def _safe_exists(p: Path) -> bool:
    """`p.exists()`, False on any OSError (see `_safe_is_file`)."""
    try:
        return p.exists()
    except OSError:
        return False


def _find_aidlc_state(payload: dict[str, Any]) -> tuple[Path, dict[str, Any]] | tuple[None, None]:
    """First candidate root (see `_candidate_roots`) holding a readable `.aidlc/state.json`."""
    for root in _candidate_roots(payload):
        state_file = root / ".aidlc" / "state.json"
        if _safe_is_file(state_file):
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


def _write_hook_state(state_file: Path, state_map: dict[str, Any]) -> None:
    """Persist hook debounce state atomically, failing open on I/O errors."""
    tmp_name: str | None = None
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{state_file.name}.", suffix=".tmp", dir=str(state_file.parent)
        )
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(state_map, indent=2, sort_keys=True) + "\n")
        os.replace(tmp_name, state_file)
    except OSError:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _check_context_rotation(payload: dict[str, Any]) -> dict[str, Any]:
    policy = _load_context_policy()
    threshold_pct = int(policy["context_rotation_threshold_pct"])
    max_steps = int(policy["max_steps_before_handoff"])
    token_budget = int(policy["context_window_token_budget"])
    handoff_cap = int(policy["handoff_max_tokens"])

    reasons: list[str] = []
    step_bucket = 0
    steps = payload.get("initialNumSteps")
    if isinstance(steps, int) and not isinstance(steps, bool) and steps >= max_steps:
        step_bucket = steps // max(max_steps, 1)
        reasons.append(f"steps={steps} >= {max_steps}")

    pct_bucket = 0
    transcript_path = payload.get("transcriptPath")
    if isinstance(transcript_path, str) and transcript_path:
        tp = Path(transcript_path)
        if tp.is_file():
            try:
                size_bytes = tp.stat().st_size
                est_tokens = size_bytes // 4
                est_pct = int((est_tokens / max(token_budget, 1)) * 100)
                if est_pct >= threshold_pct:
                    pct_bucket = (est_pct // 10) * 10
                    reasons.append(
                        f"estimated context ~{est_pct}% (~{est_tokens} tokens >= {threshold_pct}% of {token_budget})"
                    )
            except OSError:
                pass

    conv_id_raw = payload.get("conversationId")
    conv_id = conv_id_raw.strip() if isinstance(conv_id_raw, str) and conv_id_raw.strip() else ""
    inv_num = payload.get("invocationNum")

    if not conv_id:
        if isinstance(inv_num, int) and not isinstance(inv_num, bool) and inv_num > 0:
            return {}
        if not reasons:
            return {}
    else:
        art_dir = payload.get("artifactDirectoryPath")
        if isinstance(art_dir, str) and art_dir.strip():
            state_file = Path(art_dir) / "scratch" / ".aidlc_hook_state.json"
        else:
            conv_hash = hashlib.sha256(conv_id.encode("utf-8")).hexdigest()[:16]
            state_file = Path(tempfile.gettempdir()) / f"aidlc-hook-state-{conv_hash}.json"

        state_map: dict[str, Any] = {}
        try:
            if state_file.is_file():
                loaded = json.loads(state_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    state_map = loaded
        except (OSError, json.JSONDecodeError):
            state_map = {}

        if not reasons:
            if conv_id in state_map:
                del state_map[conv_id]
                _write_hook_state(state_file, state_map)
            return {}

        prev = state_map.get(conv_id)
        prev_step = int(prev.get("step_bucket", 0)) if isinstance(prev, dict) else 0
        prev_pct = int(prev.get("pct_bucket", 0)) if isinstance(prev, dict) else 0
        if step_bucket <= prev_step and pct_bucket <= prev_pct:
            return {}

        state_map[conv_id] = {
            "step_bucket": max(step_bucket, prev_step),
            "pct_bucket": max(pct_bucket, prev_pct),
        }
        _write_hook_state(state_file, state_map)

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


_ROOT_MARKERS = ("state.json", "profile.json")


def _has_aidlc_marker(d: Path) -> bool:
    return any(_safe_is_file(d / ".aidlc" / name) for name in _ROOT_MARKERS)


def _is_home_or_above(d: Path, home: Path | None) -> bool:
    return home is not None and (d == home or d in home.parents)


def _resolved(p: Path) -> Path | None:
    try:
        return p.resolve()
    except (OSError, RuntimeError):
        return None


def _payload_cwd(payload: dict[str, Any]) -> Path | None:
    cwd = payload.get("cwd")
    return Path(cwd) if isinstance(cwd, str) and cwd else None


def _nearest_marker(start: Path, bound: Path) -> Path:
    """Nearest dir from `start` up to `bound` (inclusive) holding `.aidlc/state.json` or
    `.aidlc/profile.json`; `bound` itself when none does. `start` must be at or below `bound`."""
    for d in (start, *start.parents):
        if _has_aidlc_marker(d):
            return d
        if d == bound:
            break
    return bound


def _root_from_cwd(cwd: Path, home: Path | None) -> Path:
    """Rule for a resolved cwd without a usable `$CLAUDE_PROJECT_DIR`.

    The walk's upper bound is the nearest dir at or above cwd holding `.git`, searched strictly
    below `$HOME` (a cwd that is `$HOME` itself is used as-is). Within that bound the nearest
    `.aidlc` marker wins, else the `.git` dir. Without a `.git` bound the cwd alone is the project.
    """
    if home is not None and cwd == home:
        return cwd
    for d in (cwd, *cwd.parents):
        if _is_home_or_above(d, home):
            break
        if _safe_exists(d / ".git"):
            return _nearest_marker(cwd, d)
    return cwd


def _project_root(payload: dict[str, Any]) -> Path | None:
    """The project whose `.aidlc/` state and profile apply.

    * `$CLAUDE_PROJECT_DIR` set and the payload cwd inside it: walk from cwd up to and including
      `$CLAUDE_PROJECT_DIR`; the nearest `.aidlc` marker wins, else `$CLAUDE_PROJECT_DIR`.
    * cwd outside `$CLAUDE_PROJECT_DIR` (or that dir is `$HOME`/above and cwd lies below it), or no
      env var: `_root_from_cwd` (nearest marker up to the `.git` root, never climbing into `$HOME`).
    * No cwd: `$CLAUDE_PROJECT_DIR` (or None).
    """
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    env_dir = Path(env) if env else None
    cwd = _payload_cwd(payload)
    if cwd is None or not cwd.is_absolute():
        return env_dir if env_dir is not None else cwd
    resolved_cwd = _resolved(cwd)
    if resolved_cwd is None:
        return env_dir if env_dir is not None else cwd
    home = _home_dir()
    if env_dir is not None:
        resolved_env = _resolved(env_dir)
        if resolved_env is None:
            return env_dir
        inside = resolved_cwd == resolved_env or resolved_env in resolved_cwd.parents
        if inside and (resolved_cwd == resolved_env or not _is_home_or_above(resolved_env, home)):
            return _nearest_marker(resolved_cwd, resolved_env)
    return _root_from_cwd(resolved_cwd, home)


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


def _project_volume(payload: dict[str, Any], state_root: Path | None = None) -> tuple[Path, VolumeInfo] | None:
    """(root, (level, level spec, plugin config)) for the project's profile.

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
                return root, (vol[0], vol[1], cfg)
    except Exception:
        return None
    return None


def _volume_line(vol: VolumeInfo | None, root: Path | None = None) -> str:
    """Bracketed profile summary; with `root` (multi-root sessions) the line names that root."""
    if vol is None:
        return ""
    from _volume import describe

    text = describe(vol[0], vol[1], vol[2])
    if root is not None:
        head, sep, tail = text.partition(": ")
        text = f"{head} for {root}{sep}{tail}" if sep else f"{text} ({root})"
    return f"[{text}]"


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

    `$CLAUDE_PROJECT_DIR` resolves to `root` (the settings dir inspected), then other `$VAR`s and `~` expand.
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
    script must exist, and `disableAllHooks: true` cancels the project's hooks. Only the settings
    Claude Code actually loaded are inspected: `$CLAUDE_PROJECT_DIR` when set (even if the cwd
    resolves to another project), else the resolved project root (`_project_root`); no ancestor
    settings. The user's home directory is skipped: `~/.claude/settings.json` holds the
    user-scope hook itself.
    """
    event = payload.get("hook_event_name") or payload.get("hookEventName")
    events = (event,) if isinstance(event, str) and event else _GUARDED_EVENTS
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    root = Path(env) if env else _project_root(payload)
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
    hit = _project_volume(payload, project_root)
    vol_root, vol = hit if hit is not None else (None, None)
    volume_off = vol is not None and not vol[1].get("enabled", True)
    # With several candidate roots (Antigravity multi-root), messages name the root they describe.
    multi_root = len(_candidate_roots(payload)) > 1

    if event == "PreInvocation":
        # Rotation is an AI-DLC instruction: it fires for an active (not completed) run at any
        # volume, or for a profile at volume >= 1 (no run yet, or only a completed one).
        active_run = state is not None and state.get("phase") != "completed"
        if active_run or (vol is not None and not volume_off):
            return _check_context_rotation(payload)
        return {}

    if state is None:
        if event == "SessionStart":
            roots = _candidate_roots(payload)
            tuning_root = vol_root if vol_root is not None else (roots[0] if roots else None)
            vol_text = _volume_line(vol, vol_root if multi_root else None)
            text = " ".join(t for t in (vol_text, _tuning_line(tuning_root)) if t)
            if text:
                return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
        return {}

    phase = state.get("phase", "")
    mode = state.get("mode", "balanced")
    depth = state.get("depth", "standard")
    pending_rb = state.get("pending_rollback_review")

    if event == "SessionStart":
        if phase == "completed":
            vol_text = _volume_line(vol, vol_root if multi_root else None)
            text = " ".join(t for t in (vol_text, _tuning_line(project_root)) if t)
            if text:
                return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
            return {}
        units = state.get("units", {})
        active_units = [
            f"{uid}:{u.get('status', 'pending')}"
            for uid, u in units.items()
            if u.get("status") != "approved"
        ]
        where = f" for {project_root}" if multi_root and project_root is not None else ""
        summary = (
            f"[AI-DLC Active Session{where}] Title: {state.get('title', 'Untitled')} | "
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
        if state.get("headless") is True:
            human_gate = state.get("human_gate", "github_pr")
            summary += (
                f" [Headless VM mode: no local /dev/tty; autonomous phase gates active, "
                f"verifier APPROVED + trace --strict enforced; human gate={human_gate} — "
                "deliver via feature branch + Pull Request, never push/merge directly to main.]"
            )
        if isinstance(pending_rb, dict) and pending_rb:
            summary += (
                f" [ROLLBACK REVIEW REQUIRED: {pending_rb.get('id', 'rollback')}] "
                f"({pending_rb.get('from_phase')} -> {pending_rb.get('to_phase')}: "
                f"{pending_rb.get('reason', '')}). Notify user, present "
                f"{pending_rb.get('artifact', '.aidlc/rollbacks/')}, call {terms['ask']}, "
                f"and run scripts/state.py signoff --gate rollback_review + ack-rollback --approved-by human."
            )
        if project_root is not None:
            scripts_dir = PLUGIN_ROOT / "scripts"
            if str(scripts_dir) not in sys.path:
                sys.path.insert(0, str(scripts_dir))
            try:
                from _audit import GENESIS_HASH, read_entries, verify_chain

                aidlc = project_root / ".aidlc"
                entries = read_entries(aidlc)
                expected_head = state.get("audit_head")
                if entries and not (isinstance(expected_head, str) and expected_head.strip()):
                    summary += (
                        " [AUDIT INTEGRITY WARNING] .aidlc/state.json is missing audit_head while "
                        "audit.jsonl has entries. Stop and alert the user."
                    )
                else:
                    head_arg = (
                        expected_head
                        if isinstance(expected_head, str) and expected_head.strip()
                        else GENESIS_HASH
                    )
                    audit_errs = verify_chain(aidlc, expected_head=head_arg)
                    if audit_errs:
                        summary += (
                            f" [AUDIT INTEGRITY WARNING] .aidlc/audit/audit.jsonl failed verification: "
                            f"{audit_errs[0]}. Stop and alert the user."
                        )
            except Exception:
                pass
        return {"injectSteps": [{"systemMessage": {"systemMessage": summary}}]}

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
