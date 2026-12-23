"""Generate or verify the committed OpenAPI document.

python scripts/export_openapi.py           # rewrite the document
python scripts/export_openapi.py --check   # fail if it is stale
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "packages"), str(ROOT / "apps" / "api"), str(ROOT)]

TARGET = (
    ROOT / "packages" / "enterprise_ai_contracts" / "schemas" / "openapi" / "agentic-platform-api.v1.json"
)


def render() -> str:
    from api_service.main import build_app
    from platform_config import Settings

    settings = Settings(database_url="postgresql://unused", tool_grant_signing_key="unused")  # type: ignore[arg-type]
    return json.dumps(build_app(settings).openapi(), indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rendered = render()
    if args.check:
        if not TARGET.exists() or TARGET.read_text(encoding="utf-8") != rendered:
            print("OpenAPI document is out of date; run scripts/export_openapi.py", file=sys.stderr)
            return 1
        return 0
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(rendered, encoding="utf-8", newline="\n")
    print(TARGET)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
