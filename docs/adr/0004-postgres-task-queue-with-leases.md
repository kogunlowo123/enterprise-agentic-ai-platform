# ADR 0004: PostgreSQL task queue with leases, a per-workflow advisory lock and a dead-letter state

Status: Accepted

## Context

The API must return quickly and must not run agent code. Something has to
carry "start workflow W" and "resume workflow W" from the API to a worker, and
it has to keep working when a worker dies mid-task, when two workers pick up
work for the same workflow, and when a task can never succeed.

The local profile must start offline with one datastore.

## Decision

A `tasks` table in the platform database is the queue
([`queue.py`](../../packages/persistence/queue.py)).

1. **Enqueue with a dedupe key.** `dedupe_key` is unique. The API enqueues
   `start:<workflow_id>` on submission and `decision:<approval_id>` on an
   approval decision; the worker enqueues `expiry:<approval_id>` when an
   approval expires. Re-enqueueing the same key is a no-op, so a client retry
   after a crash between "insert workflow" and "enqueue" repairs itself.
2. **Claim with a lease.** A worker claims the oldest runnable task with
   `SELECT ... FOR UPDATE SKIP LOCKED`, sets it to `leased`, increments
   `attempts` and sets `lease_expires_at` (default 60 seconds). A task whose
   lease has lapsed is claimable again. Delivery is at-least-once.
3. **Per-workflow lock.** Before running, the worker takes a session-level
   advisory lock keyed on the workflow id (`pg_try_advisory_lock`). If another
   worker holds it, the claim is refunded (the attempt is not counted) and the
   task is released with a one-second delay.
4. **Retry with backoff.** A failed run releases the task with
   `min(30, 2^attempts)` seconds of delay and records the error text
   (truncated to 500 characters).
5. **Dead-letter.** A task that has used `max_attempts` (default 3) is moved
   to `dead` at the next claim. The worker then marks the workflow `failed`
   with code `task_dead_lettered`, appends a `workflow.failed` audit event and
   increments the `enterprise_ai.tasks.dead_lettered` counter. Dead tasks are
   never retried automatically.
6. **Idempotent handlers.** Because delivery is at-least-once, correctness
   rests on the handler: checkpoints, deterministic ids and the tool server's
   write ledger ([ADR 0001](0001-langgraph-fixed-graph-with-postgres-checkpoints.md),
   [ADR 0007](0007-hash-chained-audit-and-deterministic-event-ids.md)).

## Alternatives considered

- **A message broker (RabbitMQ, Redis Streams, a cloud queue).** Better
  throughput and delivery tooling. Rejected for the local profile: another
  service to run, and enqueue could no longer share a database with the
  workflow row it refers to.
- **`LISTEN`/`NOTIFY` without a table.** Notifications are lost if no worker
  is listening. Could be added on top of the table to reduce polling latency.
- **Run the workflow in the API process (background task).** Rejected; work
  would be lost on restart and the API would hold agent and tool credentials
  in its request path.
- **Row lock held for the duration of the task instead of a lease.** Ties task
  lifetime to a database transaction and connection; a long model call would
  hold a transaction open.

## Consequences

- One datastore, transactional claim, and queue state that can be inspected
  with SQL.
- Workers poll (default every 0.5 seconds when idle), so there is a small
  latency floor and a steady trickle of queries.
- Throughput is bounded by PostgreSQL and by the connection pool (10 per
  process).
- A resume task enqueued while the start task is still running is not lost:
  it is released as `busy` and retried after the lock is free.

## Risks

- **No lease heartbeat.** The lease is set once at claim. A task that
  legitimately runs longer than the lease becomes claimable by another worker.
  The advisory lock prevents the second worker from running the workflow
  concurrently while the first worker's connection is alive, and idempotent
  steps make a later re-run safe, but the first worker's `complete` call then
  fails its ownership check and the task is processed again. Default budgets
  allow up to 900 seconds of workflow time against a 60-second lease; with the
  mock provider a run takes well under the lease.
- **Advisory lock is tied to a pooled connection.** If that connection drops
  mid-run the lock is released while the worker may still be executing.
- **Dead tasks need a human.** There is no automatic redrive and no endpoint
  for it; see the [incident runbook](../runbooks/incident-response.md).
- `done` and `dead` rows are never deleted (retention job **Planned**).

## Reconsider when

- Real model latency makes runs approach the lease length: add a heartbeat
  that extends the lease, or lengthen the lease.
- Task volume makes polling or table growth a measurable cost.
- Work needs priorities, scheduling or fan-out that a single table does not
  express well.

## Evidence

Status: **Implemented and tested**. Lease heartbeat: **Planned**.

- `tests/integration/test_persistence.py::test_enqueue_deduplicates_and_claim_leases_one_task_per_worker`
- `tests/integration/test_persistence.py::test_lapsed_lease_is_redelivered_and_exhausted_task_is_dead_lettered`
- `tests/integration/test_persistence.py::test_released_task_waits_for_its_backoff`
- `tests/integration/test_persistence.py::test_workflow_lock_is_exclusive_across_connections`
- `tests/integration/test_resilience.py::test_task_abandoned_by_a_dead_worker_is_picked_up_after_its_lease`
- `tests/integration/test_resilience.py::test_worker_does_not_run_a_workflow_another_worker_holds`
- `tests/integration/test_resilience.py::test_task_that_keeps_failing_is_dead_lettered_and_the_workflow_fails`
- `tests/integration/test_resilience.py::test_crash_after_the_write_is_retried_without_writing_twice`
