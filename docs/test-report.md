# Test and evaluation report

Status of the flagship MVP acceptance gate as of 2026-12-23. All seven gate items are met. Nothing in this
report was measured against a real model provider, a cloud service or
production data.

## Environment

| Item | Value |
|---|---|
| Host | Windows 11 Pro, x86-64 |
| Container engine | Podman 5.8.10 (rootless, WSL machine), podman-compose 1.6.0 |
| Python | 3.12 (host 3.12.10; `python:3.12-slim` images) |
| Database | PostgreSQL 16 (`postgres:16-alpine`) |
| Key libraries | FastAPI 0.168, Pydantic 2.14, LangGraph 1.3.6, langgraph-checkpoint-postgres 3.3.0, MCP Python SDK 1.30.0, psycopg 3.3, OpenTelemetry 1.46 |
| Model provider | Deterministic mock. Token counts and costs are simulated. |
| Data | Synthetic tenants `acme` and `globex`, synthetic suppliers |

Two facts about this environment shape how the suites were run:

- The host's Application Control policy blocks the native library that psycopg
  loads, so anything that talks to PostgreSQL cannot run directly on the host.
  Lint, type checks and the unit, contract, integration and security suites were
  run inside the `dev` image built from the repository's `Dockerfile`, with the
  working tree mounted and a PostgreSQL 16 container on the same network. The
  acceptance suite and the demo scripts use HTTP only and ran on the host.
- Docker is not installed on the test machine. Locally the Compose stack was run
  with Podman; under Docker it runs in CI on a GitHub-hosted Ubuntu runner.

## Commands and results

Static checks and the four in-process suites, inside the `dev` image:

```sh
podman build --target dev -t eaip-dev:local .
podman run --rm --network <net> -v "<repo>:/app" \
  -e TEST_DATABASE_URL=postgresql://postgres:<password>@<postgres>:5432/postgres \
  eaip-dev:local sh -c "ruff check . && ruff format --check . && mypy && pytest"
```

| Check | Result |
|---|---|
| `ruff check .` | Passed |
| `ruff format --check .` | 127 files formatted |
| `mypy` (strict) | No issues in 65 source files |
| `python -m enterprise_ai_contracts.export --check` | No drift |
| `python scripts/lock_prompts.py --check` | No drift |
| `python scripts/export_openapi.py --check` | No drift |
| `pip-audit` | No known vulnerabilities |
| `gitleaks dir` 8.30.1 over the files git would track | No leaks, after one token-shaped test literal was replaced (see defects) |
| `pytest tests/unit` | 112 passed |
| `pytest tests/contract` | 31 passed |
| `pytest tests/integration` | 58 passed |
| `pytest tests/security` | 25 passed |
| `pytest` (all of the above; acceptance skipped without a stack) | 226 passed, 7 skipped, 39 s |

Acceptance suite against the running Compose stack, on the host:

```sh
PLATFORM_BASE_URL=http://127.0.0.1:8080 \
EAIP_ACCEPTANCE_RESTART_CMD="podman stop <worker> <api> && podman start <worker> <api>" \
uv run pytest tests/acceptance
```

Result: 7 passed in 21 s on the final build.

One-command demonstration from a clean copy (a new directory holding only the
files git would track, with no `.env` and no virtual environment):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo.ps1 -Compose "uvx podman-compose"
```

Result: exit code 0 in 93 s with images already built; six of six scenarios
passed; containers, network and volume removed afterwards. `scripts/demo.sh`
with `COMPOSE="uvx podman-compose"` gave the same result from the working tree.

## Acceptance gate

| Gate item | Result | Evidence |
|---|---|---|
| A clean clone starts API, worker, PostgreSQL and the local MCP server through Compose | Met: Podman locally, Docker Compose from a fresh checkout in CI | Clean-copy demo run above. A copy of the working tree stood in for a clone because nothing has been committed. |
| A deterministic workflow passes through all six agents using the mock provider | Met | `test_six_agent_workflow_completes_after_human_approval`, `test_audit_trail_records_every_agent_tool_model_and_approval_event`; acceptance `approved_write` (7 steps, 8 model calls, 5 tool calls, 44 events, 11 checkpoints) |
| A read-only tool call succeeds within its scope; an unauthorized call is denied and audited | Met | `test_valid_grant_reads_only_the_granted_tenant`, `test_injected_instruction_in_tool_output_cannot_obtain_an_ungranted_tool`; acceptance `denied_tool` |
| A write pauses for human approval, is bound to the exact request digest and cannot be replayed | Met | `test_decision_requires_the_exact_request_digest`, `test_approve_then_consume_once`, `test_a_spent_approval_cannot_be_replayed`, `test_policy_change_after_approval_still_blocks_the_write` |
| State survives a process restart and replay does not duplicate side effects | Met | `test_workflow_state_survives_a_full_restart_of_api_and_worker`, `test_crash_after_the_write_is_retried_without_writing_twice`, `test_redelivered_resume_task_does_not_repeat_side_effects`; acceptance restart scenario against real containers |
| Step, time and tool budgets stop runaway workflows | Met for steps, model calls, tool calls and cost end to end. The duration budget is unit-tested only. | `test_budget_limits_stop_a_workflow`, `tests/unit/test_budget.py` |
| Contract, unit, integration, security and acceptance tests run in CI | Met | [Run 51383495686](https://github.com/kogunlowo123/enterprise-agentic-ai-platform/actions/runs/51383495686) on `main`: static checks, the four suites against a PostgreSQL service, the Compose acceptance scenarios with a stop and start of API and worker, dependency audit, secret scan, image scan and SBOM all passed. |

The step-by-step sequence in
[`runbooks/local-quickstart.md`](runbooks/local-quickstart.md) (token minting,
then `curl` and `jq` for submit, approve, result, events, history and chain
verification) was also executed against the running stack, with `curl` and `jq`
run from a container on the host network because `jq` is not installed on the
host. Every expected value was observed.

The clean-copy demo ran before the last code change (the recovery of lost
follow-up writes, below). After that change the full in-process suite, the
acceptance suite and the quickstart sequence were run again on a rebuilt
image; the clean-copy demo itself was not repeated.

## CI

The first run on GitHub failed in the supply-chain job because the image scan
action was referenced by a tag that does not exist; the other three jobs passed.
After that was corrected, two consecutive runs passed all four jobs. The
acceptance job starts the stack with Docker Compose and the resource limits
overlay, which is the first execution of either. The step that compares
contract schemas with the base branch runs only on pull requests and has not
executed.

## Evidence from the clean-copy run

`scripts/demo.py` writes `evidence/<timestamp>/bundle.json` (ignored by git).
Summary of the run at 2026-12-23T16:03Z:

| Scenario | Outcome |
|---|---|
| `approved_write` | `completed`, `status_updated`; services stopped and started while awaiting approval; requester's own approval attempt 403; second decision 409 |
| `denied_tool` | `supplier_directory_export_all` denied by policy, reason "agent is not granted this tool"; workflow assessed high risk and ended `rejected` after the approver denied |
| `policy_rejection` | `rejected`, `screening_hit`, no approval requested |
| `budget_stop` | `failed`, `budget_exceeded: max_steps` after exactly 2 steps |
| `access_controls` | no token 401, malformed token 401, other tenant 404 (workflow and events), requester listing approvals 403 |
| `audit_integrity` | chain valid over 145 events |

Pinned inputs recorded in the bundle: contract 1.0.0, and SHA-256 digests of the
prompt lock file, the tool policy and the model alias table.

## Defects found and fixed during testing

- A request body sent with chunked transfer encoding that exceeded the size
  limit produced 500 instead of 413. The middleware now discards the partial
  response and returns the error envelope.
- The API mapped a 400 from the framework (unparseable JSON) to `internal`. It
  now maps to `validation_failed`.
- The MCP client used a deprecated transport entry point; it now uses
  `streamable_http_client` with an explicit HTTP client and timeout.
- If the API stopped after storing a workflow or an approval decision but before
  writing the audit event and the queue task, the event was never written, and
  a decided approval left its workflow waiting until expiry. Both follow-up
  writes are now idempotent with deterministic event ids: a retried submission
  rewrites them, and the worker repairs decisions
  (`test_submit_retry_repairs_a_workflow_stored_without_its_event_or_task`,
  `test_decision_committed_without_its_event_or_task_is_recovered`).
- A review after the first push found three access-control gaps, all fixed with
  tests: chain verification was open to any tenant holding `audit.read` (now the
  operator role `platform.audit`); an idempotency key was not bound to the
  caller, so another user in the tenant who guessed a key received that
  workflow's record (now a conflict, and the budget is part of the comparison);
  and the tool server did not enforce single use of a grant (it now records
  each grant id and refuses a second presentation).
- A unit test held a token-shaped string literal that the secret scanner
  flagged. It was never a credential; the test now builds the value at run time.
- Under rootless Podman, CPU and memory limits in `compose.yaml` prevented the
  application containers from starting. The limits moved to an overlay file.
- `podman restart` refuses a container whose one-shot migration dependencies
  have exited. The demo and acceptance suite stop and start the services instead.

## Not tested, and known limitations

- **CI.** Actions are pinned by tag, not by commit digest. The pull-request
  compatibility step has not executed. Branch protection is not configured.
- **Real models.** The mock model is deterministic and, in the injection
  scenario, deliberately obedient to the injected text. The tests show that the
  platform's controls hold when the model misbehaves. They say nothing about how
  often a real model would misbehave, about answer quality, or about real cost
  and latency.
- **External identity provider.** JWKS verification is unit-tested with an
  injected key resolver only. The local profile uses a shared HS256 secret.
- **Tool grants use a shared HS256 key** between the platform and the tool
  server, so the tool server could mint grants. Asymmetric signing is planned.
  Each grant is accepted once by the tool server, but a grant captured in
  transit before its first use is not bound to the connection presenting it.
- **Duration budget** is unit-tested only and measures execution time, not time
  spent waiting for a human.
- **Metrics are not exported**, and trace export over OTLP was not run against a
  collector.
- **Rate limiting is per API replica** and applies after authentication, so
  unauthenticated requests are not limited by the platform.
- **The policy version that produced a tool decision is not recorded** in the
  audit event or the tool ledger.
- **`/v1/audit/verify` scans the whole chain inline.** It is restricted to the
  `platform.audit` operator role.
- **A dead-lettered task cannot be re-driven.** The workflow is already
  terminal; recovery is a new submission and a new approval.
- **A submission that crashes before its audit event is written and is never
  retried by the client** stays without a `workflow.started` event and without
  a task.
- **Worker.** Leases are not renewed while a task runs; a task that outlives its
  lease is redelivered, which the idempotency design tolerates but which wastes
  work. Graceful shutdown has no dedicated test.
- **Tenant isolation is enforced in SQL predicates**, not by PostgreSQL row-level
  security. Each database has one application role, which also runs migrations.
- **No load, soak or large-scale failure-injection testing.** No throughput,
  latency or availability figure is claimed.
- **One workflow type.** The planner's plan is validated against the fixed graph;
  plans are not executed dynamically.
- **Runbook procedures** for backup, restore and secret rotation describe the
  production profile and have not been executed.
