# DataGuard architecture

One PostgreSQL transaction associates the input digest and contract version with each
batch. A per-schema transaction lock serializes concurrent batch ingestion. The order
table uses one row per event ID. The delivery table uses one row per input line and
stores the outcome, reason codes and any correcting batch.

```mermaid
flowchart LR
    A[Order JSONL] --> B[JSON Schema and identity checks]
    B --> C[Accepted orders]
    B --> D[Quarantined deliveries]
    D --> E[PostgreSQL alert]
    F[Corrected order batch] --> B
    C --> G[Correction lineage]
    D --> G
```

```mermaid
erDiagram
    BATCH ||--o{ DELIVERY : records
    BATCH ||--o{ ORDER : accepts
    BATCH ||--o| ALERT : emits
    BATCH |o--o{ DELIVERY : resolves
```

A byte-identical retry with the same batch ID returns the committed batch report.
An unchanged event under a new batch ID is recorded as a duplicate. Changed data
for an accepted event ID is quarantined as a conflict. The first valid order for
a previously rejected event links prior eligible deliveries to its accepting batch.
The original rejection and batch alert remain visible.

The Compose profile binds to loopback and takes its password from the local
environment. PostgreSQL receives parameterized values and the batch has a 4 MiB
input limit. Quarantine retains reason codes, validated event IDs, batch digests
and line numbers. Operators keep input payloads in their source files. A failure
before commit rolls back orders, deliveries, alerts and lineage together. The
recovery and benchmark scenarios create unique schemas and drop only those schemas.

## Local webhook delivery

The alert table records incoming notifications transactionally with quarantine. A separate
delivery table stores a stable UUID and endpoint before sending. The opt-in worker selects
a bounded batch, skips delivery rows locked by another worker and stores each attempt.
The HTTP connection uses a three-second socket timeout. A 2xx response marks delivery complete.

The sender may retry a delivered notification if it receives a failure or loses the response.
The stable `Idempotency-Key` allows the receiver to deduplicate that retry. The payload
contains the batch identifier and quarantine count. The verified scope uses a local HTTP
receiver that honors the key. External notification providers are tracked in the project registry.

## Interoperable batch lineage

The ingest transaction records a stable run seed and timing alongside the batch report.
A failed transaction rolls back the run record with its other changes. The exporter
derives an OpenLineage run ID from the seed and deployment namespace. It emits source
digests and logical dataset slices with committed row counts. The recovery-link slice
is a projection of the correction references stored on rejected deliveries.

```mermaid
flowchart LR
    A[Original JSONL batch] --> B[Original audit run]
    B --> C[Original delivery slice]
    D[Correction JSONL] --> E[Correction run]
    C --> E
    E --> F[Corrected order and recovery link slices]
```

Older batches have an observation run dated at first export. The event payload
uses synthetic or operator-chosen batch IDs and metadata digests. The local
verification reconstructs the correction edge from emitted JSON. Catalog deployment
and event transport remain separate integration work.

## Kubernetes recovery Job

The isolated kind verification builds the non-root DataGuard image from the
locked dependencies. PostgreSQL uses a ClusterIP Service and an ephemeral
volume. A fresh Secret supplies the database password and the Job connection
string. The Job uses a read-only root filesystem and a finite deadline. The
runner uses an isolated kubeconfig, checks the Job output and removes the
temporary cluster. This is a single-node test of the recovery workload.
