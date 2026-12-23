"""Regenerate or verify ``prompts/manifests/prompts.lock.json``.

python scripts/lock_prompts.py           # rewrite the lock file
python scripts/lock_prompts.py --check   # fail if the lock file is stale
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "packages"), str(ROOT)]

from agent_runtime.prompts import LOCK_FILE, build_lock  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    prompts_root = ROOT / "prompts"
    rendered = json.dumps(build_lock(prompts_root), indent=2, sort_keys=True) + "\n"
    target = prompts_root / LOCK_FILE
    if args.check:
        if not target.exists() or target.read_text(encoding="utf-8") != rendered:
            print("prompts.lock.json is out of date; run scripts/lock_prompts.py", file=sys.stderr)
            return 1
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(rendered, encoding="utf-8", newline="\n")
    print(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
