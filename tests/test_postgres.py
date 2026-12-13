import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from dataguard.lineage import export_lineage
from dataguard.lineage_scenario import verify_lineage
from dataguard.scenarios import demo, jsonl, order
from dataguard.store import scratch_store
from dataguard.webhook import flush_alerts, queue_alerts
from dataguard.webhook_scenario import flaky_receiver, verify_webhook


@pytest.fixture
def dsn():
    value = os.environ.get("DATAGUARD_TEST_DSN")
    if not value:
        pytest.skip("Set DATAGUARD_TEST_DSN for DataGuard PostgreSQL checks")
    return value


def test_quarantine_alert_rollback_and_recovery(dsn):
    result = demo(dsn)
    assert result["rollback_verified"] and result["replay_verified"]
    assert result["counts"]["recovered"] == 1


def test_conflict_keeps_original_order_and_alert(dsn):
    with scratch_store(dsn) as store:
        store.ingest("first", jsonl([order("a", 100)]))
        report = store.ingest("conflict", jsonl([order("a", 101)]))
        assert report["quarantined"] == 1
        with store.connect() as db:
            assert db.execute("SELECT amount_minor FROM orders").fetchone() == (100,)
            assert db.execute(
                "SELECT reasons FROM deliveries WHERE batch_id='conflict'"
            ).fetchone() == (["event_conflict"],)
        with pytest.raises(ValueError, match="different input"):
            store.ingest("first", jsonl([order("a", 101)]))
        assert store.status()["alerts"] == 1


def test_parallel_batch_replay_creates_one_alert_and_one_order(dsn):
    data = jsonl([order("a", 100), order("b", -1)])
    with scratch_store(dsn) as store, ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(store.ingest, "one", data) for _ in range(2)]
        assert sorted(result.result()["replayed"] for result in futures) == [False, True]
        assert store.status() == {
            "batches": 1,
            "orders": 1,
            "deliveries": 2,
            "alerts": 1,
            "recovered": 0,
        }


def test_webhook_retries_after_receiver_already_applied_alert(dsn):
    report = verify_webhook(dsn)
    assert report["durable_attempt_count"] == 2
    assert report["requests_observed"] == 2
    assert report["effects_applied"] == 1


def test_webhook_skips_locked_delivery_and_preserves_destination(dsn):
    with scratch_store(dsn) as store, flaky_receiver() as (endpoint, requests, _):
        store.ingest("one", jsonl([order("a", -1)]))
        assert queue_alerts(store, endpoint, 1) == ["one"]
        with store.connect() as db:
            db.execute("SELECT batch_id FROM webhook_deliveries FOR UPDATE")
            assert flush_alerts(store, endpoint)["attempted"] == 0
            assert not requests
        other_path = endpoint + "-other"
        with pytest.raises(ValueError, match="bound to another"):
            flush_alerts(store, other_path)
        assert flush_alerts(store, endpoint)["failed"] == 1
        assert flush_alerts(store, endpoint)["delivered"] == 1


def test_initializing_delivery_tables_preserves_existing_alert(dsn):
    with scratch_store(dsn) as store, flaky_receiver() as (endpoint, requests, _):
        with store.connect() as db:
            db.execute("DROP TABLE webhook_deliveries")
        store.ingest("prior-release", jsonl([order("a", -1)]))
        store.initialize()
        assert flush_alerts(store, endpoint)["failed"] == 1
        assert requests[0][1]["batch_id"] == "prior-release"
        assert store.status()["alerts"] == 1


def test_lineage_links_correction_and_excludes_failed_attempt(dsn):
    report = verify_lineage(dsn)
    assert report["events"] == 4
    assert report["correction_input"] == "dataguard.deliveries/initial"
    assert report["replay_events_identical"]
    assert report["uncommitted_correction_excluded"]


def test_existing_batch_gets_stable_observation_events(dsn):
    with scratch_store(dsn) as store:
        store.ingest("legacy", jsonl([order("a", 1)]))
        with store.connect() as db:
            db.execute("DROP TABLE lineage_runs")
        store.initialize()
        start, complete = export_lineage(store, "legacy", "example")
        assert [start, complete] == export_lineage(store, "legacy", "example")
        assert start["job"]["name"] == "dataguard.observe_order_batch"
        assert start["eventTime"] == complete["eventTime"]
        assert start["run"] != export_lineage(store, "legacy", "other")[0]["run"]
