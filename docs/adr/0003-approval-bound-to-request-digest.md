# ADR 0003: Approvals bound to a request digest, consumed once, with separation of duties

Status: Accepted

## Context

The workflow performs one write, and policy requires a human to approve it. An
approval that is only a flag on a workflow ("approved: true") has three
weaknesses: it does not say what was approved, it can be reused, and nothing
stops the person who asked for the change from approving it.

## Decision

1. **Binding.** When the executor proposes a write, the platform creates an
   approval whose `request_digest` is the SHA-256 of the canonical JSON of
   tenant, workflow, invocation, agent, tool and exact arguments
   ([`approvals/__init__.py`](../../packages/approvals/__init__.py)). There is
   one approval per invocation (`invocation_id` is unique in the `approvals`
   table), so re-running the proposing node returns the existing approval.
2. **Presentation.** To decide, the approver must send that digest back in the
   request body (`POST /v1/approvals/{id}/decision` with `decision`,
   `request_digest`, `reason`). A mismatch is rejected with
   `approval_digest_mismatch`.
3. **Separation of duties.** The caller needs the `approval.decide` role, must
   be in the same tenant, and must not be the principal who submitted the
   workflow.
4. **Finality.** The decision is a conditional update that succeeds only while
   the status is `pending`. Of several concurrent decisions exactly one wins.
5. **Expiry.** An approval expires `EAIP_APPROVAL_TTL_SECONDS` after creation
   (default 900). The worker's maintenance loop marks due approvals `expired`,
   including approved ones that were never consumed, and enqueues a resume
   task so the waiting workflow ends.
6. **Single consumption.** Before the write, `executor_apply` consumes the
   approval with a conditional update from `approved` to `consumed`, checking
   the invocation id and recomputing the digest from the arguments it is about
   to send. A repeat consumption by the same invocation with the same digest
   succeeds, so a worker that crashed after consuming can finish; any other
   use fails with `ApprovalNotUsable`.
7. **Policy is re-evaluated at execution.** `ToolGateway.execute_write` checks
   policy again after consumption. An approval does not outlive a policy change
   that removes the grant.
8. **The decision is read from the store.** The value that resumes the graph is
   only a wake-up signal, so a forged or replayed resume task cannot supply a
   decision.

## Alternatives considered

- **A boolean approval on the workflow.** Rejected for the reasons in Context.
- **Approver re-enters the arguments instead of a digest.** Equivalent
  binding, worse ergonomics and more room for transcription error.
- **Signed approval tokens returned to the approver.** Adds key management
  without adding assurance over a server-side record the approver cannot
  alter.
- **Multiple approvers (m-of-n).** Not needed for the reference workflow.
  **Planned** only if a workflow requires it.

## Consequences

- What the approver approved is provably what runs: the digest covers the
  exact arguments, and the same digest is recomputed at consumption.
- An approval cannot authorise a second invocation, a different tool or
  different arguments.
- A client must read the approval to obtain the digest before deciding; this
  is intended, because it forces the approver's client to fetch what is being
  approved.
- Denial and expiry end the workflow as `rejected` with distinct outcome
  codes.

## Risks

- The digest proves integrity of the request, not that the approver understood
  it. The API returns the tool name and arguments in the approval record; how
  a user interface presents them is outside this repository.
- Separation of duties compares principal ids. Two identities controlled by
  one person defeat it; that is an identity-provider concern.
- Expiry depends on the worker's maintenance loop (every five seconds). If no
  worker is running, expired approvals are still refused at decision time by
  the `expires_at` check, but waiting workflows are not ended until a worker
  starts.

## Reconsider when

- A workflow performs more than one write or needs staged approvals.
- Regulation requires more than one approver or approver attestation.
- Approvals must be decided from a channel that cannot fetch the digest.

## Evidence

Status: **Implemented and tested**.

- `tests/integration/test_approvals.py::test_decision_requires_the_exact_request_digest`
- `tests/integration/test_approvals.py::test_requester_cannot_approve_their_own_request`
- `tests/integration/test_approvals.py::test_decision_is_final`
- `tests/integration/test_approvals.py::test_only_one_of_many_concurrent_decisions_wins`
- `tests/integration/test_approvals.py::test_only_one_of_many_concurrent_consumers_of_different_invocations_wins`
- `tests/integration/test_resilience.py::test_a_spent_approval_cannot_be_replayed`
- `tests/integration/test_resilience.py::test_expired_approval_cannot_be_decided_and_ends_the_workflow`
- `tests/integration/test_resilience.py::test_policy_change_after_approval_still_blocks_the_write`
- `tests/security/test_api_security.py::test_approval_decision_controls`
