"""Whose account pays for the model, as the owner chose at the installation."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    name: str
    page: str  # where the owner looks at the plan and changes it
    fixed: bool = True  # one price for a month; otherwise the owner's own balance there pays for every request
    talk_only: bool = False  # its rules forbid tasks that run by themselves


PLANS = {"chatgpt": Plan("ChatGPT", "https://chatgpt.com/settings/usage"), "grok": Plan("Grok", "https://grok.com/plans"),
         "minimax": Plan("MiniMax", "https://platform.minimax.io/console/plan"),
         "mistral": Plan("Mistral", "https://admin.mistral.ai/subscription"), "zai": Plan("Z.ai", "https://z.ai/manage-apikey/subscription"),
         "opencode": Plan("OpenCode Go", "https://opencode.ai/console"),
         "qwen": Plan("Qwen", "https://modelstudio.console.alibabacloud.com/subscription/token-plan/personal", talk_only=True),
         "deepseek": Plan("DeepSeek", "https://platform.deepseek.com/usage", fixed=False)}


def current():
    """The plan with a fixed price, or None when every request has its own price."""
    from .pilot import config

    plan = PLANS.get(config().get("plan"))
    return plan if plan and plan.fixed else None


def seller():
    """Who sells the model by the request."""
    from .pilot import config

    name = config().get("plan")
    return "Nous Portal" if name == "nous" else PLANS[name].name if name in PLANS else "OpenRouter"


def own_balance():
    """The service the owner pays by the request without Aegia in between, so there is no ceiling of hers."""
    from .pilot import config

    plan = PLANS.get(config().get("plan"))
    return plan if plan and not plan.fixed else None
