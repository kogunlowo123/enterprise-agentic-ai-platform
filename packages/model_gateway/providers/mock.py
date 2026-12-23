"""Deterministic offline model provider.

The mock returns the output of a registered responder for the request's prompt
id, computed only from the typed variables. The same request always produces
the same response and the same token counts, so workflows, budgets and cost
attribution are reproducible without a network or an API key.

It stands in for a model at the adapter boundary. It demonstrates nothing about
model reasoning quality, and its token counts and costs are simulated.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from typing import Any

from enterprise_ai_contracts.records import ModelRequest, ModelResponse, TokenUsage
from model_gateway.providers import ProviderError

Responder = Callable[[dict[str, Any]], dict[str, Any]]


def estimate_tokens(text: str) -> int:
    """Stable stand-in for a tokenizer: one token per four characters."""
    return max(1, math.ceil(len(text) / 4))


class MockProvider:
    name = "mock"

    def __init__(self, responders: Mapping[str, Responder]) -> None:
        self._responders = dict(responders)

    def complete(self, request: ModelRequest, model: str) -> ModelResponse:
        responder = self._responders.get(request.prompt_id)
        if responder is None:
            raise ProviderError(f"mock provider has no responder for prompt {request.prompt_id!r}")
        output = responder(request.variables)
        return ModelResponse(
            provider=self.name,
            model=model,
            output=output,
            usage=TokenUsage(
                input_tokens=estimate_tokens(request.rendered_prompt),
                output_tokens=estimate_tokens(json.dumps(output, sort_keys=True)),
            ),
            simulated=True,
        )
