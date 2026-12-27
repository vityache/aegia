"""Deterministic route proposals, without execution or implicit model access."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from . import bypass, explicit, flags, signals
from .registry import BACKENDS, Registry, RegistryError, load

METHOD_BYPASS = "bypass"
METHOD_EXPLICIT = "rules.explicit"
METHOD_RULES = "rules.signals"
METHOD_DEFAULT = "rules.default-domain"
METHOD_UNRESOLVED = "unresolved"


def _result(**fields) -> dict[str, Any]:
    return {
        "bypass": False, "bypass_kind": "", "domain": None, "executor": None,
        "model": None, "backend": None, "review": False, "confirm": False,
        "await_instruction": False, "resolved": False, "ask_user": False,
        "confidence": 0.0, "method": METHOD_UNRESOLVED, "signals": (), "reason": "",
        "substance": None, "routeless": False, "ready_to_execute": False,
    } | fields


def _skipped(skip: bypass.Bypass):
    return _result(bypass=True, bypass_kind=skip.kind, method=METHOD_BYPASS,
                   confidence=1.0, signals=(skip.reason,), reason=skip.reason)


def _aliases(registry: Registry, given: Mapping[str, str | None]) -> dict[str, str | None]:
    """Use explicitly supplied metadata or unambiguous pairs in the register."""
    models: dict[str, set] = {}
    for domain in registry.domains.values():
        if domain.model:
            models.setdefault(domain.model.casefold(), set()).add(domain.backend)
    result = {name: next(iter(backends)) if len(backends) == 1 else None for name, backends in models.items()}
    seen = set()
    for name, backend in given.items():
        if (not isinstance(name, str) or not name.strip()
                or (backend is not None and (not isinstance(backend, str) or backend not in BACKENDS))):
            raise RegistryError("неверные метаданные модельного алиаса")
        key = name.strip().casefold()
        if key in seen:
            raise RegistryError("имена модельных алиасов должны быть однозначными")
        seen.add(key)
        result[key] = backend
    return result


def classify(text: str, *, registry: Registry | None = None, topic: int | None = None,
             pending_question: bool = False, attachments: Sequence[str] = (),
             aliases: Mapping[str, str | None] | None = None) -> dict[str, Any]:
    """Propose a route and explain it; ambiguous work stays unresolved.

    Confidence is an ordinal signal score, not a probability. Every result
    explicitly states that runtime readiness has not been established.
    """
    if not isinstance(text, str):
        raise ValueError("Routing text must be a string")
    if topic is not None and (type(topic) is not int or topic < 0):
        raise ValueError("Routing topic must be a nonnegative integer")
    if (not isinstance(attachments, Sequence) or isinstance(attachments, str)
            or any(not isinstance(kind, str) for kind in attachments)):
        raise ValueError("Routing attachments must be a sequence of kinds")
    if type(pending_question) is not bool or (aliases is not None and not isinstance(aliases, Mapping)):
        raise ValueError("Invalid routing context")
    normalised = bypass.normalise(text)
    immediate = bypass.detect(normalised, has_attachment=bool(attachments))
    if immediate.kind == bypass.BYPASS_STOP:
        return _skipped(immediate)
    registry = registry if registry is not None else load()
    models = _aliases(registry, aliases or {})
    named = explicit.detect(normalised, aliases=tuple(models))
    words = signals.score(normalised, topic=topic, registry=registry)
    extra = []
    if "image" in attachments and "vision" in registry.domains:
        extra.append(("vision", "пришло изображение" if words.table else "изображение без задачи",
                      2 if words.table else signals.MIN_SCORE))
    if signals.has_url(normalised) and "computer.browser" in registry.domains:
        extra.append(("computer.browser", "ссылка" if words.table else "ссылка без задачи",
                      2 if words.table else signals.MIN_SCORE))
    scored = signals.score(normalised, topic=topic, registry=registry, extra=extra)
    if not named:
        skip = bypass.detect(normalised, task_score=scored.points, has_attachment=bool(attachments))
        if (not skip and pending_question and not scored.table and not attachments
                and len(normalised) <= bypass.MAX_ANSWER_LENGTH):
            skip = bypass.Bypass(bypass.BYPASS_ANSWER, "короткий ответ на открытый вопрос агента")
        if skip:
            return _skipped(skip)

    domain, method = None, METHOD_UNRESOLVED
    fired = named.fired + scored.fired
    confidence = round(min(0.4, scored.points * 0.05), 2)
    if named.domain:
        if named.domain not in registry.domains:
            raise RegistryError("для названного исполнителя нет домена в реестре")
        domain, method, confidence = named.domain, METHOD_EXPLICIT, 1.0
    elif scored.confident:
        domain = scored.domain
        method = METHOD_EXPLICIT if named else METHOD_RULES
        confidence = 1.0 if named else round(min(1.0, 0.6 + scored.margin * 0.05 + scored.points * 0.02), 2)
    elif named:
        domain = scored.domain if scored.domain and scored.margin > 0 else registry.default_domain
        method, confidence = METHOD_DEFAULT, 0.5
    route = registry.domain(domain) if domain else None
    marks = flags.detect(normalised, domain=domain, domain_review=route.review if route else "on_trigger")
    chosen_model = named.model
    if (chosen_model and route and domain.startswith("coding.") and route.model
            and route.model.startswith(chosen_model + "-")):
        chosen_model = route.model
        fired += ("выбран кодовый вариант названного семейства из реестра",)
    model = chosen_model or (route.model if route else None)
    executor = named.executor or (route.executor if route else None)
    backend = route.backend if route else None
    if chosen_model:
        backend = models.get(chosen_model.casefold())
    if named.executor in {"claude_code", "codex"}:
        backend = "subscription"
    if domain:
        reason = f"{domain} по методу {method}; " + signals.describe(fired)
    elif marks.await_instruction:
        reason = "задание ещё не поставлено — жду описания, ничего не начинаю"
    else:
        missing = "" if registry.has_private_half else " (приватная половина реестра не загружена)"
        reason = "правила не дали ответа, классификатор не подключён — нужен выбор маршрута" + missing
    return _result(domain=domain, executor=executor, model=model, backend=backend,
                   review=marks.review, confirm=marks.confirm, await_instruction=marks.await_instruction,
                   resolved=domain is not None, ask_user=domain is None and not marks.await_instruction,
                   confidence=confidence, method=method, signals=fired + marks.fired, reason=reason,
                   substance=route.substance if route else None, routeless=route.routeless if route else False)
