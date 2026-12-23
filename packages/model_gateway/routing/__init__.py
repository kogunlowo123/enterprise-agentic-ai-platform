"""Model gateway: alias resolution, timeouts, bounded retries, circuit breaking
and output validation in front of every provider adapter."""

from __future__ import annotations

import concurrent.futures
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from enterprise_ai_contracts import telemetry as attrs
from enterprise_ai_contracts.records import ModelRequest, ModelResponse
from model_gateway.providers import ModelProvider, ProviderError, TransientProviderError
from telemetry import model_tokens, span

Alias = Literal["small", "general", "strong", "judge"]


class ModelTimeout(TransientProviderError):
    pass


class CircuitOpen(ProviderError):
    """Calls to this alias are suspended after repeated failures."""


class InvalidModelOutput(ProviderError):
    """The model returned output that does not satisfy the required schema."""


class AliasConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str
    model: str
    input_usd_per_1k_tokens: float = Field(ge=0)
    output_usd_per_1k_tokens: float = Field(ge=0)


class AliasTable(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int
    pricing_version: str
    aliases: dict[Alias, AliasConfig]

    @classmethod
    def from_file(cls, path: Path) -> AliasTable:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


@dataclass(frozen=True)
class PromptRef:
    prompt_id: str
    version: str
    sha256: str
    rendered: str


@dataclass(frozen=True)
class Completion[OutputT: BaseModel]:
    output: OutputT
    response: ModelResponse
    alias: str
    estimated_cost_usd: float
    pricing_version: str


class _Breaker:
    def __init__(self, threshold: int, cooldown_seconds: float, clock: Callable[[], float]) -> None:
        self._threshold = threshold
        self._cooldown = cooldown_seconds
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None

    def before_call(self) -> None:
        if self._opened_at is None:
            return
        if self._clock() - self._opened_at < self._cooldown:
            raise CircuitOpen("circuit open")
        self._opened_at = None  # half-open: allow one trial call
        self._failures = self._threshold - 1

    def success(self) -> None:
        self._failures = 0
        self._opened_at = None

    def failure(self) -> None:
        self._failures += 1
        if self._failures >= self._threshold:
            self._opened_at = self._clock()


class ModelGateway:
    def __init__(
        self,
        aliases: AliasTable,
        providers: Mapping[str, ModelProvider],
        *,
        timeout_seconds: float,
        max_retries: int,
        backoff_seconds: float = 0.2,
        breaker_threshold: int = 5,
        breaker_cooldown_seconds: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        missing = {cfg.provider for cfg in aliases.aliases.values()} - set(providers)
        if missing:
            raise ValueError(f"aliases reference unconfigured providers: {sorted(missing)}")
        self._aliases = aliases
        self._providers = dict(providers)
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._backoff = backoff_seconds
        self._sleep = sleep
        self._breakers = {
            alias: _Breaker(breaker_threshold, breaker_cooldown_seconds, clock) for alias in aliases.aliases
        }
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="model-call")

    def estimate_cost(self, alias: Alias, input_tokens: int, output_tokens: int) -> float:
        cfg = self._aliases.aliases[alias]
        cost = (
            input_tokens / 1000 * cfg.input_usd_per_1k_tokens
            + output_tokens / 1000 * cfg.output_usd_per_1k_tokens
        )
        return round(cost, 8)

    def complete[OutputT: BaseModel](
        self,
        alias: Alias,
        prompt: PromptRef,
        variables: dict[str, Any],
        output_model: type[OutputT],
    ) -> Completion[OutputT]:
        cfg = self._aliases.aliases.get(alias)
        if cfg is None:
            raise ProviderError(f"unknown model alias {alias!r}")
        provider = self._providers[cfg.provider]
        breaker = self._breakers[alias]
        request = ModelRequest(
            alias=alias,
            prompt_id=prompt.prompt_id,
            prompt_version=prompt.version,
            prompt_sha256=prompt.sha256,
            rendered_prompt=prompt.rendered,
            variables=variables,
            output_schema=output_model.model_json_schema(),
            timeout_seconds=self._timeout,
        )
        with span(
            "model.invoke",
            {
                attrs.MODEL_ALIAS: alias,
                attrs.GEN_AI_SYSTEM: cfg.provider,
                attrs.GEN_AI_REQUEST_MODEL: cfg.model,
                attrs.PROMPT_ID: prompt.prompt_id,
                attrs.PROMPT_VERSION: prompt.version,
            },
        ) as current:
            response = self._call_with_retries(provider, request, cfg.model, breaker)
            try:
                output = output_model.model_validate(response.output)
            except ValidationError as exc:
                raise InvalidModelOutput(
                    f"{prompt.prompt_id}: output failed schema validation ({exc.error_count()} errors)"
                ) from exc
            current.set_attribute(attrs.GEN_AI_USAGE_INPUT_TOKENS, response.usage.input_tokens)
            current.set_attribute(attrs.GEN_AI_USAGE_OUTPUT_TOKENS, response.usage.output_tokens)
            current.set_attribute(attrs.MODEL_SIMULATED, response.simulated)
        model_tokens.add(response.usage.input_tokens, {"direction": "input", attrs.MODEL_ALIAS: alias})
        model_tokens.add(response.usage.output_tokens, {"direction": "output", attrs.MODEL_ALIAS: alias})
        return Completion(
            output=output,
            response=response,
            alias=alias,
            estimated_cost_usd=self.estimate_cost(
                alias, response.usage.input_tokens, response.usage.output_tokens
            ),
            pricing_version=self._aliases.pricing_version,
        )

    def _call_with_retries(
        self, provider: ModelProvider, request: ModelRequest, model: str, breaker: _Breaker
    ) -> ModelResponse:
        attempt = 0
        while True:
            breaker.before_call()
            try:
                response = self._call_once(provider, request, model)
            except TransientProviderError:
                breaker.failure()
                if attempt >= self._max_retries:
                    raise
                self._sleep(self._backoff * (2**attempt))
                attempt += 1
                continue
            except ProviderError:
                breaker.failure()
                raise
            breaker.success()
            return response

    def _call_once(self, provider: ModelProvider, request: ModelRequest, model: str) -> ModelResponse:
        future = self._executor.submit(provider.complete, request, model)
        try:
            return future.result(timeout=self._timeout)
        except concurrent.futures.TimeoutError as exc:
            future.cancel()
            raise ModelTimeout(f"model call exceeded {self._timeout}s") from exc
