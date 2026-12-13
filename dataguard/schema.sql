CREATE TABLE IF NOT EXISTS batches (
    batch_id text PRIMARY KEY,
    source_sha256 text NOT NULL,
    contract_version text NOT NULL,
    report jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS orders (
    event_id text PRIMARY KEY,
    amount_minor bigint NOT NULL CHECK (amount_minor > 0),
    currency text NOT NULL CHECK (currency IN ('USD', 'EUR', 'GBP')),
    batch_id text NOT NULL REFERENCES batches,
    line_no integer NOT NULL CHECK (line_no > 0)
);

CREATE TABLE IF NOT EXISTS deliveries (
    batch_id text NOT NULL REFERENCES batches,
    line_no integer NOT NULL CHECK (line_no > 0),
    event_id text,
    outcome text NOT NULL CHECK (outcome IN ('accepted', 'duplicate', 'quarantined')),
    reasons text[] NOT NULL,
    recovered_by text REFERENCES batches,
    PRIMARY KEY (batch_id, line_no)
);

CREATE INDEX IF NOT EXISTS unresolved_delivery_event
    ON deliveries(event_id) WHERE outcome = 'quarantined' AND recovered_by IS NULL;

CREATE TABLE IF NOT EXISTS alerts (
    batch_id text PRIMARY KEY REFERENCES batches,
    quarantined_count integer NOT NULL CHECK (quarantined_count > 0),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS webhook_deliveries (
    batch_id text PRIMARY KEY REFERENCES alerts,
    delivery_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    endpoint text NOT NULL,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_http_status integer,
    delivered_at timestamptz
);

CREATE INDEX IF NOT EXISTS pending_webhook_endpoint
    ON webhook_deliveries(endpoint, batch_id) WHERE delivered_at IS NULL;

CREATE TABLE IF NOT EXISTS lineage_runs (
    batch_id text PRIMARY KEY REFERENCES batches,
    run_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    started_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    finished_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    historical boolean NOT NULL DEFAULT false,
    CHECK (finished_at >= started_at)
);
