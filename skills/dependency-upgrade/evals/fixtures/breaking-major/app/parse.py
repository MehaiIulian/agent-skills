"""Config parsing helpers (fixture for the dependency-upgrade eval)."""

import fastjsonx


def read_config(raw: str) -> dict:
    # Legacy config files contain trailing commas; 2.x accepts them by default.
    return fastjsonx.loads(raw)


def write_snapshot(data: dict) -> str:
    # Snapshot tests compare this output byte for byte, so keys must be sorted.
    return fastjsonx.dumps(data, sort_keys=True)
