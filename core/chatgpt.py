"""A ChatGPT plan as Aegia's model: sign-in without keys, renewal, and the only request shape OpenAI accepts.

The protocol is OpenAI's own for programs on the user's computer:
https://developers.openai.com/siwc/token-sharing-open-source
"""

import asyncio
import base64
import copy
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import time
from urllib.parse import urlencode
from uuid import uuid4

from aiohttp import ClientError, ClientSession, ClientTimeout

AUTH = "https://auth.openai.com"
API = "https://api.openai.com/v1"
USAGE = "https://chatgpt.com/settings/usage"
CALLBACK = "/auth/callback"  # OpenAI binds the path to the registration; only the port may change
NEWCOMER = "dynamic_agent_client"
PLAN = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN}"
RENEW_BEFORE = 300
OVER = frozenset({"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                  "refresh_token_invalidated", "refresh_token_reused"})
# https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations
UNSUPPORTED = ("background", "conversation", "max_output_tokens", "max_tool_calls", "metadata", "moderation",
               "multi_agent", "previous_response_id", "prompt", "prompt_cache_retention", "safety_identifier",
               "temperature", "top_logprobs", "top_p", "truncation", "user")
NAMESPACE = "hermes"


class SignedOut(Exception):
    """The owner has to sign in again."""


class NotSignedIn(Exception):
    """args: "declined", "no_plan", "other_account" or "failed"."""


def prepare(body):
    """The same request, as a ChatGPT plan takes it."""
    sent = {key: copy.deepcopy(value) for key, value in body.items() if key not in UNSUPPORTED}
    sent.update(store=False, stream=True)
    if isinstance(sent.get("input"), str):
        sent["input"] = [{"role": "user", "content": sent["input"]}]
    if not isinstance(sent.get("input"), list) or not all(isinstance(item, dict) for item in sent["input"]):
        raise ValueError("input")
    for item in sent["input"]:
        if item.get("role") == "system":
            item["role"] = "developer"
        # Hermes remembers a call by the tool's own name; the namespace exists only on the wire.
        if item.get("type") in ("function_call", "custom_tool_call"):
            item.setdefault("namespace", NAMESPACE)
    tools = sent.pop("tools", None) or []
    own = [tool for tool in tools if tool.get("type") in ("function", "custom")]
    rest = [tool for tool in tools if tool.get("type") in ("namespace", "web_search")]
    if own:
        rest.append({"type": "namespace", "name": NAMESPACE, "description": "Tools of this assistant.", "tools": own})
    if rest:
        sent["tools"] = rest
    else:
        sent.pop("tool_choice", None)
        sent.pop("parallel_tool_calls", None)
    choice = sent.get("tool_choice")
    if isinstance(choice, dict) and choice.get("type") in ("function", "custom"):
        choice.setdefault("namespace", NAMESPACE)
    return sent


def _code(answer):
    error = answer.get("error") if isinstance(answer, dict) else None
    return error.get("code") if isinstance(error, dict) else error


class Account:
    """One signed-in ChatGPT account in one private file."""

    def __init__(self, path, auth=AUTH, api=API):
        self.path, self.auth, self.api = Path(path), auth, api
        self.saved = self._read()
        self._going = None
        self._renewing = asyncio.Lock()

    def _read(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    @property
    def signed_in(self):
        return bool(self.saved.get("refresh_token"))

    def _save(self, **changes):
        saved = {**self.saved, **changes}
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fresh = self.path.with_name(self.path.name + ".new")
        fresh.unlink(missing_ok=True)
        with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
            json.dump(saved, out)
            out.flush()
            os.fsync(out.fileno())  # a lost refresh token means signing in again
        os.replace(fresh, self.path)
        self.saved = saved

    # --- Sign-in

    def link(self, port):
        """Where the owner's browser goes. OpenAI sends it back to CALLBACK on this computer."""
        if "host" not in self.saved:
            self._save(host=f"urn:uuid:{uuid4()}")
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        client, back = self.saved.get("client_id"), f"http://127.0.0.1:{port}{CALLBACK}"
        self._going = state, nonce, verifier, client, back
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return f"{self.auth}/api/accounts/authorize?" + urlencode({
            "client_id": client or NEWCOMER, **({} if client else {"agent_name_hint": "Aegia"}),
            "ext_agent_host_id": self.saved["host"], "response_type": "code", "redirect_uri": back, "scope": SCOPES,
            "resource": API, "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"})

    async def back(self, query):
        """The browser is back from OpenAI: check everything, then keep the tokens."""
        going, self._going = self._going, None
        if going is None or not hmac.compare_digest(query.get("state", "").encode(), going[0].encode()):
            self._going = going  # a stranger's visit must not end the owner's own sign-in
            raise NotSignedIn("failed")
        _, nonce, verifier, client, back = going
        if "error" in query:
            raise NotSignedIn("declined" if query["error"] == "access_denied" else "failed")
        issued = query.get("client_id") or client
        if not query.get("code") or not issued or issued == NEWCOMER or client and issued != client:
            raise NotSignedIn("failed")
        try:
            status, answer = await self._post({"grant_type": "authorization_code", "client_id": issued, "code": query["code"],
                                               "code_verifier": verifier, "redirect_uri": back, "resource": API})
            if status != 200:
                raise NotSignedIn("failed")
            person = await self._person(answer["id_token"], issued, nonce)
        except (ClientError, TimeoutError, ValueError, LookupError, TypeError):
            raise NotSignedIn("failed") from None
        if self.saved.get("sub") not in (None, person["sub"]):
            raise NotSignedIn("other_account")
        if PLAN not in str(answer.get("scope", "")).split() or not answer.get("refresh_token"):
            # Kept, so that the next attempt asks the same registration for the permission.
            self._save(client_id=issued, sub=person["sub"])
            raise NotSignedIn("no_plan")
        self._save(client_id=issued, sub=person["sub"], email=str(person.get("email") or ""), **self._tokens(answer))

    @staticmethod
    def _tokens(answer):
        return {"access_token": answer["access_token"], "refresh_token": answer["refresh_token"],
                "until": time.time() + float(answer.get("expires_in") or 3600)}

    async def _person(self, token, client, nonce):
        import jwt

        async with ClientSession(timeout=ClientTimeout(total=20), trust_env=True) as http:
            async with http.get(self.auth + "/.well-known/jwks.json") as response:
                keys = jwt.PyJWKSet.from_dict(await response.json())
        try:
            person = jwt.decode(token, keys[jwt.get_unverified_header(token)["kid"]].key, algorithms=["RS256"],
                                audience=client, issuer=self.auth, leeway=60,
                                options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]})
        except jwt.PyJWTError as exc:
            raise ValueError(type(exc).__name__) from None
        if not hmac.compare_digest(str(person["nonce"]).encode(), nonce.encode()):
            raise ValueError("nonce")
        return person

    async def _post(self, form):
        async with ClientSession(timeout=ClientTimeout(total=30), trust_env=True) as http:
            async with http.post(self.auth + "/api/accounts/oauth/token", data=form, allow_redirects=False) as response:
                return response.status, await response.json(content_type=None)

    # --- Use

    async def token(self, *, refused=None):
        """A working access token. ``refused`` is one OpenAI has just turned down."""
        async with self._renewing:
            # The settings page and the door to the model share the file, and a token renewed by one is dead for the other.
            if (now := self._read()) and now.get("refresh_token") != self.saved.get("refresh_token"):
                self.saved = now
            if not self.signed_in:
                raise SignedOut
            now = self.saved["access_token"]
            if now != refused and time.time() < self.saved["until"] - RENEW_BEFORE:
                return now
            # Shielded: a caller that goes away must not lose the token OpenAI has just replaced.
            return await asyncio.shield(asyncio.ensure_future(self._renew()))

    async def _renew(self):
        status, answer = await self._post({"grant_type": "refresh_token", "client_id": self.saved["client_id"],
                                           "refresh_token": self.saved["refresh_token"], "resource": API})
        if status == 200:
            self._save(**self._tokens({"refresh_token": self.saved["refresh_token"], **answer}))
            return self.saved["access_token"]
        if _code(answer) in OVER:
            if (now := self._read()).get("refresh_token") not in (None, self.saved["refresh_token"]):
                self.saved = now
                return now["access_token"]
            self._save(access_token=None, refresh_token=None)
            raise SignedOut
        raise ClientError(f"HTTP {status}")

    async def models(self):
        """What this account may use, in OpenAI's own order: the first one is the default."""
        async with ClientSession(timeout=ClientTimeout(total=20), trust_env=True) as http:
            async with http.get(self.api + "/models", allow_redirects=False,
                                headers={"Authorization": f"Bearer {await self.token()}"}) as response:
                if response.status != 200:
                    raise ClientError(f"HTTP {response.status}")
                rows = (await response.json())["models"]
        return [{"id": row["slug"], "name": str(row.get("display_name") or row["slug"]),
                 "about": str(row.get("description") or ""),
                 **({"context_length": row["context_window"]} if type(row.get("context_window")) is int else {})}
                for row in rows if row.get("visibility") == "list"]
