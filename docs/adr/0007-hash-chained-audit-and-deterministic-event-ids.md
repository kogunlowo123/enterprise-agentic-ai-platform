# ADR 0007: Hash-chained append-only audit log with deterministic event ids

Status: Accepted

## Context

An auditor needs to answer, for any workflow: who asked for what, which agents
ran, which tools were requested, allowed, denied and executed, who approved,
what it cost, and how it ended. The record must resist quiet alteration.

Two properties of the runtime make this harder. Workflow steps are re-executed
after a crash or a resume ([ADR 0001](0001-langgraph-fixed-graph-with-postgres-checkpoints.md)),
so a naive emitter would write the same fact twice. And the application's own
database role is the writer, so the application must not be able to rewrite
history unnoticed.

## Decision

1. **One table, append-only.** Events are rows in `audit_events`
   ([`0001_platform.sql`](../../migrations/0001_platform.sql)). Triggers raise
   an exception on `UPDATE`, `DELETE` and `TRUNCATE`.
2. **Hash chain.** Each row stores `prev_hash` and
   `hash = SHA-256(prev_hash + canonical_json(envelope))`. The first row
   chains from 64 zeros. Appends take a transaction-scoped advisory lock so
   concurrent writers produce one unbroken chain
   ([`audit.py`](../../packages/persistence/audit.py)).
3. **Deterministic event ids.** Inside a workflow, the emitter derives the
   event id as a UUIDv5 from the workflow and a stable key such as
   `step.started:planner`, `tool.requested:<invocation_id>` or `final`
   ([`agent_runtime`](../../packages/agent_runtime/__init__.py)). The insert
   uses `ON CONFLICT (event_id) DO NOTHING`, so re-emitting a fact after a
   retry stores nothing and does not disturb the chain.
4. **Identifiers and digests, not payloads.** Events carry ids, the tool
   name, argument and result digests, token counts and cost. They do not carry
   prompts, tool arguments or tool results.
5. **Verification.** `AuditLog.verify_chain` recomputes the chain from the
   first row and reports the first sequence number that does not match. It is
   exposed as `GET /v1/audit/verify` for callers with the `platform.audit` role, which is not a tenant role.
6. **Tenant-scoped reads.** `GET /v1/workflows/{id}/events` returns a
   workflow's events for the caller's tenant only, paged by sequence number.

Events appended by the API outside a workflow step (`workflow.started`,
`tool.approved`, `tool.denied` by an approver) and the worker's dead-letter
`workflow.failed` use the envelope's own generated id. They are written once,
on paths that do not repeat: workflow creation is idempotent and only the
creating request appends, and a decision succeeds once.

## Alternatives considered

- **Application logs as the audit trail.** Rejected; logs are not
  transactional with the facts they describe, have no integrity protection
  and are shaped for operators.
- **Per-tenant chains.** Verification could then be scoped to a tenant.
  Rejected for now in favour of one global order that is simple to verify;
  see Risks.
- **Random event ids with deduplication by content.** Fragile; two legitimate
  events can have equal content.
- **An external append-only store or ledger service.** Stronger guarantees
  against a privileged database user. **Planned** for the production profile;
  not available offline.
- **Signing each event with a platform key.** Adds origin authenticity, not
  completeness. Could be added to the chain later.

## Consequences

- Altering or removing any row is detectable by recomputing the chain, and
  the triggers stop the application role from doing so through ordinary SQL.
- A workflow's audit trail is the same whether it ran once or was retried
  several times.
- The chain lock serialises audit appends across all tenants and workflows.
- The audit trail cannot answer "what were the exact arguments" on its own; it
  gives the digest, and the arguments are in the `approvals` and
  `tool_invocations` tables and in checkpoints, which are not chained.

## Risks

- **A database superuser or the table owner can defeat it.** They can disable
  the triggers, rewrite rows and recompute every hash. In the local profile
  the application role owns the database and is also the role that runs
  migrations, so a compromise of that credential is sufficient. The chain
  makes tampering detectable only against a copy of the head hash held
  elsewhere; nothing exports the head hash today (**Planned**).
- **Truncating the tail** (removing the newest rows) leaves a valid shorter
  chain. Detecting it needs an external record of the last sequence number
  and hash.
- **The verify endpoint is global.** It scans the whole table and reports the
  total event count, so it is restricted to the `platform.audit` operator role
  and refused for every tenant role. It still runs the scan inline on request.
- **Audit appends are not in the same transaction as the fact they record.**
  The API inserts the workflow row, then appends `workflow.started`, then
  enqueues the task, as separate statements; a decision, its event and its
  resume task are separate in the same way. Both follow-ups are idempotent
  and repaired rather than made atomic. A client retry of a submission with
  the same idempotency key writes the event (with a deterministic id) and the
  task again. For decisions, the worker's maintenance loop finds any decided
  approval whose workflow still waits with no task in flight and writes the
  event and the task (`resume_decided_approvals`). Covered by
  `tests/integration/test_resilience.py::test_submit_retry_repairs_a_workflow_stored_without_its_event_or_task`
  and `::test_decision_committed_without_its_event_or_task_is_recovered`.
  What remains: between the fact and the repair the audit trail lacks the
  event, and a submission whose client never retries is never repaired.
- A single global lock is a throughput limit.
- No retention or archival job exists; the table grows without bound.

## Reconsider when

- A production deployment is planned: separate the migration role from the
  runtime role, revoke trigger and DDL rights from the runtime role, and
  forward events and periodic head hashes to write-once storage.
- Audit append latency shows up in workflow latency.
- Tenants require independent verification or independent retention.

## Evidence

Status: **Implemented and tested**. External anchoring and forwarding:
**Planned**.

- `tests/integration/test_persistence.py::test_audit_chain_verifies_and_storing_the_same_event_twice_keeps_one`
- `tests/integration/test_persistence.py::test_audit_rows_cannot_be_updated_deleted_or_truncated`
- `tests/integration/test_persistence.py::test_tampering_behind_the_trigger_breaks_the_chain`
- `tests/integration/test_persistence.py::test_concurrent_appends_keep_one_unbroken_chain`
- `tests/integration/test_workflow.py::test_audit_trail_records_every_agent_tool_model_and_approval_event`
- `tests/integration/test_resilience.py::test_redelivered_resume_task_does_not_repeat_side_effects`
