"""The local door to a ChatGPT plan. Hermes knows only a local key; the sign-in stays and renews here."""

import asyncio
from decimal import Decimal
import hmac
import json
import logging
import sqlite3
import time
from uuid import uuid4

from aiohttp import ClientError, ClientSession, ClientTimeout, web

from . import chatgpt, spend
from .words import tr

PROVIDER = "ChatGPT"
ENDS = {"response.completed", "response.incomplete", "response.failed", "error"}
log = logging.getLogger(__name__)


def _said(code, port):
    """The owner's words for a refusal OpenAI names by code; None for the rest."""
    if code == "signed_out":
        return tr("Вход в {service} закончился. Откройте на компьютере, где работает Эгида: {link}",
                  service="ChatGPT", link=f"http://127.0.0.1:{port}/chatgpt")
    if code == "subscription_sharing_usage_limit_exceeded":
        return tr("ChatGPT больше не принимает запросы: исчерпан предел вашего тарифа или предел, заданный для Эгиды. "
                  "Посмотреть и изменить: {link}", link=chatgpt.USAGE)
    if code in ("subscription_sharing_user_not_eligible", "chatpass_v2_scope_not_authorized",
                "chatpass_v2_invalid_authorization_context"):
        return tr("Этот аккаунт ChatGPT не разрешает Эгиде пользоваться подпиской. Настройки: {link}", link=chatgpt.USAGE)
    if code in ("subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"):
        return tr("{service} сейчас не отвечает. Попробуйте ещё раз немного позже.", service="ChatGPT")
    return None


def _refuse(status, code, message):
    return web.json_response({"error": {"message": message, "code": code, "type": "aegia"}}, status=status)


def _data(block):
    raw = b"\n".join(line[5:].strip() for line in block.splitlines() if line.startswith(b"data:"))
    try:
        event = json.loads(raw)
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


async def _blocks(content):
    """Whole server-sent events. A finished answer arrives as one line of any length."""
    kept = b""
    async for chunk in content.iter_any():
        *whole, kept = (kept + chunk).replace(b"\r\n", b"\n").split(b"\n\n")
        for block in whole:
            yield block
    if kept.strip():
        yield kept


def build_app(account, credential, port, main_model):
    def guarded(handler):
        async def checked(request):
            if not hmac.compare_digest(request.headers.get("Authorization", "").encode(), f"Bearer {credential}".encode()):
                return _refuse(401, "unauthorized", "Требуется ключ бюджетного адаптера.")
            return await handler(request)
        return checked

    def note(request, model, outcome, usage):
        usage, task = usage if isinstance(usage, dict) else {}, request.match_info.get("task", "")
        count = {key: usage[key] if type(usage.get(key)) is int else None for key in ("input_tokens", "output_tokens")}
        try:
            # The plan pays: nothing is charged for a single request.
            spend.record(spend.Attempt(ident=uuid4().hex, at=time.time(), kind="auxiliary" if task else "api", task=task,
                                       model=model, provider=PROVIDER, outcome=outcome, estimated=Decimal(0), **count))
        except (OSError, sqlite3.Error, ValueError):
            log.error("Could not record the attempt in the spend report")

    async def failure(upstream):
        body = await upstream.read()
        try:
            error = json.loads(body).get("error")
        except (ValueError, AttributeError):
            error = None
        code = error.get("code") if isinstance(error, dict) else None
        if words := _said(code, port):
            # 400 ends the turn: repeating or switching the model would not help the owner.
            return _refuse(503 if code.endswith("unavailable") else 400, code, words)
        if upstream.status in (401, 403):
            return _refuse(400, code or "refused", _said("subscription_sharing_user_not_eligible", port))
        message = error.get("message") if isinstance(error, dict) else None
        return _refuse(upstream.status, code, str(message or f"ChatGPT: HTTP {upstream.status}")[:2000])

    async def respond(request):
        try:
            body = json.loads(await request.read())
            sent = chatgpt.prepare(body)
            model = str(sent["model"])
        except (ValueError, LookupError, AttributeError, TypeError):
            return _refuse(400, "invalid_request", "Запрос не разобран.")
        outcome, usage, turned_down = "fail", None, None
        try:
            async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=15, sock_read=300), trust_env=True) as http:
                while True:
                    token = await account.token(refused=turned_down)
                    upstream = await http.post(account.api + "/responses", json=sent, allow_redirects=False,
                                               headers={"Authorization": f"Bearer {token}", "Accept": "text/event-stream"})
                    if upstream.status != 401 or turned_down:
                        break
                    turned_down = token
                    upstream.release()
                async with upstream:
                    if upstream.status != 200 or upstream.content_type != "text/event-stream":
                        return await failure(upstream)
                    streams, items = body.get("stream") is True, []
                    response = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store"})
                    if streams:
                        await response.prepare(request)
                    async for block in _blocks(upstream.content):
                        event = _data(block) or {}
                        kind = event.get("type")
                        final = event.get("response") if isinstance(event.get("response"), dict) else {}
                        if kind == "response.output_item.done":
                            items.append(event.get("item"))
                        if kind in ("response.failed", "error"):
                            error = final.get("error") if final else event.get("error") or event
                            if isinstance(error, dict) and (words := _said(error.get("code"), port)):
                                error["message"] = words
                                block = b"event: " + kind.encode() + b"\ndata: " + json.dumps(event).encode()
                        if kind in ENDS:
                            outcome, usage = "ok" if kind != "error" and kind != "response.failed" else "fail", final.get("usage")
                        if streams:
                            await response.write(block + b"\n\n")
                        elif kind in ENDS:
                            if outcome == "fail":
                                error = final.get("error") or event.get("error") or event
                                return _refuse(400, error.get("code"), str(error.get("message")))
                            return web.json_response({**final, "output": final.get("output") or items})
                    if streams:
                        await response.write_eof()
                        return response
                    return _refuse(502, "upstream_failed", "ChatGPT не закончил ответ.")
        except chatgpt.SignedOut:
            return _refuse(400, "signed_out", _said("signed_out", port))
        except (ClientError, TimeoutError, ConnectionError) as exc:
            log.warning("ChatGPT request failed: %s", type(exc).__name__)
            return _refuse(502, "upstream_failed", "ChatGPT не ответил.")
        finally:
            note(request, model, outcome, usage)

    async def models(_request):
        try:
            return web.json_response({"object": "list", "data": [{"object": "model", **row} for row in await account.models()]})
        except chatgpt.SignedOut:
            return _refuse(400, "signed_out", _said("signed_out", port))
        except (ClientError, TimeoutError, LookupError, TypeError, ValueError):
            return _refuse(503, "catalog_unavailable", _said("subscription_sharing_usage_unavailable", port))

    async def health(_request):
        answer = {"ready": True, "paid_ready": account.signed_in}
        if not account.signed_in:
            answer["refusal"] = _said("signed_out", port)
        return web.json_response(answer)

    async def paid(_request):
        try:
            await account.token()
        except (chatgpt.SignedOut, ClientError, TimeoutError, ValueError):
            return web.json_response({"ready": False}, status=503)
        return web.json_response({"ready": True, "model": main_model(), "endpoint": PROVIDER})

    # The owner signs in again here. Only the same account is accepted, so the link needs no secret.
    async def leave(_request):
        raise web.HTTPSeeOther(account.link(port))

    async def back(request):
        try:
            await account.back(request.query)
            said = tr("Готово: Эгида снова работает по вашей подписке ChatGPT. Эту страницу можно закрыть.")
        except chatgpt.NotSignedIn as exc:
            said = (tr("Это другой аккаунт ChatGPT. Войдите в тот, с которым Эгида работала раньше.")
                    if exc.args[0] == "other_account" else tr("Войти не получилось. Откройте ссылку из чата ещё раз."))
        return web.Response(text=said, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    app = web.Application(client_max_size=64 * 1024 * 1024)
    for base in ("/llm", r"/llm/task/{task:[a-z][a-z0-9_]{0,63}}"):
        app.router.add_post(base + "/v1/responses", guarded(respond))
        app.router.add_get(base + "/v1/models", guarded(models))
    app.add_routes([web.get("/health", health), web.get("/health/paid", paid),
                    web.get("/chatgpt", leave), web.get(chatgpt.CALLBACK, back)])
    return app
