"""Aegia notices by herself that something she has stopped working, and says so once, in plain words.

Hermes has ``hermes doctor --live``: by hand, in a terminal, in English. Here the
gateway looks around on its own. Only what is switched on in this profile is looked
at, every look is free and only reads. One failure is not news: networks blink, so a
trouble is told after two looks in a row, once, never at night, and its end is told too.
"""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import contextvars
from dataclasses import dataclass
import asyncio
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from ..safety import fail_open
from . import channels, connections, libraries
from .profile import home
from .words import tr

logger = logging.getLogger("aegia")
FIRST, AGAIN, USUAL, HEAVY = 120, 600, 3600, 6 * 3600  # seconds
NIGHT = 22, 9
SILENT_TICKS = 320  # the schedule beats every minute
IN_A_ROW = 3  # failures of real work that make an ability suspect
HOSTS = ("github.com", "wikipedia.org", "one.one.one.one")
STATE = "self-check.json"

WHAT = {
    "guard": "проверка опасных шагов", "settings": "файл настроек {name}", "model": "модель", "strong": "сильная модель", "pictures": "рисование картинок",
    "reviewer": "второй проверяющий", "voice": "распознавание голоса", "sight": "просмотр картинок на компьютере",
    "print": "чтение надписей на картинках", "service": "сервис {name}", "library": "библиотека Python {name}",
    "program": "программа {name}", "installer": "установка программ и библиотек", "executor": "исполнитель {name}",
    "schedule": "расписание", "channel": "канал {name}", "search": "поиск в интернете", "pages": "чтение сайтов", "internet": "интернет"}
# trouble: what it means for the owner, and what helps
TROUBLES = {
    "guard": ("Я не узнаю опасный шаг.", "Пока не поручайте мне удаление, отправку и установку, обновите или переустановите Эгиду."),
    "settings": ("Я не могу его прочитать, поэтому часть шагов буду останавливать.", "Исправьте его или верните прежний."),
    "model": ("Я не смогу отвечать и выполнять поручения.", "Проверьте ключ и баланс у сервиса модели или выберите другую модель командой /model."),
    "strong": ("Тяжёлые задачи пока делает обычная модель.", "Обычно это проходит само, иначе выберите другую сильную модель."),
    "door": ("Не отвечает служба Эгиды на этом компьютере, через которую я обращаюсь к модели.", "Перезагрузите компьютер, служба запустится сама."),
    "pictures": ("Сервис сейчас не предлагает нарисовать картинку на ваших условиях.", "Обычно это проходит само."),
    "reviewer": ("Он не отвечает, поэтому я чаще спрашиваю вас на карточках.", "Обычно это проходит само."),
    "voice": ("Голосовые сообщения я не разберу.", "Пока пишите текстом."),
    "sight": ("Программа Ollama или её модель не отвечает, без неё фотографию на компьютере я не рассмотрю.", "Запустите Ollama."),
    "print": ("Пропали файлы, с которыми я читаю надписи на компьютере.", "Верните их из копии."),
    "service": ("Он не отвечает, поэтому дела в нём стоят.", "Обычно это проходит само."),
    "sign_in": ("Срок входа закончился.", "Напишите мне «войди в {name} заново», я пришлю ссылку."),
    "library": ("Она не загружается, задачи с ней не выполнятся.", "Напишите мне «почини библиотеку {name}»."),
    "program": ("Раньше она была на компьютере, теперь её нет, навыки с ней не сработают.", "Напишите мне «поставь {name}»."),
    "installer": ("Не найдена программа uv.", "Переустановите Эгиду или верните uv."),
    "executor": ("Его программа не находится, поручить ему работу не получится.", "Установите её снова."),
    "schedule": ("Напоминания и задачи по расписанию могут не сработать.", "Напишите /restart."),
    "channel": ("Сообщения оттуда до меня не доходят.", "Связь я восстанавливаю сама, проверьте интернет."),
    "search": ("Ответы о свежих событиях и ценах я не найду.", "Обычно это проходит само."),
    "pages": ("Страницу по ссылке я не открою.", "Обычно это проходит само."),
    "internet": ("Без него не работают модель, поиск и сервисы.", "Проверьте подключение компьютера."),
}
# These break for the owner even if they have never worked here. Anything else must have worked first:
# what was never set up is not a breakage.
ALWAYS = {"guard", "settings", "model", "reviewer", "schedule", "channel", "search", "pages", "internet"}


@dataclass(frozen=True)
class Look:
    kind: str
    name: str = ""
    trouble: str = ""  # empty: works
    detail: str = ""

    @property
    def ident(self):
        return f"{self.kind}:{self.name}"

    def title(self):
        return tr(WHAT[self.kind], name=self.name)

    def line(self):
        means, todo = TROUBLES[self.trouble]
        what = self.title()
        return " ".join(filter(None, (f"{what[:1].upper()}{what[1:]}.", tr(means), self.detail, tr(todo, name=self.name))))


# --- the looks ---------------------------------------------------------------


def _config():
    from hermes_cli.config import load_config_readonly

    return load_config_readonly()


def _pilot():
    from .pilot import config

    return config()


def _json(url, seconds=20):
    """(status, body) of an address on this computer; no proxy stands between."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=seconds) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, {}


def online() -> bool:
    for host in HOSTS:
        try:
            socket.create_connection((host, 443), timeout=5).close()
            return True
        except OSError:
            continue
    return False


def _guard(_deep):
    from . import constitution, tool_gate

    knows = bool(tool_gate.findings_for("terminal", {"command": "rm -r old"})) and not tool_gate.findings_for(
        "terminal", {"command": "ls"})
    return [Look("guard", trouble="" if knows and constitution.load().principles else "guard")]


def _settings(_deep):
    from . import limits
    from .reviewer import runtime

    looks = []
    for name, read in (("limits.yaml", limits.settings), ("reviewer.yaml", runtime.settings)):
        try:
            read()
            looks.append(Look("settings", name))
        except (OSError, ValueError):
            looks.append(Look("settings", name, "settings"))
    return looks


def _model(_deep):
    address = str((_config().get("model") or {}).get("base_url") or "")
    if urlsplit(address).hostname != "127.0.0.1" or "/llm/" not in address:
        return []  # a plan or a model reached directly: a refused request speaks for itself
    door = address.split("/llm/")[0]
    try:
        status, body = _json(door + "/health/paid")
        if status == 200:
            pictures = [Look("pictures", trouble="" if body["pictures"] else "pictures")] if (
                "pictures" in body and _pilot().get("cloud_pictures") is True) else []
            helper = [Look("strong", trouble="" if body["strong"] else "strong")] if "strong" in body else []
            return [Look("model"), *helper, *pictures]
        if status != 503:
            return []  # not our door
        return [Look("model", trouble="model", detail=str(_json(door + "/health")[1].get("refusal") or ""))]
    except (OSError, ValueError):
        return [Look("model", trouble="door")]


def _reviewer(_deep):
    from .reviewer import runtime

    try:
        on = runtime.settings().enabled
    except (OSError, ValueError):
        return []
    return [Look("reviewer", trouble="reviewer" if _failures.get("reviewer", 0) >= IN_A_ROW else "")] if on else []


def _voice(_deep):
    stt = _config().get("stt") or {}
    if stt.get("enabled") is False or stt.get("provider") != "local":
        return []
    # In its own process: a broken library may take the whole gateway down with it.
    done = subprocess.run([sys.executable, "-I", "-c", "import faster_whisper"], capture_output=True, timeout=90)
    return [Look("voice", trouble="voice" if done.returncode else "")]


def _sight(_deep):
    from . import pilot_ocr
    from .pilot_media import local_route

    pilot, looks = _pilot(), []
    if pilot.get("image_ollama_native") is True and (route := local_route(pilot)):
        model, base = route
        try:
            names = {row["name"] for row in _json(base.removesuffix("/v1") + "/api/tags", 5)[1]["models"]}
            there = model in names or f"{model}:latest" in names
        except (OSError, ValueError, KeyError):
            there = False
        looks.append(Look("sight", trouble="" if there else "sight"))
    if pilot.get("image_ocr"):
        looks.append(Look("print", trouble="" if pilot_ocr.local_models(pilot["image_ocr"]) else "print"))
    return looks


def _services(_deep):
    def look(item):
        name, row = item
        try:
            connections.look(connections.Service(name, row["url"]))
        except connections.SignIn:
            return Look("service", name, "sign_in")
        except Exception as exc:
            logger.info("Aegia: self-check of a service failed type=%s", type(exc).__name__)
            return Look("service", name, "service")
        return Look("service", name)

    return _together(look, connections.installed().items())


def _libraries(_deep):
    if not (names := libraries.wanted()):
        return []
    if not libraries.python().exists():
        return [Look("library", name, "library") for name in names]
    return [Look("library", name, "library" if libraries.probe(name)[1] else "") for name in names]


def _programs(_deep):
    from . import capabilities

    found, missing = capabilities.programs()
    looks = [Look("program", name) for name in found] + [Look("program", name, "program") for name in missing]
    if _pilot().get("delivery") is True:
        looks.append(Look("installer", trouble="" if shutil.which("uv") else "installer"))
    for name, entry in (_pilot().get("executors") or {}).items():
        if isinstance(entry, dict) and entry.get("enabled") is True and entry.get("executable"):
            looks.append(Look("executor", name, "" if Path(entry["executable"]).exists() else "executor"))
    return looks


def _schedule(_deep):
    from cron import jobs

    if _gateway() is None or not jobs.list_jobs():
        return []
    age = jobs.get_ticker_success_age()
    return [Look("schedule", trouble="" if age is not None and age < SILENT_TICKS else "schedule")]


def _channels(_deep):
    from gateway.status import read_runtime_status

    if _gateway() is None:
        return []
    now, set_up = (read_runtime_status() or {}).get("platforms") or {}, _config().get("platforms") or {}
    names = {"telegram": "Telegram", channels.CHAT: tr("в браузере")}
    return [Look("channel", names[name], "" if (now.get(name) or {}).get("state") == "connected" else "channel")
            for name in channels.OWN if isinstance(set_up.get(name), dict) and set_up[name].get("enabled") is True]


def _web(deep):
    """Real searches speak for themselves; one of her own only when they fail or the owner asks."""
    if "web" not in (channels.toolsets() or ()):
        return []
    from tools.web_tools import web_extract_tool, web_search_tool

    tries = {"search": ("web_search", lambda: web_search_tool("Wikipedia", limit=1)),
             "pages": ("web_extract", lambda: asyncio.run(web_extract_tool(["https://example.com"])))}
    looks = []
    for kind, (tool, run) in tries.items():
        if deep or _failures.get(tool, 0) >= IN_A_ROW:
            if works := _answered(tool, run()):
                _failures.pop(tool, None)
            looks.append(Look(kind, trouble="" if works else kind))
    return looks


# look, whether it needs the network, whether it is too heavy for every hour
LOOKS = {"guard": (_guard, False, False), "settings": (_settings, False, False), "model": (_model, True, False),
         "reviewer": (_reviewer, True, False), "voice": (_voice, False, True), "sight": (_sight, False, False),
         "services": (_services, True, True), "libraries": (_libraries, False, True), "programs": (_programs, False, False),
         "schedule": (_schedule, False, False), "channels": (_channels, True, False), "web": (_web, True, False)}


def _together(work, items):
    with ThreadPoolExecutor(8) as pool:
        return [job.result() for job in [pool.submit(contextvars.copy_context().run, work, item) for item in items]]


def look_around(heavy=True, deep=False, suspects=()) -> tuple[list, set]:
    """(looks, names of the groups that gave an answer). A look that cannot be made says nothing."""
    net = online()

    def one(name):
        look, network, slow = LOOKS[name]
        if network and not net or slow and not heavy and name not in suspects:
            return name, None
        try:
            return name, look(deep)
        except Exception as exc:
            logger.warning("Aegia: self-check %s could not look type=%s", name, type(exc).__name__)
            return name, None

    answers = {name: looks for name, looks in _together(one, LOOKS) if looks is not None}
    answers["internet"] = [Look("internet", trouble="" if net else "internet")]
    return [look for looks in answers.values() for look in looks], set(answers)


# --- real work as a witness --------------------------------------------------

_failures = {}


def saw(name, works):
    if works:
        _failures.pop(name, None)
    else:
        _failures[name] = _failures.get(name, 0) + 1


def _answered(tool, result) -> bool:
    data = json.loads(result) if isinstance(result, str) else result
    if tool == "web_search":
        return data.get("success") is True and bool((data.get("data") or {}).get("web"))
    return any(row.get("content") and not row.get("error") for row in data.get("results") or ())


@fail_open
def post_tool_call(*, tool_name, result=None, status="ok", **_event):
    if tool_name not in ("web_search", "web_extract") or status == "cancelled":
        return
    try:
        works = _answered(tool_name, result)
    except (ValueError, AttributeError):
        works = False
    saw(tool_name, works)


# --- what is remembered between looks ----------------------------------------


_keeping = threading.Lock()


def _path():
    return home() / "plugin-data" / "aegia" / STATE


def _read():
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        if isinstance(data["open"], dict) and isinstance(data["worked"], list):
            return data
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"open": {}, "worked": [], "heavy": 0}


def _write(data):
    path = _path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = path.with_suffix(".fresh")
    fresh.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    fresh.chmod(0o600)
    os.replace(fresh, path)


def remember(looks, answered, data):
    """Adds these looks to what is known. Returns the troubles to tell and the ones that are over."""
    known, news, over = data["open"], [], []
    worked = set(data["worked"])
    for look in looks:
        if look.trouble:
            if look.kind not in ALWAYS and look.ident not in worked:
                continue
            row = known.setdefault(look.ident, {"times": 0, "told": False})
            row.update(times=row["times"] + 1, group=_group(look.kind), look=[look.kind, look.name, look.trouble, look.detail])
            if row["times"] >= 2 and not row["told"]:
                news.append(look)
        else:
            worked.add(look.ident)
            if (row := known.pop(look.ident, None)) and row["told"]:
                over.append(look)
    # What was taken away by the owner is no longer a trouble.
    seen = {look.ident for look in looks}
    for ident in [ident for ident, row in known.items() if ident not in seen and row["group"] in answered]:
        known.pop(ident)
    data["worked"] = sorted(worked)
    return news, over


def forget(ident):
    """The owner has taken it away with the button: its absence is not a breakage."""
    with _keeping:
        data = _read()
        data["worked"] = [known for known in data["worked"] if known != ident]
        data["open"].pop(ident, None)
        _write(data)


def _group(kind):
    return {"pictures": "model", "print": "sight", "service": "services", "library": "libraries", "program": "programs",
            "installer": "programs", "executor": "programs", "channel": "channels", "search": "web", "pages": "web"}.get(kind, kind)


def known_troubles():
    """What the owner has been told and is still broken."""
    return [Look(*row["look"]) for row in _read()["open"].values() if row["told"]]


# --- the rounds --------------------------------------------------------------


def _gateway():
    from hermes_cli.plugin_messages import _gateway_loop

    runner, loop = _gateway_loop()
    return None if runner is None else (runner, loop)


def tell(text) -> bool:
    """To the owner's own chats, without a model and outside any conversation."""
    if (live := _gateway()) is None:
        return False
    runner, loop = live

    async def send():
        sent = [await runner._send_home_channel_message(platform, chat, transport, text, "Aegia: self-check notice to %s:%s failed: %s")
                for platform, _config_, chat, transport in runner._home_channel_transports() if platform.value in channels.OWN]
        return any(sent)

    try:
        return asyncio.run_coroutine_threadsafe(send(), loop).result(60)
    except Exception as exc:
        logger.warning("Aegia: self-check notice failed type=%s", type(exc).__name__)
        return False


def night() -> bool:
    from hermes_time import now

    return not NIGHT[1] <= now().hour < NIGHT[0]


def notice(news, over) -> str:
    parts = []
    if news:
        parts.append(tr("Проверила себя. Не работает:") + "\n" + "\n".join(f"— {look.line()}" for look in news))
    if over:
        parts.append(tr("Снова работает: {names}.", names=", ".join(look.title() for look in over)))
    return "\n\n".join(parts)


def step(clock=time.time) -> int:
    """One look around. Returns the seconds until the next one."""
    data = _read()
    heavy = clock() - data["heavy"] >= HEAVY
    looks, answered = look_around(heavy, suspects={row["group"] for row in data["open"].values()})
    with _keeping:
        return _count(looks, answered, _read(), clock() if heavy else None)


def _count(looks, answered, data, heavy):
    news, over = remember(looks, answered, data)
    if heavy is not None:
        data["heavy"] = heavy
    # An end nobody was awake for is kept, or the owner would go on thinking it is broken.
    over = [*(Look(*row) for row in data.pop("over", ()) if f"{row[0]}:{row[1]}" not in data["open"]), *over]
    waiting = bool(news or over)
    if waiting and not night() and tell(notice(news, over)):
        for look in news:
            data["open"][look.ident]["told"] = True
        over, waiting = [], False
    data["over"] = [[look.kind, look.name] for look in over]
    if news:
        logger.info("Aegia: self-check found %s", ", ".join(look.trouble for look in news))
    _write(data)
    return AGAIN if waiting or any(not row["told"] for row in data["open"].values()) else USUAL


class Rounds:
    """Lives in the gateway only: elsewhere there is nobody to tell."""

    def __init__(self):
        self.stop = threading.Event()

    def start(self):
        threading.Thread(target=contextvars.copy_context().run, args=(self.run,), name="aegia-self-check", daemon=True).start()

    def run(self):
        pause = FIRST
        while not self.stop.wait(pause):
            pause = USUAL
            try:
                if _pilot().get("self_check") is True and _gateway() is not None:
                    pause = step()
            except Exception as exc:
                logger.warning("Aegia: self-check round failed type=%s", type(exc).__name__)


# --- for the owner and for the model -----------------------------------------


def check() -> str:
    """The owner asked: look at everything now, and count what was found as told."""
    looks, answered = look_around(deep=True)
    with _keeping:
        data = _read()
        remember(looks, answered, data)
        for row in data["open"].values():
            row["told"] = True
        data["over"] = []
        _write(data)
        return report(looks, data["worked"])


def report(looks, worked) -> str:
    """The answer to the owner's own question: the whole picture, broken first."""
    broken = [look for look in looks if look.trouble and (look.kind in ALWAYS or look.ident in worked)]
    works = list(dict.fromkeys(look.title() for look in looks if not look.trouble))
    parts = [tr("Не работает:") + "\n" + "\n".join(f"— {look.line()}" for look in broken) if broken else tr("Проверила себя, поломок нет.")]
    if works:
        parts.append(tr("Работает: {names}.", names=", ".join(works)))
    return "\n\n".join(parts)


_noted = OrderedDict()


def note(session_id) -> str:
    """Told to the model once per conversation and set of troubles, so "fix it" has a meaning."""
    troubles = known_troubles()
    key = tuple(sorted(look.ident for look in troubles))
    if not session_id or _noted.get(session_id, ()) == key:
        return ""
    _noted[session_id] = key
    while len(_noted) > 128:
        _noted.popitem(last=False)
    if not troubles:
        return "Самопроверка Эгиды: поломки, о которых говорилось раньше, прошли."
    return ("Самопроверка Эгиды нашла поломки и уже сказала о них владельцу: " + " ".join(look.line() for look in troubles)
            + " Не повторяй это без повода. Спросит или попросит починить — действуй по этим сведениям.")
