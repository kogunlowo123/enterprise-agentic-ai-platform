# ADR 0001: Fixed LangGraph graph with PostgreSQL checkpoints

Status: Accepted

## Context

The reference workflow has six agents, one human approval and exactly one
write. It must survive a restart of every process at any point, pause for an
unbounded time while a human decides, and never perform the write twice. It
must also be explainable to an auditor: which steps ran, in what order, and
why the workflow ended.

Two questions follow. Who decides the order of steps, and where does workflow
state live between steps.

## Decision

1. The order of steps is fixed in code as a LangGraph `StateGraph`
   ([`supplier_onboarding.py`](../../packages/orchestration/supplier_onboarding.py)):
   `supervisor`, `planner`, `researcher`, `security_coordinator`,
   `executor_propose`, `approval_gate`, `executor_apply`, `reviewer`,
   `finalize`. The only branching is deterministic: any step that sets
   `outcome` routes to `finalize`, and `approval_gate` loops while the approval
   is still pending. Model output never selects the next node.
2. State is checkpointed after every node by the synchronous `PostgresSaver`
   from `langgraph-checkpoint-postgres`, on the platform database's connection
   pool. The checkpoint thread id is the workflow id.
3. The human approval is a LangGraph `interrupt` in `approval_gate`. The value
   passed on resume (`{"wake": true}`) is ignored as a decision; the node reads
   the decision from the approval store.
4. `WorkflowEngine.run` is safe to call repeatedly. It inspects the checkpoint
   and starts a new thread, continues one that was cut short, or wakes one that
   is waiting.
5. Because a node is re-executed from its start after a crash or a resume,
   every side effect inside a node is idempotent: audit events have
   deterministic ids, tool invocations have deterministic ids and idempotency
   keys, and approval creation is idempotent per invocation.

## Alternatives considered

- **Model-directed routing (a supervisor model chooses the next agent).**
  Rejected. The set of reachable states would depend on model output, which
  makes the approval and write controls harder to reason about and harder to
  test deterministically.
- **A hand-written state machine with its own state table.** Viable, and
  smaller in dependencies. Rejected because checkpointing, interrupt/resume and
  state history would have to be written and tested here, and the result would
  not demonstrate the framework most teams evaluating this design already use.
- **A dedicated workflow engine (for example Temporal).** Stronger durability
  and timer semantics. Rejected for the local profile because it adds a server
  and a second datastore to a stack that must start offline on one machine.
- **In-memory checkpoints.** Rejected; state would not survive a restart.

## Consequences

- The graph can be read top to bottom and every path is enumerable. Tests
  assert specific paths and outcome codes.
- A workflow can wait for approval indefinitely with no process holding it.
- Checkpoint history gives a replay view (`GET /v1/workflows/{id}/history`)
  without extra bookkeeping.
- Adding a workflow type means writing a new graph in code; there is no
  configuration-driven graph.
- Node bodies must be written to be re-executable. This is a standing
  constraint on every future node.

## Risks

- Checkpoint tables are created and owned by the library
  (`PostgresSaver.setup()`); a library upgrade can change their schema outside
  this repository's migration files.
- Checkpoints contain the full workflow state, including tool results. They
  are not covered by the audit hash chain and have no retention job.
- The synchronous saver ties one pooled connection to each running graph step.

## Reconsider when

- A workflow needs model-chosen control flow that cannot be expressed as a
  bounded loop inside a node.
- Workflows need durable timers, long sleeps or cross-workflow signals.
- Checkpoint volume or schema ownership becomes an operational problem.

## Evidence

Status: **Implemented and tested**.

- `tests/integration/test_workflow.py::test_six_agent_workflow_completes_after_human_approval`
- `tests/integration/test_workflow.py::test_history_exposes_checkpoints_and_tool_invocations_for_replay`
- `tests/integration/test_resilience.py::test_workflow_state_survives_a_full_restart_of_api_and_worker`
- `tests/integration/test_resilience.py::test_redelivered_resume_task_does_not_repeat_side_effects`
