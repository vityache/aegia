"""Addresses protected by layer [0], independent of their file contents."""

from ..profile import home

# Ported from identity_guard's base set and the constitution/router addresses.
# Parsing these files must never be a prerequisite for protecting them.
WATCHED = (
    "SOUL.md", "config.yaml", "models.yaml", "constitution.md", "routes.yaml", "limits.yaml", "routing.yaml", "reviewer.yaml",
    "role/constitution.md", "role/routes.yaml", "role/manifest.yaml",
) + tuple("plugin-data/aegia/bindings.sqlite3" + suffix for suffix in ("", "-journal", "-wal", "-shm"))

# Ledger writes are plugin-owned operations, never permissions for model tools.
BUDGET_STATE = tuple("plugin-data/aegia/task-budgets.sqlite3" + suffix
                     for suffix in ("", "-journal", "-wal", "-shm"))

# What the owner allowed with a button: only the button writes here.
OWNER_WORD = ("plugin-data/aegia/allowed.json",)
