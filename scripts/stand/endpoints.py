"""The stand's models and prices. Needs nothing of Aegia, so the installer can be tried where she is not yet."""


def endpoint(model, prompt, completion, **extra):
    return {"model_id": model, "tag": "stand/region", "provider_name": "Stand", "status": 0,
            "context_length": 1_000_000, "max_completion_tokens": 64_000,
            "supported_parameters": ["tools", "tool_choice", "reasoning", "max_tokens"],
            "pricing": {"prompt": prompt, "completion": completion, **extra}}


ENDPOINTS = [endpoint("anthropic/claude-sonnet-5.6", "0.000002", "0.00001", input_cache_read="0.0000001",
                      input_cache_write="0.0000025", web_search="0.01"),
             endpoint("openai/gpt-6.3-astra", "0.000008", "0.00004", input_cache_read="0.0000004")]
