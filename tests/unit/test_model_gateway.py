from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from enterprise_ai_contracts.records import ModelRequest, ModelResponse, TokenUsage
from model_gateway.providers import ProviderError, TransientProviderError
from model_gateway.providers.mock import MockProvider
from model_gateway.routing import (
    AliasTable,
    CircuitOpen,
    InvalidModelOutput,
    ModelGateway,
    ModelTimeout,
    PromptRef,
)

ALIASES = AliasTable.from_file(
    Path(__file__).resolve().parents[2] / "packages" / "model_gateway" / "aliases" / "aliases.yaml"
)
PROMPT = PromptRef("echo", "v1", "0" * 64, 'Say something about {"x": 1}')


class Echo(BaseModel):
    value: int


class Scripted:
    """Provider that plays back a list of results or exceptions."""

    name = "mock"

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.calls = 0

    def complete(self, request: ModelRequest, model: str) -> ModelResponse:
        self.calls += 1
        step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(step, Exception):
            raise step
        if callable(step):
            step = step()
        return ModelResponse(
            provider="mock",
            model=model,
            output=step,
            usage=TokenUsage(input_tokens=10, output_tokens=5),
            simulated=True,
        )


def gateway(provider: Any, **kwargs: Any) -> ModelGateway:
    slept: list[float] = []
    kwargs.setdefault("timeout_seconds", 2.0)
    kwargs.setdefault("max_retries", 2)
    gw = ModelGateway(ALIASES, {"mock": provider}, sleep=slept.append, **kwargs)
    gw.slept = slept  # type: ignore[attr-defined]
    return gw


def test_mock_provider_is_deterministic() -> None:
    provider = MockProvider({"echo": lambda variables: {"value": variables["x"] * 2}})
    gw = gateway(provider)
    first = gw.complete("small", PROMPT, {"x": 21}, Echo)
    second = gw.complete("small", PROMPT, {"x": 21}, Echo)
    assert first.output.value == 42
    assert first.response == second.response
    assert first.response.simulated is True
    assert first.estimated_cost_usd == second.estimated_cost_usd > 0


def test_cost_uses_alias_pricing() -> None:
    gw = gateway(Scripted([{"value": 1}]))
    assert gw.estimate_cost("strong", 1000, 1000) == pytest.approx(0.025)
    assert gw.estimate_cost("small", 1000, 1000) < gw.estimate_cost("strong", 1000, 1000)


def test_unknown_prompt_is_a_provider_error() -> None:
    with pytest.raises(ProviderError):
        gateway(MockProvider({})).complete("small", PROMPT, {"x": 1}, Echo)


def test_transient_errors_are_retried_with_backoff_then_succeed() -> None:
    provider = Scripted([TransientProviderError("busy"), TransientProviderError("busy"), {"value": 7}])
    gw = gateway(provider)
    assert gw.complete("general", PROMPT, {"x": 1}, Echo).output.value == 7
    assert provider.calls == 3
    assert gw.slept == [0.2, 0.4]  # type: ignore[attr-defined]


def test_retries_are_bounded() -> None:
    provider = Scripted([TransientProviderError("busy")])
    with pytest.raises(TransientProviderError):
        gateway(provider, max_retries=2).complete("general", PROMPT, {"x": 1}, Echo)
    assert provider.calls == 3


def test_permanent_errors_are_not_retried() -> None:
    provider = Scripted([ProviderError("bad request")])
    with pytest.raises(ProviderError):
        gateway(provider).complete("general", PROMPT, {"x": 1}, Echo)
    assert provider.calls == 1


def test_slow_provider_times_out() -> None:
    def slow() -> dict[str, int]:
        time.sleep(0.5)
        return {"value": 1}

    provider = Scripted([slow])
    with pytest.raises(ModelTimeout):
        gateway(provider, timeout_seconds=0.05, max_retries=0).complete("general", PROMPT, {"x": 1}, Echo)


def test_output_that_violates_the_schema_is_rejected() -> None:
    provider = Scripted([{"value": "not-a-number", "extra": "ignore me"}])
    with pytest.raises(InvalidModelOutput):
        gateway(provider).complete("general", PROMPT, {"x": 1}, Echo)
    assert provider.calls == 1


def test_circuit_opens_after_repeated_failures_and_recovers_after_cooldown() -> None:
    now = [0.0]
    provider = Scripted([ProviderError("down")])
    gw = gateway(
        provider, max_retries=0, breaker_threshold=3, breaker_cooldown_seconds=30, clock=lambda: now[0]
    )
    for _ in range(3):
        with pytest.raises(ProviderError):
            gw.complete("judge", PROMPT, {"x": 1}, Echo)
    with pytest.raises(CircuitOpen):
        gw.complete("judge", PROMPT, {"x": 1}, Echo)
    assert provider.calls == 3  # the open circuit did not reach the provider
    now[0] = 31.0
    provider.script = [{"value": 3}]
    assert gw.complete("judge", PROMPT, {"x": 1}, Echo).output.value == 3


def test_alias_table_must_reference_configured_providers() -> None:
    with pytest.raises(ValueError):
        ModelGateway(ALIASES, {}, timeout_seconds=1, max_retries=0)
