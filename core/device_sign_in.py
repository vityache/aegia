"""Grok and Nous Portal by the owner's own account. Hermes signs in, keeps and renews the tokens; this is the owner's side.

The service opens its own page, the owner confirms a short code there, and nothing is pasted anywhere.
"""

import asyncio
from dataclasses import dataclass
import logging
import threading
from types import SimpleNamespace

from aiohttp import web

from .words import tr

log = logging.getLogger(__name__)


class SignedOut(Exception):
    """The owner has to sign in again."""


@dataclass(frozen=True)
class Service:
    name: str
    provider: str  # as Hermes calls it


SERVICES = {"grok": Service("Grok", "xai-oauth"), "nous": Service("Nous Portal", "nous"),
            "minimax": Service("MiniMax", "minimax-oauth")}


def _grok_ask():
    import httpx
    from hermes_cli import auth

    where = auth._xai_oauth_discovery(20.0)
    with httpx.Client(timeout=20.0, headers={"Accept": "application/json"}) as client:
        return {**auth._xai_oauth_request_device_code(client), "where": where}


def _grok_wait(asked):
    import httpx
    from hermes_cli import auth

    with httpx.Client(timeout=20.0, headers={"Accept": "application/json"}) as client:
        given = auth._xai_oauth_poll_device_token(
            client, token_endpoint=asked["where"]["token_endpoint"], device_code=asked["device_code"],
            expires_in=int(asked["expires_in"]), poll_interval=int(asked["interval"]))
    tokens = {name: str(given.get(name) or "").strip() for name in ("access_token", "refresh_token", "id_token")}
    auth._save_xai_oauth_tokens({**tokens, "expires_in": given.get("expires_in"), "token_type": given.get("token_type") or "Bearer"},
                                discovery=asked["where"], set_active=False)
    auth.unsuppress_credential_source("xai-oauth", "device_code")


def _nous():
    from hermes_cli import auth, auth_nous

    portal = auth_nous._nous_portal_env_override() or auth.PROVIDER_REGISTRY["nous"].portal_base_url
    return auth, auth_nous, portal.rstrip("/"), auth.PROVIDER_REGISTRY["nous"].client_id


def _nous_ask():
    auth, inner, portal, client_id = _nous()
    with inner._nous_http_client(15.0, True) as client:
        # Only the right to ask models. Hermes itself also asks for the owner's cloud machines.
        return auth._request_device_code(client=client, portal_base_url=portal, client_id=client_id, scope="inference:invoke")


def _nous_wait(asked):
    from datetime import UTC, datetime

    auth, inner, portal, client_id = _nous()
    with inner._nous_http_client(15.0, True) as client:
        given = auth._poll_for_token(client=client, portal_base_url=portal, client_id=client_id, device_code=asked["device_code"],
                                     expires_in=int(asked["expires_in"]), poll_interval=int(asked["interval"]))
    now = datetime.now(UTC)
    lives = auth._coerce_ttl_seconds(given.get("expires_in", 0))
    auth.persist_nous_credentials(auth.refresh_nous_oauth_from_state({
        "portal_base_url": portal, "client_id": client_id, "scope": given.get("scope") or "inference:invoke",
        "inference_base_url": auth._validate_nous_inference_url_from_network(given.get("inference_base_url")),
        "token_type": given.get("token_type", "Bearer"), "access_token": given["access_token"],
        "refresh_token": given.get("refresh_token"), "obtained_at": now.isoformat(), "expires_in": lives,
        "expires_at": inner._iso_after(now, lives), "grant_obtained_at": now.isoformat(),
        "refresh_expires_at": inner.nous_refresh_expires_at(given, now), "tls": {}}))


def _minimax_ask():
    import httpx
    from hermes_cli import auth, auth_minimax

    known = auth.PROVIDER_REGISTRY["minimax-oauth"]
    verifier, challenge, state = auth_minimax._minimax_pkce_pair()
    with httpx.Client(timeout=15.0, headers={"Accept": "application/json"}, follow_redirects=True) as client:
        asked = auth_minimax._minimax_request_user_code(client, portal_base_url=known.portal_base_url, client_id=known.client_id,
                                                        code_challenge=challenge, state=state)
    return {**asked, "verification_uri_complete": asked["verification_uri"], "verifier": verifier}


def _minimax_wait(asked):
    import httpx
    from hermes_cli import auth, auth_constants, auth_minimax

    known, interval = auth.PROVIDER_REGISTRY["minimax-oauth"], asked.get("interval")
    with httpx.Client(timeout=15.0, headers={"Accept": "application/json"}, follow_redirects=True) as client:
        given = auth_minimax._minimax_poll_token(
            client, portal_base_url=known.portal_base_url, client_id=known.client_id, user_code=str(asked["user_code"]),
            code_verifier=asked["verifier"], expired_in=int(asked["expired_in"]), interval_ms=None if interval is None else int(interval))
    auth_minimax._minimax_save_auth_state({
        "provider": "minimax-oauth", "region": "global", "portal_base_url": known.portal_base_url,
        "inference_base_url": known.inference_base_url, "client_id": known.client_id, "scope": auth_constants.MINIMAX_OAUTH_SCOPE,
        "token_type": given.get("token_type", "Bearer"), "access_token": given["access_token"], "refresh_token": given["refresh_token"],
        "resource_url": given.get("resource_url"), **auth_minimax._minimax_expiry_fields(given["expired_in"])}, set_active=False)


STEPS = {"grok": (_grok_ask, _grok_wait), "nous": (_nous_ask, _nous_wait), "minimax": (_minimax_ask, _minimax_wait)}


class SignIn:
    def __init__(self, service):
        self.service, self.name = service, SERVICES[service].name
        self.code = self.trouble = None  # what the page shows: a code to compare, or "declined", "late", "no_plan", "failed"
        self._asked = None

    @property
    def signed_in(self):
        from hermes_cli.auth import get_provider_auth_state

        state = get_provider_auth_state(SERVICES[self.service].provider) or {}
        return bool((state.get("tokens") or state).get("refresh_token"))

    async def link(self):
        """Ask the service for a code. The owner confirms it at the returned address."""
        self.code = self.trouble = None
        try:
            asked = await asyncio.to_thread(STEPS[self.service][0])
            address, self.code = str(asked["verification_uri_complete"]), str(asked["user_code"])
        except Exception as exc:
            log.warning("%s sign-in did not start: %s", self.name, type(exc).__name__)
            self.trouble = "failed"
            raise SignedOut from None
        self._asked = asked
        # Not a pool's thread: Python would wait for it on exit until the code expires.
        threading.Thread(target=self._wait, args=(asked,), daemon=True).start()
        return address

    def _wait(self, asked):
        trouble = None
        try:
            STEPS[self.service][1](asked)
        except Exception as exc:
            code = getattr(exc, "oauth_error_code", "") or getattr(exc, "code", "")
            trouble = {"access_denied": "declined", "expired_token": "late", "device_code_timeout": "late",
                       "timeout": "late", "authorization_denied": "declined",
                       "subscription_required": "no_plan"}.get(code, "failed")
            log.warning("%s sign-in did not finish: %s", self.name, trouble)
        if asked is self._asked:
            self.code, self.trouble = None, trouble


def refusal(service, port):
    return tr("Вход в {service} закончился. Откройте на компьютере, где работает Эгида: {link}",
              service=SERVICES[service].name, link=f"http://127.0.0.1:{port}/sign-in")


def routes(service):
    """The owner signs in again here, at the local door to the model."""
    sign_in = SignIn(service)

    async def leave(_request):
        try:
            raise web.HTTPSeeOther(await sign_in.link())
        except SignedOut:
            return web.Response(text=tr("Войти не получилось. Откройте ссылку из чата ещё раз."), status=503)

    return [web.get("/sign-in", leave)]


async def nous_key(*, refused=None):
    from hermes_cli.anon_challenge import background_caller
    from hermes_cli.auth import resolve_nous_runtime_credentials

    def ask():
        with background_caller():
            return resolve_nous_runtime_credentials(force_refresh=refused is not None, stale_access_token=refused)

    if not SignIn("nous").signed_in:
        raise SignedOut
    try:
        return (await asyncio.to_thread(ask))["api_key"]
    except Exception as exc:
        if getattr(exc, "relogin_required", False):
            raise SignedOut from None
        log.warning("Nous Portal key was not renewed: %s", type(exc).__name__)
        raise ValueError("nous_key") from None


async def grok_admits(model):
    """One word to the model. Some plans are signed in and still turned away, and the owner should learn it now, not in the chat."""
    from aiohttp import ClientSession, ClientTimeout
    from hermes_cli.auth import resolve_xai_oauth_runtime_credentials, xai_grok_proxy_headers_for

    known = await asyncio.to_thread(resolve_xai_oauth_runtime_credentials)
    base = known["base_url"].rstrip("/")
    async with ClientSession(timeout=ClientTimeout(total=40), trust_env=True) as client:
        async with client.post(base + "/responses", allow_redirects=False, headers={
                **xai_grok_proxy_headers_for(base), "Authorization": f"Bearer {known['api_key']}"}, json={
                "model": model, "input": [{"role": "user", "content": "Hi"}], "store": False, "stream": True}) as answer:
            if answer.status != 200:
                log.warning("Grok answered the first word with HTTP %d", answer.status)
            return answer.status != 403


def door(service, port):
    """Hermes talks to these services by itself. The door only tells whether the sign-in is alive, and renews it.

    With a key there is nothing to renew: the service itself says when the key is no longer good."""
    account = SignIn(service) if service in SERVICES else SimpleNamespace(signed_in=True)

    async def health(_request):
        alive = account.signed_in
        return web.json_response({"ready": True, "paid_ready": alive, **({} if alive else {"refusal": refusal(service, port)})})

    async def paid(_request):
        return web.json_response({"ready": account.signed_in}, status=200 if account.signed_in else 503)

    app = web.Application()
    app.add_routes([web.get("/health", health), web.get("/health/paid", paid), *(routes(service) if service in SERVICES else [])])
    return app
