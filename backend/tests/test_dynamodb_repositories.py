"""DynamoDB repositories verified against moto, with tables built from template.yaml."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from moto import mock_aws

from aws_helpers import REGION, create_tables_from_template  # noqa: E402
from repositories import (  # noqa: E402
    ConcurrencyConflict,
    DynamoDBForecastRepository,
    DynamoDBIdempotencyRepository,
    DynamoDBNotificationRepository,
    DynamoDBOrderRepository,
    ExpiredRescheduleToken,
    InvalidRescheduleState,
    InvalidRescheduleToken,
)
from repository import SlotFull  # noqa: E402


@pytest.fixture(autouse=True)
def _aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")


def _order(oid: str, day: str = "2026-12-20", slot: str = "09:00", **extra: Any) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    return {
        "orderId": oid, "name": "Asha", "contact": "+91 98765 43210", "address": "Agra Fort",
        "lat": 27.1767, "lng": 78.0081, "date": day, "slotStart": slot, "status": "pending",
        "risk": "unknown", "riskScore": None, "riskReason": ["No forecast has been evaluated yet."],
        "failedAttempts": 0, "customerConfirmed": False, "version": 1, "isSample": False,
        "createdAt": now, "updatedAt": now, **extra,
    }


def _risk_eval(order: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    return (
        {"risk": "high", "riskScore": 80, "riskReason": ["Fog"], "visibilityM": 150.0,
         "forecastSource": "live", "forecastFetchedAt": "2026-12-20T00:00:00+00:00"},
        {"executedOn": "aws_lambda"},
    )


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


@pytest.fixture
def repo():
    with mock_aws():
        names = create_tables_from_template()
        yield DynamoDBOrderRepository(
            orders_table=names["Orders"], slots_table=names["Slots"], events_table=names["OrderEvents"],
            default_capacity=2, region_name=REGION,
        )


def test_create_get_list_slot_capacity_and_events(repo: DynamoDBOrderRepository) -> None:
    created = repo.create(_order("o1"), "owner-1")
    assert created["orderId"] == "o1" and created["lat"] == 27.1767 and created["riskReason"]

    repo.create(_order("o2"), "owner-1")
    with pytest.raises(SlotFull):
        repo.create(_order("o3"), "owner-1")  # capacity is 2
    assert repo.get("o3") is None  # transaction fully rolled back
    assert repo.get_slot("2026-12-20", "09:00") == {
        "date": "2026-12-20", "slotStart": "09:00", "capacity": 2, "booked": 2,
    }

    repo.create(_order("o4", slot="12:00"), "owner-1")
    assert [o["orderId"] for o in repo.list_by_date("2026-12-20")] == ["o1", "o2", "o4"]
    slots = repo.list_slots_for_dates(["2026-12-20", "2026-12-21"])
    assert set(slots) == {("2026-12-20", "09:00"), ("2026-12-20", "12:00")}
    assert [e["type"] for e in repo.list_events("o1")] == ["created"]
    assert "rescheduleTokenHash" not in repo.get("o1")


def test_duplicate_order_id_is_rejected_without_booking_slot(repo: DynamoDBOrderRepository) -> None:
    from botocore.exceptions import ClientError

    repo.create(_order("dup"), "owner")
    with pytest.raises(ClientError):
        repo.create(_order("dup"), "owner")
    assert repo.get_slot("2026-12-20", "09:00")["booked"] == 1


def test_assign_agent_list_by_agent_pending_and_update_risk(repo: DynamoDBOrderRepository) -> None:
    repo.create(_order("a1"), "owner")
    repo.create(_order("a2", slot="12:00"), "owner")
    repo.create(_order("a3", day="2026-12-21"), "owner")

    assigned = repo.assign_agent("a1", "agent-7", "owner")
    assert assigned["agentId"] == "agent-7" and assigned["version"] == 2
    assert repo.assign_agent("missing", "agent-7", "owner") is None
    repo.assign_agent("a3", "agent-7", "owner")

    assert [o["orderId"] for o in repo.list_by_agent("agent-7", "2026-12-20")] == ["a1"]
    assert [o["orderId"] for o in repo.list_by_agent("agent-7")] == ["a1", "a3"]
    assert [o["orderId"] for o in repo.list_pending("2026-12-20")] == ["a1", "a2"]
    assert len(repo.list_pending()) == 3

    scored = repo.update_risk("a2", _risk_eval({})[0], "aws_lambda")
    assert scored["risk"] == "high" and scored["riskScore"] == 80 and scored["riskExecutionMode"] == "aws_lambda"
    assert scored["version"] == 1  # risk refresh must not bump version (matches SQLite)
    assert repo.update_risk("missing", _risk_eval({})[0], "local") is None
    assert "assigned" in [e["type"] for e in repo.list_events("a1")]


def test_reschedule_token_flow_moves_capacity_and_is_single_use(repo: DynamoDBOrderRepository) -> None:
    repo.create(_order("r1"), "owner")
    expiry = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    updated = repo.set_reschedule_token("r1", _hash("tok"), expiry, "owner")
    assert updated["hasActiveRescheduleToken"] is True
    assert repo.set_reschedule_token("nope", _hash("x"), expiry, "owner") is None
    record = repo.get_reschedule_record("r1")
    assert record["rescheduleTokenHash"] == _hash("tok") and record["tokenExpiry"] == expiry

    now = datetime.now(timezone.utc).isoformat()
    with pytest.raises(InvalidRescheduleToken):
        repo.apply_reschedule_transaction(
            order_id="r1", token_hash_provided=_hash("wrong"), now_iso=now, action="confirm",
            new_date=None, new_slot_start=None, new_address=None, new_lat=None, new_lng=None,
            risk_evaluator=_risk_eval,
        )

    result, execution = repo.apply_reschedule_transaction(
        order_id="r1", token_hash_provided=_hash("tok"), now_iso=now, action="reschedule",
        new_date="2026-12-21", new_slot_start="15:00", new_address="New Road, Agra", new_lat=27.2, new_lng=78.1,
        risk_evaluator=_risk_eval,
    )
    assert execution["executedOn"] == "aws_lambda"
    assert (result["date"], result["slotStart"], result["address"]) == ("2026-12-21", "15:00", "New Road, Agra")
    assert result["version"] == 2 and result["customerConfirmed"] is True and result["risk"] == "high"
    assert result["hasActiveRescheduleToken"] is False
    assert repo.get_slot("2026-12-20", "09:00")["booked"] == 0
    assert repo.get_slot("2026-12-21", "15:00")["booked"] == 1
    assert "rescheduled" in [e["type"] for e in repo.list_events("r1")]

    with pytest.raises(InvalidRescheduleToken):  # token consumed
        repo.apply_reschedule_transaction(
            order_id="r1", token_hash_provided=_hash("tok"), now_iso=now, action="confirm",
            new_date=None, new_slot_start=None, new_address=None, new_lat=None, new_lng=None,
            risk_evaluator=_risk_eval,
        )


def test_reschedule_into_full_slot_expired_token_and_bad_state(repo: DynamoDBOrderRepository) -> None:
    repo.create(_order("f1"), "owner")
    repo.create(_order("f2", day="2026-12-22", slot="18:00"), "owner")
    repo.create(_order("f3", day="2026-12-22", slot="18:00"), "owner")  # 18:00 now full (cap 2)
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    repo.set_reschedule_token("f1", _hash("t"), future, "owner")
    now = datetime.now(timezone.utc).isoformat()
    with pytest.raises(SlotFull):
        repo.apply_reschedule_transaction(
            order_id="f1", token_hash_provided=_hash("t"), now_iso=now, action="reschedule",
            new_date="2026-12-22", new_slot_start="18:00", new_address=None, new_lat=None, new_lng=None,
            risk_evaluator=_risk_eval,
        )
    assert repo.get("f1")["slotStart"] == "09:00" and repo.get_slot("2026-12-20", "09:00")["booked"] == 1

    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    repo.set_reschedule_token("f1", _hash("old"), past, "owner")
    with pytest.raises(ExpiredRescheduleToken):
        repo.apply_reschedule_transaction(
            order_id="f1", token_hash_provided=_hash("old"), now_iso=now, action="confirm",
            new_date=None, new_slot_start=None, new_address=None, new_lat=None, new_lng=None,
            risk_evaluator=_risk_eval,
        )

    repo.set_reschedule_token("f1", _hash("t2"), future, "owner")
    repo.apply_agent_sync_event(
        agent_id="x", event_id="e", order_id="f1", expected_version=1, action="deliver", reason=None,
        device_time=now, now_iso=now, risk_evaluator=_risk_eval, token_issuer=lambda: ("", "", ""),
    )
    repo.assign_agent("f1", "agent-1", "owner")
    current = repo.get("f1")["version"]
    repo.apply_agent_sync_event(
        agent_id="agent-1", event_id="e2", order_id="f1", expected_version=current, action="deliver", reason=None,
        device_time=now, now_iso=now, risk_evaluator=_risk_eval, token_issuer=lambda: ("", "", ""),
    )
    with pytest.raises(InvalidRescheduleState):
        repo.apply_reschedule_transaction(
            order_id="f1", token_hash_provided=_hash("t2"), now_iso=now, action="confirm",
            new_date=None, new_slot_start=None, new_address=None, new_lat=None, new_lng=None,
            risk_evaluator=_risk_eval,
        )


def test_agent_sync_applied_duplicate_conflict_rejected_and_failed_offers_reschedule(
    repo: DynamoDBOrderRepository,
) -> None:
    repo.create(_order("s1"), "owner")
    repo.assign_agent("s1", "agent-1", "owner")  # version 2
    now = datetime.now(timezone.utc).isoformat()

    def sync(event_id: str, version: int, action: str, agent: str = "agent-1", reason: str | None = None):
        return repo.apply_agent_sync_event(
            agent_id=agent, event_id=event_id, order_id="s1", expected_version=version, action=action,
            reason=reason, device_time=now, now_iso=now, risk_evaluator=_risk_eval,
            token_issuer=lambda: ("RAWTOKEN", _hash("RAWTOKEN"), (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()),
        )

    item, execution = sync("ev-1", 2, "dispatch")
    assert item["outcome"] == "applied" and item["order"]["status"] == "dispatched" and item["currentVersion"] == 3
    assert execution["executedOn"] == "aws_lambda"

    dup, _ = sync("ev-1", 2, "dispatch")
    assert dup["outcome"] == "duplicate"

    stale, _ = sync("ev-2", 2, "deliver")
    assert stale["outcome"] == "conflict" and stale["currentVersion"] == 3

    other, _ = sync("ev-3", 3, "deliver", agent="agent-2")
    assert other["outcome"] == "rejected" and "not assigned" in other["error"]

    bad, _ = sync("ev-4", 3, "dispatch")
    assert bad["outcome"] == "rejected" and "Invalid transition" in bad["error"]

    failed, _ = sync("ev-5", 3, "fail", reason="incorrect_address")
    assert failed["outcome"] == "applied" and failed["rescheduleOffered"] is True
    assert failed["rescheduleUrl"] == "/reschedule/s1?token=RAWTOKEN"
    assert failed["order"]["failedAttempts"] == 1 and failed["order"]["incompleteAddress"] is True
    assert failed["order"]["hasActiveRescheduleToken"] is True
    assert "rescheduleTokenHash" not in failed["order"]
    assert [e["type"] for e in repo.list_events("s1") if e["type"].startswith("status_")] == [
        "status_dispatched", "status_failed",
    ]

    missing, _ = repo.apply_agent_sync_event(
        agent_id="agent-1", event_id="x", order_id="nope", expected_version=1, action="deliver", reason=None,
        device_time=now, now_iso=now, risk_evaluator=_risk_eval, token_issuer=lambda: ("", "", ""),
    )
    assert missing["outcome"] == "rejected"


def test_concurrent_version_change_is_reported_as_conflict_not_overwrite(repo: DynamoDBOrderRepository) -> None:
    repo.create(_order("c1"), "owner")
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    repo.set_reschedule_token("c1", _hash("t"), future, "owner")
    now = datetime.now(timezone.utc).isoformat()

    def racing_evaluator(order: dict[str, Any]):
        repo.assign_agent("c1", "other-agent", "owner")  # bumps version mid-flight
        return _risk_eval(order)

    with pytest.raises(ConcurrencyConflict):
        repo.apply_reschedule_transaction(
            order_id="c1", token_hash_provided=_hash("t"), now_iso=now, action="confirm",
            new_date=None, new_slot_start=None, new_address=None, new_lat=None, new_lng=None,
            risk_evaluator=racing_evaluator,
        )
    assert repo.get("c1")["agentId"] == "other-agent"


@pytest.fixture
def forecasts():
    with mock_aws():
        names = create_tables_from_template()
        yield DynamoDBForecastRepository(names["Forecasts"], region_name=REGION)


def test_forecast_live_simulation_preserved_and_cleared(forecasts: DynamoDBForecastRepository) -> None:
    future_ttl = int(datetime.now(timezone.utc).timestamp()) + 3600
    assert forecasts.upsert_live_batch("27.18:78.01", {"2026-12-20T09:00": 800.0, "2026-12-20T10:00": 1200.0},
                                       "2026-12-20T00:00:00+00:00", future_ttl) == 2
    live = forecasts.get_effective("27.18:78.01", "2026-12-20T09:00")
    assert live["visibilityM"] == 800.0 and live["source"] == "live" and live["isSimulated"] is False

    sim = forecasts.set_simulation("27.18:78.01", "2026-12-20T09:00", 150.0, "2026-12-20T01:00:00+00:00")
    assert sim["visibilityM"] == 150.0 and sim["isSimulated"] is True and sim["liveVisibilityM"] == 800.0

    # A live refresh must not wipe the simulation override.
    forecasts.upsert_live_batch("27.18:78.01", {"2026-12-20T09:00": 900.0}, "2026-12-20T02:00:00+00:00", future_ttl)
    still = forecasts.get_effective("27.18:78.01", "2026-12-20T09:00")
    assert still["isSimulated"] is True and still["liveVisibilityM"] == 900.0

    restored = forecasts.clear_simulation("27.18:78.01", "2026-12-20T09:00")
    assert restored["visibilityM"] == 900.0 and restored["isSimulated"] is False

    # Simulation-only rows disappear on clear.
    forecasts.set_simulation("27.18:78.01", "2026-12-20T15:00", 100.0, "2026-12-20T01:00:00+00:00")
    assert forecasts.clear_simulation("27.18:78.01", "2026-12-20T15:00") is None
    assert forecasts.get_effective("27.18:78.01", "2026-12-20T15:00") is None
    assert forecasts.clear_simulation("x", "y") is None

    assert len(forecasts.list_forecasts(date_prefix="2026-12-20")) == 2
    assert len(forecasts.list_forecasts(date_prefix="2026-12-21")) == 0
    assert len(forecasts.list_forecasts(location_cell="27.18:78.01", date_prefix="2026-12-20T10")) == 1


def test_forecast_stale_cache_flagged(forecasts: DynamoDBForecastRepository) -> None:
    forecasts.upsert_live_batch("c", {"2026-12-20T09:00": 500.0}, "t", int(datetime.now(timezone.utc).timestamp()) - 10)
    got = forecasts.get_effective("c", "2026-12-20T09:00")
    assert got["isStale"] is True and got["source"] == "stale_cache"


@pytest.fixture
def notif():
    with mock_aws():
        names = create_tables_from_template()
        yield (
            DynamoDBNotificationRepository(names["Notifications"], region_name=REGION),
            DynamoDBIdempotencyRepository(names["IdempotencyKeys"], region_name=REGION),
        )


def test_notification_outbox_idempotent_publish_failure_recovery(notif) -> None:
    repo, _ = notif
    row, created = repo.enqueue_outbox(
        event_type="high_risk_detected", order_id="o1", dedupe_key="k1", payload={"orderId": "o1"},
        provider="aws", is_simulated=False,
    )
    assert created and row["publishStatus"] == "outbox_pending" and row["payload"] == {"orderId": "o1"}
    again, created2 = repo.enqueue_outbox(
        event_type="high_risk_detected", order_id="o1", dedupe_key="k1", payload={}, provider="aws", is_simulated=False,
    )
    assert created2 is False and again["id"] == row["id"]

    failed = repo.mark_publish_failed(row["id"], "boom")
    assert failed["publishStatus"] == "publish_failed" and failed["lastError"] == "boom"
    assert [i["id"] for i in repo.list_outbox_recoverable()] == [row["id"]]

    published = repo.mark_published(row["id"], provider="aws", is_simulated=False, sqs_message_id="m-1")
    assert published["publishStatus"] == "enqueued" and published["deliveryStatus"] == "enqueued_sqs"
    assert published["sqsMessageId"] == "m-1" and published["lastError"] is None
    assert repo.list_outbox_recoverable() == []
    assert repo.mark_published("nope", provider="aws", is_simulated=False) is None

    summary = repo.get_summary()
    assert summary["counts"]["enqueuedSqs"] == 1 and summary["counts"]["outboxRecoverable"] == 0


def test_notification_local_retry_dlq_and_replay_on_dynamodb(notif) -> None:
    repo, _ = notif
    row, _ = repo.enqueue_outbox(
        event_type="t", order_id="o9", dedupe_key="k9", payload={"a": 1}, provider="local",
        is_simulated=True, max_attempts=2, force_fail=True,
    )
    repo.mark_published(row["id"], provider="local", is_simulated=True)
    now = datetime.now(timezone.utc)

    claimed = repo.claim_due_local_notifications(now.isoformat())
    assert [c["id"] for c in claimed] == [row["id"]] and claimed[0]["deliveryStatus"] == "processing"
    assert repo.claim_due_local_notifications(now.isoformat()) == []  # already claimed

    retry = repo.record_local_failure(row["id"], error="x", retry_delay_seconds=0, now_dt=now)
    assert retry["deliveryStatus"] == "retrying" and retry["attempts"] == 1
    assert repo.claim_due_local_notifications((now + timedelta(seconds=1)).isoformat())

    dead = repo.record_local_failure(row["id"], error="x2", retry_delay_seconds=0, now_dt=now)
    assert dead["deliveryStatus"] == "failed" and dead["attempts"] == 2
    summary = repo.get_summary()
    assert summary["counts"]["dlq"] == 1 and summary["counts"]["failed"] == 1
    dlq_id = summary["dlqItems"][0]["id"]

    replayed = repo.replay_dlq(dlq_id, now.isoformat())
    assert replayed["deliveryStatus"] == "pending" and replayed["attempts"] == 0 and replayed["forceFail"] is False
    assert repo.get_summary()["counts"]["dlq"] == 0
    assert repo.replay_dlq("missing", now.isoformat()) is None

    ok = repo.mark_local_succeeded(row["id"], now.isoformat())
    assert ok["deliveryStatus"] == "successful" and ok["attempts"] == 1 and ok["deliveredAt"]


def test_idempotency_repository_roundtrip_first_write_wins(notif) -> None:
    _, idem = notif
    assert idem.lookup("owner", "POST /api/orders", "key-1") is None
    idem.save_response(owner_id="owner", route_key="POST /api/orders", idempotency_key="key-1",
                       request_hash="h1", status_code=201, response_payload={"orderId": "o1", "lat": 27.5})
    idem.save_response(owner_id="owner", route_key="POST /api/orders", idempotency_key="key-1",
                       request_hash="h2", status_code=201, response_payload={"orderId": "DIFFERENT"})
    got = idem.lookup("owner", "POST /api/orders", "key-1")
    assert got["requestHash"] == "h1" and got["responsePayload"] == {"orderId": "o1", "lat": 27.5}
    assert got["statusCode"] == 201
    assert idem.lookup("other-owner", "POST /api/orders", "key-1") is None
