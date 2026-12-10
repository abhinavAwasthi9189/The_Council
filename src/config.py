"""Load council configuration from config.toml."""

import tomllib
from pathlib import Path
from typing import Any

# config.toml lives in the repo root; resolve it there so the app works
# no matter which directory you launch it from.
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.toml"


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Parse config.toml and return a dict.

    Defaults to config.toml in the repo root.
    Raises FileNotFoundError or ValueError with a clear message.
    """
    config_file = Path(path) if path is not None else DEFAULT_CONFIG_PATH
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
