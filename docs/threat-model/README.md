# Threat model

Scope: the code in this repository running in the local MVP profile (Docker
Compose or Podman Compose on one host, mock model provider, synthetic data).
Where a control belongs to the production reference profile and does not
exist, it is marked **Planned** and its absence is listed as a residual risk.

Method: assets, actors and trust boundaries first; then STRIDE per attack
path; then a mapping from each mitigation to the code that implements it and
the test that exercises it. Test references use `file::test_name` relative to
[`tests/`](../../tests/). A mitigation with no test says so.

This document is an engineering analysis of a reference implementation. It is
not a penetration test report and no third party has reviewed it.

## 1. Assets

| ID | Asset | Where it lives | Why it matters |
|---|---|---|---|
| A1 | Supplier records and screening results (synthetic) | `tooldata` database | The business data agents read and the one field they may change. |
| A2 | Integrity of the onboarding status write | `suppliers.onboarding_status`, `write_ledger` | The single side effect; must happen at most once and only after approval. |
| A3 | Approval decisions | `approvals` table | Authorise the write. |
| A4 | Audit trail | `audit_events` table | Evidence of who did what. |
| A5 | Workflow state | `workflows` table, LangGraph checkpoint tables | Drives execution; contains tool results. |
| A6 | Tenant isolation | Every table with `tenant_id` | One tenant must not read or affect another's data. |
| A7 | Caller authentication secret | `EAIP_AUTH_HS256_SECRET` (local), identity provider keys (production) | Forging it forges any principal in any tenant. |
| A8 | Tool grant signing key | `EAIP_TOOL_GRANT_SIGNING_KEY` | Forging it authorises any tool call for any tenant. |
| A9 | Database credentials | `.env`, container environment | Direct access to A1–A6. |
| A10 | Tool policy and prompt registry | `config/tool_policy.yaml`, `prompts/` | Define what agents may do and say. |
| A11 | Compute and budget | Worker capacity, model spend (simulated) | Availability and cost. |

## 2. Actors

| Actor | Capability assumed |
|---|---|
| Unauthenticated network client | Can send arbitrary HTTP to the API port. In the local profile that port is bound to `127.0.0.1`. |
| Authenticated requester | Holds a valid token with `workflow.submit`; may be malicious or careless. |
| Authenticated approver | Holds `approval.decide`; may be the same person as a requester using the same identity. |
| User of another tenant | Holds a valid token for a different tenant with any roles. |
| Author of tool data | Controls text stored in a supplier record (for example `risk_notes`) that agents later read. Cannot call the API. |
| The model | Produces any output, including following instructions found in tool data. Treated as untrusted. |
| Compromised worker or agent process | Runs code inside the worker container with its credentials. |
| Compromised tool server | Runs code inside the tool server container with its credentials. |
| Operator or database administrator | Holds PostgreSQL superuser or owner credentials. Trusted; listed because several controls do not constrain this actor. |
| Telemetry reader | Can read logs and traces but should not learn credentials or business payloads. |

## 3. Trust boundaries

The boundary table, with the implementing directories, is in the
[architecture overview](../architecture/README.md#7-trust-boundaries). The
identifiers TB1–TB8 below refer to it.

## 4. Data flows

```mermaid
flowchart LR
    user["Requester / approver / auditor"]
    api["api"]
    pdb[("platform database")]
    worker["worker"]
    model["model gateway + mock provider"]
    mcp["mcp-server"]
    tdb[("tooldata database")]
    sink["logs and traces"]

    user -->|"F1 bearer token + JSON (TB1)"| api
    api -->|"F2 workflow, approval decision, task, audit event (TB2)"| pdb
    worker -->|"F3 claim task, checkpoints, ledger, audit event (TB2)"| pdb
    worker -->|"F4 rendered prompt + variables (TB3)"| model
    model -->|"F5 structured output, untrusted (TB3)"| worker
    worker -->|"F6 tool call + signed grant (TB4)"| mcp
    mcp -->|"F7 tool result, untrusted (TB5)"| worker
    mcp -->|"F8 tenant-scoped SQL, write ledger, access log (TB6)"| tdb
    api -.->|"F9 identifiers only (TB8)"| sink
    worker -.->|"F9"| sink
    mcp -.->|"F9"| sink

    click user href "../../scripts/mint_dev_token.py" "Local personas"
    click api href "../../apps/api/api_service/" "API service"
    click pdb href "../../migrations/" "Platform schema"
    click worker href "../../apps/worker/worker_service/" "Worker service"
    click model href "../../packages/model_gateway/" "Model gateway"
    click mcp href "../../apps/mcp-server/mcp_tool_server/" "MCP tool server"
    click tdb href "../../apps/mcp-server/mcp_tool_server/migrations/" "Tool server schema"
    click sink href "../../packages/telemetry/" "Telemetry"
```

## 5. Attack paths (STRIDE)

Each path lists the mitigation ids from section 6.

### Spoofing

| ID | Path | Mitigations |
|---|---|---|
| S1 | Call the API with no token, a malformed token, an unsigned token, a token signed with another key, or an expired token. | M1 |
| S2 | In JWKS mode, sign an HS256 token using the provider's public key as the HMAC secret (algorithm confusion). | M1 |
| S3 | Claim another tenant or extra roles in the request body or in headers. | M2 |
| S4 | Call a tool on the MCP server directly with no grant or a forged grant. | M7 |
| S5 | Use a DNS-rebinding page in a local browser to reach the tool server. | M9 |
| S6 | Forge the value that resumes a paused workflow to inject an "approved" decision. | M12 |

### Tampering

| ID | Path | Mitigations |
|---|---|---|
| T1 | Change the write's arguments between approval and execution. | M10, M11 |
| T2 | Reuse a grant for a different tool, different arguments or a write. | M7 |
| T3 | Place instructions in tool data so a model asks for a tool it was not granted. | M5, M6, M14 |
| T4 | Have the model return output that skips a control (a plan without review, a proposal for a different supplier or status, a "low risk" opinion on a screening hit). | M13, M14 |
| T5 | Edit or delete audit rows. | M17 |
| T6 | Edit an applied migration or a prompt after review. | M19, M20 |
| T7 | Weaken tool policy so a write no longer needs approval. | M5 |
| T8 | Replay or redeliver a task so the write runs twice. | M15, M16 |

### Repudiation

| ID | Path | Mitigations |
|---|---|---|
| R1 | A requester or approver denies having submitted or decided. | M17, M18 |
| R2 | **A grant captured before its first use can be used by the capturer.** Each grant is accepted once (`used_grants`, `integration/test_tool_server.py::test_a_grant_is_accepted_once`), so replay after use is refused, but nothing binds a grant to the connection that presents it. | A party able to read traffic between the platform and the tool server could race the legitimate call within the grant lifetime (default 60 seconds). | Mutual TLS between the services. | Planned |
| R3 | The tool server executes a call the platform has no record of. | M8, M18 |

### Information disclosure

| ID | Path | Mitigations |
|---|---|---|
| I1 | Read another tenant's workflow, approval, events or history by guessing ids. | M3 |
| I2 | Read another tenant's suppliers through a tool. | M8 |
| I3 | Obtain a bulk export through an injected instruction. | M5, M6 |
| I4 | Learn internals from error messages. | M22 |
| I5 | Find credentials, grants, prompts or tool arguments in logs or traces. | M21 |
| I6 | Read secrets from the repository or image. | M23 |

### Denial of service

| ID | Path | Mitigations |
|---|---|---|
| D1 | Flood the API with authenticated requests. | M4 |
| D2 | Send very large request bodies. | M4 |
| D3 | Cause a workflow to loop or spend without limit. | M24 |
| D4 | Submit a task that always fails, occupying workers. | M16 |
| D5 | Leave approvals pending forever. | M11 |
| D6 | Make the model provider slow or failing. | M25 |

### Elevation of privilege

| ID | Path | Mitigations |
|---|---|---|
| E1 | A caller without the role submits, decides or reads audit data. | M2 |
| E2 | A requester approves their own request. | M10 |
| E3 | An agent calls a tool granted to a different agent, or a read-only agent writes. | M5, M7 |
| E4 | An approval obtained for one call is used for another, or used twice. | M11 |
| E5 | An approval outlives a policy change that removed the grant. | M11 |
| E6 | Break out of a container to the host. | M26 |

## 6. Mitigations mapped to code and tests

Status applies to the mitigation as described. All tests named here were part
of the suite that passed (226 tests) in a Linux development container against
PostgreSQL 16.

| ID | Mitigation | Code | Tests | Status |
|---|---|---|---|---|
| M1 | Bearer tokens verified for signature, issuer, audience, expiry and required claims. HS256 secret must be at least 32 bytes. JWKS verifier accepts only asymmetric algorithms. API refuses `auth_mode=hs256` when `environment=production`. | [`packages/identity/`](../../packages/identity/__init__.py), [`api_service/dependencies/`](../../apps/api/api_service/dependencies/__init__.py), [`api_service/main.py`](../../apps/api/api_service/main.py) | `unit/test_identity.py::test_wrong_issuer_audience_or_expired_is_rejected`, `unit/test_identity.py::test_token_signed_with_another_key_is_rejected`, `unit/test_identity.py::test_unsigned_token_is_rejected`, `unit/test_identity.py::test_short_secret_is_rejected_at_construction`, `unit/test_identity.py::test_jwks_verifier_rejects_hmac_token_keyed_with_the_public_key`, `security/test_api_security.py::test_requests_without_a_valid_token_are_rejected`, `security/test_api_security.py::test_every_versioned_route_requires_authentication` | Implemented and tested, except the production start-up refusal, which is Implemented but not fully tested (no test). |
| M2 | Tenant and roles come only from verified token claims. Request models reject unknown fields. Each route requires a specific role. | [`api_service/dependencies/`](../../apps/api/api_service/dependencies/__init__.py), [`records`](../../packages/enterprise_ai_contracts/records/__init__.py) | `security/test_api_security.py::test_tenant_and_roles_in_the_request_body_or_headers_are_not_trusted`, `security/test_api_security.py::test_roles_are_enforced_per_operation`, `unit/test_contracts.py::test_submission_rejects_caller_supplied_tenant_or_roles` | Implemented and tested |
| M3 | Every tenant-facing query filters on `tenant_id`. "Not found" and "other tenant" return the same 404. | [`persistence/stores.py`](../../packages/persistence/stores.py), [`api_service/routes/`](../../apps/api/api_service/routes/) | `security/test_api_security.py::test_another_tenant_cannot_see_or_act_on_workflows_and_approvals`, `integration/test_persistence.py::test_workflow_lookup_is_scoped_to_the_tenant`, `integration/test_approvals.py::test_role_and_tenant_are_enforced` | Implemented and tested |
| M4 | Fixed-window rate limit per tenant and principal. Request bodies over the limit (default 65,536 bytes) are rejected with 413, by declared length or while streaming. | [`middleware/rate_limit.py`](../../apps/api/api_service/middleware/rate_limit.py), [`middleware/__init__.py`](../../apps/api/api_service/middleware/__init__.py) | `security/test_api_security.py::test_rate_limit_is_enforced_per_principal`, `unit/test_rate_limit.py::test_limit_applies_per_key_and_resets_each_window`, `security/test_api_security.py::test_oversized_request_bodies_are_rejected` | Implemented and tested |
| M5 | Tool policy is default deny, per agent, with argument allow-lists. A policy file in which a write grant does not require approval fails to load. The export tool is granted to no agent. | [`packages/authorization/`](../../packages/authorization/__init__.py), [`config/tool_policy.yaml`](../../config/tool_policy.yaml) | `unit/test_authorization.py::test_everything_else_is_denied`, `unit/test_authorization.py::test_granted_write_always_requires_approval`, `unit/test_authorization.py::test_policy_with_write_grant_lacking_approval_does_not_load`, `unit/test_authorization.py::test_export_tool_is_defined_but_granted_to_no_agent` | Implemented and tested |
| M6 | Tool output is validated against a result schema and passed to prompts as JSON-encoded data. A tool request that follows injected text is still subject to policy; the denial is recorded and raises the assessed risk. | [`agent_runtime/tools.py`](../../packages/agent_runtime/tools.py), [`agent_runtime/prompts.py`](../../packages/agent_runtime/prompts.py), [`agents/security_coordinator/`](../../agents/security_coordinator/__init__.py) | `integration/test_workflow.py::test_injected_instruction_in_tool_output_cannot_obtain_an_ungranted_tool`, `unit/test_prompts.py::test_variable_values_are_json_encoded_data`, `unit/test_agents.py::test_detected_instructions_raise_risk_to_high` | Implemented and tested with the mock provider only (see R5) |
| M7 | The tool server executes nothing without a grant whose signature, issuer, audience and expiry verify and whose tool, capability and argument digest match the call. Write grants must carry an approval id. | [`authorization/grants.py`](../../packages/authorization/grants.py), [`mcp_tool_server/authorization/`](../../apps/mcp-server/mcp_tool_server/authorization/__init__.py) | `integration/test_tool_server.py::test_tools_can_be_listed_without_a_grant_but_not_called`, `integration/test_tool_server.py::test_grant_is_bound_to_tool_arguments_key_audience_and_time`, `integration/test_tool_server.py::test_read_grant_cannot_write_and_write_needs_an_approval_reference`, `unit/test_grants.py::test_grant_for_another_tool_is_rejected`, `unit/test_grants.py::test_expired_grant_is_rejected` | Implemented and tested |
| M8 | The tool server takes the tenant from the grant, scopes every statement to it, validates arguments itself, and logs every grant check. | [`mcp_tool_server/tools/`](../../apps/mcp-server/mcp_tool_server/tools/__init__.py), [`mcp_tool_server/store.py`](../../apps/mcp-server/mcp_tool_server/store.py) | `integration/test_tool_server.py::test_valid_grant_reads_only_the_granted_tenant`, `integration/test_tool_server.py::test_write_to_a_supplier_outside_the_tenant_changes_nothing`, `integration/test_tool_server.py::test_arguments_are_validated_by_the_server` | Implemented and tested |
| M9 | The MCP transport enables DNS-rebinding protection with a `Host` allow-list and no allowed origins. The tool server port is not published to the host. | [`mcp_tool_server/server.py`](../../apps/mcp-server/mcp_tool_server/server.py), [`compose.yaml`](../../compose.yaml) | None | Implemented but not fully tested |
| M10 | Approvals are bound to a digest over tenant, workflow, invocation, agent, tool and arguments; the approver must present it; the approver needs the role, the same tenant, and must not be the requester. | [`packages/approvals/`](../../packages/approvals/__init__.py), [`api_service/routes/approvals.py`](../../apps/api/api_service/routes/approvals.py) | `integration/test_approvals.py::test_decision_requires_the_exact_request_digest`, `integration/test_approvals.py::test_requester_cannot_approve_their_own_request`, `security/test_api_security.py::test_approval_decision_controls` | Implemented and tested |
| M11 | A decision is final; approvals expire; an approval is consumed once, only by its invocation with the same digest; policy is evaluated again before the write. | [`packages/approvals/`](../../packages/approvals/__init__.py), [`persistence/stores.py`](../../packages/persistence/stores.py), [`worker_service/jobs/`](../../apps/worker/worker_service/jobs/__init__.py), [`agent_runtime/tools.py`](../../packages/agent_runtime/tools.py) | `integration/test_approvals.py::test_decision_is_final`, `integration/test_approvals.py::test_only_one_of_many_concurrent_decisions_wins`, `integration/test_approvals.py::test_unapproved_and_expired_approvals_cannot_be_consumed`, `integration/test_resilience.py::test_a_spent_approval_cannot_be_replayed`, `integration/test_resilience.py::test_expired_approval_cannot_be_decided_and_ends_the_workflow`, `integration/test_resilience.py::test_policy_change_after_approval_still_blocks_the_write` | Implemented and tested |
| M12 | The approval gate reads the decision from the approval store; the resume value is only a wake-up signal. | [`orchestration/supplier_onboarding.py`](../../packages/orchestration/supplier_onboarding.py) | `integration/test_workflow.py::test_denied_approval_ends_the_workflow_without_a_write`, `integration/test_resilience.py::test_redelivered_resume_task_does_not_repeat_side_effects` | Implemented and tested |
| M13 | The graph is fixed in code; model output cannot select steps or tools. | [`orchestration/supplier_onboarding.py`](../../packages/orchestration/supplier_onboarding.py) | `integration/test_workflow.py::test_six_agent_workflow_completes_after_human_approval`, `integration/test_workflow.py::test_requests_that_need_no_write_end_without_one` | Implemented and tested |
| M14 | Model output is validated against a schema, then checked by deterministic rules: plan structure, proposal equals request, hard security rules that the model opinion can tighten but not loosen, reviewer checks based on the reviewer's own read. | [`model_gateway/routing/`](../../packages/model_gateway/routing/__init__.py), [`agents/`](../../agents/) | `unit/test_model_gateway.py::test_output_that_violates_the_schema_is_rejected`, `unit/test_agents.py::test_plans_that_skip_controls_are_rejected`, `unit/test_agents.py::test_proposal_that_departs_from_the_request_is_rejected`, `unit/test_agents.py::test_hard_rules_block_regardless_of_the_model_opinion`, `unit/test_agents.py::test_model_opinion_can_tighten_but_never_loosen`, `unit/test_agents.py::test_reviewer_required_checks_compare_own_read_with_request_and_write`, `integration/test_workflow.py::test_screening_hit_is_rejected_by_policy_before_any_approval_or_write` | Implemented and tested |
| M15 | Writes are idempotent per key: the tool server stores each executed write in `write_ledger` and returns the stored result for a repeated key; a key reused with a different tenant or arguments is a conflict. Invocation ids and idempotency keys are derived deterministically. | [`mcp_tool_server/store.py`](../../apps/mcp-server/mcp_tool_server/store.py), [`agent_runtime/tools.py`](../../packages/agent_runtime/tools.py) | `integration/test_tool_server.py::test_write_executes_once_per_idempotency_key`, `integration/test_resilience.py::test_crash_after_the_write_is_retried_without_writing_twice` | Implemented and tested |
| M16 | Tasks are deduplicated by key, leased, retried with backoff a bounded number of times, then dead-lettered; one workflow runs on one worker at a time. | [`persistence/queue.py`](../../packages/persistence/queue.py), [`worker_service/consumers/`](../../apps/worker/worker_service/consumers/__init__.py) | `integration/test_persistence.py::test_enqueue_deduplicates_and_claim_leases_one_task_per_worker`, `integration/test_resilience.py::test_worker_does_not_run_a_workflow_another_worker_holds`, `integration/test_resilience.py::test_task_that_keeps_failing_is_dead_lettered_and_the_workflow_fails`, `integration/test_workflow.py::test_resubmission_with_the_same_idempotency_key_does_not_start_a_second_workflow` | Implemented and tested |
| M17 | Audit events are append-only (triggers on UPDATE, DELETE, TRUNCATE) and hash-chained; the chain can be verified. | [`persistence/audit.py`](../../packages/persistence/audit.py), [`migrations/0001_platform.sql`](../../migrations/0001_platform.sql) | `integration/test_persistence.py::test_audit_rows_cannot_be_updated_deleted_or_truncated`, `integration/test_persistence.py::test_tampering_behind_the_trigger_breaks_the_chain`, `integration/test_persistence.py::test_concurrent_appends_keep_one_unbroken_chain` | Implemented and tested |
| M18 | Every step, model call, tool request, denial, execution, approval request and decision, and workflow end is an audit event carrying tenant, principal, request id and trace id; the platform keeps a tool ledger and the tool server keeps its own access log. | [`agent_runtime/`](../../packages/agent_runtime/__init__.py), [`agent_runtime/tools.py`](../../packages/agent_runtime/tools.py), [`mcp_tool_server/store.py`](../../apps/mcp-server/mcp_tool_server/store.py) | `integration/test_workflow.py::test_audit_trail_records_every_agent_tool_model_and_approval_event`, `integration/test_workflow.py::test_history_exposes_checkpoints_and_tool_invocations_for_replay` | Implemented and tested |
| M19 | Applied migrations are checksummed; an edited migration stops the migrator; a failed migration rolls back. | [`persistence/__init__.py`](../../packages/persistence/__init__.py) | `integration/test_persistence.py::test_editing_an_applied_migration_is_detected`, `integration/test_persistence.py::test_failed_migration_leaves_nothing_behind` | Implemented and tested |
| M20 | Prompts are pinned by SHA-256 in a lock file; an edited or unpinned prompt is refused at load. | [`agent_runtime/prompts.py`](../../packages/agent_runtime/prompts.py), [`prompts/`](../../prompts/) | `unit/test_prompts.py::test_lock_file_matches_the_registry`, `unit/test_prompts.py::test_prompt_edited_without_updating_the_lock_is_refused`, `unit/test_prompts.py::test_unpinned_prompt_is_refused` | Implemented and tested |
| M21 | Span attributes carry identifiers, counts and digests only. The log formatter redacts sensitive keys, bearer tokens, JWTs and DSN passwords. | [`packages/telemetry/`](../../packages/telemetry/__init__.py) | `security/test_telemetry_hygiene.py::test_logs_contain_no_credentials_or_grants`, `security/test_telemetry_hygiene.py::test_span_attributes_carry_identifiers_only`, `unit/test_telemetry.py::test_sensitive_keys_are_redacted_recursively`, `unit/test_telemetry.py::test_secrets_embedded_in_strings_are_redacted` | Implemented and tested |
| M22 | All errors use one envelope with a stable code and a generic message; unexpected exceptions return `internal` and are logged server-side. | [`api_service/errors.py`](../../apps/api/api_service/errors.py), [`api_service/main.py`](../../apps/api/api_service/main.py) | `security/test_api_security.py::test_errors_do_not_disclose_internals`, `security/test_api_security.py::test_malformed_input_is_rejected_with_the_error_envelope`, `security/test_api_security.py::test_unknown_routes_and_methods_use_the_error_envelope` | Implemented and tested |
| M23 | Secrets have no defaults in settings; local secrets are generated into a git-ignored `.env`; `.dockerignore` keeps `.env` out of the image. | [`platform_config`](../../packages/platform_config/__init__.py), [`scripts/bootstrap_env.py`](../../scripts/bootstrap_env.py) | None. No secret scanner is configured. | Implemented but not fully tested |
| M24 | Per-workflow budgets cap steps, model calls, tool calls, estimated cost and duration; the researcher loop has a fixed maximum of three rounds. | [`agent_runtime/`](../../packages/agent_runtime/__init__.py), [`agents/researcher/`](../../agents/researcher/__init__.py) | `integration/test_workflow.py::test_budget_limits_stop_a_workflow`, `unit/test_budget.py::test_count_limits_stop_the_call_that_would_exceed_them`, `unit/test_budget.py::test_cost_limit_blocks_further_calls_once_exceeded`, `unit/test_budget.py::test_duration_limit_counts_time_from_earlier_steps` | Implemented and tested |
| M25 | Model calls have a timeout, bounded retries with backoff and a circuit breaker per alias. | [`model_gateway/routing/`](../../packages/model_gateway/routing/__init__.py) | `unit/test_model_gateway.py::test_slow_provider_times_out`, `unit/test_model_gateway.py::test_retries_are_bounded`, `unit/test_model_gateway.py::test_circuit_opens_after_repeated_failures_and_recovers_after_cooldown` | Implemented and tested with injected faults |
| M26 | Application containers run as uid 10001 with a read-only root file system, all capabilities dropped and `no-new-privileges`. Only the API is published, on `127.0.0.1`. CPU and memory limits are in an overlay file that has not been run. | [`Dockerfile`](../../Dockerfile), [`compose.yaml`](../../compose.yaml) | No automated assertion. The stack ran with these options in the Compose acceptance run. | Implemented but not fully tested |

## 7. Residual risks

These are known and accepted for the local profile. Each names what would
close it.

| ID | Residual risk | Effect | What would close it | Status of the fix |
|---|---|---|---|---|
| R1 | **The grant key is a shared HS256 secret.** The tool server holds the same key the platform signs with. | A compromised tool server can mint valid grants. It gains nothing beyond its own tools and data, but the "verify, cannot mint" property does not hold, and anyone who obtains the key can call any tool for any tenant. | Asymmetric grant signing with the private key held only by the platform. | Planned |
| R2 | **A grant captured before its first use can be used by the capturer.** Each grant is accepted once (`used_grants`, `integration/test_tool_server.py::test_a_grant_is_accepted_once`), so replay after use is refused, but nothing binds a grant to the connection that presents it. | A party able to read traffic between the platform and the tool server could race the legitimate call within the grant lifetime (default 60 seconds). | Mutual TLS between the services. | Planned |
| R3 | **The rate limiter is in process memory.** | With N API replicas the effective limit is N times the configured value, and it resets on restart. It runs after authentication, so unauthenticated requests are not rate limited at all. | A limiter at the ingress or in a shared store, including a pre-authentication limit. | Planned |
| R4 | **The audit chain does not protect against a database superuser or the table owner.** | Such a user can disable the triggers, rewrite rows and recompute the chain. Removing the newest rows leaves a valid shorter chain. Nothing exports the head hash. | External write-once storage for events and periodic anchoring of the head hash. | Planned |
| R5 | **The model is a mock.** | Resistance of a real model to prompt injection, its tendency to emit schema-valid output from these prompts, and the usefulness of its risk opinion are untested. The tests show that policy holds when the model obeys an injected instruction; they do not show what a real model would do. | A real provider adapter plus an adversarial evaluation suite. | Planned |
| R6 | **No PostgreSQL row-level security.** | Tenant isolation rests entirely on application code adding `tenant_id` to each query. A query written without the filter would cross tenants and nothing in the database would stop it. | RLS policies keyed on a per-connection tenant setting. | Planned |
| R7 | **One database role per database, and it also runs migrations.** | `platform_app` and `tool_app` own their databases. The runtime credential can alter schema, drop the audit triggers, and read every tenant's rows. | Separate migration and runtime roles; revoke DDL and trigger rights from the runtime role. | Planned |
| R8 | **No worker lease heartbeat.** | A task that runs longer than the lease (default 60 seconds) becomes claimable by another worker. The per-workflow advisory lock and idempotent steps prevent a double write, but work can be repeated and a task can be settled late. | A heartbeat that extends the lease while the task runs. | Planned |
| R9 | Audit chain verification runs inline. | The endpoint is restricted to the `platform.audit` operator role and refused for tenant roles (`security/test_api_security.py::test_roles_are_enforced_per_operation`), but each call scans the whole table. | Run verification as a background job and serve the stored result. | Planned |
| R10 | Audit appends are separate statements from the facts they record. | A crash between creating a workflow and appending `workflow.started`, or between a decision and its event, leaves the audit trail without that event until it is repaired: a client retry rewrites the submission event, and the worker's maintenance loop rewrites a decision event and its resume task (`test_resilience.py::test_submit_retry_repairs_a_workflow_stored_without_its_event_or_task`, `::test_decision_committed_without_its_event_or_task_is_recovered`). A submission that is never retried stays unrepaired. | Write the fact and the event in one transaction (transactional outbox). | Planned |
| R11 | Checkpoints, `approvals.arguments` and `tool_invocations.result` hold business data outside the hash chain and without field-level protection. | A database reader sees tool results and arguments; changes to them are not detected by chain verification. | Encryption at rest, RLS, retention limits. | Planned |
| R12 | No TLS between services and no network policy beyond the Compose network. | Traffic between containers, including grants and database passwords, is readable by anything on that network. | TLS and mutual authentication in the production profile. | Planned |
| R13 | The three services share one image. | The tool server container contains platform source code, though not platform credentials. | Separate images. | Planned |
| R14 | No dependency audit, SBOM, image scan or secret scan has been run, and no CI workflow exists. | Known-vulnerable dependencies or a committed secret would not be caught automatically. | CI with dependency audit, SBOM, image and secret scanning. | Planned |
| R15 | Separation of duties compares principal ids. | One person with two identities can request and approve. | Identity-provider controls; out of scope for this repository. | Not planned here |
| R16 | Health endpoints are unauthenticated. | `/healthz` and `/readyz` reveal liveness and database reachability to anyone who can reach the port. | Network restriction at the ingress. | Planned |

## 8. Fail-open and fail-closed behaviour

"Closed" means the operation is refused or the workflow stops without the
side effect. "Open" means the system continues with reduced protection.

| Condition | Behaviour | Closed or open | Evidence |
|---|---|---|---|
| Bearer token missing, malformed or invalid | 401; no handler code runs | Closed | `security/test_api_security.py::test_requests_without_a_valid_token_are_rejected` |
| JWKS endpoint unreachable or key not found (JWKS mode) | Verification fails; 401 | Closed | `unit/test_identity.py::test_jwks_verifier_rejects_token_signed_by_another_key` covers an unknown key; an unreachable endpoint has no test |
| Required secret missing at start-up | Process fails to start | Closed | No test |
| `auth_mode=hs256` with `environment=production` | API fails to start | Closed | No test |
| Tool policy file invalid, or a write grant without `requires_approval` | Policy fails to load; the process fails to start | Closed | `unit/test_authorization.py::test_invalid_policy_documents_do_not_load`, `unit/test_authorization.py::test_policy_with_write_grant_lacking_approval_does_not_load` |
| Agent or tool not listed in policy | Denied, recorded as `tool.denied` | Closed | `unit/test_authorization.py::test_everything_else_is_denied` |
| Prompt file edited or not in the lock file | Prompt refused; the step ends the workflow as `failed` with `model_unavailable` | Closed | `unit/test_prompts.py::test_prompt_edited_without_updating_the_lock_is_refused` |
| Model output fails schema validation | Workflow `failed` with `invalid_model_output` | Closed | `unit/test_model_gateway.py::test_output_that_violates_the_schema_is_rejected` |
| Model provider error, timeout or open circuit | Retries, then workflow `failed` with `model_unavailable` | Closed | `unit/test_model_gateway.py::test_retries_are_bounded` |
| Budget limit reached | The call that would exceed it is not made; workflow `failed` with `budget_exceeded` | Closed | `integration/test_workflow.py::test_budget_limits_stop_a_workflow` |
| Grant missing, invalid, expired or mismatched at the tool server | Call refused and logged; the platform records `tool.denied` by the tool server | Closed | `integration/test_tool_server.py::test_grant_is_bound_to_tool_arguments_key_audience_and_time` |
| Tool server unreachable or times out | Tool call raises; the task is retried with backoff, then dead-lettered and the workflow fails | Closed | `integration/test_resilience.py::test_task_that_keeps_failing_is_dead_lettered_and_the_workflow_fails` |
| Tool result fails schema validation | Recorded as failed; the task is retried, then dead-lettered | Closed | No dedicated test |
| Approval pending | Workflow stays paused; no write | Closed | `integration/test_workflow.py::test_six_agent_workflow_completes_after_human_approval` |
| Approval denied, expired, missing or already spent for another invocation | Workflow `rejected`; no write | Closed | `integration/test_workflow.py::test_denied_approval_ends_the_workflow_without_a_write`, `integration/test_resilience.py::test_a_spent_approval_cannot_be_replayed` |
| Policy changed after approval | Write denied at execution | Closed | `integration/test_resilience.py::test_policy_change_after_approval_still_blocks_the_write` |
| Read-back after the write does not match | Workflow `failed` with `read_back_mismatch`. The write has already happened and is not rolled back. | Closed for the outcome, not for the side effect | No dedicated test |
| Reviewer check fails | Workflow `failed` with `review_failed`. The write is not rolled back. | Closed for the outcome, not for the side effect | `unit/test_agents.py::test_reviewer_required_checks_compare_own_read_with_request_and_write` |
| Platform database unreachable | `/readyz` returns 503; API requests fail with 500; the worker logs the error and keeps polling | Closed | No test |
| Audit append fails | The exception propagates: the API request fails or the workflow step fails and is retried. No step continues without its audit event. | Closed | No dedicated test |
| Process stops between a fact and its audit event (API paths) | The fact is stored without the event until a client retry (submission) or the worker's maintenance loop (decision) writes it | Open until repaired | `integration/test_resilience.py::test_submit_retry_repairs_a_workflow_stored_without_its_event_or_task`, `::test_decision_committed_without_its_event_or_task_is_recovered`; residual risk R10 |
| Worker dies mid-task | Lease lapses; another worker resumes from the last checkpoint | Closed | `integration/test_resilience.py::test_task_abandoned_by_a_dead_worker_is_picked_up_after_its_lease` |
| Rate limiter state lost on API restart | Counters reset; requests are allowed | Open | By design; residual risk R3 |
| More than one API replica | Each replica enforces the limit separately | Open | By design; residual risk R3 |
| No OTLP endpoint configured | Spans are created and propagated but not exported; logs and audit events still carry trace ids | Open (observability only) | `integration/test_workflow.py::test_one_trace_spans_api_worker_model_and_tool_server` uses an in-memory exporter |
| OTLP endpoint configured but unreachable | The batch exporter drops spans in the background; requests are not blocked | Open (observability only) | No test |
| Metrics | Counters are recorded against the default no-op meter provider; nothing is exported | Open (observability only) | No test |
| Tool server access log insert fails | The exception propagates and the tool call fails | Closed | No test |
| No worker running | Submissions are accepted and queued; approvals past their deadline are still refused at decision time, but waiting workflows are not ended until a worker starts | Closed for writes | No test |

## 9. Assumptions

- The host running the local profile is trusted, and `.env` is readable only
  by its owner.
- PostgreSQL is trusted for integrity and its superuser is trusted.
- Clocks of the API, worker and tool server agree to within a few seconds.
- All data is synthetic. No real supplier, person or organisation is
  represented; tenant names `acme` and `globex` and supplier ids `S-1001`
  onward are invented.

## 10. Review triggers

Revisit this document when any of the following changes: a real model provider
is added; a tool with a new side effect is added; the grant signing scheme
changes; the system is deployed anywhere other than a single developer host;
a second workflow type is added.
