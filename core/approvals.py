"""Use only a host-declared mandatory policy; stock approve is bypassable."""


def native() -> bool:
    from hermes_cli import plugins

    return "mandatory" in getattr(plugins, "VALID_TOOL_APPROVAL_POLICIES", ())


def mandatory(message: str, rule_key: str) -> dict:
    if native():
        return {"action": "approve", "message": message, "rule_key": rule_key,
                "approval_policy": "mandatory"}
    return {"action": "block", "message": message + " Обязательное разовое подтверждение владельца недоступно; шаг не выполнен."}
