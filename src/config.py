"""Load council configuration from config.toml."""

import tomllib
from pathlib import Path
from typing import Any


def load_config(path: str | Path = "config.toml") -> dict[str, Any]:
    """Parse config.toml and return a dict.

    Raises FileNotFoundError or ValueError with a clear message.
    """
    config_file = Path(path)
    if not config_file.exists():
        raise FileNotFoundError(
            f"Config file not found: {config_file}\n"
            f"Copy config.example.toml to {config_file} and fill it in."
        )
    try:
        raw = config_file.read_bytes()
        return tomllib.loads(raw.decode("utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"Invalid config.toml: {e}") from e
