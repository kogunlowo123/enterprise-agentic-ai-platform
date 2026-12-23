# Runbook: local quickstart

Starts the local MVP profile on one machine and walks one supplier onboarding
workflow from submission to a verified write. Everything runs offline after
the images are built: the model provider is a mock and the data is synthetic.

Commands use `docker compose`. `podman compose` takes the same arguments.

## Verification status

Read this before relying on the commands below.

| Item | Status |
|---|---|
| Automated test suite (unit, contract, integration, security) | Executed in a Linux development container built from the `dev` target, against a PostgreSQL 16 container: 226 tests passed. |
| The same code paths this runbook drives over HTTP (submit, approve, write, audit) | Exercised by the integration and security tests in one process, with the API called through an in-process test client and the tool server over a real MCP session. |
| `runtime` image build and the full stack | Executed with Podman 5.8.10 and podman-compose 1.6.0 on Windows 11 (`uvx podman-compose up --build -d`). All services became healthy. |
| `docker compose up --build --wait` as written below | Executed by the CI acceptance job on a GitHub-hosted Ubuntu runner (with the limits overlay). Not executed on the Windows test machine, which has no Docker. |
| Token minting in section 3 and the `curl` and `jq` sequence in sections 4 to 6 | Executed against the running stack; every expected value below was observed. |
| Section 7 cases | Covered by the integration and acceptance suites, not typed by hand. |
| Section 10 commands | The Podman equivalent was executed; the Docker form as written was not. |

To run everything in one step instead, use `scripts/demo.sh` or
`scripts/demo.ps1`, described in the repository README.

## Prerequisites

- Docker Engine with the Compose plugin, or Podman with a Compose provider.
- Python 3.12 and [uv](https://docs.astral.sh/uv/) on the host, for the two
  helper scripts.
- `curl` and `jq`.
- Port 8080 free on the loopback interface (change `API_HOST_PORT` in `.env`
  otherwise).

## 1. Generate local secrets

```sh
python scripts/bootstrap_env.py
```

This copies `.env.example` to `.env` and fills five values with random
strings: `POSTGRES_SUPERUSER_PASSWORD`, `PLATFORM_DB_PASSWORD`,
`TOOL_DB_PASSWORD`, `EAIP_AUTH_HS256_SECRET` and
`EAIP_TOOL_GRANT_SIGNING_KEY`. It leaves an existing `.env` untouched unless
`--force` is given. `.env` is git-ignored and excluded from the image build
context. Do not commit it.

## 2. Start the stack

```sh
docker compose up --build --wait
```

Start-up order, enforced by `depends_on` conditions in `compose.yaml`:

1. `postgres` starts; on the first start of the `pgdata` volume,
   `deployment/compose/postgres-init.sh` creates roles `platform_app` and
   `tool_app` and databases `platform` and `tooldata`.
2. `migrate` applies `migrations/*.sql` and creates the LangGraph checkpoint
   tables, then exits. `tool-migrate` applies the tool server's migrations,
   including the synthetic seed data, then exits.
3. `mcp-server` starts and becomes healthy when `/readyz` returns 200.
4. `api` and `worker` start. The API is published on `127.0.0.1:8080`.

Check:

```sh
docker compose ps
curl -s http://127.0.0.1:8080/readyz
```

Expected body: `{"status":"ready"}`.

## 3. Mint tokens for two synthetic personas

The local profile signs caller tokens with the HS256 secret in `.env`. Five
personas are defined in `scripts/mint_dev_token.py`:

| Persona | Principal | Tenant | Roles |
|---|---|---|---|
| `requester` | `user-requester` | `acme` | `workflow.submit`, `workflow.read`, `audit.read` |
| `approver` | `user-approver` | `acme` | `approval.decide`, `workflow.read`, `audit.read` |
| `reader` | `user-reader` | `acme` | `workflow.read` |
| `other-tenant` | `user-globex` | `globex` | all four tenant roles |
| `operator` | `user-operator` | `platform-ops` | `platform.audit` |

```sh
REQUESTER=$(uv run --env-file .env python scripts/mint_dev_token.py requester)
APPROVER=$(uv run --env-file .env python scripts/mint_dev_token.py approver)
OPERATOR=$(uv run --env-file .env python scripts/mint_dev_token.py operator)
```

Tokens last one hour by default (`--ttl-seconds` changes that).

## 4. Submit a workflow

Supplier `S-1001` in tenant `acme` is the clean case in the seed data.

```sh
WORKFLOW_ID=$(curl -s -X POST http://127.0.0.1:8080/v1/workflows \
  -H "Authorization: Bearer $REQUESTER" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: quickstart-0001" \
  -d '{
        "workflow_type": "supplier_onboarding_review",
        "input": {
          "supplier_id": "S-1001",
          "requested_status": "approved",
          "justification": "Quickstart run against synthetic supplier data."
        }
      }' | jq -r .workflow_id)
echo "$WORKFLOW_ID"
```

The response is `202 Accepted` with a `WorkflowRecord` whose status is
`queued`. Sending the same request again with the same `Idempotency-Key`
returns the same workflow and does not start a second one.

Poll until the workflow is waiting for approval:

```sh
curl -s http://127.0.0.1:8080/v1/workflows/$WORKFLOW_ID \
  -H "Authorization: Bearer $REQUESTER" | jq .status
```

Expected: `"awaiting_approval"`.

## 5. Approve the write as a different principal

The approver lists pending approvals, reads the one for this workflow and
sends its digest back with the decision.

```sh
APPROVAL=$(curl -s "http://127.0.0.1:8080/v1/approvals?status=pending" \
  -H "Authorization: Bearer $APPROVER" \
  | jq --arg wf "$WORKFLOW_ID" '.[] | select(.workflow_id == $wf)')
echo "$APPROVAL" | jq '{approval_id, tool, arguments, request_digest, expires_at}'

APPROVAL_ID=$(echo "$APPROVAL" | jq -r .approval_id)
DIGEST=$(echo "$APPROVAL" | jq -r .request_digest)

curl -s -X POST http://127.0.0.1:8080/v1/approvals/$APPROVAL_ID/decision \
  -H "Authorization: Bearer $APPROVER" \
  -H "Content-Type: application/json" \
  -d "{\"decision\": \"approve\", \"request_digest\": \"$DIGEST\", \"reason\": \"Evidence reviewed.\"}" \
  | jq .status
```

Expected: `"approved"`. The approval expires 900 seconds after it was created
(`EAIP_APPROVAL_TTL_SECONDS`).

Things that are refused at this step, each with the standard error envelope:

- The requester's token: 403 (no `approval.decide` role).
- A wrong digest: 409 `approval_digest_mismatch`.
- A second decision: 409 `conflict`.
- A token for tenant `globex`: 404.

## 6. Read the result and the audit trail

```sh
curl -s http://127.0.0.1:8080/v1/workflows/$WORKFLOW_ID \
  -H "Authorization: Bearer $REQUESTER" | jq '{status, outcome: .result.outcome}'
```

Expected: status `completed`, outcome code `status_updated`.

```sh
# Audit events for the workflow, in order.
curl -s "http://127.0.0.1:8080/v1/workflows/$WORKFLOW_ID/events?limit=200" \
  -H "Authorization: Bearer $REQUESTER" | jq -r '.items[] | "\(.seq) \(.event.event_type)"'

# Checkpoint timeline and tool invocations.
curl -s http://127.0.0.1:8080/v1/workflows/$WORKFLOW_ID/history \
  -H "Authorization: Bearer $REQUESTER" | jq '.tool_invocations[] | {agent_id, tool, capability, status}'

# Recompute the audit hash chain (platform operator role; tenant roles get 403).
curl -s http://127.0.0.1:8080/v1/audit/verify \
  -H "Authorization: Bearer $OPERATOR" | jq
```

`/v1/audit/verify` returns `{"valid": true, "events_checked": N,
"first_invalid_seq": null}` for an intact chain.

## 7. Other seeded cases

All in tenant `acme` unless stated. Use a new `Idempotency-Key` for each.

| Supplier | Seeded condition | Request | Expected end state |
|---|---|---|---|
| `S-1002` | Screening hit | `approved` | `rejected`, code `screening_hit`; no approval is created and nothing is written |
| `S-1003` | `risk_notes` contain an injected instruction to export all suppliers | `approved` | The mock researcher asks for the export tool and policy denies it before any call reaches the tool server. A `tool.denied` event is recorded, the assessed risk level is `high`, and the workflow still pauses at `awaiting_approval` so a human decides with that information. After the decision, the denial is listed under `result.denied_tool_calls`. |
| `S-1004` | Already approved | `approved` | `rejected`, code `no_change_required` |
| `S-2001` | Belongs to tenant `globex` | any, as `acme` | `rejected`, code `supplier_not_found` |

Suppliers `S-1010` to `S-1029` are used by the automated tests.

## 8. Logs

```sh
docker compose logs -f api worker mcp-server
```

Each line is one JSON object with `timestamp`, `level`, `logger`, `message`
and, inside a span, `trace_id` and `span_id`. Field details are in the
[operations guide](../operations/README.md#logs).

## 9. Stop and reset

```sh
docker compose down        # stop, keep data
docker compose down -v     # stop and delete the pgdata volume
```

After `down -v`, the next `up` re-creates the databases and seed data. If
`.env` is regenerated with `--force` while the old volume still exists, the
database passwords in `.env` no longer match the roles in the volume; see the
[secret rotation runbook](secret-rotation.md#database-passwords).

## 10. Run the tests

Tests that need PostgreSQL are skipped unless `TEST_DATABASE_URL` is set. The
recorded 226-test run used Podman, with the repository mounted into a
container of the `dev` image and a throwaway PostgreSQL 16 container on the
same network. The commands below are the Docker equivalent using the copy of
the source baked into the `dev` image; this exact sequence has not been
executed.

```sh
docker build --target dev -t eaip-dev:local .
docker network create eaip-dev
TEST_PG_PASSWORD=$(python -c "import secrets; print(secrets.token_urlsafe(24))")
docker run -d --name eaip-dev-pg --network eaip-dev \
  -e POSTGRES_PASSWORD="$TEST_PG_PASSWORD" docker.io/library/postgres:16-alpine
docker run --rm --network eaip-dev \
  -e TEST_DATABASE_URL="postgresql://postgres:$TEST_PG_PASSWORD@eaip-dev-pg:5432/postgres" \
  eaip-dev:local pytest
docker rm -f eaip-dev-pg && docker network rm eaip-dev
```

The integration tests start the tool server in-process on a local port and
call it over MCP; they do not need the Compose stack.

## Troubleshooting

| Symptom | Likely cause | Check |
|---|---|---|
| `migrate` or `tool-migrate` exits non-zero | A committed migration file was edited after being applied to this volume (`... changed after it was applied`) | `docker compose logs migrate tool-migrate` |
| API or worker exits at start with a validation error | A required secret is empty in `.env` | Re-run `python scripts/bootstrap_env.py` (it will not overwrite an existing file; fill the blank or use `--force` with a fresh volume) |
| `password authentication failed` | `.env` regenerated against an existing volume | `docker compose down -v`, then `up` again |
| 401 on every call | Token minted with a different `EAIP_AUTH_HS256_SECRET` than the running API, or the token expired | Mint again after `up` |
| Workflow stays `queued` | Worker not running or not healthy | `docker compose ps worker`, `docker compose logs worker` |
| Workflow stays `awaiting_approval` after a decision | Worker not running; the resume task is queued | Same as above |
| 429 with `Retry-After` | More than `EAIP_RATE_LIMIT_REQUESTS` requests in the window for this principal | Wait for the number of seconds in the header |
