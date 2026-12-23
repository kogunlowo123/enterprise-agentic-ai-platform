"""Versioned prompt registry.

Prompts are files under ``prompts/registry/<prompt_id>/<version>.md``. The lock
file ``prompts/manifests/prompts.lock.json`` pins, for each prompt id, the
approved version, its SHA-256 and its declared variables. Loading a prompt
whose content does not match the pinned hash fails: a prompt cannot change
without the lock file changing in the same reviewed commit.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from model_gateway.routing import PromptRef

_PLACEHOLDER = re.compile(r"\{\{\s*([a-z_][a-z0-9_]*)\s*\}\}")
LOCK_FILE = Path("manifests") / "prompts.lock.json"


class PromptError(Exception):
    pass


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_prompt(path: Path) -> str:
    # Normalise line endings so the hash does not depend on the checkout platform.
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


@dataclass(frozen=True)
class PromptVersion:
    prompt_id: str
    version: str
    sha256: str
    variables: tuple[str, ...]
    template: str

    def render(self, variables: dict[str, Any]) -> PromptRef:
        """Substitute variables as JSON literals.

        Values are data, not instructions: each is JSON-encoded so that text
        inside a value cannot terminate the block it is placed in.
        """
        provided, declared = set(variables), set(self.variables)
        if provided != declared:
            missing, extra = sorted(declared - provided), sorted(provided - declared)
            raise PromptError(f"{self.prompt_id}: variables mismatch (missing={missing}, extra={extra})")
        rendered = _PLACEHOLDER.sub(
            lambda match: json.dumps(variables[match.group(1)], sort_keys=True, ensure_ascii=False),
            self.template,
        )
        return PromptRef(self.prompt_id, self.version, self.sha256, rendered)


def build_lock(root: Path) -> dict[str, Any]:
    """Compute lock entries from the registry, taking the highest version of each prompt."""
    prompts: dict[str, Any] = {}
    registry = root / "registry"
    for directory in sorted(p for p in registry.iterdir() if p.is_dir()):
        versions = sorted(directory.glob("v*.md"), key=lambda p: int(p.stem[1:]))
        if not versions:
            continue
        latest = versions[-1]
        template = read_prompt(latest)
        prompts[directory.name] = {
            "version": latest.stem,
            "path": latest.relative_to(root).as_posix(),
            "sha256": sha256_text(template),
            "variables": sorted(set(_PLACEHOLDER.findall(template))),
        }
    return {"lock_version": 1, "prompts": prompts}


class PromptRegistry:
    def __init__(self, root: Path) -> None:
        self._root = root
        try:
            lock = json.loads((root / LOCK_FILE).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PromptError(f"cannot read prompt lock file: {exc}") from exc
        self._entries: dict[str, dict[str, Any]] = lock["prompts"]
        self._cache: dict[str, PromptVersion] = {}

    def ids(self) -> list[str]:
        return sorted(self._entries)

    def get(self, prompt_id: str) -> PromptVersion:
        if prompt_id in self._cache:
            return self._cache[prompt_id]
        entry = self._entries.get(prompt_id)
        if entry is None:
            raise PromptError(f"prompt {prompt_id!r} is not pinned in the lock file")
        template = read_prompt(self._root / entry["path"])
        actual = sha256_text(template)
        if actual != entry["sha256"]:
            raise PromptError(f"prompt {prompt_id!r} content does not match its pinned hash")
        declared = sorted(set(_PLACEHOLDER.findall(template)))
        if declared != entry["variables"]:
            raise PromptError(f"prompt {prompt_id!r} variables do not match the lock file")
        prompt = PromptVersion(prompt_id, entry["version"], actual, tuple(declared), template)
        self._cache[prompt_id] = prompt
        return prompt
