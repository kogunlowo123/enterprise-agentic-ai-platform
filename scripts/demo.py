"""Run the demonstration scenarios against a running stack and write an evidence bundle.

    python scripts/demo.py --base-url http://127.0.0.1:8080 [--restart-cmd "..."]

Exit codes: 0 all scenarios passed, 1 a scenario failed, 2 the stack was not reachable.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import traceback
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "packages"), str(ROOT)]

from enterprise_ai_contracts import CONTRACT_VERSION  # noqa: E402
from tests.acceptance import scenarios  # noqa: E402


def load_env() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip())


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.environ.get("PLATFORM_BASE_URL", "http://127.0.0.1:8080"))
    parser.add_argument("--restart-cmd", default=os.environ.get("EAIP_ACCEPTANCE_RESTART_CMD"))
    parser.add_argument("--out", type=Path, default=ROOT / "evidence")
    args = parser.parse_args()
    load_env()
    secret = os.environ.get("EAIP_AUTH_HS256_SECRET")
    if not secret:
        print("EAIP_AUTH_HS256_SECRET is not set; run scripts/bootstrap_env.py", file=sys.stderr)
        return 2
    api = scenarios.Api(
        args.base_url,
        secret,
        issuer=os.environ.get("EAIP_AUTH_ISSUER", "https://idp.local.invalid/"),
        audience=os.environ.get("EAIP_AUTH_AUDIENCE", "enterprise-agentic-ai-platform"),
    )
    try:
        api.wait_ready(timeout=120)
    except TimeoutError as exc:
        print(f"stack not reachable at {args.base_url}: {exc}", file=sys.stderr)
        return 2

    plan = [
        ("approved_write", lambda: scenarios.approved_write(api, restart_command=args.restart_cmd)),
        ("denied_tool", lambda: scenarios.denied_tool(api)),
        ("policy_rejection", lambda: scenarios.policy_rejection(api)),
        ("budget_stop", lambda: scenarios.budget_stop(api)),
        ("access_controls", lambda: scenarios.access_controls(api)),
        ("audit_integrity", lambda: scenarios.audit_integrity(api)),
    ]
    results: dict[str, object] = {}
    failed = False
    for name, run in plan:
        try:
            results[name] = {"passed": True, "evidence": run()}
            print(f"PASS  {name}")
        except Exception as exc:
            failed = True
            results[name] = {"passed": False, "error": f"{type(exc).__name__}: {exc}"}
            print(f"FAIL  {name}: {exc}", file=sys.stderr)
            traceback.print_exc()
    api.close()

    bundle = {
        "generated_at": datetime.now(UTC).isoformat(),
        "base_url": args.base_url,
        "model_provider": "mock (deterministic; token counts and costs are simulated)",
        "data": "synthetic",
        "versions": {
            "contract": CONTRACT_VERSION,
            "prompt_lock_sha256": sha256_file(ROOT / "prompts" / "manifests" / "prompts.lock.json"),
            "tool_policy_sha256": sha256_file(ROOT / "config" / "tool_policy.yaml"),
            "model_aliases_sha256": sha256_file(ROOT / "packages/model_gateway/aliases/aliases.yaml"),
        },
        "scenarios": results,
    }
    target = args.out / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target.mkdir(parents=True, exist_ok=True)
    (target / "bundle.json").write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"evidence bundle: {target / 'bundle.json'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
