# Operations

What the platform emits, what to measure, how it fails, what it costs to run
and what is missing before it could be operated in production.

No load test, soak test or failure-injection exercise against a running
stack has been performed. No service level objective has a numeric target.
Figures in this document are configuration values read from the code, not
measurements, unless stated otherwise.

Status phrases follow the definitions in the
[architecture overview](../architecture/README.md).

## 1. Service level indicators and proposed objectives

The indicators below are the ones the system's design makes meaningful. For
each, the table says where the data would come from today. Targets are
deliberately absent: setting one requires a baseline, and none has been
measured.

| # | Indicator | Definition | Data source available today | Proposed objective |
|---|---|---|---|---|
| 1 | API availability | Share of API requests that do not end in a 5xx response | `status` field of the `api.access` log line | To be set after a baseline exists |
| 2 | API latency | Distribution of `duration_ms` per route for `POST /v1/workflows` and `POST /v1/approvals/{id}/decision` | `api.access` log line; span duration when traces are exported | To be set after a baseline exists |
| 3 | Time to first step | Time from workflow creation to the first `agent.step.started` event | `workflows.created_at` and `audit_events.occurred_at` | To be set after a baseline exists |
| 4 | Automated processing time | Time from creation to `awaiting_approval` or to a terminal state when no approval is needed; and from decision to terminal state | `audit_events` timestamps | To be set after a baseline exists |
| 5 | Workflow failure rate | Share of workflows ending `failed`, by error code. `rejected` is a business outcome and is not a failure | `workflows.status` and `workflows.error`; counter `enterprise_ai.workflows.finished` once metrics are exported | To be set after a baseline exists |
| 6 | Dead-letter rate | Tasks reaching `dead` per period | `tasks.status`; counter `enterprise_ai.tasks.dead_lettered` once exported | Proposed: any dead-lettered task is investigated |
| 7 | Queue delay | Age of the oldest runnable task | SQL on `tasks` (section 6) | To be set after a baseline exists |
| 8 | Write correctness | Every row in `write_ledger` has a matching consumed approval and exactly one `tool.executed` event | Reconciliation queries in the [incident runbook](../runbooks/incident-response.md#6-suspected-unauthorised-or-duplicated-write-sev1) | Proposed: no exceptions |
| 9 | Audit integrity | `GET /v1/audit/verify` returns `valid: true` | The endpoint | Proposed: always true; any failure is a SEV1 incident |
| 10 | Policy denial rate | Share of tool decisions that are denials, by tool | `tool.denied` audit events; counter `enterprise_ai.tool.decisions` once exported | No target; a change in the rate is a signal to investigate |

Approval waiting time (creation to decision) is a property of the human
process, not of the service, and is excluded from service objectives. It is
bounded by the approval lifetime (default 900 seconds).

Status: indicators 3, 4, 7, 8 and 9 can be computed from data the system
already stores. Indicators that depend on exported metrics are blocked on
section 2. No dashboard, alert rule or objective exists (**Planned**).

## 2. Metrics

Four counters are defined in
[`packages/telemetry`](../../packages/telemetry/__init__.py) through the
OpenTelemetry metrics API.

| Counter | Incremented when | Attributes |
|---|---|---|
| `enterprise_ai.workflows.finished` | The `finalize` node runs | `status` (`completed`, `rejected`, `failed`), `code` (outcome code) |
| `enterprise_ai.tool.decisions` | The tool gateway evaluates policy for a read call or a write proposal | `enterprise_ai.tool.name`, `enterprise_ai.tool.decision` (`true` or `false`) |
| `enterprise_ai.model.tokens` | A model call returns valid output | `direction` (`input`, `output`), `enterprise_ai.model.alias` |
| `enterprise_ai.tasks.dead_lettered` | A consumer claims a task that is out of attempts | none |

**These counters are not exported.** No `MeterProvider`, metric reader or
exporter is configured anywhere in the code, so the instruments bind to
OpenTelemetry's default no-op provider and their values are discarded. The
instrumentation points exist and are executed; nothing can read them. Status:
**Implemented but not fully tested** (no test reads a counter value). Wiring
a meter provider and an OTLP metric exporter is **Planned**.

Further gaps:

- A workflow that fails by dead-lettering does not pass through `finalize`,
  so it is counted by `enterprise_ai.tasks.dead_lettered` but not by
  `enterprise_ai.workflows.finished`.
- `enterprise_ai.tool.decisions` counts the policy decision in the platform.
  A refusal by the tool server and the policy re-check before a write are
  not counted.
- There are no histograms (request duration, step duration, queue delay) and
  no gauges (queue depth, pending approvals).
- Estimated cost is not a metric; it is in `cost.usage.recorded` audit
  events.

## 3. Traces

Spans are created in every service whether or not an exporter is configured.
When `EAIP_OTEL_EXPORTER_OTLP_ENDPOINT` is set, each service exports spans by
OTLP over HTTP to `<endpoint>/v1/traces` through a batch processor. With no
endpoint, spans are not exported, but trace ids still appear in logs and
audit events.

Service names: `agentic-api`, `agentic-worker`, `mcp-tool-server`.

| Span name | Service | Attributes set |
|---|---|---|
| `<METHOD> <path>` (for example `POST /v1/workflows`) | api | `enterprise_ai.request.id`; after authentication `enterprise_ai.tenant.id`, `enterprise_ai.principal.id` |
| `workflow.run` | worker | `enterprise_ai.workflow.id`, `enterprise_ai.workflow.type`, `enterprise_ai.tenant.id`, `enterprise_ai.request.id` |
| `agent.step <name>` (for example `agent.step executor.apply`) | worker | `enterprise_ai.agent.id`, `enterprise_ai.workflow.id`, `enterprise_ai.tenant.id`, `enterprise_ai.agent.step` |
| `agent.model_call` | worker | `enterprise_ai.agent.id`, `enterprise_ai.prompt.id` |
| `model.invoke` | worker | `enterprise_ai.model.alias`, `gen_ai.system`, `gen_ai.request.model`, `enterprise_ai.prompt.id`, `enterprise_ai.prompt.version`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `enterprise_ai.model.simulated` |
| `tool.call` | worker | `enterprise_ai.agent.id`, `enterprise_ai.tool.name`, `enterprise_ai.tool.capability`, `enterprise_ai.tool.invocation_id`, `enterprise_ai.tool.deduplicated` |
| `tool.execute` | mcp-server | `enterprise_ai.tool.name`, `enterprise_ai.tool.capability`; after the grant verifies `enterprise_ai.tenant.id`, `enterprise_ai.agent.id`, `enterprise_ai.tool.invocation_id` |

The span path in the API uses the raw request path, so a path containing a
workflow or approval id produces a distinct span name per id. A backend that
indexes span names should group these by route.

On failure a span's status is set to error with the exception class name
only; the exception message is not attached.

Propagation:

- The API continues an inbound `traceparent` header if the client sends one.
- On submission the API stores the request's `traceparent` in the workflow
  row. The worker runs every task for that workflow, including resumes after
  an approval, as a child of that stored context. One trace therefore covers
  submission and all agent, model and tool spans. The approver's decision
  request is a separate trace; its trace id is in the `tool.approved` or
  `tool.denied` audit event.
- The MCP client sends `traceparent` to the tool server, which continues it.

Span attributes are identifiers, counts and digests. Prompts, tool
arguments, tool results and credentials are never set as attributes.

Status: span creation, attributes and cross-service propagation are
**Implemented and tested** with an in-memory span processor
(`tests/integration/test_workflow.py::test_one_trace_spans_api_worker_model_and_tool_server`,
`tests/security/test_telemetry_hygiene.py::test_span_attributes_carry_identifiers_only`).
The OTLP export path is **Implemented but not fully tested**: no collector
has received spans from this code. Collector, trace storage and dashboards
are **Planned**.

## 4. Logs

Every service writes one JSON object per line to standard output
([`JsonLogFormatter`](../../packages/telemetry/__init__.py)). Keys are
sorted.

| Field | Present | Content |
|---|---|---|
| `timestamp` | always | ISO 8601, UTC |
| `level` | always | `INFO`, `WARNING`, `ERROR`, ... |
| `logger` | always | Logger name |
| `message` | always | Message text after redaction |
| `trace_id`, `span_id` | when logged inside a span | Lower-case hex, 32 and 16 characters |
| `exception` | when an exception is logged | Formatted traceback after redaction |
| any `extra` field | per call site | See below |

Example (synthetic values):

```json
{"duration_ms": 12.4, "level": "INFO", "logger": "api.access", "message": "request", "method": "POST", "path": "/v1/workflows", "request_id": "3f2b8c1e-7a55-4d0e-9d1c-0c2a6f1b9e77", "span_id": "5b8aa5a2d2c872e8", "status": 202, "timestamp": "2026-01-15T10:22:31.418000+00:00", "trace_id": "0af7651916cd43dd8448eb211c80319c"}
```

Log lines the code emits:

| Logger | Message | Level | Extra fields |
|---|---|---|---|
| `api.access` | `request` | INFO | `request_id`, `method`, `path`, `status`, `duration_ms` |
| `api_service.main` | `unhandled error` | ERROR | `request_id`, `exception` |
| `worker_service.main` | `worker started` | INFO | `concurrency` |
| `worker_service.main` | `shutdown requested` | INFO | `signal` |
| `worker_service.main` | `worker stopped` | INFO | — |
| `worker_service.main` | `consumer loop error` | ERROR | `owner`, `exception` |
| `worker_service.main` | `maintenance loop error` | ERROR | `exception` |
| `worker_service.consumers` | `workflow task settled` | INFO | `workflow_id`, `kind`, `status` |
| `worker_service.consumers` | `workflow task failed` | ERROR | `workflow_id`, `task_id`, `attempt`, `exception` |
| `worker_service.consumers` | `task dead-lettered` | ERROR | `workflow_id`, `task_id` |
| `worker_service.jobs` | `approval expired` | INFO | `approval_id`, `workflow_id` |

The two `*.main` modules name their logger after the module. When a service
is started as `python -m api_service.main` or `python -m worker_service.main`,
as the image does, that module runs as `__main__`, so the `logger` field of
those lines reads `__main__` rather than the module path shown above.

uvicorn's own access log is disabled in the API and the tool server. The
tool server writes no per-call log line; its record of calls is the
`tool_access_log` table.

Redaction, applied to the message, to every extra field and to tracebacks:

- A value whose key matches `authorization`, `password`, `passwd`, `secret`,
  `token`, `api_key`, `signing_key`, `grant`, `cookie`, `dsn` or
  `database_url` (case-insensitive, anywhere in the key) is replaced with
  `[REDACTED]`.
- Inside strings: `Bearer <value>`, anything shaped like a JWT, and the
  password part of a URL with credentials are replaced.

Redaction is pattern-based. A secret logged under an unrelated key and not
shaped like a bearer token, JWT or URL credential would not be caught; the
primary control is that the code does not log secrets or payloads.

Status: **Implemented and tested**
(`tests/unit/test_telemetry.py::test_log_formatter_emits_json_and_redacts_message_and_extras`,
`tests/security/test_telemetry_hygiene.py::test_logs_contain_no_credentials_or_grants`).
Log shipping, retention and search are **Planned**.

## 5. Audit events

The audit trail is the system of record for what happened in a workflow and
is separate from logs. Events emitted by this repository:

`workflow.started`, `workflow.completed`, `workflow.failed`,
`agent.step.started`, `agent.step.completed`, `model.invoked`,
`cost.usage.recorded`, `tool.requested`, `tool.denied`,
`tool.approval.requested`, `tool.approved`, `tool.executed`.

Defined in the contracts but not emitted here: `retrieval.performed`,
`evaluation.completed`, `security.finding.raised`.

Read them with `GET /v1/workflows/{id}/events` (role `audit.read`), paged by
`cursor` and `limit` (maximum 200).

## 6. Capacity

### Configured limits

| Limit | Default | Compose value | Setting |
|---|---|---|---|
| Worker consumer threads per worker process | 2 | 2 | `EAIP_WORKER_CONCURRENCY` (1 to 32) |
| Task lease | 60 s | 60 s | `EAIP_WORKER_LEASE_SECONDS` |
| Idle poll interval | 0.5 s | 0.5 s | `EAIP_WORKER_POLL_SECONDS` |
| Task attempts before dead-letter | 3 | 3 | `EAIP_WORKER_MAX_ATTEMPTS` |
| Database connections per API or worker process | up to 10 | up to 10 | fixed in `Database` |
| Database connections for the tool server | up to 5 | up to 5 | fixed in `server.py` |
| Requests per principal per window | 60 per 60 s | 120 per 60 s | `EAIP_RATE_LIMIT_REQUESTS`, `EAIP_RATE_LIMIT_WINDOW_SECONDS` |
| Request body size | 65,536 bytes | 65,536 bytes | `EAIP_MAX_REQUEST_BYTES` |
| Model call timeout | 15 s | 15 s | `EAIP_MODEL_TIMEOUT_SECONDS` |
| Model call retries | 2 | 2 | `EAIP_MODEL_MAX_RETRIES` |
| Concurrent model calls per process | 8 | 8 | fixed thread pool in the model gateway |
| Tool call timeout | 10 s | 10 s | `EAIP_MCP_TIMEOUT_SECONDS` |
| Grant lifetime | 60 s | 60 s | `EAIP_TOOL_GRANT_TTL_SECONDS` |
| Approval lifetime | 900 s | 900 s | `EAIP_APPROVAL_TTL_SECONDS` |
| Container CPU / memory: api | — | 1.0 CPU / 512 MB | `compose.yaml` |
| Container CPU / memory: worker | — | 1.0 CPU / 512 MB | `compose.yaml` |
| Container CPU / memory: mcp-server | — | 0.5 CPU / 256 MB | `compose.yaml` |

Default per-workflow budget (`WorkflowBudget`; a submission may supply its
own within the model's bounds): 12 steps, 12 model calls, 10 tool calls,
900 seconds of active time, 0.50 USD estimated cost.

### How it scales, by design

- **Concurrent workflows** equal the total number of consumer threads across
  worker processes. A workflow paused for approval holds no thread.
- **Workers scale horizontally.** Claims use `FOR UPDATE SKIP LOCKED` and a
  per-workflow advisory lock, so adding worker processes is safe.
- **The API scales horizontally** except for the rate limiter, which is per
  process.
- **The tool server is stateless** and can be replicated.
- **PostgreSQL is the shared bottleneck.** Known contention points: the
  global advisory lock that serialises audit appends, one pooled connection
  held for the workflow lock for the duration of a run (in addition to the
  connections used for queries), and idle polling by every consumer thread.
- A worker process with `C` consumer threads can need up to `C` connections
  for workflow locks plus connections for queries, checkpoints and audit
  appends, all from a pool of 10. Raising `EAIP_WORKER_CONCURRENCY` much
  beyond the default without raising the pool size risks pool waits; the
  pool size is not configurable through settings today.

None of this has been measured. Throughput, latency percentiles, the worker
count at which audit-append contention dominates, and memory use under load
are unknown. A load test is **Planned**.

### Queue and growth queries

```sql
-- Queue depth and oldest runnable task.
SELECT status, count(*), min(created_at) AS oldest FROM tasks GROUP BY status;

-- Workflows by state.
SELECT status, count(*) FROM workflows GROUP BY status;

-- Pending approvals and the nearest deadline.
SELECT count(*), min(expires_at) FROM approvals WHERE status = 'pending';

-- Table sizes.
SELECT relname, pg_size_pretty(pg_total_relation_size(relid))
FROM pg_catalog.pg_statio_user_tables ORDER BY pg_total_relation_size(relid) DESC;
```

## 7. Failure modes

| Component failure | Detection | Automatic behaviour | Operator action |
|---|---|---|---|
| API process exits | Compose restarts it (`unless-stopped`); health check on `/readyz` | In-flight requests are lost. Clients retry; `Idempotency-Key` prevents a duplicate workflow. Rate-limit counters reset. | None |
| Worker process exits or is killed mid-task | Health check on the heartbeat file (stale after 30 s); `leased` tasks past `lease_expires_at` | The lease lapses and any worker resumes the workflow from its last checkpoint. Steps are idempotent; the write is deduplicated by the tool server. | None |
| Worker receives SIGTERM | Log `shutdown requested` | Consumer threads finish their current task and exit. Compose allows 30 s before killing. | None |
| Tool server down | Health check on `/readyz`; worker log `workflow task failed` | The task is retried after 2, 4, then 8 seconds (attempts 1 to 3); with three attempts it is then dead-lettered and the workflow fails with `task_dead_lettered`. | Restore the tool server; resubmit failed requests ([incident runbook](../runbooks/incident-response.md#5-dead-lettered-tasks)) |
| Tool server refuses a grant | `tool.denied` event with `denied_by: tool_server`; `refused` row in `tool_access_log` | Treated as a denial, not retried | Check key and clock agreement between worker and tool server |
| PostgreSQL down | `/readyz` returns 503 on API and tool server; worker log `consumer loop error` | API requests fail with 500. Workers keep polling and recover when the database returns. | Restore the database |
| Model provider error or timeout | `model_unavailable` outcome; with a real provider, `model.invoke` spans in error | Up to 2 retries with backoff (0.2 s, 0.4 s) for transient errors; the circuit for an alias opens after 5 consecutive failures for 30 s. The workflow then fails; it is not retried at task level. | Resubmit after the provider recovers |
| Model output invalid | `invalid_model_output` outcome | Workflow fails; no retry | Investigate the prompt or responder |
| Budget exhausted | `budget_exceeded` outcome | Workflow fails before the call that would exceed the limit | Resubmit with a larger budget if justified |
| Approval not decided in time | `approval expired` log line | Approval set to `expired`; workflow ends `rejected` with `approval_expired` | Resubmit |
| No worker running | Tasks accumulate in `queued` | Submissions are accepted; nothing runs; approvals are not expired, though late decisions are still refused | Start a worker |
| Task repeatedly failing | `task dead-lettered` log line; rows with `status = 'dead'` | Workflow marked `failed`; no automatic redrive | [Incident runbook](../runbooks/incident-response.md#5-dead-lettered-tasks) |
| Two workers claim tasks for one workflow | — | The second fails to take the workflow lock, refunds the attempt and retries in 1 s | None |
| Task runs longer than its lease | — | The task becomes claimable by another worker; the workflow lock prevents concurrent execution while the first worker's connection is alive. No lease heartbeat exists. | Raise `EAIP_WORKER_LEASE_SECONDS` above the longest expected run |
| OTLP endpoint unreachable | Export errors in the service's log | Spans are dropped; requests are not blocked | Fix the collector |
| Audit chain verification fails | `GET /v1/audit/verify` returns `valid: false` | None | SEV1: [incident runbook](../runbooks/incident-response.md#7-audit-chain-verification-fails-sev1) |

Worker death mid-task, restart of API and worker, two workers contending for
one workflow, repeated task failure, approval expiry and budget exhaustion
are covered by `tests/integration/test_resilience.py` and
`tests/integration/test_workflow.py` using in-process consumers. Model
timeout, retry and circuit behaviour are covered by
`tests/unit/test_model_gateway.py` with injected faults. Container restarts,
health checks, SIGTERM handling, a stopped database and an unreachable OTLP
endpoint have not been exercised.

## 8. Cost model

### What is implemented

- Each alias in
  [`aliases.yaml`](../../packages/model_gateway/aliases/aliases.yaml) has an
  input and an output price per 1,000 tokens.
- After each model call the gateway computes
  `input_tokens / 1000 * input_price + output_tokens / 1000 * output_price`,
  rounded to eight decimal places.
- The amount is added to the workflow's usage, checked against
  `max_estimated_cost_usd`, and written to a `cost.usage.recorded` audit
  event with the alias, token counts, `pricing_version` and `simulated`.
- The workflow result includes cumulative usage.

Status: **Implemented and tested**
(`tests/unit/test_model_gateway.py::test_cost_uses_alias_pricing`,
`tests/unit/test_budget.py::test_cost_limit_blocks_further_calls_once_exceeded`).

### What the numbers mean

All prices are invented (`pricing_version: simulated-v1`) and all token
counts are estimates from the mock provider at four characters per token.
The resulting dollar figures demonstrate that attribution and enforcement
work. They are not a forecast of what this workflow would cost with any real
model.

| Alias | Used by | Simulated input USD / 1k tokens | Simulated output USD / 1k tokens |
|---|---|---|---|
| `small` | supervisor | 0.0002 | 0.0008 |
| `general` | planner, researcher, executor | 0.0010 | 0.0040 |
| `strong` | security_coordinator | 0.0050 | 0.0200 |
| `judge` | reviewer | 0.0010 | 0.0040 |

A workflow that runs to completion makes one supervisor call, one planner
call, up to four researcher calls (at most three `next_action` rounds plus
one `summarize`), one security coordinator call, one executor
call and one reviewer call.

### Attribution queries

```sql
-- Estimated cost per tenant per day (platform database).
SELECT tenant_id, date_trunc('day', occurred_at) AS day,
       sum((envelope->'payload'->>'estimated_cost_usd')::numeric) AS estimated_cost_usd,
       sum((envelope->'payload'->>'input_tokens')::bigint) AS input_tokens,
       sum((envelope->'payload'->>'output_tokens')::bigint) AS output_tokens
FROM audit_events WHERE event_type = 'cost.usage.recorded'
GROUP BY tenant_id, day ORDER BY day, tenant_id;
```

The same grouping works per workflow (`workflow_id`), per agent (`agent_id`)
and per alias (`envelope->'payload'->>'alias'`).

### What is not modelled

Infrastructure cost (compute, database, storage, telemetry), tool call cost,
human approval time, per-tenant spending caps across workflows, and
reconciliation against a provider invoice. All **Planned**; none is needed
while the provider is a mock.

## 9. Data retention

No retention, archival or deletion job exists. Every table grows without
bound. All rows in the table below are **Planned**.

| Data | Where | Growth driver | Constraint on deletion | Proposed handling |
|---|---|---|---|---|
| Audit events | `audit_events` | About two events per step plus events per model and tool call | Triggers block `DELETE`; removing rows breaks the hash chain | Export to write-once storage with the chain head, then partition by time and detach old partitions under a documented procedure |
| Workflows | `workflows` | One row per submission; holds input and result | Referenced by `tasks`, `approvals`, `tool_invocations` | Delete terminal workflows and dependants after a retention period |
| Checkpoints | LangGraph tables | One checkpoint per node execution; each holds the full state, including tool results | Needed until the workflow is terminal; afterwards only for the history endpoint | Delete checkpoints of terminal workflows after a short period |
| Tasks | `tasks` | One per start, decision and expiry | None once `done`; `dead` rows are evidence | Delete `done` tasks after days; keep `dead` longer |
| Approvals | `approvals` | One per proposed write; holds the arguments | Evidence for the write | Keep as long as the audit trail |
| Tool invocation ledger | `tool_invocations` | One per tool call; holds the result | Evidence | Keep as long as the audit trail, or drop `result` earlier |
| Write ledger | `write_ledger` (tooldata) | One per executed write | Deleting a row removes deduplication for that key | Keep at least as long as any workflow that could retry the write can exist |
| Tool access log | `tool_access_log` (tooldata) | One per grant check | Not integrity-protected | Time-based deletion |
| Logs and traces | Container stdout; optional OTLP | Per request and per span | — | Set by the log and trace backend |

Deleting a tenant's data on request has no procedure. It conflicts with the
append-only audit table by design and needs a decision recorded in an ADR
before any implementation.

## 10. Production readiness checklist

| Area | Item | Status |
|---|---|---|
| Identity | Token verification, role checks, tenant from claims | Implemented and tested |
| Identity | JWKS verification of asymmetric tokens | Implemented and tested with a locally generated key pair; not connected to a real identity provider |
| Identity | Refuse HS256 caller tokens in production | Implemented but not fully tested |
| Authorisation | Default-deny tool policy, argument allow-lists, approval required for writes | Implemented and tested |
| Authorisation | Signed tool grants (HS256) verified by the tool server | Implemented and tested |
| Authorisation | Asymmetric grant signing; grant replay store | Planned |
| Approvals | Digest binding, separation of duties, expiry, single consumption | Implemented and tested |
| Workflow | Fixed six-agent graph with durable checkpoints and resume | Implemented and tested |
| Workflow | Budgets for steps, model calls, tool calls, cost and duration | Implemented and tested |
| Workflow | More than one workflow type | Planned |
| Reliability | Idempotent submission, at-least-once tasks, idempotent write | Implemented and tested |
| Reliability | Retry with backoff and dead-letter | Implemented and tested |
| Reliability | Lease heartbeat; dead-letter redrive tooling | Planned |
| Model | Deterministic mock provider behind aliases with timeout, retries and circuit breaker | Implemented and tested |
| Model | Real provider adapter; model evaluation; injection testing against a real model | Planned |
| Audit | Hash-chained append-only events with verification endpoint | Implemented and tested |
| Audit | External write-once copy and chain-head anchoring; fact and event in one transaction | Planned |
| Data | Tenant filter on every query | Implemented and tested |
| Data | Row-level security; separate migration and runtime roles; encryption at rest | Planned |
| Data | Checksummed forward migrations | Implemented and tested |
| Data | Backups, restore rehearsal, retention jobs | Planned |
| API | Error envelope, request size limit, per-principal rate limit | Implemented and tested |
| API | Shared or ingress rate limiting; pre-authentication limiting; TLS | Planned |
| Contracts | Versioned models, generated JSON Schema and OpenAPI, drift tests, compatibility checker | Implemented and tested |
| Observability | Spans with cross-service propagation; JSON logs with redaction | Implemented and tested |
| Observability | OTLP trace export | Implemented but not fully tested |
| Observability | Metric counters | Implemented but not fully tested (recorded, not exported) |
| Observability | Metric export, dashboards, alerts, objectives with targets | Planned |
| Packaging | Container image (non-root, multi-stage); `dev` target used to run the test suite | Implemented and tested (`runtime` target built and run in the Compose acceptance run) |
| Packaging | Compose stack with hardening options and health checks | Implemented and tested on Podman 5.8.10 with podman-compose 1.6.0, and on Docker Compose in CI |
| Packaging | Compose CPU and memory limits overlay | Implemented and tested (applied in the CI acceptance job) |
| Packaging | Kubernetes manifests | Planned |
| Packaging | Helm chart | Planned |
| Delivery | GitHub Actions workflow (lint, types, tests, drift checks, Compose acceptance, dependency audit, secret scan, image scan, SBOM) | Implemented but not fully tested: passes on `main`; the pull-request compatibility step has not executed |
| Delivery | Jenkinsfile | Planned |
| Delivery | Dependency audit (`pip-audit`) and secret scan (`gitleaks`) | Executed locally: no findings |
| Delivery | Image vulnerability scan, SBOM | Executed in CI: no unfixed critical or high findings; SBOM generated per run |
| Quality | Lint (`ruff check`) clean | Executed on the host: passed |
| Quality | Static typing (`mypy`, strict) | Executed in the `dev` container: no issues in 65 source files |
| Quality | Unit, contract, integration and security suites | 226 passed in the `dev` container against PostgreSQL 16 |
| Quality | Acceptance tests over HTTP against the Compose stack | 7 passed, including a stop and start of the API and worker while an approval was pending |
| Quality | Load, soak and failure-injection tests | Planned |
| Operations | Runbooks for incident response, backup, rotation and upgrades | Written; procedures not executed |
| Security | Threat model | Written; not independently reviewed |
| Security | Penetration test | Planned |

The system is a reference implementation for local use. The **Planned** rows
under Authorisation, Audit, Data, API, Observability and Delivery are the
minimum that would have to be closed before any deployment that handles
non-synthetic data.
