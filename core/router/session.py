"""First-message choice of a conversation's toolsets for an admitted, standalone Telegram owner."""
from __future__ import annotations

import asyncio
from importlib.util import find_spec
import logging
import os
import re
import shutil
from time import monotonic

from .. import pilot_agent_tools as tools, pilot_media as media, pilot_ocr
from ..pilot import config
from ..profile import home
from . import classify, load
from .registry import RegistryError, SessionRoute

log = logging.getLogger(__name__)
WINDOW = re.compile(r"\b(?:окн\w*|window)\b", re.I)
OBSERVE = re.compile(
    r"\b(?:сним\w*|скрин\w*|работ\w*|занят\w*|видно|активност\w*|состояни\w*|"
    r"check|capture|inspect|status|screenshot|observe)\b", re.I)

def _image_available(settings):
    ocr = (pilot_ocr.local_models(settings.get("image_ocr")) and find_spec("rapidocr")
           and find_spec("onnxruntime"))
    return bool(settings.get("auto_local_image") is True and (ocr or media.local_route(settings)))


def _window_available():
    driver = os.environ.get("HERMES_CUA_DRIVER_CMD")
    if not driver or not shutil.which(driver) or not find_spec("mcp"):
        return False
    from tools.computer_use.cua_backend_driver import cua_driver_runtime_contract_status

    return cua_driver_runtime_contract_status(driver)["ready"]


class SessionRouter:
    def __init__(self, pilot):
        self.pilot = pilot

    async def select(self, **event):
        return await asyncio.to_thread(self._select, **event)

    def _select(self, *, source, session_key, message_id, text, enabled_toolsets, **_kwargs):
        """A subset of the profile's toolsets, or None to keep them all."""
        settings = config()
        if not tools.permitted(source, settings):
            return None
        started = monotonic()
        key = self.pilot.key(source, message_id)
        access = self.pilot.agent_tools.admitted(session_key, key) if key else None
        ingress = access.ingress if access else None
        image = bool(ingress and ingress.sources and not ingress.unavailable and not ingress.forwarded)
        request = ingress.text if ingress else text
        domain, route = "text", SessionRoute()
        try:
            registry = load()
            proposal = classify(request, registry=registry, attachments=("image",) if image else ())
            if image and request.strip() and not media.LOCAL_DENIED.search(request) and _image_available(settings):
                domain = "vision"
            elif ingress and ingress.private:
                domain = "text"
            elif WINDOW.search(request) and OBSERVE.search(request) and _window_available():
                domain = "computer.gui"
            elif proposal["domain"] not in (None, "vision", "computer.gui", "computer.browser"):
                domain = proposal["domain"]
            if capability := registry.domain(domain):
                route = capability.session
        except RegistryError:
            log.warning("Session route registry is unreadable; keeping the profile's toolsets")

        toolsets = [name for name in route.toolsets if name in enabled_toolsets]
        if not toolsets:
            return None
        from ..executor_tools import TOOLSET
        # A session cannot add schemas later. The model chooses executor operations,
        # including in follow-up turns whose wording does not name an executor.
        if (TOOLSET in enabled_toolsets and self.pilot.executor_tools.enabled()
                and not (ingress and ingress.private)):
            toolsets.append(TOOLSET)
        log.info("Session route: domain=%s toolsets=%s elapsed_ms=%.2f model_calls=0",
                 domain, toolsets, (monotonic() - started) * 1000)
        return {"toolsets": toolsets}
