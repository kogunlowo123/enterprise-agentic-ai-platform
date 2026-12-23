# Runbook: backup and restore

How to back up and restore the two PostgreSQL databases that hold all
durable state.

**Execution status.** None of the procedures in this document has been
executed, locally or elsewhere. No backup job, schedule or retention policy
exists in this repository (**Planned**). The commands are standard
PostgreSQL tooling applied to this schema; rehearse them in a disposable
environment before relying on them, and record the rehearsal here.

Commands use `docker compose`; `podman compose` takes the same arguments.

## What holds state

| Store | Contents | Loss means |
|---|---|---|
| Database `platform` | `workflows`, `tasks`, `approvals`, `tool_invocations`, `audit_events`, LangGraph checkpoint tables, `schema_migrations` | Workflow history, pending approvals, the audit trail and the ability to resume paused workflows |
| Database `tooldata` | `suppliers`, `screening_results`, `write_ledger`, `tool_access_log`, `tool_schema_migrations` | Supplier data, the record of executed writes (and with it write deduplication) and the tool access log |
| `.env` | Database passwords, HS256 caller secret, grant signing key | Roles in a restored volume cannot be logged into; see below |

The application containers are stateless. Both databases live in one
PostgreSQL instance on the `pgdata` volume.

Not in the databases and therefore not covered by a database backup: the
tool policy, prompts, model aliases and migrations (in the repository and the
image), and `.env` (on the host only).

## Consistency between the two databases

The platform records that a write was executed (`tool_invocations`, the
`tool.executed` audit event, the checkpoint); the tool server records the
write itself (`suppliers`, `write_ledger`). They are separate databases and a
logical dump of one is not atomic with a dump of the other.

Take both dumps with no writes in flight: stop the worker first. The API can
stay up; it does not write to `tooldata`, and submissions made during the
dump are either in the platform dump or not, consistently.

If the two are restored to different points in time:

| Situation | Effect | Handling |
|---|---|---|
| `platform` older than `tooldata` | A workflow that had completed is restored as paused or running. When it resumes, it derives the same invocation id and idempotency key, and the tool server returns the stored result from `write_ledger` with `deduplicated: true`. No second write. If the approval was restored as `pending`, it must be decided again. | None needed beyond re-deciding approvals. |
| `tooldata` older than `platform` | The platform shows a completed workflow and a `tool.executed` event for a write that is no longer in `suppliers` or `write_ledger`. Nothing re-runs it, because the workflow is terminal. | Find them with the reconciliation query below and resubmit each as a new workflow. |

## Backup (logical, local profile)

```sh
# 1. Quiesce writes. In-flight tasks finish within the stop grace period.
docker compose stop worker

# 2. Dump both databases in custom format.
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
docker compose exec -T postgres pg_dump -U postgres -d platform -Fc > "platform-$STAMP.dump"
docker compose exec -T postgres pg_dump -U postgres -d tooldata -Fc > "tooldata-$STAMP.dump"

# 3. Record the audit chain head with the backup.
docker compose exec -T postgres psql -U postgres -d platform -At \
  -c "SELECT seq, hash FROM audit_events ORDER BY seq DESC LIMIT 1" > "audit-head-$STAMP.txt"

# 4. Resume.
docker compose start worker
```

Roles and their passwords are cluster-level objects and are not in a
per-database dump. Either keep `.env` with the backup set (encrypted, with
access restricted), or dump roles separately:

```sh
docker compose exec -T postgres pg_dumpall -U postgres --roles-only > "roles-$STAMP.sql"
```

`roles-*.sql` contains password hashes. The dumps contain every tenant's
workflow inputs, tool results and approval arguments. Store all of them
encrypted and with the same access restrictions as the database.

The file `audit-head-*.txt` is the only record outside the database of how
long the chain was and what its last hash was. Keep it somewhere the database
administrator cannot rewrite; it is what allows a later truncation or rewrite
of the chain to be noticed.

## Restore into a fresh local stack

```sh
# 1. Start from an empty volume. This deletes the current local databases.
docker compose down -v

# 2. Start PostgreSQL only. The init script creates the roles (with the
#    passwords in the current .env) and two empty databases.
docker compose up -d --wait postgres

# 3. Restore. Do not run the migrate services first: the dumps contain the
#    schema, the migration tables and the checkpoint tables.
docker compose exec -T postgres pg_restore -U postgres -d platform --no-owner --role=platform_app < platform-<STAMP>.dump
docker compose exec -T postgres pg_restore -U postgres -d tooldata --no-owner --role=tool_app < tooldata-<STAMP>.dump

# 4. Start everything. The migrate services find every migration already
#    applied, compare checksums and apply only newer files.
docker compose up -d --wait
```

`pg_restore` loads `audit_events` with `INSERT`/`COPY`, which the append-only
triggers allow; they block only `UPDATE`, `DELETE` and `TRUNCATE`.

If the image is newer than the backup and contains migration files that were
edited rather than added, `migrate` stops with `... changed after it was
applied`. Restore with an image whose migrations match, then upgrade
normally.

## Verify after a restore

```sh
# 1. Chain integrity.
curl -s http://127.0.0.1:8080/v1/audit/verify -H "Authorization: Bearer $TOKEN"
```

```sql
-- 2. Chain head equals the one recorded at backup time (platform database).
SELECT seq, hash FROM audit_events ORDER BY seq DESC LIMIT 1;

-- 3. Protective triggers are present and enabled.
SELECT tgname, tgenabled FROM pg_trigger
WHERE tgrelid = 'audit_events'::regclass AND NOT tgisinternal;

-- 4. Non-terminal workflows and their tasks.
SELECT w.workflow_id, w.status, t.kind, t.status AS task_status, t.lease_expires_at
FROM workflows w LEFT JOIN tasks t ON t.workflow_id = w.workflow_id AND t.status IN ('queued','leased')
WHERE w.status IN ('queued','running','awaiting_approval');

-- 5. Approvals that will expire soon after restore.
SELECT approval_id, workflow_id, status, expires_at FROM approvals
WHERE status IN ('pending','approved') ORDER BY expires_at;
```

Tasks restored in the `leased` state become claimable when their lease time
passes, which after a restore is immediately. Approval deadlines are absolute
timestamps: an approval that was pending at backup time and whose deadline
has passed is expired by the worker and its workflow ends as `rejected` with
`approval_expired`. Resubmit those requests.

### Reconciliation between the two databases

Run the first query in `platform` and the second in `tooldata`, then compare
the two lists of invocation ids.

```sql
-- platform: writes the platform believes were executed
SELECT invocation_id, tenant_id, workflow_id, completed_at
FROM tool_invocations WHERE capability = 'write' AND status = 'executed' ORDER BY completed_at;
```
```sql
-- tooldata: writes the tool server executed
SELECT invocation_id, tenant_id, approval_id, executed_at
FROM write_ledger ORDER BY executed_at;
```

An id only in the first list is a write lost by restoring `tooldata` to an
earlier point: resubmit it. An id only in the second list is a write whose
workflow was restored to an earlier point: it will be deduplicated when the
workflow resumes.

## Production profile

**Planned.** The intended approach, none of which exists here:

- Managed PostgreSQL with continuous WAL archiving and point-in-time
  recovery, so both databases can be restored to the same instant. Running
  the two databases in one instance, as the local profile does, makes a
  physical backup consistent across them.
- Scheduled restore rehearsals with the verification steps above automated.
- Audit events and periodic chain heads forwarded to write-once storage
  outside the database.
- Recovery point and recovery time objectives. None is defined; no restore
  has been timed.
- Retention and deletion of backups in line with data retention rules for
  the tenant data they contain.
