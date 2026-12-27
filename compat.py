"""Does the installed Hermes still offer every surface Aegia relies on?"""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib import import_module

from . import surfaces


@dataclass
class Report:
    hermes_version: str
    missing_hooks: list[str] = field(default_factory=list)
    missing_middleware: list[str] = field(default_factory=list)
    missing_context_methods: list[str] = field(default_factory=list)
    missing_helpers: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.missing_hooks or self.missing_middleware
                    or self.missing_context_methods or self.missing_helpers)


def check() -> Report:
    """Compare ``surfaces`` with what the running Hermes exposes."""
    import hermes_cli
    from hermes_cli.middleware import VALID_MIDDLEWARE
    from hermes_cli.plugins import VALID_HOOKS, PluginContext

    missing_helpers = []
    for module, name in sorted(surfaces.HELPERS):
        try:
            found = callable(getattr(import_module(module), name, None))
        except ImportError:
            found = False
        if not found:
            missing_helpers.append(f"{module}.{name}")
    return Report(
        hermes_version=str(getattr(hermes_cli, "__version__", "unknown")),
        missing_hooks=sorted(surfaces.HOOKS - set(VALID_HOOKS)),
        missing_middleware=sorted(surfaces.MIDDLEWARE - set(VALID_MIDDLEWARE)),
        missing_context_methods=sorted(m for m in surfaces.CONTEXT_METHODS
                                       if not callable(getattr(PluginContext, m, None))),
        missing_helpers=missing_helpers,
    )
