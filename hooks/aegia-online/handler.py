"""Extend the native restart notice to a cold gateway start."""

import asyncio


async def handle(event, context):
    if event == "command:start":
        from agent.i18n import t
        from aegia_plugin.core.pilot import config

        owners = config().get("owners", ())
        if (context.get("platform") == "telegram" and not context.get("args")
                and str(context.get("user_id")) in {str(owner) for owner in owners}):
            return {"decision": "handled", "message": t("aegia.identity.welcome")}
        return None

    from gateway.run import (
        _gateway_runner_ref, _planned_restart_notification_pending, _restart_notification_pending,
    )

    if "telegram" not in context["platforms"]:
        return
    from aegia_plugin.core.profile import home

    try:
        # The installation has its own first words for the owner; "back online" would be odd there.
        (home() / ".first-start").unlink()
        return
    except FileNotFoundError:
        pass
    if _restart_notification_pending() or _planned_restart_notification_pending():
        return
    runner = _gateway_runner_ref()
    if runner is not None:
        # A Bot API flood-control wait must not hold inbound startup indefinitely.
        await asyncio.wait_for(runner._send_home_channel_startup_notifications(), timeout=5)
