from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import get_connection, init_db
from app.main import create_app
from app.schemas import BookingCreate
from app.service import ConflictError, create_booking


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "test.db"


@pytest.fixture()
def client(db_path: Path) -> Iterator[TestClient]:
    app = create_app(db_path, enable_reset=True)
    with TestClient(app) as test_client:
        yield test_client


def test_utc_normalisation_and_time_validation(client: TestClient) -> None:
    naive_resp = client.post(
        "/bookings",
        json={
            "room_id": 1,
            "user_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T09:00:00",
            "end_time": "2026-12-10T10:00:00",
            "idempotency_key": "naive-1",
        },
    )
    assert naive_resp.status_code == 422

    inverted_resp = client.post(
        "/bookings",
        json={
            "room_id": 1,
            "user_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T10:00:00Z",
            "end_time": "2026-12-10T10:00:00Z",
            "idempotency_key": "inverted-1",
        },
    )
    assert inverted_resp.status_code == 422

    resp = client.post(
        "/bookings",
        json={
            "room_id": 1,
            "user_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T14:30:00+05:30",
            "end_time": "2026-12-10T06:00:00-04:00",
            "idempotency_key": "tz-norm-1",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert datetime.fromisoformat(body["start_utc"]) == datetime(
        2026, 12, 10, 9, 0, 0, tzinfo=timezone.utc
    )
    assert datetime.fromisoformat(body["end_utc"]) == datetime(
        2026, 12, 10, 10, 0, 0, tzinfo=timezone.utc
    )


def test_idempotent_retry_returns_200_and_mismatch_returns_409(
    client: TestClient,
) -> None:
    payload = {
        "room_id": 1,
        "user_id": 1,
        "attendee_count": 3,
        "start_time": "2026-12-10T10:00:00Z",
        "end_time": "2026-12-10T11:00:00Z",
        "idempotency_key": "idem-key-1",
    }

    first = client.post("/bookings", json=payload)
    assert first.status_code == 201

    retry = client.post("/bookings", json=payload)
    assert retry.status_code == 200
    assert retry.json() == first.json()

    mismatch = client.post(
        "/bookings",
        json={**payload, "attendee_count": 2},
    )
    assert mismatch.status_code == 409

    listed = client.get("/rooms/1/bookings")
    assert listed.status_code == 200
    assert len(listed.json()) == 1


def test_overlapping_409_vs_back_to_back_201(client: TestClient) -> None:
    initial = client.post(
        "/bookings",
        json={
            "room_id": 1,
            "user_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T10:00:00Z",
            "end_time": "2026-12-10T11:00:00Z",
            "idempotency_key": "slot-base",
        },
    )
    assert initial.status_code == 201

    overlap = client.post(
        "/bookings",
        json={
            "room_id": 1,
            "user_id": 2,
            "attendee_count": 2,
            "start_time": "2026-12-10T10:30:00Z",
            "end_time": "2026-12-10T11:30:00Z",
            "idempotency_key": "slot-overlap",
        },
    )
    assert overlap.status_code == 409

    after = client.post(
        "/bookings",
        json={
            "room_id": 1,
            "user_id": 2,
            "attendee_count": 2,
            "start_time": "2026-12-10T11:00:00Z",
            "end_time": "2026-12-10T12:00:00Z",
            "idempotency_key": "slot-after",
        },
    )
    assert after.status_code == 201

    before = client.post(
        "/bookings",
        json={
            "room_id": 1,
            "user_id": 2,
            "attendee_count": 2,
            "start_time": "2026-12-10T09:00:00Z",
            "end_time": "2026-12-10T10:00:00Z",
            "idempotency_key": "slot-before",
        },
    )
    assert before.status_code == 201


def test_capacity_400_and_missing_entities_404(client: TestClient) -> None:
    over_capacity = client.post(
        "/bookings",
        json={
            "room_id": 1,
            "user_id": 1,
            "attendee_count": 5,
            "start_time": "2026-12-10T13:00:00Z",
            "end_time": "2026-12-10T14:00:00Z",
            "idempotency_key": "over-capacity",
        },
    )
    assert over_capacity.status_code == 400

    missing_room = client.post(
        "/bookings",
        json={
            "room_id": 999,
            "user_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T13:00:00Z",
            "end_time": "2026-12-10T14:00:00Z",
            "idempotency_key": "missing-room",
        },
    )
    assert missing_room.status_code == 404

    missing_user = client.post(
        "/bookings",
        json={
            "room_id": 1,
            "user_id": 999,
            "attendee_count": 2,
            "start_time": "2026-12-10T13:00:00Z",
            "end_time": "2026-12-10T14:00:00Z",
            "idempotency_key": "missing-user",
        },
    )
    assert missing_user.status_code == 404
    assert client.get("/bookings/999").status_code == 404
    assert client.post("/bookings/999/cancel").status_code == 404
    assert client.get("/rooms/999/bookings").status_code == 404


def test_cancellation_is_idempotent_and_frees_slot(client: TestClient) -> None:
    booked = client.post(
        "/bookings",
        json={
            "room_id": 2,
            "user_id": 1,
            "attendee_count": 4,
            "start_time": "2026-12-10T10:00:00Z",
            "end_time": "2026-12-10T11:00:00Z",
            "idempotency_key": "cancel-target",
        },
    )
    assert booked.status_code == 201
    booking_id = booked.json()["id"]

    blocked = client.post(
        "/bookings",
        json={
            "room_id": 2,
            "user_id": 2,
            "attendee_count": 4,
            "start_time": "2026-12-10T10:30:00Z",
            "end_time": "2026-12-10T11:30:00Z",
            "idempotency_key": "rebook-slot",
        },
    )
    assert blocked.status_code == 409

    cancelled = client.post(f"/bookings/{booking_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"

    cancelled_again = client.post(f"/bookings/{booking_id}/cancel")
    assert cancelled_again.status_code == 200
    assert cancelled_again.json()["status"] == "CANCELLED"

    rebooked = client.post(
        "/bookings",
        json={
            "room_id": 2,
            "user_id": 2,
            "attendee_count": 4,
            "start_time": "2026-12-10T10:30:00Z",
            "end_time": "2026-12-10T11:30:00Z",
            "idempotency_key": "rebook-slot-2",
        },
    )
    assert rebooked.status_code == 201

    active = client.get("/rooms/2/bookings")
    assert active.status_code == 200
    assert [b["id"] for b in active.json()] == [rebooked.json()["id"]]

    all_bookings = client.get("/rooms/2/bookings", params={"include_cancelled": True})
    assert all_bookings.status_code == 200
    assert [b["id"] for b in all_bookings.json()] == [booking_id, rebooked.json()["id"]]


def test_update_booking_reschedule_move_and_conflict_checks(
    client: TestClient,
) -> None:
    first = client.post(
        "/bookings",
        json={
            "room_id": 1,
            "user_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T09:00:00Z",
            "end_time": "2026-12-10T10:00:00Z",
            "idempotency_key": "upd-1",
        },
    )
    assert first.status_code == 201
    first_id = first.json()["id"]

    second = client.post(
        "/bookings",
        json={
            "room_id": 1,
            "user_id": 2,
            "attendee_count": 2,
            "start_time": "2026-12-10T11:00:00Z",
            "end_time": "2026-12-10T12:00:00Z",
            "idempotency_key": "upd-2",
        },
    )
    assert second.status_code == 201

    # Extending own slot into free time (09:00-10:30) does not conflict with self
    extended = client.patch(
        f"/bookings/{first_id}",
        json={"end_time": "2026-12-10T10:30:00Z"},
    )
    assert extended.status_code == 200
    assert datetime.fromisoformat(extended.json()["end_utc"]) == datetime(
        2026, 12, 10, 10, 30, 0, tzinfo=timezone.utc
    )

    # Extending into second booking's slot (11:00-12:00) returns 409
    conflict = client.patch(
        f"/bookings/{first_id}",
        json={"end_time": "2026-12-10T11:30:00Z"},
    )
    assert conflict.status_code == 409

    # Moving to a room whose capacity is too small returns 400 (Room 4 capacity is 2)
    too_small = client.patch(
        f"/bookings/{first_id}",
        json={"room_id": 4, "attendee_count": 3},
    )
    assert too_small.status_code == 400

    # Partial update making end <= start returns 400
    invalid_range = client.patch(
        f"/bookings/{first_id}",
        json={"start_time": "2026-12-10T11:00:00Z"},
    )
    assert invalid_range.status_code == 400

    # Empty patch payload returns 422
    assert client.patch(f"/bookings/{first_id}", json={}).status_code == 422

    # Valid move to Room 2 with 6 attendees succeeds
    moved = client.patch(
        f"/bookings/{first_id}",
        json={"room_id": 2, "attendee_count": 6},
    )
    assert moved.status_code == 200
    assert moved.json()["room_id"] == 2
    assert moved.json()["attendee_count"] == 6

    # Cancelled booking cannot be updated
    assert client.post(f"/bookings/{first_id}/cancel").status_code == 200
    assert (
        client.patch(
            f"/bookings/{first_id}",
            json={"attendee_count": 2},
        ).status_code
        == 409
    )


def test_list_rooms_users_get_booking_and_date_filter(client: TestClient) -> None:
    rooms = client.get("/rooms")
    assert rooms.status_code == 200
    assert len(rooms.json()) == 8
    assert rooms.json()[0]["location_name"] == "London Central"

    users = client.get("/users")
    assert users.status_code == 200
    assert len(users.json()) == 6

    morning = client.post(
        "/bookings",
        json={
            "room_id": 3,
            "user_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T08:00:00Z",
            "end_time": "2026-12-10T09:00:00Z",
            "idempotency_key": "filter-1",
        },
    ).json()
    afternoon = client.post(
        "/bookings",
        json={
            "room_id": 3,
            "user_id": 2,
            "attendee_count": 2,
            "start_time": "2026-12-10T14:00:00Z",
            "end_time": "2026-12-10T15:00:00Z",
            "idempotency_key": "filter-2",
        },
    ).json()

    fetched = client.get(f"/bookings/{morning['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["idempotency_key"] == "filter-1"

    filtered = client.get(
        "/rooms/3/bookings",
        params={
            "start_from": "2026-12-10T12:00:00Z",
            "end_to": "2026-12-10T18:00:00Z",
        },
    )
    assert filtered.status_code == 200
    assert [b["id"] for b in filtered.json()] == [afternoon["id"]]


def test_reset_endpoint_behavior_and_gate(
    client: TestClient,
    tmp_path: Path,
) -> None:
    payload = {
        "room_id": 1,
        "user_id": 1,
        "attendee_count": 2,
        "start_time": "2026-12-10T10:00:00Z",
        "end_time": "2026-12-10T11:00:00Z",
        "idempotency_key": "reset-check-1",
    }
    created = client.post("/bookings", json=payload)
    assert created.status_code == 201
    assert len(client.get("/rooms/1/bookings").json()) == 1

    reset_resp = client.post("/reset")
    assert reset_resp.status_code == 200
    assert reset_resp.json() == {"status": "reset"}
    assert client.get("/rooms/1/bookings").json() == []

    recreated = client.post("/bookings", json=payload)
    assert recreated.status_code == 201
    assert recreated.json()["id"] == 1

    prod_app = create_app(tmp_path / "prod.db", enable_reset=False)
    with TestClient(prod_app) as prod_client:
        assert prod_client.post("/reset").status_code == 404


def test_db_check_constraint_rejects_malformed_timestamps(db_path: Path) -> None:
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO bookings (
                    room_id, user_id, idempotency_key, attendee_count, start_utc, end_utc
                ) VALUES (1, 1, 'bad-ts-1', 1, 'not-a-date', 'also-not-a-date')
                """
            )
    finally:
        conn.close()


def test_concurrent_bookings_prevent_double_booking(db_path: Path) -> None:
    init_db(db_path)
    workers = 6
    barrier = threading.Barrier(workers)
    start = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)

    def attempt_booking(idx: int) -> str:
        conn = get_connection(db_path)
        try:
            payload = BookingCreate(
                room_id=1,
                user_id=(idx % 6) + 1,
                attendee_count=2,
                start_time=start,
                end_time=end,
                idempotency_key=f"concurrent-{idx}",
            )
            barrier.wait(timeout=5)
            _, created = create_booking(conn, payload)
            return "created" if created else "replayed"
        except ConflictError:
            return "conflict"
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(attempt_booking, range(workers)))

    assert results.count("created") == 1
    assert results.count("conflict") == workers - 1

    with TestClient(create_app(db_path)) as verify_client:
        active = verify_client.get("/rooms/1/bookings")
        assert active.status_code == 200
        assert len(active.json()) == 1
