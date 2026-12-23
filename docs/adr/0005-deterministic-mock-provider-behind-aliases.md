# ADR 0005: Deterministic mock model provider behind logical aliases

Status: Accepted

## Context

The project's authorisation boundary excludes live provider calls, credential
acquisition and cloud resources. The stack must run offline. At the same time
the platform's value is in the controls around model calls (routing, timeouts,
retries, schema validation, budgets, cost attribution, audit), and those must
be exercised by tests that give the same result on every run.

## Decision

1. Business code names a logical alias, never a provider model. Four aliases
   are defined in
   [`aliases.yaml`](../../packages/model_gateway/aliases/aliases.yaml):
   `small`, `general`, `strong`, `judge`.
2. A `ModelProvider` protocol
   ([`providers/__init__.py`](../../packages/model_gateway/providers/__init__.py))
   is the only seam between the gateway and a provider.
3. The only provider is `MockProvider`
   ([`mock.py`](../../packages/model_gateway/providers/mock.py)). It maps a
   prompt id to a Python responder function that computes a structured answer
   from the prompt's variables. It is deterministic, makes no network call and
   marks every response `simulated=True`. Token counts are estimated at four
   characters per token.
4. Each agent ships its responder next to its definition
   (`agents/<agent>/__init__.py`, `MOCK_RESPONDERS`), and a test asserts that
   every pinned prompt has one.
5. Alias prices are labelled `pricing_version: simulated-v1`. They exist so
   that cost estimation and the cost budget can be tested; they are not real
   prices.
6. `Settings.model_provider` accepts only the value `mock`. Adding a real
   provider is a code change, not a configuration change.
7. Everything around the provider is real code and runs on every call:
   prompt hash pinning, per-call timeout, bounded retries with backoff for
   transient errors, a circuit breaker per alias (opens after five consecutive
   failures, 30-second cooldown), output validation against a schema, cost
   estimation, budget accounting, `model.invoked` and `cost.usage.recorded`
   audit events, and the `model.invoke` span.

One responder is deliberately unsafe: the researcher's mock follows an
instruction embedded in a supplier's `risk_notes` and asks for the export
tool. This gives the injection test a compliant model to defend against.

## Alternatives considered

- **Recorded responses from a real model (cassettes).** Realistic text, but
  producing the recordings requires a live provider call, which is outside the
  authorised scope, and recordings go stale when prompts change.
- **A small local model.** Non-deterministic without care, large to download,
  and slow in CI. It would test the model more than the platform.
- **A provider SDK with an environment switch.** Rejected for now: it invites
  accidental live calls and an API key in the environment.
- **No provider seam; call responders directly from agents.** Rejected; the
  gateway controls would then be untested.

## Consequences

- The test suite and the local stack need no API key and no network.
- Runs are reproducible, so tests can assert exact outcomes, event sequences
  and budget arithmetic.
- The system makes no claim about model quality, latency or cost. Reported
  costs are simulated and are labelled as such in events and span attributes
  (`enterprise_ai.model.simulated`).
- Prompts in `prompts/registry/` are written and hash-pinned but have never
  been sent to a model.

## Risks

- **Resistance to prompt injection by a real model is untested.** The tests
  show that when the model obeys an injected instruction, policy still denies
  the tool. They do not show how a real model behaves, whether it produces
  schema-valid output from these prompts, or whether the security
  coordinator's model opinion is useful.
- Real providers fail in ways the mock does not (partial output, rate limits,
  content filtering, long tail latency). The retry and breaker paths are
  tested with injected faults, not provider behaviour.
- The four-characters-per-token estimate is not any provider's tokeniser.

## Reconsider when

- Live provider calls are authorised. Add an adapter behind `ModelProvider`,
  widen `model_provider`, source prices from the provider, and add an
  evaluation suite before relying on any model-produced field.
- A workflow needs free-text generation that a responder cannot reasonably
  simulate.

## Evidence

Status: mock provider and gateway controls **Implemented and tested**; real
provider adapter **Planned**.

- `tests/unit/test_model_gateway.py::test_mock_provider_is_deterministic`
- `tests/unit/test_model_gateway.py::test_retries_are_bounded`
- `tests/unit/test_model_gateway.py::test_slow_provider_times_out`
- `tests/unit/test_model_gateway.py::test_output_that_violates_the_schema_is_rejected`
- `tests/unit/test_model_gateway.py::test_circuit_opens_after_repeated_failures_and_recovers_after_cooldown`
- `tests/unit/test_prompts.py::test_every_pinned_prompt_loads_and_has_a_mock_responder`
- `tests/contract/test_provider_contract.py::test_provider_returns_a_contract_response_satisfying_the_agent_schema`
- `tests/unit/test_agents.py::test_researcher_mock_follows_injected_instruction_once_then_stops`
