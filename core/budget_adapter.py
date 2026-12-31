"""Reserve every physical Chat Completions attempt before sending it."""

import argparse
import asyncio
from decimal import Decimal
import hmac
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlsplit
from uuid import uuid4

from aiohttp import ClientError, ClientSession, ClientTimeout, web

from . import (adapter_receipts, billing, device_sign_in, direct_plans, limits, nous_route, openrouter_route, picture_route,
               provider_gate, spend, strong, task_budget)
from .words import tr

OPENROUTER = "https://openrouter.ai/api/v1"
RECEIPT_DRAIN_SECONDS = 8
# A long answer may stream for minutes; silence may not.
TEXT_SECONDS = 600
SILENCE_SECONDS = 90
PICTURE_SECONDS = 150
RECEIPT_POLL_SECONDS = 5
OLD_RECEIPTS_EVERY = 60
# Statuses the provider returns before any model has worked on the request.
REFUSED = frozenset({400, 401, 402, 403, 404, 429})
GENERATION = re.compile(r"gen-[0-9A-Za-z-]{1,180}")
log = logging.getLogger(__name__)


def _error(status, code, message):
    return web.json_response({"error": {"message": message, "code": code}}, status=status)


def _busy(body):
    """The service's own refusal of a free model, with words the owner understands. The rest stays: Hermes decides by it."""
    try:
        answer = json.loads(body)
        error = answer["error"]
        said = str(error["message"])
    except (ValueError, KeyError, TypeError):
        return body
    known = error.get("metadata")
    error["metadata"] = {"raw": said, **(known if isinstance(known, dict) else {})}
    error["message"] = (tr("Бесплатные запросы на сегодня кончились. Новые появятся в полночь по всемирному времени (UTC).")
                        if "per-day" in said else
                        tr("Бесплатная модель сейчас перегружена: ею пользуются многие. Попробуйте позже или выберите другую модель в настройках Эгиды."))
    return json.dumps(answer).encode()


def _refusal(exc, service):
    """What the owner reads about a model that cannot be bought on these terms."""
    code, model, *prices = exc.args
    model = str(model)[:120]
    if code == "not_in_list":
        return tr("Модели {model} нет в вашем списке models в limits.yaml. Запрос не отправлен.", model=model)
    if code == "unknown_model":
        return tr("{service} не предлагает вам модель {model}. Запрос не отправлен.", service=service, model=model)
    if code == "no_private_route":
        return tr("У модели {model} сейчас нет тарифа без хранения переписки. Запрос не отправлен. "
                  "Разрешить другие тарифы можно строкой zdr: false в limits.yaml.", model=model)
    if code == "too_expensive":
        prompt, completion = (f"{price.normalize():f}" for price in prices)
        return tr("Модель {model} дороже вашего предела max_price: вход ${prompt}, ответ ${completion} "
                  "за миллион токенов. Запрос не отправлен.", model=model, prompt=prompt, completion=completion)
    return tr("У модели {model} сейчас нет тарифа с понятной ценой. Запрос не отправлен.", model=model)


def _unpriced(reason, model):
    """Why a request was held back before it cost anything."""
    if reason == "images_not_supported":
        # Hermes knows this English phrase: it goes on with the words alone and the conversation is not stuck.
        return web.json_response({"error": {
            "message": tr("Модель {model} не видит картинок. Запрос не отправлен.", model=str(model)[:120]),
            "code": reason, "metadata": {"raw": "This model does not support image input"}}}, status=400)
    return _error(400, "price_unknown", tr("Не могу заранее посчитать, сколько будет стоить этот запрос, поэтому он не отправлен. Деньги не потрачены. "
                                           "Начните беседу заново командой /new или выберите другую модель командой /model."))


def _invoice(usage, provider, expected_provider):
    if not isinstance(usage, dict) or usage.get("is_byok") is True:
        return None
    if expected_provider and (not isinstance(provider, str) or provider.casefold() != expected_provider.casefold()):
        return None
    if not expected_provider and usage.get("is_byok") is not False:
        return None
    raw = usage.get("cost")
    if type(raw) not in (int, Decimal):
        return None
    try:
        return billing.parse({
            "version": 1, "currency": "USD", "status": "actual", "source": "provider_usage",
            "charged": str(raw), "estimated": None, "byok": False, "upstream_estimated": None,
        }, usage=usage).invoice
    except billing.BillingError:
        return None


async def _stream(request, upstream, settle, bill, disconnect):
    response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    connected = request.transport is not None and not request.transport.is_closing()
    if connected:
        try:
            await response.prepare(request)
        except (ConnectionError, ClientError):
            connected = False
    if not connected:
        disconnect()
    invoice = None
    provider = None
    suspect = False
    try:
        async for line in upstream.content:
            done = line.startswith(b"data:") and line[5:].strip() == b"[DONE]"
            if line.startswith(b"data:") and not done:
                try:
                    chunk = json.loads(line[5:], parse_float=Decimal)
                except ValueError:
                    chunk = None
                if isinstance(chunk, dict) and "error" not in chunk:
                    provider = chunk.get("provider") or provider
                    receipt = bill(chunk.get("usage"), provider)
                    if receipt is not None:
                        suspect |= invoice is not None and receipt != invoice
                        invoice = receipt
            if done:
                settle(None if suspect else invoice, suspect=suspect)
            if connected:
                try:
                    await response.write(line + (b"\n" if done else b""))
                except (ConnectionError, ClientError):
                    connected = False
                    disconnect()
            if done or (invoice is not None and not connected):
                break
    finally:
        settle(None if suspect else invoice, suspect=suspect)
    if connected:
        try:
            await response.write_eof()
        except (ConnectionError, ClientError):
            disconnect()
    return response


DIRECT = ("grok", "minimax", *direct_plans.KEYS)  # Hermes asks these by itself


def build_app(endpoint, credential, current_route, *, upstream_key=None, contract=openrouter_route.CONTRACT,
              listing=None, main_model=None, receipt_lookup=None, current_picture_route=None, strong_route=None,
              service="OpenRouter", account_key=None, signed_out=""):
    """current_route(model) returns a priced route, None while prices are unverified, or raises Refused.
    strong_route(model) does the same for the one model the owner chose for heavy tasks.

    account_key() gives the current key of an account whose keys change, or raises SignedOut."""
    jobs = set()
    # The smallest hold a turn of each model has needed: less than that cannot start one.
    least = {}
    receipts_ready = not contract
    client_headers = {"Content-Type": "application/json"}
    if upstream_key is not None:
        client_headers["Authorization"] = f"Bearer {upstream_key}"

    def authorized(request):
        return hmac.compare_digest(request.headers.get("Authorization", "").encode(), f"Bearer {credential}".encode())

    async def completion(request):
        if not authorized(request):
            return _error(401, "unauthorized", "Требуется ключ бюджетного адаптера.")
        try:
            body = json.loads(await request.read())
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return _unpriced("", "")
        picture = current_picture_route is not None and body.get("model") == picture_route.MODEL
        try:
            priced = strong_route if strong_route and request.match_info.get("task") == strong.ROLE else current_route
            route = current_picture_route() if picture else await priced(body.get("model"))
        except openrouter_route.Refused as exc:
            return _error(400, exc.args[0], _refusal(exc, service))
        except (ClientError, TimeoutError, LookupError, TypeError, ValueError, limits.SettingsError) as exc:
            log.warning("Price lookup failed: %s", type(exc).__name__)
            route = None
        if route is None:
            return _error(400, "catalog_unverified", tr("Подходящий тариф {service} не подтверждён. Запрос не отправлен.", service=service))
        attempt_contract = picture_route.CONTRACT if picture else contract
        try:
            # A large picture takes a moment to measure; other answers go on meanwhile.
            outbound, upper = await asyncio.to_thread(route.prepare, body)
        except ValueError as exc:
            return _unpriced(str(exc), body.get("model"))
        if not receipts_ready:
            return _error(400, "budget_unavailable", "Журнал бюджета недоступен. Запрос не отправлен. Подробности в /spend.")
        headers = dict(client_headers)
        if account_key is not None:
            try:
                headers["Authorization"] = f"Bearer {await account_key()}"
            except device_sign_in.SignedOut:
                return _error(400, "signed_out", signed_out)
            except ValueError:
                return _error(502, "upstream_failed", tr("{service} сейчас не отвечает. Попробуйте ещё раз немного позже.", service=service))
        task = request.match_info.get("task", "")
        if body.get("stream") is True:
            least[body["model"]] = min(upper, least.get(body["model"], upper))
        role = picture_route.ROLE if picture else task or ("main" if body.get("stream") is True else "auxiliary")
        ledger = task_budget.Ledger()
        attempt = uuid4().hex
        try:
            config = limits.settings()
            member = provider_gate.reserve_profile_attempt(ledger, config, attempt, upper, role=role,
                                                           adapter_contract=attempt_contract, model=body["model"])
        except (task_budget.BudgetError, limits.SettingsError, OSError, sqlite3.Error) as exc:
            denied = provider_gate._denial(ledger, exc)
            code = "strong_share" if exc.args[:1] == ("strong_share",) else "budget_denied"
            return _error(400, code, denied["message"])

        settled = False
        # Pictures and older routes are billed by the receipt inside the answer.
        bill = getattr(route, "bill", None) or (lambda usage, provider: _invoice(usage, provider, route.provider))
        receipts = getattr(route, "receipts", True)

        def settle(invoice, *, suspect=False):
            nonlocal settled
            if settled:
                return
            if invoice is None and not receipts:
                invoice = upper
            ledger.settle(member, attempt, invoice, invalidate_adapter_contract=suspect)
            settled = True
            if contract:
                try:
                    adapter_receipts.reconcile(ledger)
                except (OSError, sqlite3.Error, ValueError):
                    # The admission ledger has already recorded the charge or held reservation.
                    log.error("Could not record the physical attempt in the spend report")

        drain_timer = None

        def disconnect():
            nonlocal drain_timer
            if drain_timer is None:
                drain_timer = asyncio.get_running_loop().call_later(RECEIPT_DRAIN_SECONDS, job.cancel)

        async def post(client):
            upstream = await client.post(endpoint, json=outbound, allow_redirects=False, headers=headers)
            if upstream.status != 401 or account_key is None:
                return upstream
            # An account's key may end before its time. The refused request did no work, so it may go once more.
            upstream.release()
            try:
                headers["Authorization"] = f"Bearer {await account_key(refused=headers['Authorization'][7:])}"
            except (device_sign_in.SignedOut, ValueError):
                settle(Decimal(0))
                raise
            return await client.post(endpoint, json=outbound, allow_redirects=False, headers=headers)

        async def physical_attempt():
            try:
                # One physical POST. Losing the caller only gives the existing response
                # a brief opportunity to supply its receipt.
                timeout = (ClientTimeout(total=PICTURE_SECONDS) if picture
                           else ClientTimeout(total=TEXT_SECONDS, sock_connect=15, sock_read=SILENCE_SECONDS))
                async with ClientSession(timeout=timeout, trust_env=False) as client:
                    async with await post(client) as upstream:
                        generation = upstream.headers.get("X-Generation-Id", "")
                        if contract and GENERATION.fullmatch(generation):
                            try:
                                ledger.note_generation(attempt, generation, refused=upstream.status in REFUSED)
                            except (OSError, sqlite3.Error):
                                # Without the number the reservation merely stays held.
                                log.error("Could not record the provider receipt number")
                        if upstream.status == 200 and upstream.content_type == "text/event-stream":
                            return await _stream(request, upstream, settle, bill, disconnect)
                        result = await upstream.read()
                        if upstream.status == 200 and upstream.content_type == "application/json":
                            payload = json.loads(result, parse_float=Decimal)
                            if isinstance(payload, dict) and "error" not in payload:
                                settle(bill(payload.get("usage"), payload.get("provider")))
                        if upstream.status in REFUSED and not receipts:
                            settle(Decimal(0))
                            if upstream.status == 401:
                                return _error(400, "signed_out", signed_out)
                            if upstream.status == 402:
                                return _error(400, "no_credit", tr("На счету {service} закончились деньги. Пополнить: {link}",
                                                                   service=service, link=nous_route.BILLING))
                        if 300 <= upstream.status < 400:
                            return _error(502, "upstream_redirect", "Шлюз поставщика перенаправил запрос.")
                        if upstream.status == 429 and body["model"].endswith(":free"):
                            result = _busy(result)
                        return web.Response(body=result, status=upstream.status, content_type=upstream.content_type)
            except device_sign_in.SignedOut:
                return _error(400, "signed_out", signed_out)
            except (ClientError, TimeoutError, ValueError):
                return _error(502, "upstream_failed", "Поставщик не подтвердил списание.")
            finally:
                if drain_timer is not None:
                    drain_timer.cancel()
                if not settled:
                    settle(None)

        job = asyncio.create_task(physical_attempt())
        jobs.add(job)

        def finished(task):
            jobs.discard(task)
            if not task.cancelled() and task.exception() is not None:
                log.error("Physical attempt could not finish recording")

        job.add_done_callback(finished)
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            disconnect()
            raise

    app = web.Application(client_max_size=16 * 1024 * 1024)

    async def collect_receipts():
        tick = 0
        while True:
            try:
                if task_budget.path().exists():
                    count = await adapter_receipts.collect(
                        task_budget.Ledger(), receipt_lookup, include_old=tick % OLD_RECEIPTS_EVERY == 0)
                    if count:
                        log.info("Settled %d interrupted attempts by provider receipt", count)
            except (ClientError, TimeoutError, OSError, sqlite3.Error, ValueError) as exc:
                log.warning("Receipt lookup failed: %s", type(exc).__name__)
            tick += 1
            await asyncio.sleep(RECEIPT_POLL_SECONDS)

    async def receipt_lifecycle(_app):
        nonlocal receipts_ready
        if contract:
            try:
                if task_budget.path().exists():
                    adapter_receipts.reconcile(task_budget.Ledger(), recover=True)
                receipts_ready = True
            except (OSError, sqlite3.Error, ValueError, task_budget.BudgetError) as exc:
                log.error("Budget receipt recovery failed: %s", type(exc).__name__)
        collector = asyncio.create_task(collect_receipts()) if contract and receipt_lookup else None
        yield
        if collector is not None:
            collector.cancel()
            await asyncio.gather(collector, return_exceptions=True)
        running = tuple(jobs)
        for job in running:
            job.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    app.cleanup_ctx.append(receipt_lifecycle)
    app.router.add_post("/llm/v1/chat/completions", completion)
    app.router.add_post(r"/llm/task/{task:[a-z][a-z0-9_]{0,63}}/v1/chat/completions", completion)
    async def models(request):
        # Hermes switches to a model only after seeing it here.
        if not authorized(request):
            return _error(401, "unauthorized", "Требуется ключ бюджетного адаптера.")
        try:
            return web.json_response({"object": "list", "data": await listing()})
        except (ClientError, TimeoutError, LookupError, TypeError, ValueError, limits.SettingsError):
            return _error(503, "catalog_unverified", tr("Подходящий тариф {service} не подтверждён. Запрос не отправлен.", service=service))

    if listing is not None:
        app.router.add_get("/llm/v1/models", models)
        app.router.add_get(r"/llm/task/{task:[a-z][a-z0-9_]{0,63}}/v1/models", models)
    if main_model is not None:
        async def paid_route(model):
            try:
                return await current_route(model) if receipts_ready else None
            except openrouter_route.Refused:
                raise
            except (ClientError, TimeoutError, LookupError, TypeError, ValueError, limits.SettingsError):
                return None

        async def health(request):
            # The gateway needs the local listener even when paid completions are blocked.
            model, answer = request.query.get("model") or main_model(), {"ready": True}
            try:
                answer["paid_ready"] = await paid_route(model) is not None
            except openrouter_route.Refused as exc:
                answer.update(paid_ready=False, refusal=_refusal(exc, service))
            if account_key is not None and not device_sign_in.SignIn("nous").signed_in:
                answer.update(paid_ready=False, refusal=signed_out)
            if model in least:
                answer["least"] = str(least[model])
            return web.json_response(answer)

        async def strong_ready():
            """Whether the owner's strong model can be bought now; None when none is chosen."""
            try:
                chosen = strong.settings()
                return None if chosen is None else await strong_route(chosen.model) is not None
            except (ClientError, TimeoutError, LookupError, TypeError, ValueError, limits.SettingsError):
                return False  # Refused is a ValueError too

        async def paid_health(_request):
            try:
                route = await paid_route(main_model())
            except openrouter_route.Refused:
                route = None
            payload = {"ready": route is not None}
            if route is not None:
                payload.update(model=route.model, endpoint=route.tag)
            if current_picture_route is not None:
                payload["pictures"] = current_picture_route() is not None
            if strong_route is not None and (ready := await strong_ready()) is not None:
                payload["strong"] = ready
            return web.json_response(payload, status=200 if route is not None else 503)

        app.router.add_get("/health", health)
        app.router.add_get("/health/paid", paid_health)
    return app


async def serve(app, port, ready=None):
    runner = web.AppRunner(app, access_log=None, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
        if ready is not None:
            Path(ready).write_text(str(runner.addresses[0][1]))
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


async def fetch_catalog(client, base, path):
    async with client.get(base + path, allow_redirects=False) as response:
        if response.status != 200:
            raise ClientError(f"HTTP {response.status}")
        return (await response.json())["data"]


async def picture_terms(fetch, prices):
    """The picture route may be missing on its own; text goes on without it."""
    try:
        endpoints = (await fetch(f"/models/{picture_route.MODEL}/endpoints"))["endpoints"]
        route = picture_route.select(endpoints, prices.models.values(), prices.private)
    except (ClientError, TimeoutError, LookupError, TypeError, ValueError):
        route = None
    if route is None:
        log.warning("Picture route is closed: its published terms do not fit the audited contract")
    return route


def configured_model():
    from hermes_cli.config import load_config_readonly

    model = load_config_readonly().get("model")
    return model.get("default") if isinstance(model, dict) else model


async def fetch_receipt(client, generation):
    async with client.get(OPENROUTER + "/generation", params={"id": generation}, allow_redirects=False) as response:
        if response.status == 404:
            return adapter_receipts.MISSING
        if response.status != 200:
            return None
        return adapter_receipts.amount(json.loads(await response.text(), parse_float=Decimal), generation)


def local_upstream(url):
    """Only a rehearsal on this computer may stand in for OpenRouter: the key goes there."""
    parts = urlsplit(url)
    if parts.scheme != "http" or parts.hostname != "127.0.0.1" or parts.username or parts.query or parts.fragment:
        raise argparse.ArgumentTypeError("Only a local rehearsal address is accepted")
    return url.rstrip("/")


def _secret(name):
    """systemd hands it over in a folder of its own; a Mac and Windows have only the owner's private one."""
    if folder := os.environ.get("CREDENTIALS_DIRECTORY"):
        return (Path(folder) / name).read_text().strip()
    from .profile import home

    return (home() / ".secrets" / name.replace("adapter-key", "adapter.key")).read_text().strip()


async def live_plan(port, upstream):
    from . import chatgpt, plan_adapter
    from .profile import home

    credential = _secret("adapter-key")
    if not credential:
        raise SystemExit("The adapter needs its local credential")
    account = chatgpt.Account(home() / ".secrets/chatgpt.json", *([upstream, upstream + "/openai/v1"] if upstream else []))
    await serve(plan_adapter.build_app(account, credential, port, configured_model), port)


async def _serve_catalog(prices, refresh, build, port):
    """Prices are asked again every two minutes; five minutes without an answer close paid requests."""
    valid_until = 0.0

    async def keep_fresh():
        nonlocal valid_until
        while True:
            try:
                await refresh()
                valid_until = time.monotonic() + 300
            except (ClientError, TimeoutError, ValueError, ArithmeticError, LookupError, TypeError, AttributeError) as exc:
                log.warning("Paid catalog check failed: %s", type(exc).__name__)
            await asyncio.sleep(120)

    def fresh():
        return time.monotonic() < valid_until

    async def current_route(model):
        return await prices.route(model) if fresh() else None

    async def strong_route(model):
        return await prices.strong(model) if fresh() else None

    async def listing():
        if not fresh():
            raise LookupError("prices are not verified yet")
        return await prices.listing()

    catalog = asyncio.create_task(keep_fresh())
    try:
        await serve(build(current_route, listing, fresh, strong_route), port)
    finally:
        catalog.cancel()
        await asyncio.gather(catalog, return_exceptions=True)


async def live_nous(port, upstream):
    credential = _secret("adapter-key")
    if not credential:
        raise SystemExit("The adapter needs its local credential")
    base = nous_route.rehearse(upstream) if upstream else nous_route.BASE

    async def fetch(path):
        async with ClientSession(timeout=ClientTimeout(total=15), trust_env=False) as client:
            return await fetch_catalog(client, base, path)

    prices = nous_route.Catalog(fetch, limits.settings)

    def build(current_route, listing, _fresh, _strong_route):
        app = build_app(base + "/chat/completions", credential, current_route, contract=openrouter_route.NOUS, listing=listing,
                        main_model=configured_model, service="Nous Portal", account_key=device_sign_in.nous_key,
                        signed_out=device_sign_in.refusal("nous", port))
        app.add_routes(device_sign_in.routes("nous"))
        return app

    await _serve_catalog(prices, prices.refresh, build, port)


async def live(port):
    credential, upstream_key = _secret("adapter-key"), _secret("openrouter.key")
    if not credential or not upstream_key or credential == upstream_key:
        raise SystemExit("The adapter needs separate local and upstream credentials")
    drawing = None

    async def fetch(path):
        async with ClientSession(timeout=ClientTimeout(total=15), trust_env=False,
                                 headers={"Authorization": f"Bearer {upstream_key}"}) as client:
            return await fetch_catalog(client, OPENROUTER, path)

    prices = openrouter_route.Catalog(fetch, limits.settings)

    async def refresh():
        nonlocal drawing
        await prices.refresh()
        drawing = await picture_terms(fetch, prices)

    async def receipt(generation):
        async with ClientSession(timeout=ClientTimeout(total=15), trust_env=False,
                                 headers={"Authorization": f"Bearer {upstream_key}"}) as client:
            return await fetch_receipt(client, generation)

    def build(current_route, listing, fresh, strong_route):
        return build_app(OPENROUTER + "/chat/completions", credential, current_route, upstream_key=upstream_key,
                         listing=listing, main_model=configured_model, receipt_lookup=receipt, strong_route=strong_route,
                         current_picture_route=lambda: drawing if fresh() else None)

    await _serve_catalog(prices, refresh, build, port)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--access", choices=("openrouter", "chatgpt", "nous", *DIRECT), default="openrouter")
    parser.add_argument("--upstream", type=local_upstream, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.port in (8765, 8766) or not 1 <= args.port <= 65535:
        parser.error("Invalid adapter port")
    if args.access == "chatgpt":
        asyncio.run(live_plan(args.port, args.upstream))
    elif args.access == "nous":
        asyncio.run(live_nous(args.port, args.upstream))
    elif args.access in DIRECT:
        asyncio.run(serve(device_sign_in.door(args.access, args.port), args.port))
    else:
        OPENROUTER = args.upstream or OPENROUTER
        asyncio.run(live(args.port))
