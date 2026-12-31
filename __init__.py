"""Aegia — an owner-first layer for Hermes Agent, shipped as a native plugin.

Hermes is installed unmodified; everything Aegia adds arrives through the
documented plugin surface listed in ``surfaces.py``. Where that surface lacks a
hook, the gap is named in ``docs/development.md`` together with the upstream proposal
that would close it.
"""

from __future__ import annotations

__version__ = "0.1.4"


def register(ctx) -> None:
    """Entry point Hermes calls once per process when the plugin is enabled."""
    from pathlib import Path

    from . import cli, commands
    from .core.tool_gate import pre_tool_call
    from .core.router.hooks import pre_llm_call
    from .core import about, capabilities, decisions, desktop, identity, language, remembered, role, role_notes, self_check, spend, spend_prices, strong, timetable
    from .core.spend_notices import SpendNotices
    from .core.reviewer import runtime as reviewer_runtime
    from .core.words import tr

    desktop.find_driver()
    # Hermes synthesizes the entry-point manifest without reading plugin.yaml.
    ctx.register_locale_dir(Path(__file__).with_name("locales"))
    language.offer_all(ctx.register_locale)
    ctx.register_auxiliary_task("aegia_reviewer", display_name="Эгида: рецензор",
                                description="Проверка намерения и контекста по принципам владельца и роли")

    from .core.action_state import GUIDANCE, SECTION_ID
    from .surfaces import ACTION_STATE_PROMPT_MAX_CHARS, ACTION_STATE_PROMPT_POSITION
    ctx.register_system_prompt_section(
        SECTION_ID, GUIDANCE, position=ACTION_STATE_PROMPT_POSITION,
        max_chars=ACTION_STATE_PROMPT_MAX_CHARS)
    ctx.register_system_prompt_section("aegia.identity.model", identity.session_identity, max_chars=600)
    ctx.register_system_prompt_section(about.SECTION_ID, about.session_note, max_chars=about.MAX_CHARS)
    ctx.register_system_prompt_section(capabilities.SECTION_ID, capabilities.session_note,
                                       max_chars=capabilities.MAX_CHARS)
    ctx.register_system_prompt_section(role.SECTION_ID, role.session_note, max_chars=role.MAX_CHARS)
    ctx.register_system_prompt_section(role_notes.SECTION_ID, role.notes_note, max_chars=role_notes.MAX_CHARS)

    ctx.register_system_prompt_section(remembered.SECTION_ID, remembered.session_note, max_chars=remembered.MAX_CHARS)

    from hermes_cli.plugins import VALID_HOOKS
    from .surfaces import FILE_WRITE_POLICY_HOOK
    if FILE_WRITE_POLICY_HOOK in VALID_HOOKS:
        from .core import file_policy
        ctx.register_hook(FILE_WRITE_POLICY_HOOK, file_policy.pre_file_write)
        ctx.register_hook("pre_tool_call", file_policy.before_tool)
        ctx.register_hook("pre_tool_call", file_policy.reviewer_before_tool)
    else:
        ctx.register_hook("pre_tool_call", pre_tool_call)
        ctx.register_hook("pre_tool_call", reviewer_runtime.pre_tool_call)
    ctx.register_hook("pre_tool_call", timetable.before_tool)
    ctx.register_approval_transport(decisions.TRANSPORT, decisions.already_answered)
    ctx.register_hook("pre_approval_request", decisions.pre_approval_request)
    ctx.register_hook("pre_llm_call", reviewer_runtime.pre_llm_call)
    ctx.register_middleware("llm_request", reviewer_runtime.llm_request)
    ctx.register_middleware("llm_execution", spend_prices.observe_response)
    ctx.register_hook("pre_llm_call", pre_llm_call)
    if "post_gateway_admission" in VALID_HOOKS:
        from .core.pilot import TelegramPilot
        from .surfaces import SESSION_TOOLSETS_HOOK
        from functools import partial
        from hermes_cli.plugin_choices import ask_choice
        from .chat.adapter import register as register_chat

        register_chat(ctx)
        pilot = TelegramPilot(ask_choice)
        pilot.agent_tools.register(ctx)
        pilot.executor_tools.register(ctx)
        ctx.register_command("executor", handler=pilot.executors.command,
                             description=tr("Локальное управление исполнителями"), args_hint="[status|exit]")
        ctx.register_command("codex", handler=partial(pilot.executors.command, executor="codex-desktop"),
                             description=tr("Диалоги Codex Desktop"), args_hint="[status|exit]")
        ctx.register_hook("pre_gateway_dispatch", pilot.capture_metadata)
        ctx.register_hook("post_gateway_admission", pilot.dispatch)
        if SESSION_TOOLSETS_HOOK in VALID_HOOKS:
            from .core.router.session import SessionRouter
            ctx.register_hook(SESSION_TOOLSETS_HOOK, SessionRouter(pilot).select)
    ctx.register_hook("post_tool_call", self_check.post_tool_call)
    if ctx.process_role() == "gateway":
        rounds = self_check.Rounds()
        ctx.on_unload(rounds.stop.set)
        rounds.start()
    ctx.register_hook("post_api_request", spend.post_api_request)
    ctx.register_hook("api_request_error", spend.api_request_error)
    ctx.register_hook("post_auxiliary_call", spend.post_auxiliary_call)
    ctx.register_delegation_provider(strong.provider())
    work = strong.Work()
    ctx.register_hook("subagent_start", work.started)
    ctx.register_hook("post_api_request", work.answered)
    ctx.register_hook("api_request_error", work.failed)
    ctx.register_hook("transform_llm_output", work.under)
    notices = SpendNotices(ctx.post_message)
    ctx.register_hook("post_api_request", notices.daily)
    ctx.register_hook("api_request_error", notices.balance)
    from hermes_cli.plugins import VALID_HOOKS
    from .surfaces import OPTIONAL_HOOKS
    from .core import provider_gate
    for name in OPTIONAL_HOOKS & VALID_HOOKS:
        source = spend if name == "post_auxiliary_stream_end" else provider_gate
        ctx.register_hook(name, getattr(source, name))

    ctx.register_command("aegia", handler=commands.run,
                         description=tr("Проверить Эгиду и её разрешения"),
                         args_hint=tr("[ask номер|route <текст задачи>]"))
    ctx.register_command("spend", handler=commands.spend,
                         description=tr("Расходы Эгиды и ваш потолок"),
                         args_hint=tr("[день|месяц|сумма]"))

    ctx.register_cli_command(
        "aegia",
        help="Aegia: status of the plugin and of the Hermes it runs on",
        setup_fn=cli.setup,
        handler_fn=cli.run,
        description="Commands of the Aegia plugin.",
    )
