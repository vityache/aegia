"""Launch the native gateway; optionally observe imports without altering its code."""
import asyncio
from contextlib import nullcontext
from decimal import Decimal
import json
import os
import sys
from pathlib import Path

from gateway.run import start_gateway


async def observe_imports():
    target = os.environ.get("AEGIA_IMPORT_SNAPSHOT")
    if not target:
        return
    target = Path(target)
    while not target.with_suffix(".trigger").exists():
        await asyncio.sleep(0.05)
    # Take the snapshot before importing any reporting helpers.
    modules = {name: str(getattr(module, "__file__", "") or "")
               for name, module in list(sys.modules.items()) if module is not None}
    target.write_text(json.dumps({"pid": os.getpid(), "modules": modules}, indent=2) + "\n")


async def main():
    if os.environ.get("AEGIA_STAND_YOUTUBE"):
        from aegia_plugin.core import pilot_youtube
        from youtube_fixture import fetch

        pilot_youtube._get = fetch
    observer = asyncio.create_task(observe_imports())
    try:
        scope = nullcontext()
        if os.environ.get("AEGIA_STAND_BUDGET"):
            from agent.provider_request_facts import loopback_chat_tag
            from aegia_plugin.core.provider_gate import quote_scope

            if os.environ.get("OPENROUTER_API_KEY") != "stand-only-provider-receipt":
                raise RuntimeError("Stand quotes require the simulated provider")
            endpoint = os.environ["OPENROUTER_BASE_URL"].rstrip("/") + "/chat/completions"
            allowed = loopback_chat_tag(endpoint)

            def stand_quote(event):
                if event.get("loopback_chat_tag") != allowed:
                    return None
                return Decimal("0.25") if event["role"] == "title_generation" else Decimal("2.50")

            scope = quote_scope(stand_quote)
        with scope:
            return await start_gateway(verbosity=1)
    finally:
        observer.cancel()
        await asyncio.gather(observer, return_exceptions=True)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
