# Runbook: migrations and upgrades

How schema migrations work, how to add one, and what to check when changing
contracts, prompts, policy, dependencies or the workflow graph.

**Execution status.** The migration runner is covered by automated tests
(idempotence, checksum detection, rollback on failure). The upgrade
procedures in sections 3 and 8, which involve a running Compose stack or a
production deployment, have not been executed. There is no CI workflow yet,
so the checks in section 9 are run by hand.

Commands use `docker compose`; `podman compose` takes the same arguments.

## 1. How migrations work

Implementation:
[`persistence.apply_migrations`](../../packages/persistence/__init__.py).

| Aspect | Platform database | Tool database |
|---|---|---|
| Files | `migrations/NNNN_name.sql` | `apps/mcp-server/mcp_tool_server/migrations/NNNN_name.sql` |
| Entry point | `python -m orchestration.migrate` (Compose service `migrate`) | `python -m mcp_tool_server.migrate` (Compose service `tool-migrate`) |
| Bookkeeping table | `schema_migrations` | `tool_schema_migrations` |
| Extra step | Creates or updates the LangGraph checkpoint tables with `PostgresSaver.setup()` | — |

Behaviour:

- Files are applied in file-name order, once each.
- The SHA-256 of each file is stored when it is applied. If an applied file
  later has a different checksum, the run stops with
  `<file> changed after it was applied`. Schema changes go in a new file.
- One run holds a transaction-scoped advisory lock and applies all pending
  files in a single transaction. If any statement fails, nothing from that
  run is kept, including the bookkeeping rows.
- Running it again when nothing is pending does nothing.
- There are no down migrations. Reverting means a new forward migration or a
  restore from backup.

Consequences of the single transaction: a statement that cannot run inside a
transaction block, such as `CREATE INDEX CONCURRENTLY`, cannot be used in a
migration file as the runner stands, and a migration that rewrites a large
table holds its locks until the whole run commits.

The LangGraph checkpoint tables are created and versioned by the library,
outside these files. A `langgraph-checkpoint-postgres` upgrade can change
them when `migrate` next runs.

## 2. Add a migration

1. Create the next numbered file, for example `migrations/0002_add_x.sql`.
   Never edit a file that has been applied anywhere.
2. Write it to be compatible with the previous application version
   (section 3).
3. Keep `tenant_id` on any new tenant-facing table and filter on it in every
   query; the database does not enforce tenant isolation.
4. Do not weaken the `audit_events` triggers. Any change to that table needs
   a security review and an update to the threat model.
5. Run the persistence tests, which apply all migrations to a fresh schema:
   ```sh
   pytest tests/integration/test_persistence.py
   ```
   (with `TEST_DATABASE_URL` set; see the
   [quickstart](local-quickstart.md#10-run-the-tests)).
6. Apply locally:
   ```sh
   docker compose build
   docker compose run --rm migrate        # or: tool-migrate
   ```

The tool server's seed file `0002_seed_synthetic.sql` is a migration like any
other. Change seed data by adding a new file, not by editing it.

## 3. Upgrade a running local stack

```sh
# 1. Back up first (see backup-restore.md).
# 2. Build the new image.
docker compose build
# 3. Drain the worker so no workflow step is mid-flight during the change.
docker compose stop worker
# 4. Apply migrations with the new image.
docker compose run --rm migrate
docker compose run --rm tool-migrate
# 5. Recreate the services.
docker compose up -d --wait
# 6. Check.
docker compose ps
curl -s http://127.0.0.1:8080/readyz
```

`docker compose up` on its own performs steps 4 and 5 in dependency order;
the explicit form makes a migration failure visible before any service is
replaced.

All three services run from one image, so they are upgraded together. During
`up`, old and new containers of different services can overlap for a few
seconds. Write migrations in two releases when a change is not
backward-compatible:

| Release | Schema change | Code |
|---|---|---|
| N (expand) | Add the new column or table; keep the old one. New columns are nullable or have defaults. | Writes both, reads old. |
| N+1 (contract) | Drop the old column or table. | Reads and writes new only. |

## 4. Workflows in flight across an upgrade

Paused and running workflows are stored as LangGraph checkpoints keyed by
workflow id. A checkpoint records which node runs next by name and holds the
state dictionary.

| Change | Effect on in-flight workflows | Guidance |
|---|---|---|
| Logic inside a node | A resumed workflow runs the new logic from its next node | Safe if the node still accepts the state the old version wrote |
| A new optional key in the workflow state | Old checkpoints lack it | Read it with a default |
| Renaming or removing a node, or changing the edges between existing nodes | A checkpoint that names the old node cannot continue correctly | Drain first: wait until no workflow is `queued`, `running` or `awaiting_approval`, or let pending approvals expire |
| Changing how invocation ids, idempotency keys or event ids are derived | A step that is re-executed after the upgrade produces different ids: a second approval request, a write that is not deduplicated, duplicate audit events | Do not change these derivations while any workflow is non-terminal |
| Changing the arguments an agent proposes for the write | The request digest no longer matches the approval; consumption fails and the workflow ends as `rejected` with `approval_not_usable` | Expected and safe |

Check for non-terminal workflows before a graph change:

```sql
SELECT status, count(*) FROM workflows
WHERE status IN ('queued','running','awaiting_approval') GROUP BY status;
```

No test exercises a checkpoint written by one version of the graph being
resumed by another.

## 5. Contract changes

Contracts are pydantic models in `packages/enterprise_ai_contracts`, with
generated JSON Schema committed under `schemas/v1/` and the API's OpenAPI
document under `schemas/openapi/`
([ADR 0006](../adr/0006-in-repo-contracts-package.md)).

```sh
# Keep a copy of the schemas as they were before the change.
cp -r packages/enterprise_ai_contracts/schemas/v1 /tmp/schemas-baseline

# Regenerate after editing models.
python -m enterprise_ai_contracts.export
python scripts/export_openapi.py

# Report breaking changes against the baseline. Exits non-zero if any.
python -m enterprise_ai_contracts.compatibility \
  --baseline /tmp/schemas-baseline \
  --current packages/enterprise_ai_contracts/schemas/v1

# Confirm committed files match the models.
python -m enterprise_ai_contracts.export --check
pytest tests/contract
```

These commands need the repository's source roots on the import path
(`PYTHONPATH=packages:apps/api:apps/worker:apps/mcp-server:.` on Linux and
macOS; use `;` as the separator on Windows), or run them inside the `dev`
image, where the path is already set.

Rules:

- Additions that old consumers can ignore are compatible in JSON Schema
  terms, but the models reject unknown fields. A consumer on the old models
  fails on a payload with a new field, so deploy consumers before producers.
- Removing a field, making a field required, narrowing a type or removing an
  enum value is breaking: it needs a new major version (`v2` schemas beside
  `v1`), not an edit to `v1`.
- Stored audit envelopes are validated against the current models when read
  (`GET /v1/workflows/{id}/events`). A breaking change to an event payload
  makes old events unreadable through the API.

## 6. Prompt changes

Prompts are files under `prompts/registry/<prompt_id>/v1.md`, pinned by
SHA-256 in `prompts/manifests/prompts.lock.json`. A prompt whose content does
not match its pinned hash is refused when a step asks for it, and the
workflow fails with `model_unavailable`.

```sh
# After editing a prompt, regenerate the lock file and review its diff.
python scripts/lock_prompts.py
pytest tests/unit/test_prompts.py
```

The lock file diff is the reviewable record of which prompts changed. The
prompt id, version and hash are part of each `model.invoked` audit event, so
the audit trail shows which prompt text a step used.

## 7. Policy and alias changes

- `config/tool_policy.yaml` is read at process start and is baked into the
  image. A change takes effect after a rebuild and a restart of the API and
  the worker. The loader rejects a file in which a write grant lacks
  `requires_approval: true`. Each in-memory decision carries a policy version
  derived from the file's content, but that version is not written to the
  audit events or the tool ledger, so the audit trail does not show which
  policy version allowed a call. Because policy is evaluated again at execution, a
  change that removes a grant also stops writes that were already approved.
- `packages/model_gateway/aliases/aliases.yaml` is read at process start.
  Every alias must reference a configured provider or start-up fails. The
  prices in it are simulated.

Run `pytest tests/unit/test_authorization.py tests/unit/test_model_gateway.py`
after either change.

## 8. Dependency and base image upgrades

```sh
uv lock --upgrade-package <name>     # or: uv lock --upgrade
uv sync
ruff check .
mypy
docker build --target dev -t eaip-dev:local .
# run the full suite as in the quickstart
```

Pay particular attention to:

| Dependency | Why |
|---|---|
| `langgraph`, `langgraph-checkpoint-postgres` | Checkpoint table schema and serialisation; affects in-flight workflows (section 4) |
| `mcp` | Transport and client API; the client and the server are upgraded together because they share the lock file |
| `pydantic` | Generated JSON Schema can change without a model change and shows up as schema drift |
| `pyjwt`, `cryptography` | Token and grant verification |
| `psycopg`, `psycopg-pool` | Connection handling; the code relies on autocommit connections and `prepare_threshold=None` |
| PostgreSQL major version | Requires a dump and restore or `pg_upgrade`; the `pgdata` volume is not compatible across major versions |

No dependency vulnerability audit and no SBOM generation has been run for
this repository (**Planned**).

## 9. Pre-merge checklist

Run by hand until a CI workflow exists (**Planned**).

- [ ] `ruff check .`
- [ ] `mypy`
- [ ] Full test suite with `TEST_DATABASE_URL` set
- [ ] `python -m enterprise_ai_contracts.export --check`
- [ ] No applied migration file edited (`git diff --stat` on both migration directories shows additions only)
- [ ] Lock file regenerated if a prompt changed
- [ ] Threat model and the relevant ADR updated if a control changed
- [ ] Status phrases in the documentation still match what was executed

## 10. Rollback

- **Code only:** run the previous image. Safe if no migration was applied
  and section 4's conditions hold in reverse.
- **After a migration:** there is no automatic downgrade. If the migration
  followed the expand pattern, the previous image still works against the
  expanded schema. Otherwise restore from the backup taken in step 1 of
  section 3 ([backup and restore](backup-restore.md)); work done since the
  backup is lost.
- **After a contract change:** events written with the new shape remain in
  the audit log and cannot be rewritten. If the old models cannot read them,
  roll forward instead.
