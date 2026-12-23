"""Canonical identifiers, timestamps and digests.

Digests bind approvals, tool grants and idempotency keys to exact content, so
the serialisation must be stable across processes and languages: UTF-8 JSON,
sorted keys, no insignificant whitespace.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(uuid.uuid4())


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value: Any) -> str:
    """SHA-256 hex digest of the canonical JSON form of ``value``."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def derive_id(namespace: str, *parts: Any) -> str:
    """Deterministic identifier for values that must be stable across retries."""
    return f"{namespace}_{digest([namespace, *parts])[:32]}"
