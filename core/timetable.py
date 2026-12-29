"""Plans whose rules allow only a living conversation: Aegia keeps their tasks from running by themselves.

Three places hold it. She does not make such a task. What was made before rests while the plan is in use.
And Hermes is told to ask nobody for a task without a service of its own, so a task made elsewhere stops before the model.
"""

import logging

from . import direct_plans, plans
from .pilot import config

log = logging.getLogger(__name__)
TOOL = "cronjob_manage"
NOBODY = "aegia-conversation-only"  # no such service: Hermes refuses the task before asking anyone
REASON = "aegia: the plan is for conversations only"


def _own():
    """The plan in use, as Hermes calls it. A task may be pinned to it by name."""
    service = direct_plans.KEYS.get(config().get("plan"))
    return service.provider if service else None


def _by_itself(job, own=None) -> bool:
    """A script without a model, or a task the owner gave to another service."""
    return bool(job.get("no_agent") or job.get("provider") and job["provider"] != own)


def _asked(args) -> bool:
    """Would this call make the plan's model work without the owner?"""
    own = _own()
    if args.get("action") == "create":
        return not _by_itself(args, own)
    if args.get("action") not in ("resume", "run", "update"):
        return False
    from cron import jobs

    job = jobs.resolve_job_ref(str(args.get("job_id") or "")) or {}
    if args["action"] == "update":
        return args.get("no_agent") is False or bool(args.get("schedule")) and not _by_itself({**job, **args}, own)
    return not _by_itself(job, own)


def before_tool(*, tool_name, args, **_ids):
    plan = plans.current()
    if tool_name != TOOL or plan is None or not plan.talk_only or not isinstance(args, dict) or not _asked(args):
        return None
    return {"action": "block", "message": (
        "Подписка {name} по её правилам работает только в беседе: задания по расписанию, которые выполняет модель, запрещены. "
        "Задание не поставлено, другим способом не ставь. Простое напоминание с готовым текстом поставить можно: "
        "action=create, no_agent=true и script, который печатает этот текст. Для остальных заданий владельцу нужен другой сервис, "
        "его меняют на странице настроек. Скажи об этом владельцу на его языке.").format(name=plan.name)}


def rest(home, own) -> int:
    """The owner has moved to such a plan: tasks of the model wait."""
    from cron import jobs

    with jobs.use_cron_store(home):
        found = [job for job in jobs.list_jobs() if not _by_itself(job, own)]
        for job in found:
            jobs.pause_job(job["id"], REASON)
    return len(found)


def wake(home) -> int:
    """Another service again: only what was stopped here goes on, not what the owner paused."""
    from cron import jobs

    with jobs.use_cron_store(home):
        found = [job for job in jobs.list_jobs(include_disabled=True) if job.get("paused_reason") == REASON]
        for job in found:
            try:
                jobs.resume_job(job["id"])
            except ValueError as exc:  # its only moment has passed meanwhile
                log.warning("A task was not resumed: %s", type(exc).__name__)
    return len(found)
