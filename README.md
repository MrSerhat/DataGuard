# DataGuard

[![CI](https://github.com/MrSerhat/DataGuard/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/MrSerhat/DataGuard/actions/workflows/ci.yml)

DataGuard verifies a JSON Schema contract on incoming order records. It stores accepted
orders, quarantines invalid records with reason codes, emits a durable PostgreSQL alert
and links a corrected order to its rejected delivery.

## Review the project

- [Architecture and recovery rules](ARCHITECTURE.md)
- [Order contract](dataguard/order.schema.json)
- [Verified recovery](evidence/first-run.json) and [local benchmark](evidence/benchmark.json)

## Run locally

Use Python 3.13.15, uv 0.13.9 and Docker Compose. Set a local
`DATAGUARD_POSTGRES_PASSWORD` in the environment and supply the matching PostgreSQL
connection string in `DATAGUARD_DSN`. The Compose database and user are both `dataguard`
and the default host address is `127.0.0.1:55434`.

```sh
uv sync --locked
docker compose --profile postgres up -d --wait
uv run --locked python -m dataguard demo
uv run --locked python -m dataguard benchmark --rows 500 --repeats 3
docker compose --profile postgres down
```

The demo uses a temporary schema on the configured database. It processes a valid order,
a schema violation and a malformed line. It then injects a failure during correction,
checks rollback, retries the correction and verifies the accepted orders, alert
and lineage. The benchmark reports transaction timings from a fresh schema per repetition.

To ingest order JSONL into the persistent `dataguard` schema, run `init` once and pass
the local file and its stable batch ID. An order line looks like
`{"event_id":"order-101","amount_minor":500,"currency":"USD"}`.

```sh
uv run --locked python -m dataguard init
uv run --locked python -m dataguard ingest data/orders.jsonl --batch-id orders-001
uv run --locked python -m dataguard status
```

Operators can query `dataguard.alerts` and `dataguard.deliveries` for batch counts,
line numbers, rejection reasons and the correcting batch ID.
