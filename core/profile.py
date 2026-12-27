"""The active Hermes profile, including context-local home overrides."""

from pathlib import Path

from hermes_constants import get_hermes_home


def home() -> Path:
    return Path(get_hermes_home()).expanduser().resolve()
