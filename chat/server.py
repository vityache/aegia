"""The page's side of the chat: this computer only, one owner, one secret that never stands in an address."""

import asyncio
import contextlib
import hmac
import json
import mimetypes
from pathlib import Path
import secrets
import time

from aiohttp import web

from agent.i18n import get_language

from ..core.desktop import PICTURES
from ..core.profile import home
from ..core.words import tr
from .journal import INLINE

HERE = Path(__file__).parent
# Not 127.0.0.1: a browser would show our cookie to every other program that serves a page on this computer.
HOST = "aegia.localhost"
# Safari before macOS 26 does not know that name. No other program's page is met under this one either.
SPARE = "[::1]"
COOKIE = "aegia_chat"
TICKET_SECONDS = 60
YEAR = 365 * 24 * 3600
MAX_BODY = 60 * 1024 * 1024
WORDS = {
    "title": "Эгида", "write": "Напишите сообщение", "send": "Отправить", "attach": "Прикрепить файл", "voice": "Сказать голосом",
    "voice_stop": "Закончить и отправить", "stop": "Остановить", "fresh": "Новая беседа", "earlier": "Показать раньше",
    "typing": "Эгида работает…", "lost": "Нет связи с Эгидой. Страница подключится сама.", "answer": "Ответить", "done": "Готово",
    "drop": "Убрать", "settings": "Настройки", "opening": "Открываю настройки…", "no_microphone": "Браузер не дал доступ к микрофону.",
    "hello": "Здесь вы говорите с Эгидой. Напишите, что нужно сделать, обычными словами.",
    "too_big": "Файл слишком большой: можно до 50 МБ.",
}


def words():
    return {name: tr(text) for name, text in WORDS.items()}


def secret():
    path = home() / ".secrets" / "chat.key"
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600)
        path.write_text(secrets.token_urlsafe(32))
    return path.read_text().strip()


def build_app(chat):
    key, tickets, hosts = secret(), {}, (f"{HOST}:{chat.port}", f"{SPARE}:{chat.port}")

    def same(given, expected):
        return hmac.compare_digest(str(given or "").encode(), expected.encode())

    @web.middleware
    async def guard(request, handler):
        if request.path == "/ticket":
            # The start button of this computer: it reads the key from the owner's file.
            if request.method != "POST" or not same(request.headers.get("Authorization"), "Bearer " + key):
                raise web.HTTPForbidden(text="")
            return await handler(request)
        if request.host not in hosts:
            raise web.HTTPForbidden(text="")
        if request.path == "/" and "t" in request.query:
            if tickets.pop(request.query["t"], 0) < time.monotonic():
                raise web.HTTPForbidden(text=tr("Ссылка уже использована. Откройте чат Эгиды из меню программ."))
            response = web.HTTPSeeOther("/")
            response.set_cookie(COOKIE, key, httponly=True, samesite="Lax", path="/", max_age=YEAR)
            raise response
        if not same(request.cookies.get(COOKIE), key):
            raise web.HTTPForbidden(text=tr("Откройте чат Эгиды из меню программ."))
        if request.method != "GET" and request.headers.get("Origin") != f"http://{request.host}":
            raise web.HTTPForbidden(text="")
        response = await handler(request)
        if not response.prepared:
            response.headers.update({
                "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
                                           "img-src 'self' data: blob:; media-src 'self' blob:; form-action 'none'; base-uri 'none'"})
        return response

    async def ticket(request):
        value = secrets.token_urlsafe(24)
        now = time.monotonic()
        for old in [name for name, until in tickets.items() if until < now]:
            del tickets[old]
        tickets[value] = now + TICKET_SECONDS
        return web.json_response({"url": f"http://{hosts['spare' in request.query]}/?t={value}"})

    async def settings(request):
        """The settings are a program of their own: they stop and start the one this page belongs to."""
        from ..install import settings as page

        url = await asyncio.to_thread(page.link, home())
        return web.json_response({"url": url} if url else {"trouble": tr("Настройки не открылись. Попробуйте значок Эгиды в меню программ.")},
                                 status=200 if url else 503)

    async def index(request):
        return web.Response(text=(HERE / "page.html").read_text(encoding="utf-8"), content_type="text/html")

    async def script(request):
        return web.Response(text=(HERE / "page.js").read_text(encoding="utf-8"), content_type="text/javascript")

    async def sign(request):
        return web.FileResponse(PICTURES / f"sign-{request.match_info['tone']}.png")

    async def start(request):
        rows = await asyncio.to_thread(chat.journal.last)
        return web.json_response({"messages": rows, "seq": await asyncio.to_thread(chat.journal.seq), "typing": chat.typing,
                                  "words": words(), "language": get_language(), "settings": (home() / "place.json").exists()})

    async def earlier(request):
        before = request.query.get("before", "")
        return web.json_response(await asyncio.to_thread(chat.journal.last, 100, int(before) if before.isdecimal() else None))

    async def feed(request):
        """Everything that changed after the number the page already has, for as long as the page is open."""
        given = request.headers.get("Last-Event-ID") or request.query.get("after", "0")
        seq, typing = int(given) if given.isdecimal() else 0, None
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store"})
        await response.prepare(request)
        chat.pages += 1
        quiet = 0
        try:
            while True:
                rows = await asyncio.to_thread(chat.journal.since, seq)
                if rows or typing != chat.typing:
                    seq, typing, quiet = max([seq, *(row["seq"] for row in rows)]), chat.typing, 0
                    data = json.dumps({"messages": rows, "typing": typing}, ensure_ascii=False)
                    await response.write(f"id: {seq}\ndata: {data}\n\n".encode())
                elif quiet >= 8:
                    await response.write(b": here\n\n")
                    quiet = 0
                try:
                    # A scheduled job of another process gives no signal, hence the short wait.
                    async with chat.news:
                        await asyncio.wait_for(chat.news.wait(), timeout=2)
                except TimeoutError:
                    quiet += 1
        except (ConnectionError, asyncio.CancelledError):
            return response
        finally:
            chat.pages -= 1

    async def message(request):
        form = await request.post()
        text = str(form.get("text") or "").strip()[:50_000]
        files = [(item.filename or "file", item.file.read()) for item in form.getall("file", []) if isinstance(item, web.FileField)]
        if not text and not files or len(files) > 10:
            raise web.HTTPBadRequest()
        reply = str(form.get("reply") or "")
        try:
            await chat.receive(text, files, form.get("voice") == "1" and len(files) == 1, int(reply) if reply.isdecimal() else None)
        except ValueError as exc:
            return web.json_response({"trouble": tr("Файл не принят: это не то, чем он назван, или он слишком большой.")}, status=400,
                                     reason=type(exc).__name__)
        return web.json_response({})

    async def press(request):
        body = await request.json()
        picked = body.get("picked")
        if not isinstance(body.get("id"), int) or not isinstance(picked, list) or not all(isinstance(name, str) for name in picked):
            raise web.HTTPBadRequest()
        return web.json_response({"taken": await chat.press(body["id"], picked)})

    async def file(request):
        row = await asyncio.to_thread(chat.journal.get, int(request.match_info["id"]))
        path = chat.journal.files / row["file"] if row and row["file"] else None
        if path is None or not path.exists():
            raise web.HTTPNotFound()
        mime = mimetypes.guess_type(row["name"])[0] or "application/octet-stream"
        # A page or a drawing with a script inside must not run here, so only plain pictures and sound open in place.
        shown = mime in INLINE or mime.startswith(("audio/", "video/"))
        response = web.FileResponse(path, headers={"Content-Type": mime if shown else "application/octet-stream"})
        if not shown or "save" in request.query:
            from urllib.parse import quote

            response.headers["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(row["name"])
        return response

    app = web.Application(middlewares=[guard], client_max_size=MAX_BODY)
    app.add_routes([web.post("/ticket", ticket), web.get("/", index), web.get("/page.js", script), web.get("/sign-{tone:06|09}.png", sign), web.get("/start", start),
                    web.get("/earlier", earlier), web.get("/feed", feed), web.post("/message", message), web.post("/press", press), web.post("/settings", settings),
                    web.get(r"/file/{id:\d+}", file)])
    return app


async def start(chat):
    runner = web.AppRunner(build_app(chat), access_log=None, handler_cancellation=True, shutdown_timeout=2)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", chat.port).start()
        with contextlib.suppress(OSError):  # a computer may have IPv6 switched off
            await web.TCPSite(runner, "::1", chat.port).start()
    except OSError:
        await runner.cleanup()
        raise
    return runner
