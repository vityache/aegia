"""Every Hermes extension point Aegia relies on, in one place.

The plugin is only as compatible as this list: Hermes promises that documented
plugin surfaces evolve additively, and nothing else. The contract tests read
this module and fail when the installed Hermes no longer offers one of these
names, so an upgrade that breaks us is caught by a test, not by the owner.

Add a name here in the same change that starts using it.
"""

from __future__ import annotations

# Proposed additive surfaces: feature-detected, never required on stock Hermes.
OPTIONAL_HOOKS: frozenset[str] = frozenset({"post_auxiliary_stream_end", "pre_provider_attempt", "provider_attempt_finished"})
OPTIONAL_HELPERS: frozenset[tuple[str, str]] = frozenset({
    ("agent.provider_attempt_context", "provider_attempt_scope"),
    ("agent.provider_task_context", "provider_task_scope"),
    ("agent.provider_request_facts", "endpoint_tag"),
    ("agent.provider_request_facts", "credential_tag"),
})

# P1 is optional until upstream ships it. Merely returning approve on stock
# Hermes is insufficient: the host must advertise this exact policy value.
TOOL_APPROVAL_POLICY_SURFACE = ("hermes_cli.plugins", "VALID_TOOL_APPROVAL_POLICIES", "mandatory")

# P2 is optional: stock Hermes retains the conservative pre-tool file gate.
FILE_WRITE_POLICY_HOOK = "pre_file_write"
# Proposed upstream: a conversation keeps the toolsets chosen from its first message.
SESSION_TOOLSETS_HOOK = "select_session_toolsets"

# Public register_system_prompt_section contract; stable for a session.
ACTION_STATE_PROMPT_POSITION = "after_memory"
ACTION_STATE_PROMPT_MAX_CHARS = 2048

#: Hook names passed to ``ctx.register_hook``.
HOOKS: frozenset[str] = frozenset({
    # safety gate, layer [0] and the reviewer (layer [1])
    "pre_tool_call",
    "pre_llm_call",
    "pre_approval_request",
    "post_approval_response",
    # spend control
    "post_api_request",
    "api_request_error",
    "pre_auxiliary_call",
    "post_auxiliary_call",
    "subagent_start",
    "subagent_stop",
    # brain, fallbacks, provider errors
    "transform_api_error_classification",
    # inbound messages, router, session split
    "pre_gateway_dispatch",
    "post_gateway_admission",
    "gateway_platform_event",
    # delivery and tool results
    "transform_tool_result",
    "post_tool_call",
    "transform_llm_output",
    # lifecycle
    "on_session_start",
    "on_session_end",
    "on_skill_lifecycle",
})

#: Middleware kinds passed to ``ctx.register_middleware``.
MIDDLEWARE: frozenset[str] = frozenset({
    "llm_request",
    "llm_execution",
    "tool_request",
    "tool_execution",
})

#: ``PluginContext`` methods the plugin calls.
CONTEXT_METHODS: frozenset[str] = frozenset({
    "register_hook",
    "register_middleware",
    "register_tool",
    "register_skill",
    "register_command",
    "register_cli_command",
    "register_platform",
    "register_telegram_handler",
    "register_approval_transport",
    "register_auxiliary_task",
    "register_delegation_provider",
    "register_locale",
    "register_locale_dir",
    "register_system_prompt_section",
    "register_context_engine",
    # talking to the owner from a hook or command: the session-split offer,
    # re-sending a parked message, notices edited in place
    "inject_message",
    "post_message",
    "apost_message",
    "ask_choice",
    # the rounds of the self-check live in the gateway process only
    "process_role",
    "on_unload",
})

# Public profile helper; unlike os.environ this honors the active profile scope.
HELPERS: frozenset[tuple[str, str]] = frozenset({
    ("hermes_constants", "get_hermes_home"),
    ("agent.auxiliary_client", "call_llm"),
    # heavy tasks go to the owner's strong model
    ("agent.delegation_provider", "DelegationProvider"),
    # a notice to the owner outside any conversation
    ("hermes_cli.plugin_messages", "_gateway_loop"),
    ("gateway.status", "read_runtime_status"),
    ("cron.jobs", "get_ticker_success_age"),
})
