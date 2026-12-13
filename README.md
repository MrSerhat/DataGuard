# DataGuard

[![CI](https://github.com/MrSerhat/DataGuard/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/MrSerhat/DataGuard/actions/workflows/ci.yml)

DataGuard verifies a JSON Schema contract on incoming order records. It stores accepted
orders, quarantines invalid records with reason codes, emits a durable PostgreSQL alert
and links a corrected order to its rejected delivery.

## Review the project

- [Architecture and recovery rules](ARCHITECTURE.md)
- [Order contract](dataguard/order.schema.json)
- [Verified recovery](evidence/first-run.json) and [local benchmark](evidence/benchmark.json)
- [Verified webhook replay](evidence/webhook-first-run.json)
- [Verified OpenLineage export](evidence/lineage-first-run.json)
- [Verified Kubernetes recovery Job](evidence/kubernetes-first-run.json)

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

## Deliver local alerts

Run `uv run --locked python -m dataguard webhook-demo` to verify delivery against a
temporary receiver. The receiver applies the first request and responds with HTTP 503.
DataGuard retries the same payload and key. The receiver applies the alert once and
returns HTTP 204 on retry.

For persistent alerts, run `init` again to create the delivery table in an existing
DataGuard schema. Set `DATAGUARD_WEBHOOK_URL` to an explicit loopback HTTP address such
as `http://127.0.0.1:8765/alerts` for your own receiver, then run:

```sh
uv run --locked python -m dataguard flush-alerts --limit 20
```

The receiver should persist the `Idempotency-Key` and deduplicate requests before
applying the alert. A non-2xx response or connection failure leaves the alert pending
for a later command invocation. A failed attempt produces exit code 1 and a JSON
summary. Inspect `dataguard.webhook_deliveries` for attempts and the last response code.

## Export OpenLineage events

Run `init` again when upgrading an existing schema. Use a distinct namespace for
each deployment and export one committed batch at a time.

```sh
uv run --locked python -m dataguard lineage --batch-id orders-001 --namespace dataguard-local
uv run --locked python -m dataguard lineage-demo --events-output artifacts/openlineage-events.json
```

The command writes a JSON array with one OpenLineage `START` and one `COMPLETE`
event. The source is identified by batch ID and SHA-256. Output datasets describe
the logical PostgreSQL slices written by that batch. A correction reads the
original batch's delivery slice and writes a recovery-link slice. An export of a
batch from an earlier release records a separate observation job at export time.
Re-exporting the same batch and namespace keeps its event pair stable.

The demo verifies the export with a local JSON consumer. An OpenLineage service
can receive individual events from the exported array.
[OpenLineage RunEvent format](https://openlineage.io/getting-started/)

## Run the recovery Job on Kubernetes

Use Docker with Linux containers on Windows or Linux x86-64. The opt-in command
builds the application image, downloads and verifies the pinned kind and
kubectl tools, and creates a disposable Kubernetes 1.36.1 cluster.

```sh
uv run --locked python -m dataguard.kubernetes --output artifacts/kubernetes-first-run.json
```

The [PostgreSQL service](kubernetes/postgres.yaml) is cluster-internal. The
[DataGuard Job](kubernetes/job.yaml) reads a generated database Secret and runs
the same synthetic quarantine and recovery scenario as the Compose demo. The
runner verifies the completed Job, its final counts and cluster cleanup.
