"""The setup page: a small server for one owner, on this computer only, behind a one-time key.

The owner answers one plain question at a time: where to talk, what Aegia thinks with, what to bring along.
"""

import asyncio
import base64
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import importlib.resources
import importlib.util
import io
import json
import logging
from pathlib import Path
import re
import secrets
import time
import traceback
from types import SimpleNamespace
from urllib.parse import urlencode
import zoneinfo
from zoneinfo import ZoneInfo

from aiohttp import ClientError, ClientSession, ClientTimeout, web

from ..core import chatgpt, device_sign_in, direct_plans, nous_route, openrouter_route
from ..core.channels import CHAT
from ..core.plans import PLANS
from . import home as homes, move, services, words

log = logging.getLogger(__name__)
HERE = Path(__file__).parent
COOKIE = "aegia_setup"
TOKEN = re.compile(r"\d{5,20}:[A-Za-z0-9_-]{30,}")
SIGN_IN = "https://openrouter.ai/auth"
SELLERS = {"openrouter": "OpenRouter", "nous": "Nous Portal"}
GROK = re.compile(r"grok-\d+(?:\.\d+)*")
# One errand of an agent, measured on 107 real calls: new tokens, tokens read again from cache, answer tokens.
ERRAND = (16_000, 180_000, 3_300)
# The guard holds the most a request may cost. A usual request is this many bytes long.
REQUEST = 120_000
CHEAP, MIDDLE = Decimal("0.01"), Decimal("0.10")
# With a free model nothing paid may slip through: no paid request fits under a cent.
NOTHING = Decimal("0.01")
LINGER = 900  # how long an open last page keeps the installer waiting
STEPS = ("home", "move", "services", "hello")


class Trouble(Exception):
    """args: a key in words.yaml, then its values."""

    def __init__(self, key, **values):
        super().__init__(key)
        self.key, self.values = key, values


def errand(rates):
    return sum(count * rate for count, rate in zip(ERRAND, rates)) / openrouter_route.MILLION


def _listed(pricing):
    """Prices of a catalog row, dollars per million tokens."""
    prompt, cached, answer = (Decimal(str(pricing.get(key) or pricing.get("prompt") or 0)) * openrouter_route.MILLION
                              for key in ("prompt", "input_cache_read", "completion"))
    return prompt, cached, answer


def _score(row):
    index = ((row.get("benchmarks") or {}).get("artificial_analysis") or {}).get("intelligence_index")
    return index if isinstance(index, (int, float)) and not isinstance(index, bool) else None


def picks(rows):
    """The smartest model within each price step, by the catalog's own rating. No model names are built in."""
    rated = [row for row in rows if row["score"] is not None and not row["leaving"] and ":" not in row["id"]]
    chosen = []
    # A free offer has no rating of its own. It is the same model as a paid one, which tells how good it is.
    twins = {row["id"] + ":free": row for row in rows}
    free = [row for row in rows if row["id"] in twins and not row["leaving"]]
    if free:
        chosen.append({**max(free, key=lambda row: (twins[row["id"]]["score"] or 0, twins[row["id"]]["cost"])), "pick": "free"})
    for name, most in (("cheap", CHEAP), ("middle", MIDDLE), ("strong", None)):
        fits = [row for row in rated if most is None or row["cost"] <= most]
        if fits:
            best = max(fits, key=lambda row: (row["score"], -row["cost"]))
            if best["id"] not in [item["id"] for item in chosen]:
                chosen.append({**best, "pick": name})
    return chosen


def qr(link):
    import qrcode
    from qrcode.image.svg import SvgPathImage

    out = io.BytesIO()
    qrcode.make(link, image_factory=SvgPathImage, border=2).save(out)
    return out.getvalue().decode()


class Setup:
    installed = False

    def __init__(self, home, hermes, *, telegram=homes.TELEGRAM, openrouter=homes.OPENROUTER, sign_in=SIGN_IN,
                 managed=None, openai="", nous="", direct="", start=services.start, linger=services.keep_after_logout):
        self.home, self.hermes, self.telegram, self.openrouter = home, hermes, telegram, openrouter
        self.sign_in, self.managed, self.start, self.linger = sign_in, managed, start, linger
        self.key = secrets.token_urlsafe(24)
        self.port = None
        self.token, self.bot, self.link, self.owner, self.first_name = None, None, None, None, ""
        self.api_key, self.account, self._catalogs = None, None, {}
        self.openai = openai
        self.plan = chatgpt.Account(home / ".secrets/chatgpt.json", *([openai, openai + "/openai/v1"] if openai else []))
        self.plan_models = None
        self.nous, self.nous_base = nous, nous_route.rehearse(nous) if nous else nous_route.BASE
        self.devices = {name: device_sign_in.SignIn(name) for name in device_sign_in.SERVICES}
        self.direct, self.keys, self.offered, self.nous_empty = direct, {}, {}, None
        self.chat = self.telegram_on = False
        self.trouble = {}
        self.sources = []
        self.steps, self.done, self.failed, self.brought, self.missed, self.lingers = {}, False, None, {}, [], True
        self.seen = time.monotonic()
        self._waiting = self._work = self._oauth = self._ended = None

    # --- Telegram

    async def _bot(self, method, token=None, **values):
        try:
            async with ClientSession(timeout=ClientTimeout(total=40), trust_env=True) as client:
                async with client.post(f"{self.telegram}/bot{token or self.token}/{method}", json=values) as response:
                    answer = await response.json()
        except (ClientError, TimeoutError, ValueError):
            # The address holds the token, so nothing of the error may be shown or logged.
            raise Trouble("telegram_unreachable") from None
        if not isinstance(answer, dict) or answer.get("ok") is not True:
            code = answer.get("error_code") if isinstance(answer, dict) else None
            raise Trouble({401: "token_refused", 404: "token_refused", 409: "bot_busy"}.get(code, "telegram_unreachable"))
        return answer["result"]

    async def set_bot(self, token):
        token = token.strip() if isinstance(token, str) else ""
        if not TOKEN.fullmatch(token):
            raise Trouble("token_shape")
        me = await self._bot("getMe", token)
        if (await self._bot("getWebhookInfo", token)).get("url"):
            raise Trouble("bot_busy")
        self._forget_bot()
        self.token, self.bot = token, me["username"]
        code = secrets.token_urlsafe(12)
        self.link = f"https://t.me/{self.bot}?start={code}"
        self._waiting = asyncio.create_task(self._meet(code))

    def _forget_bot(self):
        if self._waiting is not None:
            self._waiting.cancel()
        self.token = self.bot = self.link = self.owner = self._waiting = None
        self.first_name = ""
        self.trouble.pop("bot", None)

    async def _meet(self, code):
        """Whoever presses Start behind our one-time link is the owner. Nobody has to look up a number."""
        offset = 0
        while True:
            try:
                for update in await self._bot("getUpdates", offset=offset, timeout=25, allowed_updates=["message"]):
                    offset = update["update_id"] + 1
                    message = update.get("message") or {}
                    person = message.get("from") or {}
                    if ((message.get("chat") or {}).get("type") == "private" and not person.get("is_bot")
                            and hmac.compare_digest(str(message.get("text") or "").encode(), f"/start {code}".encode())):
                        self.owner, self.first_name = person["id"], str(person.get("first_name") or "")
                        # The gateway must not see this message again.
                        await self._bot("getUpdates", offset=offset, timeout=0)
                        return
                self.trouble.pop("bot", None)
            except Trouble as exc:
                self.trouble["bot"] = exc
                await asyncio.sleep(3)

    async def new_bot(self):
        """Hermes' own onboarding service makes a bot from one tap; the token passes through that service once."""
        from hermes_cli import telegram_managed_bot as managed

        pairing = await asyncio.to_thread(managed.create_pairing, self.managed, "Aegia")
        if pairing is None:
            raise Trouble("managed_unreachable")
        self._forget_bot()
        self._waiting = asyncio.create_task(self._made(managed, pairing))
        return {"link": pairing.deep_link, "qr": qr(pairing.qr_payload)}

    async def _made(self, managed, pairing):
        import httpx

        result, deadline = None, time.monotonic() + managed.DEFAULT_POLL_TIMEOUT
        while result is None:
            if time.monotonic() > deadline:
                self.trouble["bot"] = Trouble("managed_late")
                return
            await asyncio.sleep(managed.POLL_INTERVAL)
            try:
                result = await asyncio.to_thread(managed.poll_pairing_result_once, self.managed, pairing)
            except (httpx.HTTPError, ValueError):
                pass
        self._waiting = None
        try:
            # The owner still presses Start: a bot may not write first.
            await self.set_bot(result.token)
        except Trouble as exc:
            self.trouble["bot"] = exc

    # --- ChatGPT

    async def chatgpt_back(self, query):
        self.plan_models = None
        try:
            await self.plan.back(query)
        except chatgpt.NotSignedIn as exc:
            raise Trouble("chatgpt_" + exc.args[0]) from None

    async def chatgpt_models(self):
        if self.plan_models is None:
            try:
                rows = await self.plan.models()
            except chatgpt.SignedOut:
                raise Trouble("chatgpt_failed") from None
            except (ClientError, TimeoutError, ValueError, LookupError, TypeError):
                raise Trouble("chatgpt_unreachable") from None
            if not rows:
                raise Trouble("chatgpt_no_plan")
            self.plan_models = rows
        return self.plan_models

    # --- Other plans

    async def device_link(self, service):
        if service not in self.devices:
            raise Trouble("sign_in_failed")
        self.offered.pop(service, None)
        self.nous_empty = None
        try:
            return await self.devices[service].link()
        except device_sign_in.SignedOut:
            raise Trouble("device_failed", service=self.devices[service].name) from None

    async def _grok(self):
        from hermes_cli.models import provider_model_ids

        # The list holds special ones too: for several agents at once, for writing code only, without thinking.
        names = [name for name in await asyncio.to_thread(provider_model_ids, "xai-oauth") if GROK.fullmatch(name)]
        names.sort(key=lambda name: [int(part) for part in name[5:].split(".")], reverse=True)
        try:
            admitted = await device_sign_in.grok_admits(names[0])
        except Exception as exc:  # Hermes raises its own errors here, and none of them says more to the owner
            log.warning("Grok was not reached: %s", type(exc).__name__)
            raise direct_plans.Refused("unreachable") from None
        if not admitted:
            raise Trouble("grok_refused")
        return names, []

    async def use_plan_key(self, service, key):
        """A key is kept only after the service has answered to it."""
        key = key.strip() if isinstance(key, str) else ""
        if service not in direct_plans.KEYS or not re.fullmatch(r"[\x21-\x7e]{16,300}", key):
            raise Trouble("plan_key_shape", service=PLANS[service].name)
        self.keys.pop(service, None)
        await self._offer(service, direct_plans.with_key(service, key, self.direct or None))
        self.keys[service] = key

    async def _offer(self, service, asked):
        try:
            names, more = await asked
        except direct_plans.Refused as exc:
            raise Trouble({"key": "plan_key_refused", "no_plan": "plan_missing" if PLANS[service].fixed else "balance_empty"}.get(exc.args[0], "plan_unreachable"),
                          service=PLANS[service].name) from None
        self.offered[service] = [{"id": name, "name": direct_plans.shown(name), "about": "", "more": name in more} for name in (*names, *more)]

    async def offers(self, service):
        if service == "chatgpt":
            return await self.chatgpt_models()
        if service in self.devices and not self.devices[service].signed_in:
            raise Trouble("device_failed", service=self.devices[service].name)
        if service not in self.offered:
            if service in direct_plans.KEYS and service not in self.keys:
                raise Trouble("plan_key_shape", service=PLANS[service].name)
            await self._offer(service, direct_plans.with_key(service, self.keys[service], self.direct or None) if service in self.keys
                              else self._grok() if service == "grok" else direct_plans.minimax())
        return self.offered[service]

    async def _public(self, address):
        try:
            async with ClientSession(timeout=ClientTimeout(total=30), trust_env=True) as client:
                async with client.get(address, allow_redirects=False) as response:
                    if response.status != 200:
                        raise Trouble("nous_unreachable")
                    return (await response.json())["data"]
        except (ClientError, TimeoutError, ValueError, LookupError):
            raise Trouble("nous_unreachable") from None

    async def _nous_prices(self, path):
        return await self._public(self.nous_base + path)

    async def _nous_account(self):
        if self.nous_empty is None:
            from hermes_cli.nous_account import get_nous_portal_account_info

            self.nous_empty = (await asyncio.to_thread(get_nous_portal_account_info)).paid_service_access is False

    async def _scores(self):
        """The Portal sells the same models under the same names and does not rate them. OpenRouter's open list does."""
        try:
            return {row["id"]: _score(row) for row in await self._public(self.openrouter + "/models")}
        except (Trouble, LookupError, TypeError, AttributeError):
            return {}

    # --- OpenRouter

    async def _router(self, path, key=None):
        try:
            async with ClientSession(timeout=ClientTimeout(total=20), trust_env=True,
                                     headers={"Authorization": f"Bearer {key or self.api_key}"}) as client:
                async with client.get(self.openrouter + path, allow_redirects=False) as response:
                    if response.status in (401, 403):
                        raise Trouble("key_refused")
                    if response.status != 200:
                        raise Trouble("router_unreachable")
                    return (await response.json())["data"]
        except (ClientError, TimeoutError, ValueError, LookupError):
            raise Trouble("router_unreachable") from None

    async def set_key(self, key):
        key = key.strip() if isinstance(key, str) else ""
        if not re.fullmatch(r"[\x21-\x7e]{16,300}", key):
            raise Trouble("key_shape")
        about = await self._router("/key", key)
        self.api_key = key
        self._catalogs = {name: value for name, value in self._catalogs.items() if name[0] != "openrouter"}
        self.account = {"empty": about.get("is_free_tier") is True or about.get("limit_remaining") == 0}

    def sign_in_link(self):
        verifier, path = secrets.token_urlsafe(48), secrets.token_urlsafe(16)
        self._oauth = path, verifier
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return self.sign_in + "?" + urlencode({"callback_url": f"http://127.0.0.1:{self.port}/openrouter/{path}",
                                              "code_challenge": challenge, "code_challenge_method": "S256"})

    async def signed_in(self, path, code):
        expected, self._oauth = self._oauth, None
        if not expected or not code or not hmac.compare_digest(path, expected[0]):
            raise Trouble("sign_in_failed")
        try:
            async with ClientSession(timeout=ClientTimeout(total=20), trust_env=True) as client:
                async with client.post(self.openrouter + "/auth/keys", json={
                        "code": code, "code_verifier": expected[1], "code_challenge_method": "S256"}) as response:
                    key = (await response.json()).get("key") if response.status == 200 else None
        except (ClientError, TimeoutError, ValueError, AttributeError):
            key = None
        if not key:
            raise Trouble("sign_in_failed")
        await self.set_key(key)

    async def _catalog(self, zdr, access="openrouter"):
        nous = access == "nous"
        if nous and not self.devices["nous"].signed_in or not nous and self.api_key is None:
            raise Trouble("key_first")
        if (access, zdr) not in self._catalogs:
            terms = SimpleNamespace(models=None, max_price=None, zdr=zdr)
            catalog = (nous_route.Catalog(self._nous_prices, lambda: terms) if nous
                       else openrouter_route.Catalog(self._router, lambda: terms))
            try:
                await catalog.refresh()
            except (LookupError, TypeError, AttributeError):
                raise Trouble("nous_unreachable" if nous else "router_unreachable") from None
            self._catalogs[access, zdr] = catalog
        return self._catalogs[access, zdr]

    async def models(self, zdr, access="openrouter"):
        catalog, rows, scores = await self._catalog(zdr, access), [], {}
        if access == "nous":
            await self._nous_account()
            scores = await self._scores()
        for row in await catalog.listing():
            try:
                rates = (await catalog.route(row["id"])).rates if zdr or access == "nous" else _listed(row["pricing"])
                rows.append({"id": row["id"], "name": str(row.get("name") or row["id"]), "cost": errand(rates),
                             "score": scores.get(row["id"], _score(row)), "leaving": bool(row.get("expiration_date")),
                             "sees": "image" in ((row.get("architecture") or {}).get("input_modalities") or ())})
            except (openrouter_route.Refused, InvalidOperation, LookupError, TypeError, AttributeError):
                continue
        rows.sort(key=lambda row: (row["cost"], row["id"]))
        if not rows:
            raise Trouble("no_models")
        chosen = picks(rows)
        while access == "openrouter" and not zdr and chosen and chosen[0]["pick"] == "free":
            # The open list also names free offers that nobody serves at the moment.
            try:
                await catalog.route(chosen[0]["id"])
                break
            except (openrouter_route.Refused, LookupError, TypeError):
                rows = [row for row in rows if row["id"] != chosen[0]["id"]]
                chosen = picks(rows)
        return {"picks": chosen, "models": rows}

    async def terms(self, model, zdr, access="openrouter"):
        """What this model costs and the smallest ceiling it can work under."""
        try:
            route = await (await self._catalog(zdr, access)).route(model)
        except (openrouter_route.Refused, LookupError, TypeError):
            raise Trouble("model_refused") from None
        floor = route.bound(REQUEST, route.output).quantize(Decimal("0.01"), "ROUND_UP")
        return {"cost": errand(route.rates), "floor": max(floor, Decimal("0.01"))}

    async def awake(self, model, zdr):
        """A free model is shared by everybody and may refuse for a long time. One word tells before anything is installed."""
        asked = {"model": model, "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 16,
                 "provider": {"data_collection": "deny", **({"zdr": True} if zdr else {})}}
        for pause in (2, 0):
            try:
                async with ClientSession(timeout=ClientTimeout(total=20), trust_env=True) as client:
                    async with client.post(self.openrouter + "/chat/completions", json=asked, allow_redirects=False,
                                           headers={"Authorization": f"Bearer {self.api_key}"}) as response:
                        if response.status == 200 and "error" not in await response.json():
                            return
            except (ClientError, TimeoutError, ValueError, TypeError):
                pass
            await asyncio.sleep(pause)
        raise Trouble("free_busy")

    # --- Finish

    async def finish(self, wish):
        if self._work is not None and not self._work.done() or self.done:
            return
        chat, telegram = wish.get("chat") is True, wish.get("telegram") is True
        if not chat and not telegram:
            raise Trouble("where_first")
        if telegram and self.owner is None:
            raise Trouble("bot_first")
        brain = await self._brain(wish)
        language = wish.get("language") if wish.get("language") in dict(words.languages()) else "en"
        zone = wish.get("timezone")
        try:
            ZoneInfo(zone)
        except (ValueError, TypeError, OSError, LookupError):
            zone = "UTC"
        source = next((item for item in self.sources if item.name == wish.get("source")), None)
        kinds = [kind for kind in wish.get("move") or () if kind in ("memory", "manners", "skills", "jobs")]
        choice = homes.Choice(
            **brain, chat=chat, language=language, timezone=zone,
            **({"token": self.token, "owner": self.owner} if telegram else {}))
        self.chat, self.telegram_on = chat, telegram
        self.failed, self.steps = None, {name: "wait" for name in STEPS if name != "move" or source and kinds}
        self._work = asyncio.create_task(self._install(choice, source, kinds))

    async def _brain(self, wish):
        """What she thinks with, checked against the service itself."""
        access = wish.get("access") if wish.get("access") in homes.ACCESS else "openrouter"
        zdr, model, amount = _private(wish), wish.get("model"), None
        if not isinstance(model, str):
            raise Trouble("model_first")
        if access not in homes.PRICED:
            row = next((row for row in await self.offers(access) if row["id"] == model), None)
            if row is None:
                raise Trouble("model_first")
            if row.get("more") and not await direct_plans.answers(access, self.keys[access], model, self.direct or None):
                raise Trouble("model_silent", model=model)
        else:
            terms = await self.terms(model, zdr, access)
            amount = NOTHING if terms["cost"] == 0 else self._sum(wish.get("per_day"), terms["floor"])
        return {"model": model, "access": access, "key": self.api_key if access == "openrouter" else self.keys.get(access), "per_day": amount, "zdr": zdr}

    @staticmethod
    def _sum(said, floor):
        try:
            amount = Decimal(str(said or "").strip().replace(",", "."))
            if not amount.is_finite() or amount <= 0 or amount >= 100_000:
                raise InvalidOperation
        except InvalidOperation:
            raise Trouble("ceiling_shape") from None
        if amount < floor:
            raise Trouble("ceiling_low", floor=f"{floor:f}")
        return amount

    async def _install(self, choice, source, kinds):
        async def end():
            homes.finished(self.home)
            self.done = True

        await self._go({step: lambda work=getattr(self, "_do_" + step): work(choice, source, kinds) for step in self.steps}, end)

    async def _go(self, works, end):
        """One step after another, each shown on the page. ``end`` is a part of the last one."""
        step = next(iter(works))
        try:
            for step, work in works.items():
                self.steps[step] = "now"
                await work()
                self.steps[step] = "done"
            await end()
        except Exception as exc:
            # Where, but not the words of the failure: they may carry a key.
            places = " < ".join(f"{Path(frame.filename).name}:{frame.lineno}" for frame in reversed(traceback.extract_tb(exc.__traceback__)[-6:]))
            log.warning("Setup stopped at %s: %s, %s", step, type(exc).__name__, places)
            self.steps[step] = "failed"
            unit, file = (*exc.args, "", "")[:2] if isinstance(exc, services.NotStarted) else ("", "")
            self.failed = (Trouble("not_started", unit=unit) if unit else Trouble("not_started_file", file=file) if file else exc if isinstance(exc, Trouble)
                           else Trouble("step_failed", what=type(exc).__name__))

    async def _do_home(self, choice, source, kinds):
        door, chat = await asyncio.to_thread(homes.free_ports, 2)
        self._place = homes.Place(self.home, door, chat, self.telegram, self.openrouter, self.openai, self.nous, self.direct)
        await asyncio.to_thread(homes.write, choice, self._place)

    async def _do_move(self, choice, source, kinds):
        self.brought, self.missed = await asyncio.to_thread(move.bring, source, self.home, kinds,
                                                              "telegram" if choice.token else CHAT)

    async def _do_services(self, choice, source, kinds):
        self.lingers = await asyncio.to_thread(self.linger)
        await asyncio.to_thread(self.start, self._place)

    async def _do_hello(self, choice, source, kinds):
        say = words.speaker(choice.language)
        text = say("hello") + "\n\n" + (say("hello_plan" if PLANS[choice.access].fixed else "hello_balance", service=PLANS[choice.access].name) if choice.access in PLANS
                                       else say("hello_free", service=SELLERS[choice.access]) if choice.per_day == NOTHING
                                       else say("hello_paid", amount=f"{choice.per_day.normalize():f}"))
        if choice.access in PLANS and PLANS[choice.access].talk_only:
            text += "\n\n" + say("hello_talk_only", service=PLANS[choice.access].name)
        elif self.brought.get("jobs"):
            text += "\n\n" + say("hello_jobs", count=self.brought["jobs"])
        if choice.chat:
            from ..chat.journal import Journal

            await asyncio.to_thread(lambda: Journal(self.home / "plugin-data/aegia/chat").add(text))
        if choice.token:
            try:
                await self._bot("sendMessage", chat_id=self.owner, text=text)
            except Trouble:
                log.warning("The greeting was not delivered")

    async def look(self):
        """Whatever has to be asked before the page is told how things stand."""

    def over(self):
        """The setup is done and its last page has been read."""
        if not self.done:
            return False
        self._ended = self._ended or time.monotonic()
        return time.monotonic() - self.seen > 20 or time.monotonic() - self._ended > LINGER

    async def chat_link(self):
        if not (self.done and self.chat):
            raise Trouble("chat_unreachable")
        from ..chat import address

        try:
            return await asyncio.to_thread(address, self._place.chat_port, (self.home / ".secrets/chat.key").read_text().strip())
        except (OSError, ValueError, LookupError):
            raise Trouble("chat_unreachable") from None

    # --- What the page sees. Neither the token nor the key ever goes back.

    def view(self, say):
        def told(exc):
            return say("trouble_" + exc.key, **exc.values) if exc else None

        return {
            "bot": self.bot, "link": self.link, "owner": self.owner is not None,
            "name": self.first_name, "bot_trouble": told(self.trouble.get("bot")),
            "key": self.api_key is not None, "account": self.account, "key_trouble": told(self.trouble.get("key")),
            "plan": {"email": self.plan.saved.get("email", "")} if self.plan.signed_in else None,
            "plan_trouble": told(self.trouble.get("plan")), "chat": self.chat, "telegram": self.telegram_on,
            "devices": {name: {"signed": item.signed_in and item.code is None, "code": item.code,  # a new one is waited for
                               "trouble": told(item.trouble and Trouble("device_" + item.trouble, service=item.name))}
                        for name, item in self.devices.items()}, "keys": sorted(self.keys), "talk_only": [name for name, plan in PLANS.items() if plan.talk_only], "nous_empty": self.nous_empty,
            "steps": self.steps, "done": self.done, "failed": told(self.failed), "brought": self.brought,
            "missed": [[kind, name] for kind, name, _ in self.missed], "lingers": self.lingers,
            "sources": [{"name": item.name, "memory": len(item.memory), "manners": bool(item.manners),
                         "skills": sorted(item.skills), "jobs": [move.title(job) for job in item.jobs],
                         "staying": [[kind, name, say("stays_" + reason)] for kind, name, reason in item.staying]}
                        for item in self.sources]}


def country(zone):
    """Where a time zone is, by the table that comes with the zones. Only a first guess for the owner to correct."""
    tables = [Path(folder, "zone.tab") for folder in zoneinfo.TZPATH]
    if importlib.util.find_spec("tzdata"):  # Windows has no table of its own
        tables.append(importlib.resources.files("tzdata") / "zoneinfo" / "zone.tab")
    for table in tables:
        if table.is_file():
            rows = (line.split("\t") for line in table.read_text(encoding="utf-8").splitlines() if not line.startswith("#"))
            return next((row[0] for row in rows if row[2:3] == [zone]), None)
    return None


def _seller(wish):
    return "nous" if wish.get("access") == "nous" else "openrouter"


def _private(wish):
    """The Portal does not say which of its models keep nothing, so nothing is promised there."""
    return _seller(wish) != "nous" and wish.get("private") is not False


def _money(value):
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(type(value).__name__)


def build_app(setup):
    page = (HERE / "page.html").read_text(encoding="utf-8")

    def answer(value, status=200):
        return web.json_response(value, status=status, dumps=lambda item: json.dumps(item, default=_money))

    def speak(request):
        return words.speaker(request.query.get("lang") or words.preferred(request.headers.get("Accept-Language")))

    @web.middleware
    async def guard(request, handler):
        # The exact host stops a foreign site from reaching this page through its own name.
        if request.host != f"127.0.0.1:{setup.port}":
            raise web.HTTPForbidden(text="")
        entry = request.path == "/" and hmac.compare_digest(request.query.get("k", "").encode(), setup.key.encode())
        known = hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), setup.key.encode())
        if not (entry or known):
            raise web.HTTPForbidden(text=words.speaker(words.preferred(request.headers.get("Accept-Language")))("open_from_terminal"))
        if request.method != "GET" and (request.headers.get("Origin") != f"http://127.0.0.1:{setup.port}"
                                        or request.content_type != "application/json"):
            raise web.HTTPForbidden(text="")
        setup.seen = time.monotonic()
        if entry:
            redirect = web.HTTPSeeOther("/")
            redirect.set_cookie(COOKIE, setup.key, httponly=True, samesite="Lax", path="/")
            raise redirect
        try:
            response = await handler(request)
        except Trouble as exc:
            response = answer({"trouble": speak(request)("trouble_" + exc.key, **exc.values)}, status=400)
        response.headers.update({
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                       "connect-src 'self'; img-src 'self' data:; form-action 'none'; base-uri 'none'"})
        return response

    async def body(request):
        try:
            value = await request.json()
        except ValueError:
            value = None
        return value if isinstance(value, dict) else {}

    async def index(request):
        return web.Response(text=page, content_type="text/html")

    async def script(request):
        return web.Response(text=(HERE / "page.js").read_text(encoding="utf-8"), content_type="text/javascript")

    async def sign(request):
        return web.FileResponse(HERE / f"sign-{request.match_info['tone']}.png")

    async def said(request):
        lang = request.query.get("lang") or words.preferred(request.headers.get("Accept-Language"))
        return answer({"lang": lang, "written": words.written(), "languages": words.languages(), "words": words.page(lang),
                       "errand": list(ERRAND), "country": country(request.query.get("zone"))})

    async def state(request):
        await setup.look()
        return answer(setup.view(speak(request)))

    async def bot(request):
        await setup.set_bot((await body(request)).get("token"))
        return answer({})

    async def bot_code(request):
        return answer({"qr": qr(setup.link) if setup.link else None})

    async def forget(request):
        setup._forget_bot()
        return answer({})

    async def new_bot(request):
        return answer(await setup.new_bot())

    async def key(request):
        setup.trouble.pop("key", None)
        await setup.set_key((await body(request)).get("key"))
        return answer({})

    async def leave(request):
        raise web.HTTPSeeOther(setup.sign_in_link())

    async def back(request):
        try:
            await setup.signed_in(request.match_info["path"], request.query.get("code"))
            setup.trouble.pop("key", None)
        except Trouble as exc:
            setup.trouble["key"] = exc
        raise web.HTTPSeeOther("/")

    async def plan_leave(request):
        setup.trouble.pop("plan", None)
        raise web.HTTPSeeOther(setup.plan.link(setup.port))

    async def plan_back(request):
        try:
            await setup.chatgpt_back(request.query)
            setup.trouble.pop("plan", None)
        except Trouble as exc:
            setup.trouble["plan"] = exc
        raise web.HTTPSeeOther("/")

    async def device(request):
        try:
            address = await setup.device_link(request.match_info["service"])
        except Trouble as exc:
            return web.Response(text=speak(request)("trouble_" + exc.key, **exc.values), status=503)
        raise web.HTTPSeeOther(address)

    async def offered(request):
        return answer({"models": await setup.offers(request.match_info["service"])})

    async def plan_key(request):
        await setup.use_plan_key(request.match_info["service"], (await body(request)).get("key"))
        return answer({})

    async def plan_models(request):
        return answer({"models": await setup.chatgpt_models()})

    async def chat(request):
        try:
            raise web.HTTPSeeOther(await setup.chat_link())
        except Trouble as exc:
            return web.Response(text=speak(request)("trouble_" + exc.key), status=503)

    async def models(request):
        wish = await body(request)
        return answer(await setup.models(_private(wish), _seller(wish)))

    async def model(request):
        wish = await body(request)
        terms = await setup.terms(wish.get("model"), _private(wish), _seller(wish))
        if terms["cost"] == 0 and _seller(wish) == "openrouter":
            await setup.awake(wish["model"], _private(wish))
        return answer(terms)

    async def finish(request):
        await setup.finish(await body(request))
        return answer({})

    async def task(request):
        await setup.task(request.match_info["name"], await body(request))
        return answer({})

    app = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    app.add_routes([web.get("/", index), web.get("/page.js", script), web.get("/sign-{tone:06|09}.png", sign), web.get("/words", said), web.get("/state", state),
                    web.post("/bot", bot), web.get("/bot/code", bot_code), web.post("/bot/new", new_bot),
                    web.post("/bot/forget", forget),
                    web.post("/key", key), web.get("/openrouter", leave), web.get("/openrouter/{path}", back),
                    web.get("/chatgpt", plan_leave), web.get(chatgpt.CALLBACK, plan_back), web.get("/chatgpt/models", plan_models),
                    web.get("/device/{service}", device), web.get("/{service:" + "|".join(("grok", "minimax", *direct_plans.KEYS)) + "}/models", offered),
                    web.post("/key/{service:" + "|".join(direct_plans.KEYS) + "}", plan_key),
                    web.get("/chat", chat), web.post("/models", models), web.post("/model", model), 
                    web.post(r"/task/{name:\w+}", task) if setup.installed else web.post("/finish", finish)])
    return app


async def serve(setup, opened, port=0):
    """Until the setup is done and its last page has been read."""
    setup.sources = [item for item in await asyncio.to_thread(move.sources, setup.hermes) if item]
    runner = web.AppRunner(build_app(setup), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
        setup.port = runner.addresses[0][1]
        opened(f"http://127.0.0.1:{setup.port}/?k={setup.key}")
        while not setup.over():
            await asyncio.sleep(1)
    finally:
        for task in (setup._waiting, setup._work):
            if task is not None and not task.done():
                task.cancel()
        await runner.cleanup()
