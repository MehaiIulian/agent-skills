#!/usr/bin/env python3
"""Per-project AI-DLC volume rocker.

A project opts in by storing a level (0-4) in `<project>/.aidlc/profile.json`. The level's
settings come from `config/config.json` -> `volume.levels`, so every project shares one
definition of "light", "strict", ... and tuning stays central. Projects without a profile
are unaffected: they follow the global `governance` / `orchestration` settings.

Level fields (all optional except name/description/enabled):
  enabled                  False = AI-DLC dormant for the project (level 0)
  mode                     governance mode for new runs (strict | balanced | autonomous)
  default_depth            depth for new runs (auto | fast-track | standard | deep)
  max_parallel_subagents   overrides orchestration.max_parallel_subagents for the project
  always_security_audit    True = security audit on every change, not only sensitive ones
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

VOLUME_MIN = 0
VOLUME_MAX = 4
PROFILE_FILE = "profile.json"
HISTORY_CAP = 50  # profile.json keeps the last N volume changes (a durable record without .aidlc state)
MODE_STRICTNESS = {"autonomous": 0, "balanced": 1, "strict": 2}
LEVEL_FIELDS = (
    "name",
    "description",
    "enabled",
    "mode",
    "default_depth",
    "max_parallel_subagents",
    "always_security_audit",
)


class ProfileError(ValueError):
    """Raised when a project profile is unreadable or holds an invalid level."""


def profile_path(project: Path) -> Path:
    return project / ".aidlc" / PROFILE_FILE


def volume_levels(cfg: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Level specs from config, keyed by int. Empty when the config has no volume section."""
    raw = (cfg.get("volume") or {}).get("levels") or {}
    out: dict[int, dict[str, Any]] = {}
    for key, spec in raw.items():
        try:
            out[int(key)] = dict(spec)
        except (TypeError, ValueError):
            continue
    return out


def load_profile(project: Path) -> dict[str, Any] | None:
    """Return the project profile, or None when the project has not set a volume."""
    path = profile_path(project)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProfileError(f"{path} is not valid JSON ({exc}).") from exc
    if not isinstance(data, dict):
        raise ProfileError(f"{path} must contain a JSON object.")
    level = data.get("volume")
    if not isinstance(level, int) or isinstance(level, bool) or not VOLUME_MIN <= level <= VOLUME_MAX:
        raise ProfileError(f"{path}: 'volume' must be an integer {VOLUME_MIN}-{VOLUME_MAX}.")
    return data


def resolve_volume(project: Path, cfg: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    """(level, spec) for a project with a profile, else None (global settings apply)."""
    profile = load_profile(project)
    if profile is None:
        return None
    level = profile["volume"]
    spec = volume_levels(cfg).get(level)
    if spec is None:
        raise ProfileError(f"Volume level {level} is not defined in config/config.json volume.levels.")
    return level, spec


def _existing_profile(path: Path) -> dict[str, Any]:
    """Best-effort read of the current profile so a rewrite keeps its level and history."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def write_profile(project: Path, level: int, set_by: str) -> dict[str, Any]:
    """Store `level` in the project profile, appending a capped (from, to, set_by, at) history entry."""
    if not VOLUME_MIN <= level <= VOLUME_MAX:
        raise ProfileError(f"volume must be {VOLUME_MIN}-{VOLUME_MAX}, got {level}.")
    path = profile_path(project)
    old = _existing_profile(path)
    previous = old.get("volume")
    if not isinstance(previous, int) or isinstance(previous, bool):
        previous = None
    history = [h for h in old.get("history", []) if isinstance(h, dict)] if isinstance(old.get("history"), list) else []
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    history.append({"from": previous, "to": level, "set_by": set_by, "at": now})
    data = {
        "volume": level,
        "set_by": set_by,
        "updated_at": now,
        "history": history[-HISTORY_CAP:],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return data


def relaxes_global(spec: dict[str, Any], cfg: dict[str, Any], level: int | None = None, current: int | None = None) -> bool:
    """True when a level turns AI-DLC off, runs a less strict mode than the global config,
    or (given `level` and the profile's `current` level) is lower than the current level."""
    if not spec.get("enabled", True):
        return True
    if level is not None and current is not None and level < current:
        return True
    global_mode = cfg.get("governance", {}).get("mode", "balanced")
    level_mode = spec.get("mode", global_mode)
    return MODE_STRICTNESS.get(level_mode, 1) < MODE_STRICTNESS.get(global_mode, 1)


def effective_settings(spec: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Settings a project at this level runs with (level overrides, else global config)."""
    gov = cfg.get("governance", {})
    orch = cfg.get("orchestration", {})
    return {
        "name": spec.get("name", ""),
        "enabled": bool(spec.get("enabled", True)),
        "mode": spec.get("mode", gov.get("mode", "balanced")),
        "default_depth": spec.get("default_depth", gov.get("default_depth", "auto")),
        "max_parallel_subagents": spec.get(
            "max_parallel_subagents", orch.get("max_parallel_subagents", 4)
        ),
        "always_security_audit": bool(spec.get("always_security_audit", False)),
    }


def _settings_text(level: int, settings: dict[str, Any]) -> str:
    security = "every change" if settings.get("always_security_audit") else "sensitive changes"
    return (
        f"AI-DLC volume {level}/{VOLUME_MAX} ({settings.get('name') or level}): mode={settings.get('mode')}, "
        f"default depth={settings.get('default_depth')}, max parallel subagents="
        f"{settings.get('max_parallel_subagents')}, security audit on {security}"
    )


def describe(level: int, spec: dict[str, Any], cfg: dict[str, Any]) -> str:
    """One-line summary of a profile level (applies to new runs), used by the CLI and the hook."""
    name = spec.get("name", str(level))
    if not spec.get("enabled", True):
        return (
            f"AI-DLC volume {level}/{VOLUME_MAX} ({name}): OFF for this project. Do not run the "
            "AI-DLC lifecycle or create .aidlc state unless the user raises the volume "
            "(state.py volume --project <dir> <level>)."
        )
    return (
        _settings_text(level, effective_settings(spec, cfg))
        + ". These project settings override the global config for new runs."
    )


def describe_run(level: int, settings: dict[str, Any]) -> str:
    """Summary of the volume settings recorded in an active run's state at `state.py init`."""
    return (
        _settings_text(level, settings)
        + ". Recorded when this run started; they stay in force until the run completes."
    )


def describe_profile_change(run_level: int | None, current: tuple[int, dict[str, Any]] | None) -> str:
    """How the project's *current* profile relates to an active run ('' when it matches)."""
    if current is None or current[0] == run_level:
        return ""
    level, spec = current
    if not spec.get("enabled", True):
        return (
            f"Project volume lowered to {level} (off); the active run continues under its own "
            "mode and gates until completed."
        )
    return f"Project volume {level} ({spec.get('name', level)}) applies to next run."


def validate_levels(cfg: dict[str, Any]) -> list[str]:
    """Return human-readable problems with config volume.levels (empty = valid or absent)."""
    if "volume" not in cfg:
        return []
    errors: list[str] = []
    raw = (cfg.get("volume") or {}).get("levels")
    if not isinstance(raw, dict):
        return ["volume.levels must be an object keyed '0'..'4'."]
    expected = {str(i) for i in range(VOLUME_MIN, VOLUME_MAX + 1)}
    if set(raw) != expected:
        errors.append(f"volume.levels must define exactly levels {sorted(expected)}.")
    for key, spec in sorted(raw.items()):
        where = f"volume.levels.{key}"
        if not isinstance(spec, dict):
            errors.append(f"{where} must be an object.")
            continue
        unknown = set(spec) - set(LEVEL_FIELDS)
        if unknown:
            errors.append(f"{where} has unknown field(s): {', '.join(sorted(unknown))}.")
        if not isinstance(spec.get("name"), str) or not spec.get("name"):
            errors.append(f"{where}.name must be a non-empty string.")
        if not isinstance(spec.get("enabled"), bool):
            errors.append(f"{where}.enabled must be boolean.")
        if "mode" in spec and spec["mode"] not in ("strict", "balanced", "autonomous"):
            errors.append(f"{where}.mode must be strict, balanced or autonomous.")
        if "default_depth" in spec and spec["default_depth"] not in ("auto", "fast-track", "standard", "deep"):
            errors.append(f"{where}.default_depth must be auto, fast-track, standard or deep.")
        mp = spec.get("max_parallel_subagents")
        if mp is not None and (not isinstance(mp, int) or isinstance(mp, bool) or not 1 <= mp <= 12):
            errors.append(f"{where}.max_parallel_subagents must be an integer 1-12.")
        if "always_security_audit" in spec and not isinstance(spec["always_security_audit"], bool):
            errors.append(f"{where}.always_security_audit must be boolean.")
    if isinstance(raw.get("0"), dict) and raw["0"].get("enabled") is not False:
        errors.append("volume.levels.0 must have enabled=false (level 0 is 'off').")
    return errors
