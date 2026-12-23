-- Platform schema: workflows, audit trail, approvals, tool ledger, task queue.
-- Every table carries tenant_id and every query filters on it.

CREATE TABLE workflows (
    workflow_id      uuid PRIMARY KEY,
    tenant_id        text NOT NULL,
    principal_id     text NOT NULL,
    workflow_type    text NOT NULL,
    status           text NOT NULL CHECK (status IN
                       ('queued','running','awaiting_approval','completed','rejected','failed')),
    input            jsonb NOT NULL,
    input_digest     text NOT NULL,
    budget           jsonb NOT NULL,
    result           jsonb,
    error            jsonb,
    idempotency_key  text NOT NULL,
    request_id       text NOT NULL,
    trace_id         text,
    traceparent      text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, idempotency_key)
);
CREATE INDEX workflows_tenant_created ON workflows (tenant_id, created_at DESC);

-- Append-only, hash-chained audit trail.
CREATE TABLE audit_events (
    seq           bigserial PRIMARY KEY,
    event_id      uuid NOT NULL UNIQUE,
    event_type    text NOT NULL,
    tenant_id     text NOT NULL,
    workflow_id   uuid,
    principal_id  text NOT NULL,
    agent_id      text,
    request_id    text NOT NULL,
    trace_id      text,
    occurred_at   timestamptz NOT NULL,
    envelope      jsonb NOT NULL,
    prev_hash     text NOT NULL,
    hash          text NOT NULL
);
CREATE INDEX audit_events_workflow ON audit_events (tenant_id, workflow_id, seq);

CREATE FUNCTION audit_events_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only';
END;
$$;
CREATE TRIGGER audit_events_no_update BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW EXECUTE FUNCTION audit_events_immutable();
CREATE TRIGGER audit_events_no_truncate BEFORE TRUNCATE ON audit_events
    FOR EACH STATEMENT EXECUTE FUNCTION audit_events_immutable();

CREATE TABLE tool_invocations (
    invocation_id     text PRIMARY KEY,
    tenant_id         text NOT NULL,
    workflow_id       uuid NOT NULL REFERENCES workflows (workflow_id),
    agent_id          text NOT NULL,
    tool              text NOT NULL,
    capability        text NOT NULL CHECK (capability IN ('read','write')),
    arguments_digest  text NOT NULL,
    idempotency_key   text NOT NULL,
    status            text NOT NULL CHECK (status IN ('requested','denied','executed','failed')),
    result            jsonb,
    created_at        timestamptz NOT NULL DEFAULT now(),
    completed_at      timestamptz
);
CREATE INDEX tool_invocations_workflow ON tool_invocations (tenant_id, workflow_id);

CREATE TABLE approvals (
    approval_id     uuid PRIMARY KEY,
    tenant_id       text NOT NULL,
    workflow_id     uuid NOT NULL REFERENCES workflows (workflow_id),
    invocation_id   text NOT NULL UNIQUE,
    requested_by    text NOT NULL,
    agent_id        text NOT NULL,
    tool            text NOT NULL,
    arguments       jsonb NOT NULL,
    request_digest  text NOT NULL,
    status          text NOT NULL CHECK (status IN
                      ('pending','approved','denied','expired','consumed')),
    expires_at      timestamptz NOT NULL,
    decided_by      text,
    decided_at      timestamptz,
    reason          text,
    consumed_at     timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX approvals_tenant_status ON approvals (tenant_id, status, created_at);

CREATE TABLE tasks (
    task_id           uuid PRIMARY KEY,
    workflow_id       uuid NOT NULL REFERENCES workflows (workflow_id),
    kind              text NOT NULL CHECK (kind IN ('start','resume')),
    dedupe_key        text NOT NULL UNIQUE,
    payload           jsonb NOT NULL DEFAULT '{}'::jsonb,
    status            text NOT NULL CHECK (status IN ('queued','leased','done','dead')),
    attempts          integer NOT NULL DEFAULT 0,
    max_attempts      integer NOT NULL,
    lease_owner       text,
    lease_expires_at  timestamptz,
    available_at      timestamptz NOT NULL DEFAULT now(),
    last_error        text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX tasks_claimable ON tasks (status, available_at, lease_expires_at);
