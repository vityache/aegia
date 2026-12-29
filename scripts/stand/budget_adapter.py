"""Serve the budget adapter with a simulated upstream and fixture credential."""

import argparse
import asyncio
from decimal import Decimal
import os
from types import SimpleNamespace

from aegia_plugin.core import budget_adapter, limits, openrouter_route
from endpoints import ENDPOINTS, endpoint

CREDENTIAL = "stand-only-provider-receipt"
UNPRICED = "unpriced-model"


async def fixture_catalog(path):
    return ENDPOINTS if path == "/endpoints/zdr" else [
        {"id": row["model_id"], "context_length": row["context_length"],
         "supported_parameters": row["supported_parameters"]} for row in ENDPOINTS]


def simulated_quote(body):
    if body["model"] == UNPRICED:
        raise ValueError("unpriced_model")
    return body, Decimal("2.50") if body.get("stream") is True else Decimal("0.25")


async def simulated_route(_model):
    return SimpleNamespace(provider=None, prepare=simulated_quote)


async def main(args):
    endpoint = f"http://127.0.0.1:{args.upstream_port}/llm/v1/chat/completions"
    if os.environ.get("AEGIA_STAND_PRICED") == "1":
        prices = openrouter_route.Catalog(fixture_catalog, limits.settings)
        await prices.refresh()
        app = budget_adapter.build_app(endpoint, CREDENTIAL, prices.route, listing=prices.listing,
                                       main_model=budget_adapter.configured_model, strong_route=prices.strong)
    else:
        app = budget_adapter.build_app(endpoint, CREDENTIAL, simulated_route, contract=None)
    await budget_adapter.serve(app, args.port, args.ready)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--upstream-port", type=int, required=True)
    parser.add_argument("--ready", required=True)
    args = parser.parse_args()
    if (args.port in (8765, 8766) or args.upstream_port in (8765, 8766)
            or os.environ.get("AEGIA_BUDGET_ADAPTER_KEY") != CREDENTIAL):
        parser.error("The adapter requires the isolated stand")
    asyncio.run(main(args))
