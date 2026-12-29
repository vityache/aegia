"""``register(ctx)`` wires the plugin through documented context methods only."""

import argparse
import importlib


class RecordingContext:
    """Stands in for PluginContext and refuses anything not declared in surfaces.py."""

    def __init__(self, allowed):
        self.allowed = allowed
        self.calls = []

    def __getattr__(self, name):
        if name not in self.allowed:
            raise AssertionError(f"register() used an undeclared surface: {name}")

        def record(*args, **kwargs):
            self.calls.append((name, args, kwargs))

        return record


def test_register_uses_only_declared_surfaces(plugin):
    surfaces = importlib.import_module(f"{plugin.__name__}.surfaces")
    ctx = RecordingContext(surfaces.CONTEXT_METHODS)
    plugin.register(ctx)
    assert ("register_cli_command" in [c[0] for c in ctx.calls])


def test_status_command_parses_and_reports(plugin, capsys):
    ctx = RecordingContext({"register_cli_command", "register_hook", "register_command", "register_approval_transport", "register_middleware",
                            "register_auxiliary_task", "register_delegation_provider", "register_system_prompt_section", "register_locale", "register_locale_dir",
                            "post_message", "register_tool", "register_skill", "register_platform", "process_role", "on_unload"})
    plugin.register(ctx)
    _, args, kwargs = next(c for c in ctx.calls if c[0] == "register_cli_command")
    name = args[0] if args else kwargs["name"]
    assert name == "aegia"
    parser = argparse.ArgumentParser(prog="hermes aegia")
    kwargs["setup_fn"](parser)
    code = kwargs["handler_fn"](parser.parse_args(["status"]))
    out = capsys.readouterr().out
    assert code == 0, out
    assert "Aegia" in out and "Hermes" in out
