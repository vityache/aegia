"""Whose account pays for the model, as the owner chose at the installation."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    name: str
    page: str  # where the owner looks at the plan and changes it


PLANS = {"chatgpt": Plan("ChatGPT", "https://chatgpt.com/settings/usage"), "grok": Plan("Grok", "https://grok.com/plans"),
         "minimax": Plan("MiniMax", "https://platform.minimax.io/console/plan"),
         "mistral": Plan("Mistral", "https://admin.mistral.ai/subscription"), "zai": Plan("Z.ai", "https://z.ai/manage-apikey/subscription")}


def current():
    """The plan with a fixed price, or None when every request has its own price."""
    from .pilot import config

    return PLANS.get(config().get("plan"))


def seller():
    """Who sells the model by the request."""
    from .pilot import config

    return "Nous Portal" if config().get("plan") == "nous" else "OpenRouter"
