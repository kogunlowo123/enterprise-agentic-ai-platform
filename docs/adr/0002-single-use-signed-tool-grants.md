# ADR 0002: Single-use signed tool grants verified by the MCP tool server

Status: Accepted

## Context

Agents reach business data only through tools on a separate MCP server. If the
tool server executed any call that arrived from the worker's network address,
then the policy check in the platform would be the only control, and a bug or
a confused agent in the worker process could call any tool with any arguments
for any tenant.

The tool server needs its own evidence that a specific call was authorised.

## Decision

1. After the policy check passes, the platform mints a grant for that one call
   ([`grants.py`](../../packages/authorization/grants.py)). The grant is a JWT
   whose claims include the tenant, principal, workflow, agent (`sub`),
   invocation id, tool, capability, a SHA-256 digest of the canonical
   arguments, the idempotency key, the approval id for writes, `iat`, `exp`
   and a random `jti`. The default lifetime is 60 seconds (configurable from 5
   to 300).
2. The MCP client opens one short session per call and sends the grant in the
   `Authorization` header of that session
   ([`tools.py`](../../packages/agent_runtime/tools.py)).
3. The tool server verifies the grant before touching data
   ([`ToolAuthorizer`](../../apps/mcp-server/mcp_tool_server/authorization/__init__.py)):
   signature, issuer, audience, expiry, required claims, then that the grant
   names this tool, this capability and these exact arguments. A write grant
   without an approval id is refused.
4. The tool server takes the tenant from the verified grant. No tool accepts a
   tenant argument.
5. Every check, allowed or refused, is written to `tool_access_log` in the
   tool database.
6. In the local profile grants are signed with HS256 using a key of at least
   32 bytes shared by the platform and the tool server. Asymmetric signing, so
   that the tool server holds only a verification key, is **Planned**.

"Single-use" describes the binding: a grant authorises one named call. It is
not enforced by a replay store; see Risks.

## Alternatives considered

- **Network trust only.** Rejected for the reason in Context.
- **Mutual TLS between worker and tool server.** Authenticates the caller but
  says nothing about which call was authorised. Useful in addition, not
  instead. **Planned** as part of the production profile.
- **Forwarding the end user's token to the tool server.** Rejected. The user's
  token proves who the user is, not that policy allowed this agent to make
  this call, and it would expose a broadly scoped credential to the tool tier.
- **A policy decision call from the tool server back to the platform.** Keeps
  one source of truth but makes the tool server depend on the platform's
  availability and adds a round trip per call. Rejected for the local profile.
- **Relying on idempotency alone instead of recording used grants.**
  Rejected. Writes are deduplicated by idempotency key, but a captured read
  grant would return tenant data again until it expired. The tool server
  records each accepted `jti` in `used_grants` and refuses a second
  presentation; the platform mints a new grant for every attempt, including
  retries.

## Consequences

- The tool server enforces authorisation independently of the worker. A grant
  for one tool, argument set or tenant cannot be used for another.
- Tool listing (`tools/list`) needs no grant; tool execution always does.
- The platform and tool server must agree on issuer, audience and key.
- Rotating the grant key requires restarting both sides together because the
  verifier accepts one key.

## Risks

- **Shared HS256 key.** The tool server holds the same key the platform signs
  with, so a compromised tool server can mint grants for itself. This only
  lets it call its own tools, but it removes the independence the design aims
  for. Mitigation is asymmetric signing (**Planned**).
- **Replay.** A grant is accepted once: the tool server stores its `jti` until
  after expiry and refuses a second presentation
  (`tests/integration/test_tool_server.py::test_a_grant_is_accepted_once`).
  A grant captured before its first use can still be used by whoever presents
  it first; transport security between the two services is **Planned**.
- **Clock skew** between the two services shortens or lengthens the effective
  lifetime.

## Reconsider when

- The tool server is operated by a different team or runs in a different trust
  zone from the platform: move to asymmetric signing first.
- Tools are added that are not idempotent by key.

## Evidence

Status: **Implemented and tested** for HS256. Asymmetric signing: **Planned**.

- `tests/unit/test_grants.py::test_grant_verifies_for_the_exact_call_it_was_issued_for`
- `tests/unit/test_grants.py::test_grant_for_other_arguments_is_rejected`
- `tests/unit/test_grants.py::test_write_grant_without_approval_reference_is_rejected`
- `tests/integration/test_tool_server.py::test_grant_is_bound_to_tool_arguments_key_audience_and_time`
- `tests/integration/test_tool_server.py::test_tools_can_be_listed_without_a_grant_but_not_called`
- `tests/integration/test_tool_server.py::test_valid_grant_reads_only_the_granted_tenant`
