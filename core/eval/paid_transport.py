"""Explicit experiment transport with a shared SQLite reservation budget.

This is NOT the live agent's P3/P4 implementation. It owns one non-streaming
HTTP attempt at a time, without SDK retry/fallback or automatic credentials.
Only invoices and technical counters are persisted, never prompts or replies.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .. import costs


class ExperimentStopped(RuntimeError):
    """Constant diagnostics only; never pass a provider exception through."""


def error_category(text: str) -> str:
    """Reduce error text to fixed tags; never retain text or echoed input."""
    folded = text.casefold()
    tags = tuple(tag for marker, tag in (
        ("temperature", "temperature"), ("max_tokens", "output-limit"),
        ("max_price", "price-cap"), ("reasoning", "reasoning"),
        ("allow_fallbacks", "fallback-policy"), ("require_parameters", "required-parameters"),
        ("provider", "provider"), ("model", "model"), ("credit", "credits"),
        ("message", "messages"), ("json", "json"),
    ) if marker in folded)
    return ",".join(tags) if tags else "unclassified"


def amount(value) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("invalid amount")
    result = Decimal(str(value))
    if not result.is_finite() or result < 0:
        raise ValueError("invalid amount")
    return result


class Budget:
    def __init__(self, path: Path, limit: Decimal):
        self.path = path
        self.limit = amount(limit)
        if self.limit <= 0:
            raise ValueError("positive budget required")
        with self.connection() as db:
            db.execute("CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY CHECK(id=1), cap TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, reserved TEXT NOT NULL, "
                       "actual TEXT, status TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO config VALUES (1, ?)", (str(self.limit),))
            if amount(db.execute("SELECT cap FROM config WHERE id=1").fetchone()[0]) != self.limit:
                raise ExperimentStopped("budget cannot change within an experiment")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def reserve(self, upper: Decimal) -> str:
        upper = amount(upper)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT reserved, actual, status FROM attempts").fetchall()
            if any(status in {"unknown", "overrun"} for _, _, status in rows):
                raise ExperimentStopped("previous invoice unavailable or outside reservation")
            used = costs.total(amount(actual if actual is not None else reserved) for reserved, actual, _ in rows)
            if costs.total((used, upper)) > self.limit:
                raise ExperimentStopped("experiment budget unavailable")
            ident = uuid4().hex
            db.execute("INSERT INTO attempts VALUES (?, ?, NULL, 'reserved')", (ident, str(upper)))
            return ident

    def finish(self, ident: str, charged: Decimal | None) -> None:
        charged = amount(charged) if charged is not None else None
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT reserved, actual, status FROM attempts WHERE id=?", (ident,)).fetchone()
            if row is None:
                raise ExperimentStopped("attempt not reserved")
            reserved, actual, status = row
            if status != "reserved":
                if (amount(actual) if actual is not None else None) == charged:
                    return
                raise ExperimentStopped("conflicting invoice")
            status = "unknown" if charged is None else "overrun" if charged > amount(reserved) else "actual"
            db.execute("UPDATE attempts SET actual=?, status=? WHERE id=?",
                       (str(charged) if charged is not None else None, status, ident))

    def summary(self) -> dict:
        with self.connection() as db:
            rows = db.execute("SELECT reserved, actual, status FROM attempts").fetchall()
        return {"limit_usd": str(self.limit), "attempts": len(rows),
                "charged_usd": str(costs.total(amount(actual) for _, actual, _ in rows if actual is not None)),
                "held_usd": str(costs.total(amount(reserved) for reserved, actual, _ in rows if actual is None)),
                "unresolved": sum(status != "actual" for _, _, status in rows)}


@dataclass(frozen=True)
class PriceCaps:
    # USD per million tokens, as accepted by provider.max_price. Whole dollars
    # avoid silently rounding a cap through binary floating point on the wire.
    prompt: int
    completion: int

    def __post_init__(self):
        if any(type(value) is not int or value < 0 for value in (self.prompt, self.completion)):
            raise ValueError("integer price caps required")

    def reserve(self, messages: list[dict], max_tokens: int) -> Decimal:
        if type(max_tokens) is not int or max_tokens <= 0:
            raise ValueError("positive output bound required")
        if not messages or any(set(message) != {"role", "content"} or
                               message["role"] not in {"system", "user", "assistant"} or
                               not isinstance(message["content"], str) for message in messages):
            raise ValueError("text messages required")
        # UTF-8 bytes bound byte-tokenized content; a separate allowance covers
        # chat framing. This is a conservative experiment estimate, not a
        # provider billing guarantee. Violations halt subsequent attempts.
        prompt_bound = sum(len(message["content"].encode("utf-8")) + 256 for message in messages) + 256
        return costs.fraction(costs.total((costs.fraction(Decimal(prompt_bound), Decimal(self.prompt)),
                                          costs.fraction(Decimal(max_tokens), Decimal(self.completion)))),
                              Decimal("0.000001"))


class Transport:
    def __init__(self, *, session, budget: Budget, model: str, prices: PriceCaps,
                 supported_parameters: tuple[str, ...] = (), response_models: tuple[str, ...] = (),
                 reasoning: dict | None = None):
        self.session, self.budget, self.model, self.prices = session, budget, model, prices
        self.supported_parameters = supported_parameters
        self.response_models = {model, *response_models}
        self.reasoning = reasoning if reasoning is not None else {"enabled": False}
        self.receipts: list[dict] = []
        self.failures: list[dict] = []
        self.context: dict[str, str] = {}
        self.stopped = False

    def call(self, *, messages: list[dict], max_tokens: int, **_unused) -> str:
        if self.stopped:
            raise ExperimentStopped("experiment stopped")
        upper = self.prices.reserve(messages, max_tokens)
        try:
            ident = self.budget.reserve(upper)
        except Exception:
            self.stopped = True
            raise ExperimentStopped("experiment budget unavailable") from None
        settled = False
        status = None
        category = "network-or-local"
        try:
            payload = {"model": self.model, "messages": messages, "max_tokens": max_tokens,
                       "stream": False, "reasoning": self.reasoning,
                       "provider": {"allow_fallbacks": False, "require_parameters": True,
                                    "max_price": {"prompt": self.prices.prompt,
                                                  "completion": self.prices.completion, "request": 0}}}
            if "temperature" in self.supported_parameters:
                payload["temperature"] = 0
            response = self.session.post(
                "https://openrouter.ai/api/v1/chat/completions",
                json=payload,
                timeout=(10, 60), allow_redirects=False)
            status = response.status_code
            if response.status_code != 200:
                category = error_category(response.text)
                raise ExperimentStopped("provider attempt failed")
            raw = json.loads(response.text, parse_float=Decimal)
            usage = raw.get("usage") or {}
            charged, _ = costs.credible(costs.reported(usage),
                                       {"input_tokens": usage.get("prompt_tokens"),
                                        "output_tokens": usage.get("completion_tokens")}, usage)
            self.budget.finish(ident, charged)
            settled = True
            self.receipts.append({"attempt": ident, "model": self.model,
                                  **self.context,
                                  "charged_usd": str(charged) if charged is not None else None,
                                  "reserved_usd": str(upper),
                                  "max_tokens": max_tokens,
                                  "prompt_tokens": usage.get("prompt_tokens"),
                                  "completion_tokens": usage.get("completion_tokens")})
            if charged is None or charged > upper:
                raise ExperimentStopped("invoice unavailable or outside reservation")
            if raw.get("model") not in self.response_models:
                raise ExperimentStopped("unexpected response model")
            self.receipts[-1]["response_model"] = raw["model"]
            choice = raw["choices"][0]
            if choice.get("finish_reason") != "stop":
                raise ExperimentStopped("provider reply incomplete")
            text = choice["message"]["content"]
            if not isinstance(text, str) or not text.strip():
                raise ExperimentStopped("provider reply unavailable")
            return text
        except Exception:
            self.stopped = True
            self.failures.append({"attempt": ident, "model": self.model, **self.context,
                                  "http_status": status if type(status) is int else None,
                                  "category": category,
                                  "stage": "reply" if settled else "attempt"})
            if not settled:
                self.budget.finish(ident, None)
            raise ExperimentStopped("provider attempt unavailable; experiment stopped") from None


def reasoning_settings(metadata: dict) -> dict:
    """Respect mandatory reasoning before spending on a guaranteed HTTP 400."""
    capabilities = metadata.get("reasoning") or {}
    if capabilities.get("mandatory"):
        if "low" not in capabilities.get("supported_efforts", []):
            raise ExperimentStopped("mandatory reasoning floor unavailable")
        return {"enabled": True, "effort": "low"}
    return {"enabled": False}
