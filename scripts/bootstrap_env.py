"""Create a local ``.env`` with freshly generated secrets.

Nothing secret is committed to the repository. This script writes random
values for the local profile into ``.env`` (git-ignored). It never overwrites
an existing file unless ``--force`` is given.
"""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GENERATED = (
    "POSTGRES_SUPERUSER_PASSWORD",
    "PLATFORM_DB_PASSWORD",
    "TOOL_DB_PASSWORD",
    "EAIP_AUTH_HS256_SECRET",
    "EAIP_TOOL_GRANT_SIGNING_KEY",
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="replace an existing .env")
    args = parser.parse_args()
    target = ROOT / ".env"
    if target.exists() and not args.force:
        print(".env already exists; leaving it unchanged")
        return 0
    lines = []
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        name = line.split("=", 1)[0]
        lines.append(f"{name}={secrets.token_urlsafe(48)}" if name in GENERATED else line)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {target} with generated local secrets")
    return 0


if __name__ == "__main__":
    sys.exit(main())
