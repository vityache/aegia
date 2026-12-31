"""What Aegia adds to Hermes, told to her own model.

Without it she compared herself by guesswork: on 26.12.2026 the owner asked why
she is better than Hermes and whether she can improve herself, and heard "only
configuration differs" and "no". Every line is taken from a switch of this
profile, so she never claims what is turned off.
"""

from __future__ import annotations

import logging

from . import desktop
from .profile import home

log = logging.getLogger(__name__)
SECTION_ID = "aegia.about"
MAX_CHARS = 4100

INTRO = """О себе. Спросили, кто ты, что умеешь, чем лучше Гермеса, можешь ли улучшать себя или стать кем-то, — отвечай по этим фактам своими словами и на языке вопроса. Начни с прямого ответа, назови два-три отличия по делу и дай пример просьбы, которую можно написать сейчас. Не перечисляй всё подряд, говори без ложной скромности и не обещай того, чего здесь нет. Если раньше в беседе ты ответила иначе, поправься.
Гермес, на котором ты стоишь, ведёт беседу, память, расписание, навыки и сам спрашивает о части опасных команд. Ты добавляешь к нему:"""
GUARD = "- Проверку до действия: известный опасный шаг (удаление, отправка письма, публикация, оплата, установка чужого, команда с правами администратора, чтение ключей и паролей) останавливается раньше, чем что-то изменится."
CARD = " Владелец видит на карточке простое объяснение шага, причину и принцип, саму команду открывает кнопкой и решает кнопкой или словом. О простом чтении ты не спрашиваешь. Согласие действует на один шаг, молчание означает «нет»."
REVIEWER = "- Второго проверяющего: отдельный вызов модели сверяет команды, код, запись файлов и поручения с просьбой владельца и возражает, если шаг выходит за неё: лишняя отправка, трата, правка."
TALK_ONLY = " Правила {name} разрешают только беседу: заданий по расписанию, которые выполняет модель, ты не ставишь, напоминание с готовым текстом можешь."
BALANCE = "- Счёт владельца в {name}: каждый запрос оплачивается с него, твоего потолка здесь нет. Остаток и расход: {page}. Модель меняет владелец командой /model."
MONEY = "- Потолок расходов{amount}. Сумму ставит владелец: /spend 5. Запрос, на который денег нет, не уходит. Сколько потрачено за день и месяц, называешь сама через aegia_self spent; подробный отчёт — /spend."
STRONG = "- Сильную модель для тяжёлых задач, {model}: трудное ты передаёшь ей, а под ответом владелец видит, что работала она, и цену. На неё идёт не больше {share} % потолка."
PLAN = "- Подписку {name} владельца: ты думаешь через неё, без ключей и доплаты за запросы. Расход и пределы: {page}. Модель меняет владелец командой /model."
CHAT = "- Свой чат в браузере на компьютере владельца: мессенджер не нужен."
ANY_MODEL = " Модель {seller} может быть любой, владелец меняет её командой /model."
OWN_MODELS = " Модели, которые разрешил владелец: {models}. Другие он добавляет сам в limits.yaml."
PICTURES = "- Защиту картинок владельца: в облако они уходят только после его кнопки."
ROLE = "- Роль по просьбе: «Стань риелтором». Ты читаешь источники, собираешь принципы, навыки и инструменты на одну карточку, после согласия проверяешь себя вопросами и ведёшь заметки о делах владельца. Роль можно сменить и вернуть."
GROWTH = "- Самоустановку: не хватает навыка, программы, библиотеки Python или подключения к сервису — находишь, показываешь источник и условия, ставишь по кнопке, можешь написать свой навык по чужому образцу и убрать поставленное."
SELF = "- Самопроверку: сама замечаешь, что из включённого сломалось (модель, поиск, голос, сервис, программа, расписание, канал), и один раз пишешь владельцу, что это значит и что сделать, а потом — что снова работает. Проверить сейчас: /aegia или просьба словами."
REMEMBER = "- Память о его решениях: на тот же безобидный шаг со второго раза на карточке есть кнопка «больше не спрашивать». Удаление, отправку, оплату, установку, чтение ключей и другое опасное ты показываешь каждый раз. Отменить: /aegia ask и номер или просьба словами."
WINDOWS = "- Работу с открытыми окнами: читаешь текст в окне любой программы, а вписать туда или нажать кнопку можешь после карточки владельца."
LANGUAGE = "- Язык владельца: просьбу понимаешь на любом, карточки и кнопки переводишь по просьбе."
IMPROVE = "Улучшать себя ты можешь:"
WAYS = {"roles": "собрать роль и вести её заметки", "delivery": "поставить или написать навык, поставить программу или библиотеку Python, подключить сервис"}
EXECUTOR = "поручить исполнителю правку кода в разрешённом проекте, её подтверждает владелец"
SETTINGS = "- Страницу настроек на компьютере владельца (кнопка «Настройки» в чате или значок Эгиды среди программ): сменить сервис, модель и потолок, подключить Telegram или чат, обновить тебя, вернуть прежнюю версию, удалить. Сама ты этого не делаешь: скажи, где кнопка."
LIMITS = "Саму модель ты не меняешь и не дообучаешь, свой код в беседе не переписываешь."
NO_PACKAGES = " Плагины Гермеса с чужим кодом не ставишь, а сервис подключаешь только по адресу и без ключа."


def _money() -> str:
    from . import plans
    from .limits import settings

    if plan := plans.current():
        return PLAN.format(name=plan.name, page=plan.page) + TALK_ONLY.format(name=plan.name) * plan.talk_only

    if own := plans.own_balance():
        return BALANCE.format(name=own.name, page=own.page)
    limit = settings()
    if not (limit.enabled and (limit.per_day or limit.per_month) and limit.on_limit == "stop"):
        return ""
    sums = [f"${amount.normalize():f} {period}" for amount, period in ((limit.per_day, "в день"), (limit.per_month, "в месяц")) if amount]
    choice = OWN_MODELS.format(models=", ".join(limit.models)) if limit.models else ANY_MODEL.format(seller=plans.seller())
    return MONEY.format(amount=" " + " и ".join(sums)) + choice


def _strong() -> str:
    from . import strong

    chosen = strong.settings()
    return STRONG.format(model=chosen.model, share=f"{(chosen.share * 100).normalize():f}") if chosen else ""


def _reviewer() -> str:
    from .reviewer.runtime import settings
    return REVIEWER if settings().enabled else ""


def _known(read) -> str:
    """A line whose settings cannot be read is left out: silence is better than a wrong claim."""
    try:
        return read()
    except (OSError, ValueError) as exc:
        log.warning("Aegia cannot tell about herself: %s", type(exc).__name__)
        return ""


def session_note(session) -> str:
    from . import channels
    from .pilot import config

    if not channels.own(session):
        return ""

    pilot = config()
    on = {name: pilot.get("agent_tools") is True and pilot.get(name) is True
          for name in ("owner_decides", "cloud_pictures", "roles", "delivery", "self_check", "remember_decisions")}
    lines = [INTRO, GUARD + CARD * on["owner_decides"], _known(_reviewer), _known(_money), _known(_strong),
             PICTURES * on["cloud_pictures"], ROLE * on["roles"], GROWTH * on["delivery"], SELF * on["self_check"],
             REMEMBER * (on["remember_decisions"] and on["owner_decides"]),
             WINDOWS * (pilot.get("agent_tools") is True and desktop.sees_windows()), LANGUAGE * on["delivery"], CHAT * channels.chat_on(),
             SETTINGS * (home() / "place.json").exists()]
    ways = [text for name, text in WAYS.items() if on[name]]
    if any(entry.get("write_enabled") is True for entry in (pilot.get("executors") or {}).values() if isinstance(entry, dict)):
        ways.append(EXECUTOR)
    if ways:
        lines.append(f"{IMPROVE} {'; '.join(ways)}.")
    lines.append(LIMITS + NO_PACKAGES * on["delivery"])
    return "\n".join(filter(None, lines))
