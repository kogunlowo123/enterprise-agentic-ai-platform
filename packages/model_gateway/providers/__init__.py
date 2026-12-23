"""Provider adapter contract.

An adapter turns a :class:`ModelRequest` into a :class:`ModelResponse` for one
concrete model. It reports failures with the exception types below so the
gateway can decide what is safe to retry. Adapters do not validate output
against the caller's schema; the gateway does that for every provider.
"""

from __future__ import annotations

from typing import Protocol

from enterprise_ai_contracts.records import ModelRequest, ModelResponse


class ProviderError(Exception):
    """The provider rejected the request. Not retried."""


class TransientProviderError(ProviderError):
    """The provider is temporarily unavailable or throttling. Retried within bounds."""


class ModelProvider(Protocol):
    name: str

    def complete(self, request: ModelRequest, model: str) -> ModelResponse: ...
