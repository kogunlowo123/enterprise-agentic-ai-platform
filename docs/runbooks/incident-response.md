# Runbook: incident response

Procedures for diagnosing and containing faults in the platform.

**Execution status.** The diagnostic queries below were written against the
schema in this repository. The containment and recovery procedures have not
been executed against a running stack or rehearsed, and there is no
production deployment. Treat them as a reviewed draft: run them first in a
disposable environment.

Commands use `docker compose`; `podman compose` takes the same arguments.

## Shell shortcuts used below

```sh
# psql in the platform database / the tool database, as the superuser
alias psql-platform='docker compose exec postgres psql -U postgres -d platform'
alias psql-tool='docker compose exec postgres psql -U postgres -d tooldata'
```

Use the superuser only for reading during an incident. Every statement in
this runbook that changes data says so.

## Severity guide

| Severity | Meaning in this system | Examples |
|---|---|---|
| SEV1 | An unauthorised or duplicated write, cross-tenant access, a broken audit chain, or a leaked signing key or database credential | Sections 6, 7, 8 |
| SEV2 | Workflows cannot progress for all tenants | Sections 1, 2, 4 |
| SEV3 | Individual workflows failed or are slow; no integrity concern | Sections 3, 5 |

## First five minutes

1. Record the time, the reporter and the symptom. Collect a `request_id`,
   `workflow_id` or `trace_id` if one is available; every log line, audit
   event and error response carries at least one of them.
2. Check process health:
   ```sh
   docker compose ps
   curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/readyz
   ```
3. Look at queue state and workflow states:
   ```sql
   SELECT status, count(*) FROM tasks GROUP BY status;
   SELECT status, count(*) FROM workflows GROUP BY status;
   ```
4. Verify the audit chain (any token with `audit.read`):
   ```sh
   curl -s http://127.0.0.1:8080/v1/audit/verify -H "Authorization: Bearer $TOKEN"
   ```
5. If any SEV1 indicator is present, contain first (section 9), then diagnose.

## 1. Workflows stay `queued`

Cause is almost always that no worker is consuming.

```sh
docker compose ps worker
docker compose logs --tail=200 worker
```

```sql
-- Oldest runnable task and how long it has waited.
SELECT task_id, workflow_id, kind, status, attempts, available_at, now() - created_at AS age
FROM tasks WHERE status IN ('queued','leased') ORDER BY created_at LIMIT 10;
```

- Worker not running: `docker compose up -d worker`. Queued tasks are picked
  up; nothing is lost.
- Worker running, tasks `leased` with `lease_expires_at` in the future:
  work is in progress.
- Worker unhealthy: its health check reads a heartbeat file that the
  maintenance thread rewrites every five seconds. A stale file means the
  maintenance loop is failing; the log line is `maintenance loop error`.
- Worker log shows `consumer loop error` repeatedly: the database is
  unreachable or the pool is exhausted (section 4).

## 2. Workflows stay `awaiting_approval`

Expected while nobody has decided. Investigate only if a decision was made.

```sql
SELECT approval_id, workflow_id, status, expires_at, decided_by, decided_at, consumed_at
FROM approvals WHERE workflow_id = '<workflow_id>';

SELECT task_id, kind, dedupe_key, status, attempts, last_error
FROM tasks WHERE workflow_id = '<workflow_id>' ORDER BY created_at;
```

- Approval `approved` and a `decision:<approval_id>` task is `queued`: the
  worker has not run it yet (section 1).
- Approval `approved` or `denied` and no `decision:` task exists: the API
  stopped between recording the decision and enqueueing. The decision cannot
  be repeated (it is final). The worker's maintenance loop repairs this on its
  own: about ten seconds after the decision it appends the missing decision
  event and enqueues the resume task, logging `resumed a decided approval
  that had no task`. If that has not happened, the worker is not running
  (section 1). No manual SQL is needed; the worker reads the decision from the
  approval row, so the repair cannot approve anything that was not approved.
- Approval `pending` past `expires_at`: no worker has been running to expire
  it. Start the worker.

## 3. A workflow ended `failed`

```sh
curl -s http://127.0.0.1:8080/v1/workflows/<workflow_id> -H "Authorization: Bearer $TOKEN" | jq '{status, error, outcome: .result.outcome}'
curl -s http://127.0.0.1:8080/v1/workflows/<workflow_id>/events?limit=200 -H "Authorization: Bearer $TOKEN" | jq -r '.items[] | "\(.seq) \(.event.event_type) \(.event.agent_id // "-")"'
```

| `error.code` | Meaning | Action |
|---|---|---|
| `budget_exceeded` | A step, model-call, tool-call, cost or duration limit was reached | Resubmit with a larger `budget` if justified |
| `invalid_model_output` | Model output failed its schema | With the mock provider this indicates a code defect in a responder |
| `model_unavailable` | Provider error after retries, open circuit, or a prompt that failed its hash check | Check worker logs; for prompts run the lock check in the [upgrade runbook](migrations-and-upgrades.md#prompt-changes) |
| `invalid_plan`, `proposal_mismatch` | A deterministic check rejected model output | Expected control behaviour; investigate only if frequent |
| `read_back_mismatch`, `review_failed` | The write happened but verification failed | SEV1: go to section 6 |
| `task_dead_lettered` | The task failed `max_attempts` times | Section 5 |

A `rejected` workflow is a business outcome (`screening_hit`,
`approval_denied`, `approval_expired`, `write_denied`, and so on), not a
fault.

## 4. Database unreachable or slow

Symptoms: `/readyz` returns 503, API returns 500 with code `internal`, worker
logs `consumer loop error`.

```sh
docker compose ps postgres
docker compose logs --tail=100 postgres
```

```sql
SELECT state, count(*) FROM pg_stat_activity WHERE datname IN ('platform','tooldata') GROUP BY state;
SELECT pid, now() - xact_start AS xact_age, state, left(query, 80)
FROM pg_stat_activity WHERE xact_start IS NOT NULL ORDER BY xact_start LIMIT 10;
-- Advisory locks currently held (workflow locks are session-level).
SELECT pid, classid, objid, granted FROM pg_locks WHERE locktype = 'advisory';
```

Each process opens at most 10 connections to the platform database (5 for
the tool server to its own). When the database returns, the API recovers on
the next request and workers resume polling. Tasks whose lease lapsed during
the outage are redelivered and continue from their last checkpoint.

## 5. Dead-lettered tasks

```sql
SELECT task_id, workflow_id, kind, attempts, last_error, updated_at
FROM tasks WHERE status = 'dead' ORDER BY updated_at DESC LIMIT 20;
```

When a task is dead-lettered the worker marks its workflow `failed` with code
`task_dead_lettered` and appends a `workflow.failed` audit event. A workflow
in a terminal state cannot be restarted: the store refuses to move it and the
consumer completes any further task for it without running the graph.
Resetting a dead task to `queued` therefore does nothing useful.

Recovery is to fix the cause shown in `last_error` and submit the request
again with a new `Idempotency-Key`. The new workflow has a new workflow id,
so it derives new invocation ids and needs its own approval. If the dead
workflow had already performed its write, the new workflow ends as
`rejected` with `no_change_required`.

Before resubmitting, check whether the dead workflow wrote:

```sql
-- platform database
SELECT invocation_id, tool, capability, status, completed_at
FROM tool_invocations WHERE workflow_id = '<workflow_id>' AND capability = 'write';
```
```sql
-- tooldata database
SELECT idempotency_key, approval_id, result, executed_at
FROM write_ledger WHERE invocation_id = '<invocation_id>';
```

## 6. Suspected unauthorised or duplicated write (SEV1)

1. Contain: stop the worker so no further writes occur.
   ```sh
   docker compose stop worker
   ```
2. Establish what the tool server actually executed. `write_ledger` has one
   row per executed write.
   ```sql
   -- tooldata database
   SELECT executed_at, tenant_id, tool, invocation_id, approval_id, result
   FROM write_ledger ORDER BY executed_at DESC LIMIT 50;
   SELECT tenant_id, supplier_id, onboarding_status, version, updated_at
   FROM suppliers WHERE supplier_id = '<supplier_id>';
   ```
   A supplier whose `version` is higher than 1 plus the number of ledger rows
   for it was changed outside the tool.
3. For each ledger row, confirm the approval chain in the platform database.
   ```sql
   SELECT a.approval_id, a.status, a.requested_by, a.decided_by, a.decided_at,
          a.consumed_at, a.request_digest, a.arguments
   FROM approvals a WHERE a.approval_id::text = '<approval_id>';
   ```
   Expect status `consumed`, `decided_by` different from `requested_by`, and
   arguments equal to the ledger result.
4. Compare with the audit trail: the workflow must show `tool.requested`,
   `tool.approval.requested`, `tool.approved` and one `tool.executed` for the
   invocation.
5. Check for calls the platform never recorded:
   ```sql
   -- tooldata database: every grant check the tool server made
   SELECT occurred_at, tool, decision, reason, tenant_id, agent_id, invocation_id
   FROM tool_access_log WHERE occurred_at > now() - interval '24 hours' ORDER BY occurred_at;
   ```
   An `allowed` row whose `invocation_id` is absent from the platform's
   `tool_invocations` table means a grant was minted outside the platform:
   treat the grant signing key as compromised (section 8).
6. Correcting the supplier record is a business decision and is done by
   submitting a new, approved workflow, not by editing the row.

## 7. Audit chain verification fails (SEV1)

`/v1/audit/verify` returns `valid: false` and `first_invalid_seq`.

1. Contain: stop the API and the worker so the chain is not extended.
   ```sh
   docker compose stop api worker
   ```
2. Take a dump of the platform database before anything else
   ([backup runbook](backup-restore.md)). Do not attempt to repair rows: the
   table rejects updates by design, and a repair would destroy evidence.
3. Inspect the break.
   ```sql
   SELECT seq, event_id, event_type, tenant_id, workflow_id, occurred_at, prev_hash, hash
   FROM audit_events WHERE seq BETWEEN <first_invalid_seq> - 2 AND <first_invalid_seq> + 2 ORDER BY seq;
   -- Are the protective triggers still present and enabled?
   SELECT tgname, tgenabled FROM pg_trigger WHERE tgrelid = 'audit_events'::regclass AND NOT tgisinternal;
   ```
   `tgenabled = 'O'` is enabled. A missing or disabled trigger means someone
   with owner or superuser rights changed the table.
4. Compare with the most recent backup to identify which rows differ.
5. Treat the database credentials as compromised and rotate them
   ([secret rotation runbook](secret-rotation.md)).

Limit of this control: a party with owner or superuser rights can rewrite the
whole chain consistently, and removing the newest rows leaves a valid shorter
chain. A passing verification is therefore not proof of integrity against
that party. See residual risk R4 in the
[threat model](../threat-model/README.md#7-residual-risks).

## 8. Suspected credential compromise (SEV1)

| Credential | Consequence if leaked | Immediate action |
|---|---|---|
| `EAIP_TOOL_GRANT_SIGNING_KEY` | Any tool can be called for any tenant by anyone who can reach the tool server | Rotate; see [secret rotation](secret-rotation.md#tool-grant-signing-key). Review `tool_access_log` and `write_ledger` for the exposure window (section 6). |
| `EAIP_AUTH_HS256_SECRET` (local profile) | Any principal in any tenant can be impersonated at the API | Rotate; all issued tokens become invalid. Review `audit_events` for `workflow.started` and `tool.approved` events in the window. |
| `PLATFORM_DB_PASSWORD` | Full read and write on the platform database, including the ability to drop audit triggers | Rotate; verify triggers and the chain (section 7). |
| `TOOL_DB_PASSWORD` | Full read and write on supplier data, bypassing grants and the ledger | Rotate; reconcile `suppliers.version` with `write_ledger` (section 6). |
| `POSTGRES_SUPERUSER_PASSWORD` | Everything above | Rotate all five secrets. |

## 9. Containment actions

| Goal | Action | Effect |
|---|---|---|
| Stop all writes to business data | `docker compose stop worker` | The worker finishes in-flight tasks within the 30-second stop grace period, then exits. Submissions are still accepted and queue up. |
| Stop tool access entirely | `docker compose stop mcp-server` | Tool calls fail; running tasks retry with backoff and are dead-lettered after three attempts, failing their workflows. Prefer stopping the worker first. |
| Stop new submissions and decisions | `docker compose stop api` | Clients receive connection errors. |
| Revoke the write grant | Remove or change the `executor` entry for `supplier_directory_set_onboarding_status` in `config/tool_policy.yaml`, rebuild the image and restart the worker and API | Policy is read at process start. Pending and approved writes are then denied at execution with `write_denied`. A policy file in which a write grant lacks `requires_approval: true` will not load. |
| Block one principal | No per-principal block exists in this repository | Revoke at the identity provider; in the local profile rotate the HS256 secret. |

## 10. After the incident

- Keep the database dump, the `docker compose logs` output for all services
  and the audit events for the affected workflows.
- Write down the timeline using `request_id` and `trace_id` to join API
  logs, worker logs, audit events and tool access log rows.
- If a control failed, add a test that reproduces the failure before fixing
  it.
- Update the threat model if a new path was found.
