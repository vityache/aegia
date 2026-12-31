"""Any model under the owner's limit: the price comes from the catalog, never from the code."""

from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
import pytest

from aegia_plugin.core import budget_adapter, limits, openrouter_route
from aegia_plugin.core.openrouter_route import Refused, select

MODEL = "vendor/text"


def endpoint(tag="vendor/region", model=MODEL, prompt="0.000002", completion="0.00001", context=1_000_000, output=64_000,
             params=("reasoning", "max_tokens"), **pricing):
    return {"model_id": model, "provider_name": "Vendor", "tag": tag, "status": 0, "context_length": context,
            "max_completion_tokens": output, "supported_parameters": ["tools", "tool_choice", *params],
            "pricing": {"prompt": prompt, "completion": completion, **pricing}}


def served(row="default"):
    """What the adapter asks for a route; None stands for prices that are not verified."""
    async def current(model):
        return None if row is None else select(model, [endpoint(model=model) if row == "default" else row], None)
    return current


def ask(text="fixture", model=MODEL, **extra):
    return {"model": model, "messages": [{"role": "user", "content": text}], **extra}


def test_one_text_answer_with_client_tools_at_a_pinned_price():
    tools = [{"type": "function", "function": {"name": "read_file"}}]
    outbound, upper = select(MODEL, [endpoint()], None).prepare(
        ask(max_tokens=65000, provider={"only": ["other"]}, models=["expensive"], tools=tools, temperature=1,
            reasoning={"effort": "high", "max_tokens": 90000}))
    assert outbound["provider"] == {
        "only": ["vendor/region"], "order": ["vendor/region"], "allow_fallbacks": False, "require_parameters": True,
        "data_collection": "deny", "zdr": True,
        "max_price": {"prompt": "2.000000", "completion": "10.000000", "request": "0"}}
    assert outbound["max_tokens"] == 8192 and outbound["tools"] == tools and outbound["reasoning"] == {"effort": "high"}
    # The endpoint does not take a temperature, so the request must not be lost because of it.
    assert "models" not in outbound and "temperature" not in outbound
    assert all(not plugin["enabled"] for plugin in outbound["plugins"])
    assert Decimal("0.08192") < upper < Decimal("0.09")


@pytest.mark.parametrize("extra", [
    {"n": 2}, {"model": MODEL + ":online"}, {"tools": [{"type": "openrouter:web_search"}]}, {"plugins": [{"id": "web"}]},
    {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "pic"}}]}]},
    {"messages": [{"role": "user", "content": [{"type": "text", "text": "x", "cache_control": {"type": "forever"}}]}]},
])
def test_unpriced_request_shapes_never_leave(extra):
    with pytest.raises(ValueError):
        select(MODEL, [endpoint()], None).prepare({**ask(), **extra})


@pytest.mark.parametrize("text", ["word " * 20_000, "слово " * 20_000, "言葉" * 20_000, "🙂" * 10_000, "\ud800" * 9])
def test_the_hold_covers_every_byte_and_never_more_than_the_context(text):
    route = select(MODEL, [endpoint()], None)
    upper = route.prepare(ask(text))[1]
    size = len(text.encode("utf-8", "surrogatepass"))
    assert (size * 2 + 8192 * 10) / Decimal(1_000_000) < upper <= route.bound(10**9, 8192) == Decimal("2.08192")
    small = select(MODEL, [endpoint(context=1000)], None)
    assert small.prepare(ask(text))[1] <= (1000 * 2 + 8192 * 10) / Decimal(1_000_000)


def test_every_published_dimension_counts():
    def full(**pricing):
        return select(MODEL, [endpoint(context=100_000, **pricing)], None).bound(10**9, 1000)
    plain = full()
    assert plain == Decimal("0.21") == full(web_search="0.01", image="0.5", audio="1", image_output="3", request="0")
    assert full(input_cache_read="0.0000001") == plain
    assert full(input_cache_write="0.0000025") == Decimal("0.26")
    assert full(internal_reasoning="0.00002") == Decimal("0.22")
    # A discount may end before the answer does.
    assert full(prompt="0.000001", completion="0.000005", discount=0.5) == plain
    tier = {"min_prompt_tokens": 50_000, "prompt": "0.000004", "completion": "0.00002"}
    assert full(overrides=[tier]) == Decimal("0.42")
    route = select(MODEL, [endpoint(overrides=[tier])], None)
    assert route.bound(49_999, 0) < route.bound(50_000, 0) / 2 + 1 and route.price == (2, 10)
    assert route.bound(1000, 0, hour=True) == 2 * route.bound(1000, 0)


@pytest.mark.parametrize("change", [
    {"prompt": "NaN"}, {"prompt": "-1"}, {"request": "0.01"}, {"surprise": "0.001"}, {"discount": 1}, {"overrides": "x"},
    {"overrides": [{"prompt": "0.1"}]}, {"overrides": [{"min_prompt_tokens": 5, "surprise": "1"}]}, {"params": ()},
    {"context": None}, {"output": 0}, {"tag": "Vendor Region"},
])
def test_unclear_terms_are_refused(change):
    with pytest.raises(Refused):
        select(MODEL, [endpoint(**change)], None)


def test_the_choice_is_cheap_whole_and_not_slow():
    def tag(*rows, context=None, **terms):
        return select(MODEL, list(rows), context, **terms).tag
    dear, cheap = endpoint("a/one", prompt="0.000003"), endpoint("b/two")
    assert tag(dear, cheap) == "b/two"
    assert tag(dear, endpoint("b/flex", prompt="0")) == "a/one" and tag(endpoint("b/flex")) == "b/flex"
    # Hermes plans for the model's whole context.
    assert tag(dear, endpoint("b/two", context=1000), context=1_000_000) == "a/one"
    assert tag(dear, endpoint("b/two", output=1000)) == "a/one"
    # Reading from cache is most of an agent's prompt.
    assert tag(cheap, endpoint("c/cached", prompt="0.0000021", input_cache_read="0.0000002")) == "c/cached"
    with pytest.raises(Refused):
        tag(cheap, deepcopy(cheap))


def test_a_short_name_answers_for_all_its_variants():
    base = endpoint("vendor")
    within = select(MODEL, [base, endpoint("vendor/eu", input_cache_write="0.000005")], None)
    assert within.tag == "vendor" and within.bound(1000, 0) == Decimal("0.005")
    # The pinned price keeps the dearer variant out.
    assert select(MODEL, [base, endpoint("vendor/fast", prompt="0.00002")], None).bound(1000, 0) == Decimal("0.002")
    with pytest.raises(Refused):
        select(MODEL, [base, endpoint("vendor/odd", surprise="1", status=-2)], None)


def test_owner_price_limit_is_held_and_named():
    limit = (Decimal("3"), Decimal("15"))
    route = select(MODEL, [endpoint()], None, ceiling=limit)
    assert route.prepare(ask())[0]["provider"]["max_price"] == {"prompt": "3", "completion": "15", "request": "0"}
    assert route.bound(1000, 0) == Decimal("0.003")
    with pytest.raises(Refused) as refused:
        select(MODEL, [endpoint(prompt="0.000008")], None, ceiling=limit)
    assert refused.value.args == ("too_expensive", MODEL, 8, 10)


def test_claude_keeps_its_cache_behind_the_local_address(_isolated_home):
    claude = "anthropic/claude-sonnet-5.6"
    talk = {"messages": [{"role": "system", "content": "Правила"}, {"role": "user", "content": "Раз"},
                         {"role": "assistant", "content": "Два"}, {"role": "user", "content": "Три"}]}

    def marks(model, **body):
        return len(openrouter_route._marks(select(model, [endpoint(model=model)], None).prepare({**ask(model=model), **body})[0]))
    assert marks(claude, **talk) == 4
    assert marks(claude) == 0 and marks("openai/gpt-6.3-astra", **talk) == 0
    own = [{"role": "user", "content": [{"type": "text", "text": "x", "cache_control": {"type": "ephemeral", "ttl": "1h"}}]}]
    assert marks(claude, messages=own) == 1


def test_output_limit_goes_under_the_name_the_endpoint_knows():
    outbound, _ = select(MODEL, [endpoint(params=("max_completion_tokens",))], None).prepare(ask(max_tokens=64))
    assert outbound["max_completion_tokens"] == 64 and "max_tokens" not in outbound


def catalog(terms, rows, open_rows=()):
    paths = []

    async def fetch(path):
        paths.append(path)
        if path == "/endpoints/zdr":
            return rows
        return [{"id": name, "context_length": 1_000_000, "supported_parameters": ["tools", "tool_choice"]}
                for name in (MODEL, "vendor/open")] if path == "/models/user" else {"endpoints": list(open_rows)}
    return openrouter_route.Catalog(fetch, lambda: terms), paths


@pytest.mark.asyncio
async def test_the_owner_narrows_or_widens_the_choice():
    prices, _ = catalog(limits.Settings(), [endpoint()])
    await prices.refresh()
    assert (await prices.route(MODEL)).zdr and [row["id"] for row in await prices.listing()] == [MODEL]
    for name, reason in (("vendor/open", "no_private_route"), ("vendor/none", "unknown_model"), ("../key", "unknown_model"),
                         (None, "unknown_model")):
        with pytest.raises(Refused, match=reason):
            await prices.route(name)

    narrow, _ = catalog(limits.Settings(models=("vendor/open",)), [endpoint()])
    await narrow.refresh()
    with pytest.raises(Refused, match="not_in_list"):
        await narrow.route(MODEL)
    assert await narrow.listing() == []

    row = endpoint()
    del row["model_id"]
    wide, paths = catalog(limits.Settings(zdr=False), [], [row])
    await wide.refresh()
    route = await wide.route("vendor/open")
    await wide.route("vendor/open")
    assert "zdr" not in route.prepare(ask(model="vendor/open"))[0]["provider"]
    assert paths.count("/models/vendor/open/endpoints") == 1 and len(await wide.listing()) == 2


def test_terms_live_in_limits_yaml_and_survive_a_new_ceiling(_isolated_home):
    path = limits.settings_path()
    path.write_text('limits: {enabled: true, per_day: "3", on_limit: stop, models: [vendor/text], zdr: false, '
                    'max_price: {prompt: "0.21", completion: "0.62"}}\n')
    limits.set_ceiling(limits.DAY, Decimal(5))
    now = limits.settings()
    assert (now.per_day, now.models, now.zdr, now.max_price) == (5, (MODEL,), False, (Decimal("0.21"), Decimal("0.62")))
    for bad in ("models: []", "models: x", "max_price: 3", "max_price: {prompt: 1, completion: null}", "zdr: maybe"):
        path.write_text(f"limits: {{enabled: true, {bad}}}\n")
        with pytest.raises(limits.SettingsError):
            limits.settings()


@pytest.mark.asyncio
async def test_hermes_can_list_models_and_the_refusal_is_plain(_isolated_home):
    prices, _ = catalog(limits.Settings(max_price=(Decimal("0.21"), Decimal("0.62"))), [endpoint()])
    await prices.refresh()
    app = budget_adapter.build_app("http://127.0.0.1:1", "synthetic", prices.route, listing=prices.listing,
                                   main_model=lambda: MODEL)
    key = {"Authorization": "Bearer synthetic"}
    async with TestClient(TestServer(app)) as client:
        assert (await client.get("/llm/v1/models")).status == 401
        assert (await (await client.get("/llm/v1/models", headers=key)).json())["data"] == []
        response = await client.post("/llm/v1/chat/completions", json=ask(), headers=key)
        text = (await response.json())["error"]["message"]
        assert response.status == 400 and MODEL in text and "$2" in text and "$10" in text and "{" not in text
        health = await (await client.get("/health")).json()
        assert (health["ready"], health["paid_ready"], health["refusal"]) == (True, False, text)
        assert (await client.get("/health/paid")).status == 503


def test_no_text_model_is_written_into_the_money_path():
    root = Path(openrouter_route.__file__).parent
    for name in ("budget_adapter", "adapter_receipts", "pilot_budget", "task_budget", "calendar_budget", "limits", "provider_gate"):
        text = (root / f"{name}.py").read_text(encoding="utf-8")
        assert "deepseek" not in text and "claude" not in text, name


@pytest.mark.parametrize("said, words", [
    ("Provider returned error", "перегружена"), ("Rate limit exceeded: free-models-per-day. Add 10 credits", "на сегодня кончились")])
def test_a_busy_free_model_is_explained_and_hermes_still_knows_why(said, words):
    import json

    from agent import error_classifier
    from aegia_plugin.core import budget_adapter
    from openai import RateLimitError
    import httpx

    def reason(body):
        answer = httpx.Response(429, content=body, request=httpx.Request("POST", "http://127.0.0.1/x"))
        error = RateLimitError(f"Error code: 429 - {json.loads(body)}", response=answer, body=json.loads(body)["error"])
        return error_classifier.classify_api_error(error, model="a/b:free").reason

    plain = json.dumps({"error": {"message": said, "code": 429, "metadata": {"provider_error_code": "overloaded"}
                                  if "Provider" in said else {}}}).encode()
    told = budget_adapter._busy(plain)
    error = json.loads(told)["error"]
    assert words in error["message"] and error["metadata"]["raw"] == said and error["code"] == 429
    assert reason(told) == reason(plain)
    assert budget_adapter._busy(b"<html>") == b"<html>"


def picture(width, height):
    import base64
    from io import BytesIO

    from PIL import Image

    out = BytesIO()
    Image.effect_noise((width, height), 90).save(out, format="PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


SEEING = {"architecture": {"input_modalities": ["text", "image"]}}


def shown(url, model=MODEL, **row):
    parts = [{"type": "text", "text": "What is here?"}, {"type": "image_url", "image_url": {"url": url}}]
    return {**ask(model=model), "messages": [{"role": "user", "content": parts}]}


def test_a_picture_is_priced_by_its_size_and_not_by_its_bytes():
    route = select(MODEL, [endpoint()], None, row=SEEING)
    words = route.prepare(ask())[1]
    large = picture(1200, 900)
    outbound, upper = route.prepare(shown(large))
    assert outbound["messages"][0]["content"][1]["image_url"]["url"] == large
    held = (upper - words) * 1_000_000 / route.tiers[0].input
    # More than any known model counts for it, far less than its bytes read as words.
    assert 1200 * 900 / 196 < held < len(large) / 20
    unknown = route.prepare(shown("https://example.com/a.png"))[1]
    assert unknown > upper


@pytest.mark.parametrize("row", [None, {}, {"architecture": {"input_modalities": ["text"]}}])
def test_a_model_that_cannot_see_gets_no_picture(row):
    with pytest.raises(ValueError, match="images_not_supported"):
        select(MODEL, [endpoint()], None, row=row).prepare(shown(picture(10, 10)))


def test_a_picture_with_a_price_of_its_own_is_not_guessed():
    dear = endpoint()
    dear["pricing"] = {**dear["pricing"], "image": "0.01"}
    with pytest.raises(ValueError, match="images_not_supported"):
        select(MODEL, [dear], None, row=SEEING).prepare(shown(picture(10, 10)))


def test_the_refusal_of_a_picture_lets_hermes_go_on_with_words(_isolated_home):
    import json

    from agent.message_sanitization import _looks_like_image_content_rejection
    from aegia_plugin.core import budget_adapter

    answer = json.loads(budget_adapter._unpriced("images_not_supported", MODEL).body)
    assert MODEL in answer["error"]["message"] and _looks_like_image_content_rejection(json.dumps(answer))
    other = json.loads(budget_adapter._unpriced("only_text_supported", MODEL).body)["error"]
    assert other["code"] == "price_unknown" and not _looks_like_image_content_rejection(json.dumps(other))
