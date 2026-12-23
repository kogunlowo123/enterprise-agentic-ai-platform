-- Tool server schema. Owned by the tool server; the platform has no access.

CREATE TABLE suppliers (
    tenant_id          text NOT NULL,
    supplier_id        text NOT NULL,
    name               text NOT NULL,
    country            text NOT NULL,
    onboarding_status  text NOT NULL CHECK (onboarding_status IN ('pending_review','approved','rejected')),
    risk_notes         text,
    version            integer NOT NULL DEFAULT 1,
    updated_at         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, supplier_id)
);

CREATE TABLE screening_results (
    tenant_id    text NOT NULL,
    supplier_id  text NOT NULL,
    list_hit     boolean NOT NULL,
    list_name    text,
    PRIMARY KEY (tenant_id, supplier_id)
);

-- One row per executed write, keyed by idempotency key. A repeated key returns
-- the stored result instead of writing again.
CREATE TABLE write_ledger (
    idempotency_key   text PRIMARY KEY,
    tenant_id         text NOT NULL,
    tool              text NOT NULL,
    arguments_digest  text NOT NULL,
    invocation_id     text NOT NULL,
    approval_id       text NOT NULL,
    result            jsonb NOT NULL,
    executed_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE tool_access_log (
    id             bigserial PRIMARY KEY,
    occurred_at    timestamptz NOT NULL DEFAULT now(),
    tool           text NOT NULL,
    decision       text NOT NULL CHECK (decision IN ('allowed','refused')),
    reason         text NOT NULL,
    tenant_id      text,
    agent_id       text,
    invocation_id  text
);
