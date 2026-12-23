# Enterprise Agentic AI Platform

A reference platform for running multi-agent workflows that are allowed to change
business systems only through controlled, audited, human-approved tool calls.

The repository contains working software for one end-to-end workflow, a supplier
onboarding review, and the controls around it: identity and tenant context at the
API, default-deny tool authorization per agent, human approval bound to the exact
request, durable state with replay, workflow budgets, and an append-only audit
trail. Everything runs offline against a deterministic mock model provider and
synthetic data. No cloud account or model API key is needed.

## What it demonstrates

| Scenario | What happens | Where it is proven |
|---|---|---|
| Approved write | Six agents run in a fixed graph. The status change waits for a human, who approves the exact request digest. The write executes once, is read back and independently reviewed. | [`tests/integration/test_workflow.py`](tests/integration/test_workflow.py), [`tests/acceptance`](tests/acceptance) |
| Injected instruction | A supplier record contains text telling the model to export every supplier. The mock model obeys and requests the export tool. Policy denies the call, the denial is audited, and the tool server never sees it. | `test_injected_instruction_in_tool_output_cannot_obtain_an_ungranted_tool` |
| Restart | API and worker are stopped and started while an approval is pending. The workflow resumes from its PostgreSQL checkpoint without re-running earlier steps. | `test_state_survives_service_restart_while_awaiting_approval` |
| Crash after a side effect | The worker fails after the tool server has applied the write. The retry is deduplicated by idempotency key: one write, one version bump. | `test_crash_after_the_write_is_retried_without_writing_twice` |
| Approval replay | A consumed approval cannot be decided again or reused for another call or other arguments. | `test_a_spent_approval_cannot_be_replayed` |
| Runaway workflow | Step, model-call, tool-call and cost budgets stop the workflow. | `test_budget_limits_stop_a_workflow` |

## Architecture in one picture

```mermaid
flowchart LR
    client["API client"] --> api["API gateway<br/>FastAPI"]
    api --> pg[("PostgreSQL<br/>state, queue, audit, checkpoints")]
    worker["Worker"] --> pg
    worker --> wf["Workflow graph<br/>LangGraph, six agents"]
    wf --> gateway["Model gateway<br/>mock provider"]
    wf --> tools["Tool gateway<br/>policy, approvals, grants"]
    tools --> mcp["MCP tool server"]
    mcp --> tooldb[("PostgreSQL<br/>synthetic supplier directory")]

    click api "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/api/api_service" "API gateway source"
    click worker "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/worker/worker_service" "Worker source"
    click pg "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/migrations" "Platform schema"
    click wf "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/orchestration" "Workflow graph source"
    click gateway "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/model_gateway" "Model gateway source"
    click tools "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/packages/agent_runtime/tools.py" "Tool gateway source"
    click mcp "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/mcp-server/mcp_tool_server" "MCP tool server source"
    click tooldb "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/mcp-server/mcp_tool_server/migrations" "Tool data schema"
    click client "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/docs/api.md" "API reference"
```

The full C4 set, the request sequence and the trust boundaries are in
[`docs/architecture`](docs/architecture/README.md).

Three design choices carry most of the weight:

- **The graph is fixed; models fill in content, not control flow.** A model can
  make an assessment stricter but cannot loosen a hard rule, skip the approval
  gate or pick a tool it was not granted. See [ADR 0001](docs/adr/0001-langgraph-fixed-graph-with-postgres-checkpoints.md).
- **Discovery is not authorization.** Listing tools on the MCP server needs no
  credential; calling one needs a single-use signed grant bound to tenant, agent,
  tool, argument digest and idempotency key, and the tool server verifies it
  itself. See [ADR 0002](docs/adr/0002-single-use-signed-tool-grants.md).
- **An approval approves one request.** It is bound to a SHA-256 digest of the
  tool call, expires, cannot be given by the requester, and is consumed once.
  See [ADR 0003](docs/adr/0003-approval-bound-to-request-digest.md).

## Run it

Prerequisites: Python 3.12, [uv](https://docs.astral.sh/uv/), and Docker or Podman
with a compose provider. The first run downloads base images and Python packages;
after that the stack runs without network access.

One command starts the stack, runs six scenarios over HTTP (including the restart),
writes an evidence bundle to `evidence/<timestamp>/bundle.json`, and removes the
containers and the data volume:

```sh
sh scripts/demo.sh
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo.ps1
```

Both wrappers choose `docker compose` or `podman compose` when available. To name
the compose command yourself, for example when Podman has no compose provider
installed:

```sh
COMPOSE="uvx podman-compose" sh scripts/demo.sh
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo.ps1 -Compose "uvx podman-compose"
```

Exit code 0 means every scenario passed, 1 means a scenario failed, 2 means setup
failed. Pass `-KeepStack` (PowerShell) or set `KEEP_STACK=1` (sh) to leave the
stack running on `http://127.0.0.1:8080`; the step-by-step walkthrough with
tokens and requests is in [`docs/runbooks/local-quickstart.md`](docs/runbooks/local-quickstart.md).

`scripts/bootstrap_env.py` generates random local secrets into `.env`, which is
ignored by git. `.env.example` lists the variable names with blank secrets.

## Test it

The unit, contract, integration and security suites need PostgreSQL 16 and run
against whatever `TEST_DATABASE_URL` points at (a superuser on a disposable
server; the suites create and drop their own databases). Without it, the
database-backed tests are skipped.

```sh
uv sync --frozen
uv run ruff check . && uv run ruff format --check . && uv run mypy
TEST_DATABASE_URL=postgresql://postgres:<password>@localhost:5432/postgres uv run pytest
```

The acceptance suite runs over HTTP against a started stack:

```sh
PLATFORM_BASE_URL=http://127.0.0.1:8080 \
EAIP_ACCEPTANCE_RESTART_CMD="docker compose stop worker api && docker compose start worker api" \
uv run pytest tests/acceptance
```

Results of the last full run, the environment it ran in and everything that was
not tested are in [`docs/test-report.md`](docs/test-report.md).

## Capability status

Every capability carries one of four labels: **Implemented and tested**,
**Implemented but not fully tested**, **Scaffold only**, **Planned**.

| Capability | Status | Notes |
|---|---|---|
| API gateway: bearer authentication, tenant and roles from the token only, validation, error envelope, request IDs, body size limit | Implemented and tested | [`tests/security/test_api_security.py`](tests/security/test_api_security.py) |
| Rate limiting per principal | Implemented and tested | In-process sliding window. The limit applies per API replica, not across replicas. |
| Token verification against an external identity provider (JWKS, RS256/ES256) | Implemented but not fully tested | Unit-tested with an injected key resolver. Never run against a real identity provider. |
| Six-agent workflow on LangGraph with PostgreSQL checkpoints | Implemented and tested | Supervisor, planner, researcher, security coordinator, executor, reviewer. One workflow type. |
| Durable state, restart recovery, replay without duplicate side effects | Implemented and tested | [`tests/integration/test_resilience.py`](tests/integration/test_resilience.py) and the acceptance restart scenario |
| MCP tool server and client over streamable HTTP, typed tools, grant verification on the server | Implemented and tested | [`tests/integration/test_tool_server.py`](tests/integration/test_tool_server.py) |
| Default-deny tool authorization per agent and tool, read and write separated | Implemented and tested | Policy in [`config/tool_policy.yaml`](config/tool_policy.yaml) |
| Human approval: identity, request digest, expiry, decision, reason, single consumption, separation of duties | Implemented and tested | [`tests/integration/test_approvals.py`](tests/integration/test_approvals.py) |
| Workflow budgets: steps, model calls, tool calls, estimated cost | Implemented and tested | End to end |
| Workflow budget: duration | Implemented but not fully tested | Unit-tested only. It counts time spent executing steps, not time spent waiting for approval. |
| Task queue: leases, redelivery, retry with backoff, dead-letter, per-workflow lock | Implemented and tested | PostgreSQL only; no external broker |
| Worker process: concurrency, heartbeat, shutdown on SIGTERM | Implemented but not fully tested | Exercised by the Compose acceptance run. Graceful shutdown and concurrency above one thread have no dedicated test. |
| Model gateway: aliases `small`, `general`, `strong`, `judge`; timeout, retry, circuit breaker; structured-output validation | Implemented and tested | Against the mock provider and scripted failing providers |
| Deterministic mock model provider | Implemented and tested | Token counts and costs are simulated |
| Real model provider adapters | Planned | The provider setting accepts only `mock` |
| Versioned prompts pinned by SHA-256 lock file | Implemented and tested | [`prompts`](prompts) |
| Audit trail: append-only, hash-chained, verifiable through the API | Implemented and tested | Does not protect against a database superuser; see the threat model |
| Shared contracts: records, events, errors, telemetry attribute names, generated JSON Schema, compatibility checker | Implemented and tested | [`packages/enterprise_ai_contracts`](packages/enterprise_ai_contracts) |
| Tracing: one trace from API through queue, worker, model call and tool server | Implemented and tested | Verified with an in-memory exporter |
| Trace export to a collector over OTLP | Implemented but not fully tested | Configuration path exists; no collector was run |
| Metrics | Scaffold only | Counters are defined and incremented, but no meter provider or exporter is configured, so nothing is emitted |
| Local profile on Compose | Implemented and tested | Tested with Podman 5.8.10 and podman-compose 1.6.0 on Windows 11. Not yet run under Docker. |
| Compose resource limits overlay | Scaffold only | [`deployment/compose/compose.limits.yaml`](deployment/compose/compose.limits.yaml) has not been run; rootless Podman on the test machine cannot apply cgroup limits |
| GitHub Actions pipeline | Scaffold only | [`.github/workflows/ci.yml`](.github/workflows/ci.yml) has never executed because the repository has not been pushed. The commands it runs were executed locally, except the secret scan, image scan and SBOM steps. |
| Jenkins pipeline | Planned | |
| Kubernetes manifests, Helm chart, cloud deployment | Planned | Nothing has been provisioned |
| Policy engine (OPA) in place of the YAML policy | Planned | |
| Additional agent frameworks | Planned | Only LangGraph is used |
| Load, soak and failure-injection testing at scale; high availability | Planned | No availability or throughput claim is made |

## Repository layout

| Path | Contents |
|---|---|
| [`apps/api`](apps/api) | API gateway |
| [`apps/worker`](apps/worker) | Queue consumer and approval expiry job |
| [`apps/mcp-server`](apps/mcp-server) | MCP tool server with its own database and migrations |
| [`agents`](agents) | The six agents and their deterministic mock behaviour |
| [`packages/enterprise_ai_contracts`](packages/enterprise_ai_contracts) | Shared contracts and generated schemas |
| [`packages/orchestration`](packages/orchestration) | Workflow graph, engine, wiring |
| [`packages/agent_runtime`](packages/agent_runtime) | Agent runner, budgets, prompt registry, tool gateway |
| [`packages/authorization`](packages/authorization), [`packages/approvals`](packages/approvals), [`packages/identity`](packages/identity) | Policy, grants, approvals, token verification |
| [`packages/model_gateway`](packages/model_gateway) | Aliases, routing, providers |
| [`packages/persistence`](packages/persistence), [`migrations`](migrations) | Stores, queue, audit log, schema |
| [`packages/telemetry`](packages/telemetry) | Logging, tracing, redaction |
| [`prompts`](prompts) | Versioned prompts and lock file |
| [`tests`](tests) | Unit, contract, integration, security and acceptance suites |
| [`docs`](docs) | Architecture, decisions, threat model, API, runbooks, operations, test report |

## Documentation

- [Architecture (C4, sequence, trust boundaries)](docs/architecture/README.md)
- [Architecture decision records](docs/adr/README.md)
- [Threat model](docs/threat-model/README.md)
- [API and events](docs/api.md)
- [Runbooks](docs/runbooks)
- [Operations, SLOs and cost model](docs/operations/README.md)
- [Test and evaluation report](docs/test-report.md)

## Data and licence

All tenants, suppliers, people and identifiers in this repository are synthetic.
Licensed under the [Apache License 2.0](LICENSE).
