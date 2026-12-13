"""Verify that a JSON consumer can reconstruct the lineage of a correction."""

import json

from dataguard.lineage import export_lineage
from dataguard.scenarios import jsonl, order
from dataguard.store import scratch_store


def identify(item):
    return (item["namespace"], item["name"])


def verify_lineage(dsn, *, output_events=None):
    with scratch_store(dsn) as store:
        namespace = "dataguard-demo"
        source = jsonl([order("order-1", 900), order("order-2", -1)])
        correction = jsonl([order("order-2", 500)])
        store.ingest("initial", source)
        try:
            store.ingest("correction", correction, fail_before_commit=True)
        except RuntimeError as error:
            if str(error) != "Injected failure before commit":
                raise
        else:
            raise RuntimeError("Expected the correction to roll back")
        try:
            export_lineage(store, "correction", namespace)
        except ValueError as error:
            if str(error) != "Unknown committed batch correction":
                raise
        else:
            raise RuntimeError("An uncommitted correction appeared in OpenLineage")

        store.ingest("correction", correction)
        initial_events = export_lineage(store, "initial", namespace)
        repair_events = export_lineage(store, "correction", namespace)
        replay = store.ingest("correction", correction)
        if not replay["replayed"] or repair_events != export_lineage(
            store, "correction", namespace
        ):
            raise RuntimeError("Replay changed the lineage events")
    events = initial_events + repair_events
    payload = json.dumps(events, indent=2) + "\n"
    if output_events is not None:
        output_events.parent.mkdir(parents=True, exist_ok=True)
        output_events.write_text(payload, encoding="utf-8")
    received = json.loads(payload)
    earlier, later = received[1], received[3]
    shared = {identify(item) for item in earlier["outputs"]} & {
        identify(item) for item in later["inputs"]
    }
    expected_edge = ("dataguard-demo.postgresql", "dataguard.deliveries/initial")
    recovery_output = "dataguard.recovery_links/correction"
    counts = {
        item["name"]: item["outputFacets"]["outputStatistics"]["rowCount"]
        for item in later["outputs"]
    }
    if (
        shared != {expected_edge}
        or counts
        != {
            "dataguard.deliveries/correction": 1,
            "dataguard.orders/correction": 1,
            recovery_output: 1,
        }
        or [event["eventType"] for event in received] != ["START", "COMPLETE"] * 2
        or received[0]["run"] != earlier["run"]
        or received[2]["run"] != later["run"]
        or earlier["run"] == later["run"]
    ):
        raise RuntimeError("The exported events did not connect the expected runs")
    return {
        "scope": "committed PostgreSQL audit exported as OpenLineage JSON and read by a local consumer",
        "events": len(received),
        "runs": 2,
        "correction_input": expected_edge[1],
        "correction_output": recovery_output,
        "uncommitted_correction_excluded": True,
        "replay_events_identical": True,
        "schema_url": earlier["schemaURL"],
    }
