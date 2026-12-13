"""Machine-specific paths, read from config.local.json at the repository root.

This repository is public, so server addresses and local drive letters never go
in the code. Put them in config.local.json (never committed; see
config.local.example.json). Every key is optional.
"""

import json
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config.local.json"


def local_setting(key, default=None):
    """Value of ``key`` in config.local.json, or ``default`` if the file or key is missing."""
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get(key, default)
    except (OSError, ValueError):
        return default
