# Architecture decision records

Each record states the context, the decision, the alternatives that were
considered, the consequences, the risks, and the conditions under which the
decision should be revisited. Records describe the code as it is; where a
record mentions something that does not exist yet it says **Planned**.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-langgraph-fixed-graph-with-postgres-checkpoints.md) | Fixed LangGraph graph with PostgreSQL checkpoints | Accepted |
| [0002](0002-single-use-signed-tool-grants.md) | Single-use signed tool grants verified by the MCP tool server | Accepted |
| [0003](0003-approval-bound-to-request-digest.md) | Approvals bound to a request digest, consumed once, with separation of duties | Accepted |
| [0004](0004-postgres-task-queue-with-leases.md) | PostgreSQL task queue with leases, a per-workflow advisory lock and a dead-letter state | Accepted |
| [0005](0005-deterministic-mock-provider-behind-aliases.md) | Deterministic mock model provider behind logical aliases | Accepted |
| [0006](0006-in-repo-contracts-package.md) | In-repository contracts package with generated JSON Schema and a compatibility checker | Accepted |
| [0007](0007-hash-chained-audit-and-deterministic-event-ids.md) | Hash-chained append-only audit log with deterministic event ids | Accepted |
| [0008](0008-repository-layout-deviations.md) | Repository layout deviations from the original plan | Accepted |

## Conventions

- File name: `NNNN-short-title.md`, numbered in order of acceptance.
- A record is not edited to change its decision. A new record supersedes it and
  the old record's status line is updated to point at the new one.
- Capability statuses use the four phrases defined in the
  [architecture overview](../architecture/README.md).
