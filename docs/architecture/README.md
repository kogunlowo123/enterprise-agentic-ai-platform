# Architecture

This document describes the system as it exists in this repository. Every
capability is labelled with one of four statuses:

- **Implemented and tested** — code exists and automated tests exercise it.
- **Implemented but not fully tested** — code exists; some paths have no automated test or have not been run end to end.
- **Scaffold only** — a file or directory exists but does not provide the capability.
- **Planned** — not present in the repository.

The reference workload is a supplier onboarding review: a requester asks for a
supplier's onboarding status to be set to `approved` or `rejected`, six agents
gather evidence and assess the request under policy, a second human approves
the single write, and an independent reviewer verifies the result. All data is
synthetic and all model calls go to a deterministic mock provider.

Diagram nodes are links. Internal nodes open the implementing directory;
third-party nodes open the vendor's documentation.

![Request flow through the platform](platform-flow.svg)

The numbered request flow at a glance. The C4 views below break it down; every
node in them links to its implementation.

## 1. System context (C4 level 1)

```mermaid
flowchart LR
    requester["Requester<br/>role: workflow.submit"]
    approver["Approver<br/>role: approval.decide"]
    auditor["Auditor<br/>role: audit.read"]
    idp["Identity provider<br/>OIDC, JWKS (production profile)"]
    platform["Enterprise Agentic AI Platform<br/>API, worker, tool server, PostgreSQL"]
    collector["OpenTelemetry collector<br/>optional OTLP/HTTP endpoint"]

    requester -->|"POST /v1/workflows"| platform
    approver -->|"POST /v1/approvals/{id}/decision"| platform
    auditor -->|"GET events, history, audit/verify"| platform
    idp -.->|"signing keys (JWKS)"| platform
    platform -.->|"spans (when endpoint is set)"| collector

    click requester href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/scripts/mint_dev_token.py" "Local persona tokens"
    click approver href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/approvals" "Approval service"
    click auditor href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/packages/persistence/audit.py" "Audit log"
    click idp href "https://openid.net/developers/how-connect-works/" "OpenID Connect"
    click platform href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps" "Deployable applications"
    click collector href "https://opentelemetry.io/docs/collector/" "OpenTelemetry Collector"
```

There is no external model provider and no external data source in the system
context. The only model provider is the in-process mock
([ADR 0005](../adr/0005-deterministic-mock-provider-behind-aliases.md)).

## 2. Containers (C4 level 2)

```mermaid
flowchart TB
    client["API client<br/>bearer token"]

    subgraph net["Compose network: platform"]
        api["api<br/>FastAPI, port 8080"]
        worker["worker<br/>queue consumers + maintenance"]
        mcp["mcp-server<br/>MCP streamable HTTP, port 8081"]
        migrate["migrate<br/>one-shot"]
        toolmigrate["tool-migrate<br/>one-shot"]
        subgraph pg["postgres (PostgreSQL 16)"]
            platformdb[("database: platform<br/>role: platform_app")]
            tooldb[("database: tooldata<br/>role: tool_app")]
        end
    end

    client -->|"HTTP 127.0.0.1:8080"| api
    api -->|"workflows, approvals, tasks, audit"| platformdb
    worker -->|"claim tasks, checkpoints, audit"| platformdb
    worker -->|"tool call + single-use grant"| mcp
    mcp -->|"suppliers, write ledger, access log"| tooldb
    migrate --> platformdb
    toolmigrate --> tooldb

    click client href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/docs/runbooks/local-quickstart.md" "Quickstart"
    click api href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/api/api_service" "API service"
    click worker href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/worker/worker_service" "Worker service"
    click mcp href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/mcp-server/mcp_tool_server" "MCP tool server"
    click migrate href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/packages/orchestration/migrate.py" "Platform migration entry point"
    click toolmigrate href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/apps/mcp-server/mcp_tool_server/migrate.py" "Tool server migration entry point"
    click platformdb href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/migrations" "Platform schema"
    click tooldb href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/mcp-server/mcp_tool_server/migrations" "Tool server schema"
```

| Container | Entry point | Responsibility | State |
|---|---|---|---|
| `api` | `python -m api_service.main` | Authenticates callers, validates requests, creates workflow records, records approval decisions, enqueues tasks, serves audit and history reads. Runs no agent code. | None in process except the rate-limit window counters. |
| `worker` | `python -m worker_service.main` | Claims tasks, runs the workflow graph under a per-workflow lock, calls the tool server, expires approvals. | None; all progress is in PostgreSQL checkpoints. |
| `mcp-server` | `python -m mcp_tool_server.server` | Exposes four tools over MCP streamable HTTP. Verifies a signed grant on every call and scopes every statement to the tenant in the grant. | None in process (`stateless_http=True`). |
| `postgres` | `postgres:16-alpine` | Two databases with separate owner roles, created by [`postgres-init.sh`](../../deployment/compose/postgres-init.sh). | Volume `pgdata`. |
| `migrate`, `tool-migrate` | `python -m orchestration.migrate`, `python -m mcp_tool_server.migrate` | Apply SQL migrations; `migrate` also creates the LangGraph checkpoint tables. Exit when done. | — |

The API and the worker share one composition root,
[`orchestration/bootstrap.py`](../../packages/orchestration/bootstrap.py). The
three long-running services are one container image with three commands
([`Dockerfile`](../../Dockerfile)).

Only the API is published to the host, bound to `127.0.0.1`. The tool server
and PostgreSQL are reachable only on the Compose network.

## 3. Components (C4 level 3)

```mermaid
flowchart TB
    subgraph apisvc["apps/api"]
        mw["RequestContextMiddleware<br/>request id, size limit, span"]
        deps["Dependencies<br/>bearer auth, rate limit, role check"]
        routes["Routes<br/>workflows, approvals, audit, health"]
    end

    subgraph workersvc["apps/worker"]
        consumer["WorkflowConsumer<br/>claim, lock, run, settle"]
        jobs["Maintenance<br/>expire approvals, resume decided approvals, heartbeat"]
    end

    subgraph shared["packages"]
        contracts["enterprise_ai_contracts<br/>records, events, errors, schemas"]
        identity["identity<br/>HS256 and JWKS verifiers"]
        engine["orchestration<br/>WorkflowEngine + fixed graph"]
        runtime["agent_runtime<br/>AgentRunner, BudgetMeter, EventEmitter"]
        prompts["agent_runtime.prompts<br/>hash-pinned registry"]
        gateway["agent_runtime.tools<br/>ToolGateway + MCP client"]
        authz["authorization<br/>ToolPolicy + GrantSigner"]
        approvals["approvals<br/>digest-bound approvals"]
        model["model_gateway<br/>aliases, retries, breaker"]
        persistence["persistence<br/>stores, queue, audit, migrations"]
        telemetry["telemetry<br/>spans, counters, JSON logs"]
        config["platform_config<br/>Settings (EAIP_*)"]
    end

    agents["agents<br/>six agent definitions"]
    mock["MockProvider<br/>deterministic responders"]

    subgraph toolsvc["apps/mcp-server"]
        toolauth["ToolAuthorizer<br/>GrantVerifier + access log"]
        tools["Tools<br/>get, screen, export, set status"]
        store["SupplierStore<br/>tenant-scoped SQL, write ledger"]
    end

    mw --> deps --> routes
    deps --> identity
    routes --> persistence
    routes --> approvals
    consumer --> engine
    jobs --> persistence
    engine --> runtime
    engine --> agents
    engine --> gateway
    engine --> approvals
    runtime --> prompts
    runtime --> model
    model --> mock
    gateway --> authz
    gateway --> persistence
    gateway -->|"MCP + grant"| toolauth
    approvals --> persistence
    toolauth --> tools --> store
    contracts -.-> routes
    contracts -.-> engine
    telemetry -.-> engine
    config -.-> consumer

    click mw href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/api/api_service/middleware" "Middleware"
    click deps href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/api/api_service/dependencies" "Dependencies"
    click routes href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/api/api_service/routes" "Routes"
    click consumer href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/worker/worker_service/consumers" "Consumers"
    click jobs href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/worker/worker_service/jobs" "Jobs"
    click contracts href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/enterprise_ai_contracts" "Contracts"
    click identity href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/identity" "Identity"
    click engine href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/orchestration" "Orchestration"
    click runtime href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/agent_runtime" "Agent runtime"
    click prompts href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/prompts" "Prompt registry and lock file"
    click gateway href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/packages/agent_runtime/tools.py" "Tool gateway"
    click authz href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/authorization" "Authorization"
    click approvals href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/approvals" "Approvals"
    click model href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/model_gateway" "Model gateway"
    click persistence href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/persistence" "Persistence"
    click telemetry href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/telemetry" "Telemetry"
    click config href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/platform_config" "Configuration"
    click agents href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/agents" "Agents"
    click mock href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/packages/model_gateway/providers/mock.py" "Mock provider"
    click toolauth href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/mcp-server/mcp_tool_server/authorization" "Tool server authorization"
    click tools href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/mcp-server/mcp_tool_server/tools" "Tool definitions"
    click store href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/apps/mcp-server/mcp_tool_server/store.py" "Supplier store"
```

### Agents

The graph in
[`supplier_onboarding.py`](../../packages/orchestration/supplier_onboarding.py)
is fixed in code. A model fills in the content of a step; it does not choose
which step runs next, which tools exist, or what a step may do.

| Graph node | Agent | Model alias | Tool grants in [`tool_policy.yaml`](../../config/tool_policy.yaml) | Deterministic control applied to the model output |
|---|---|---|---|---|
| `supervisor` | supervisor | `small` | none | Workflow ends as `unsupported_request` unless the route is supported and is `agentic_workflow`. |
| `planner` | planner | `general` | none | `plan_violations` rejects plans that skip required controls (`invalid_plan`). |
| `researcher` | researcher | `general` (two prompts) | `supplier_directory_get_supplier`, `compliance_screen_supplier` | At most three rounds; every tool request goes through policy; denials are recorded and passed on. |
| `security_coordinator` | security_coordinator | `strong` | none | Hard rules (`supplier_not_found`, `screening_incomplete`, `screening_hit`, `no_change_required`) decide first; the model opinion can tighten the result but not loosen it. |
| `executor_propose` | executor | `general` | `supplier_directory_set_onboarding_status` (write, approval required), `supplier_directory_get_supplier` | `proposal_violations` rejects a proposal that differs from the request (`proposal_mismatch`). |
| `approval_gate` | — | — | — | LangGraph `interrupt`. The decision is read from the approval store; the resume value is only a wake-up. |
| `executor_apply` | executor | — | as above | Consumes the approval, re-evaluates policy, writes once, then verifies by read-back. |
| `reviewer` | reviewer | `judge` | `supplier_directory_get_supplier` | `required_checks` compares the reviewer's own read with the request and the write; both the model verdict and every check must pass. |
| `finalize` | — | — | — | Emits `workflow.completed` or `workflow.failed`. |

`supplier_directory_export_all` is defined on the tool server and in policy but
granted to no agent. It exists so that the prompt-injection test has a real,
forbidden tool to ask for.

## 4. Sequence: supplier onboarding workflow

Participants carry links (open the participant's menu in a renderer that
supports Mermaid actor links).

```mermaid
sequenceDiagram
    autonumber
    actor R as Requester
    actor A as Approver
    participant API as api
    participant DB as platform database
    participant W as worker
    participant M as model gateway (mock)
    participant T as mcp-server
    participant TD as tooldata database

    link R: Persona tokens @ https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/scripts/mint_dev_token.py
    link A: Approval service @ https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/approvals
    link API: Routes @ https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/api/api_service/routes
    link DB: Schema @ https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/migrations
    link W: Consumer @ https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/worker/worker_service/consumers
    link M: Model gateway @ https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/packages/model_gateway
    link T: Tools @ https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/mcp-server/mcp_tool_server/tools
    link TD: Schema @ https://github.com/kogunlowo123/enterprise-agentic-ai-platform/tree/main/apps/mcp-server/mcp_tool_server/migrations

    R->>API: POST /v1/workflows (Idempotency-Key)
    API->>DB: insert workflow, append workflow.started, enqueue start:<workflow_id>
    API-->>R: 202 WorkflowRecord (status queued)

    W->>DB: claim task (FOR UPDATE SKIP LOCKED), take workflow advisory lock
    W->>M: supervisor, planner prompts
    loop researcher, up to 3 rounds
        W->>M: researcher.next_action
        W->>W: policy check, ledger row, tool.requested
        W->>T: read tool call + grant bound to tool and arguments
        T->>T: verify grant, take tenant from grant
        T->>TD: tenant-scoped SELECT, access log row
        T-->>W: result (validated against a schema)
    end
    W->>M: researcher.summarize, security_coordinator.assess
    W->>W: hard rules + combine (block ends the workflow as rejected)
    W->>M: executor.propose
    W->>DB: approval row (digest over tenant, workflow, invocation, agent, tool, arguments)
    W->>DB: checkpoint at interrupt, status awaiting_approval, task done

    A->>API: GET /v1/approvals?status=pending
    A->>API: POST /v1/approvals/{id}/decision (decision, request_digest, reason)
    API->>DB: decide (pending only, not the requester, digest must match)
    API->>DB: append tool.approved, enqueue decision:<approval_id>
    API-->>A: 200 ApprovalRecord

    W->>DB: claim resume task, resume graph from checkpoint
    W->>DB: consume approval (approved -> consumed, same invocation and digest)
    W->>W: re-evaluate policy
    W->>T: write tool call + grant carrying approval_id and idempotency key
    T->>TD: one transaction: write_ledger lookup, UPDATE supplier, write_ledger insert
    T-->>W: new version (deduplicated false)
    W->>T: read-back (executor), independent read (reviewer)
    W->>M: reviewer.verify
    W->>DB: append workflow.completed, status completed, task done

    R->>API: GET /v1/workflows/{id}
    API-->>R: 200 WorkflowRecord (status completed, result)
```

Every numbered write to the platform database that represents a business fact
also appends an audit event with a deterministic event id, so repeating a step
after a crash does not duplicate the event
([ADR 0007](../adr/0007-hash-chained-audit-and-deterministic-event-ids.md)).

Alternative endings, each covered by a test in
[`tests/integration/test_workflow.py`](../../tests/integration/test_workflow.py)
or [`test_resilience.py`](../../tests/integration/test_resilience.py):

| Condition | Workflow status | Outcome code |
|---|---|---|
| Screening hit and the request is to approve | `rejected` | `screening_hit` |
| Supplier already in the requested status | `rejected` | `no_change_required` |
| Approver denies | `rejected` | `approval_denied` |
| Approval expires before a decision | `rejected` | `approval_expired` |
| Policy no longer grants the write at apply time | `rejected` | `write_denied` |
| A budget limit is reached | `failed` | `budget_exceeded` |
| Task fails `worker_max_attempts` times | `failed` | `task_dead_lettered` |

## 5. Deployment

### Local MVP profile

```mermaid
flowchart TB
    subgraph host["Developer host"]
        cli["curl / scripts<br/>127.0.0.1:8080"]
        subgraph engine["Container engine (Docker Compose or Podman Compose)"]
            apic["api<br/>read-only rootfs, uid 10001, cap_drop ALL"]
            workerc["worker<br/>read-only rootfs, uid 10001, cap_drop ALL"]
            mcpc["mcp-server<br/>read-only rootfs, uid 10001, cap_drop ALL"]
            pgc[("postgres:16-alpine<br/>volume pgdata")]
        end
        envfile[".env<br/>generated secrets, git-ignored"]
    end

    cli --> apic
    apic --> pgc
    workerc --> pgc
    workerc --> mcpc
    mcpc --> pgc
    envfile -.-> engine

    click cli href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/docs/runbooks/local-quickstart.md" "Quickstart"
    click apic href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/compose.yaml" "compose.yaml"
    click workerc href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/compose.yaml" "compose.yaml"
    click mcpc href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/compose.yaml" "compose.yaml"
    click pgc href "https://www.postgresql.org/docs/16/" "PostgreSQL 16 documentation"
    click envfile href "https://github.com/kogunlowo123/enterprise-agentic-ai-platform/blob/main/scripts/bootstrap_env.py" "bootstrap_env.py"
    click engine href "https://docs.docker.com/compose/" "Docker Compose documentation"
```

Container hardening set in [`compose.yaml`](../../compose.yaml) for the three
application services: `read_only: true`, `cap_drop: [ALL]`,
`no-new-privileges`, `tmpfs` for `/tmp`, non-root user from the image, health
checks, and start-up ordering through `depends_on` conditions. CPU and memory
limits are in the overlay `deployment/compose/compose.limits.yaml`, applied in
the CI acceptance job; rootless Podman without cgroup delegation cannot apply
them.

### Production reference profile

No production deployment artefact exists in this repository.
There are no Kubernetes manifests and no Helm chart. The
table in the next section lists which production-profile behaviours already
have code behind them.

## 6. Operating profiles

| Concern | Local MVP profile | Production reference profile |
|---|---|---|
| Runtime | Docker Compose or Podman Compose, one host. **Implemented and tested** with Podman 5.8.10 and podman-compose 1.6.0, and with Docker Compose in CI (see the [quickstart](../runbooks/local-quickstart.md#verification-status)). | Kubernetes manifests and Helm chart. **Planned**. |
| Caller identity | HS256 tokens minted by `scripts/mint_dev_token.py` for synthetic personas. **Implemented and tested**. | `EAIP_AUTH_MODE=jwks` with RS256/ES256 tokens from an external identity provider. Verifier **Implemented and tested** against a locally generated key pair; no real identity provider has been connected. The API refuses to start with `auth_mode=hs256` when `environment=production` (**Implemented but not fully tested**: no automated test covers this start-up check). |
| Tool grants | HS256 with a key shared by the platform and the tool server. **Implemented and tested**. | Asymmetric signing so the tool server can verify but not mint. **Planned**. |
| Model provider | Deterministic mock behind aliases. **Implemented and tested**. | A real provider adapter behind the same `ModelProvider` protocol. **Planned**; `model_provider` accepts only `mock`. |
| Database | One PostgreSQL container, two databases, two roles. **Implemented and tested** at the schema level; the role separation created by `postgres-init.sh` is **Implemented but not fully tested**. | Managed PostgreSQL with separate migration and runtime roles, row-level security, backups and point-in-time recovery. **Planned**. |
| Secrets | Generated into `.env` by `scripts/bootstrap_env.py`. **Implemented but not fully tested**. | External secret store and rotation. **Planned**; procedure drafted in the [rotation runbook](../runbooks/secret-rotation.md). |
| Trace export | Off unless `EAIP_OTEL_EXPORTER_OTLP_ENDPOINT` is set; spans are still created and propagated. Span creation and propagation **Implemented and tested** with an in-memory exporter; the OTLP exporter path is **Implemented but not fully tested**. | Collector, storage and dashboards. **Planned**. |
| Metrics export | Counters are recorded through the OpenTelemetry metrics API but no `MeterProvider` or exporter is configured, so nothing is exported. **Implemented but not fully tested**. | Metric export and alerting. **Planned**. |
| Rate limiting | In-process fixed window per tenant and principal. **Implemented and tested**. | Shared limiter at the ingress or in a shared store. **Planned**. |
| Audit durability | Hash chain plus append-only triggers in the platform database. **Implemented and tested**. | Forwarding to external write-once storage. **Planned**. |
| TLS | None; traffic stays on the loopback interface and the Compose network. | TLS at the ingress and between services. **Planned**. |
| CI | — | GitHub Actions workflow: **Implemented but not fully tested** ([`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) passes on `main`; its pull-request compatibility step has not executed). Jenkinsfile: **Planned**. |

## 7. Trust boundaries

| # | Boundary | Crossing | What is trusted | Control at the boundary | Implementation |
|---|---|---|---|---|---|
| TB1 | Client to API | HTTP on `127.0.0.1:8080` | Nothing in the request except a verified token's claims. Tenant and roles come only from the token. | Bearer verification, role check per route, per-principal rate limit, 64 KiB body limit, strict request schemas (`extra="forbid"`), sanitised `X-Request-Id`. | [`apps/api/api_service/`](../../apps/api/api_service/), [`packages/identity/`](../../packages/identity/) |
| TB2 | API and worker to platform database | PostgreSQL protocol, role `platform_app` | The database is trusted for integrity; the application role is the only writer. | Tenant filter on every tenant-facing query, append-only triggers and hash chain on `audit_events`, checksummed migrations. | [`packages/persistence/`](../../packages/persistence/), [`migrations/`](../../migrations/) |
| TB3 | Deterministic code to model output | In-process call through the model gateway | Model output is untrusted. | Output validated against a schema per prompt; hard rules and structural checks decide outcomes; budgets cap steps, model calls, tool calls, estimated cost and duration. | [`packages/model_gateway/`](../../packages/model_gateway/), [`agents/`](../../agents/) |
| TB4 | Worker to tool server | MCP streamable HTTP on the Compose network | The tool server trusts only a valid grant; it does not trust the caller's network position or any argument naming a tenant. | Single-use signed grant bound to tool, capability, argument digest, tenant, invocation and (for writes) approval; `Host` header allow-list. | [`packages/authorization/grants.py`](../../packages/authorization/grants.py), [`apps/mcp-server/mcp_tool_server/authorization/`](../../apps/mcp-server/mcp_tool_server/authorization/) |
| TB5 | Tool output to agent context | Tool result returned to the worker | Tool output is untrusted data, including free-text fields such as `risk_notes`. | Result validated against a schema; prompt variables rendered as JSON-encoded data; a tool request that follows injected text still has to pass policy. | [`packages/agent_runtime/tools.py`](../../packages/agent_runtime/tools.py), [`packages/agent_runtime/prompts.py`](../../packages/agent_runtime/prompts.py) |
| TB6 | Tool server to tool database | PostgreSQL protocol, role `tool_app` | Same as TB2 for the tool server's own data. | Separate database and role; the platform holds no credential for it. Idempotent writes through `write_ledger`. | [`apps/mcp-server/mcp_tool_server/store.py`](../../apps/mcp-server/mcp_tool_server/store.py) |
| TB7 | Requester to approver | Two authenticated API calls by different principals | The approver is trusted to judge the request they are shown. | Separate role, requester cannot approve their own request, the approver must present the request digest, a decision is final, an approval is consumed once. | [`packages/approvals/`](../../packages/approvals/) |
| TB8 | Services to telemetry sink | Log stream and optional OTLP | The sink is assumed readable by operators who must not see credentials or business payloads. | Span attributes limited to identifiers, counts and digests; log formatter redacts sensitive keys, bearer tokens, JWTs and DSN passwords. | [`packages/telemetry/`](../../packages/telemetry/) |

The [threat model](../threat-model/README.md) analyses each boundary and lists
the tests that exercise each control.

## 8. Data stores

| Table | Database | Purpose |
|---|---|---|
| `workflows` | platform | One row per submission; unique on `(tenant_id, idempotency_key)`; stores status, input, budget, result, error and the submitting request's `traceparent`. |
| `tasks` | platform | Work queue: `queued`, `leased`, `done`, `dead`; unique `dedupe_key`. |
| `approvals` | platform | One approval per invocation (`invocation_id` unique); status `pending`, `approved`, `denied`, `expired`, `consumed`. |
| `tool_invocations` | platform | Ledger of every tool call the platform authorised or denied. |
| `audit_events` | platform | Append-only, hash-chained event log. |
| LangGraph checkpoint tables | platform | Created by `PostgresSaver.setup()`; thread id is the workflow id. |
| `schema_migrations` | platform | Applied migration names and checksums. |
| `suppliers`, `screening_results` | tooldata | Synthetic supplier directory. |
| `write_ledger` | tooldata | One row per executed write, keyed by idempotency key. |
| `tool_access_log` | tooldata | Every grant check, allowed or refused. |
| `tool_schema_migrations` | tooldata | Applied migration names and checksums. |

## 9. Related documents

- [Architecture decision records](../adr/README.md)
- [Threat model](../threat-model/README.md)
- [Runbooks](../runbooks/local-quickstart.md)
- [Operations](../operations/README.md)
