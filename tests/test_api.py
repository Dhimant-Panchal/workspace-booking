from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password, verify_password
from app.db import DEMO_PASSWORD, get_connection, init_db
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


def _auth_headers(
    client: TestClient,
    email: str = "alice.morgan@example.com",
    password: str = DEMO_PASSWORD,
) -> dict[str, str]:
    resp = client.post("/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    token = resp.json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_frontend_served_from_root(client: TestClient) -> None:
    home = client.get("/")
    assert home.status_code == 200
    assert "Workspace Booking" in home.text

    script = client.get("/static/app.js")
    assert script.status_code == 200


def test_password_hashing_and_auth_lifecycle(
    client: TestClient,
    db_path: Path,
) -> None:
    hashed = hash_password("my-secret-pw")
    assert "my-secret-pw" not in hashed
    assert verify_password("my-secret-pw", hashed)
    assert not verify_password("wrong-pw", hashed)

    # Unauthenticated protected calls return 401
    assert client.get("/auth/me").status_code == 401
    assert client.get("/bookings/me").status_code == 401
    assert (
        client.post(
            "/bookings",
            json={
                "room_id": 1,
                "attendee_count": 2,
                "start_time": "2026-12-10T10:00:00Z",
                "end_time": "2026-12-10T11:00:00Z",
                "idempotency_key": "unauth-1",
            },
        ).status_code
        == 401
    )

    # Register a new user and verify raw password is not stored in SQLite
    reg = client.post(
        "/auth/register",
        json={
            "email": "Jordan.Taylor@Example.com",
            "full_name": "Jordan Taylor",
            "password": "s3cure-password",
        },
    )
    assert reg.status_code == 201
    token = reg.json()["token"]
    assert reg.json()["user"]["email"] == "jordan.taylor@example.com"

    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE email = ?",
            ("jordan.taylor@example.com",),
        ).fetchone()
        assert row is not None
        assert row["password_hash"] != "s3cure-password"
        assert row["password_hash"].startswith("pbkdf2_sha256$")
    finally:
        conn.close()

    # Duplicate email returns 409; bad password returns 401
    dup = client.post(
        "/auth/register",
        json={
            "email": "jordan.taylor@example.com",
            "full_name": "Jordan Taylor",
            "password": "another-password",
        },
    )
    assert dup.status_code == 409
    assert (
        client.post(
            "/auth/login",
            json={"email": "jordan.taylor@example.com", "password": "wrong"},
        ).status_code
        == 401
    )

    headers = {"Authorization": f"Bearer {token}"}
    me = client.get("/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["full_name"] == "Jordan Taylor"

    assert client.post("/auth/logout", headers=headers).status_code == 200
    assert client.get("/auth/me", headers=headers).status_code == 401


def test_utc_normalisation_and_time_validation(client: TestClient) -> None:
    headers = _auth_headers(client)

    naive_resp = client.post(
        "/bookings",
        headers=headers,
        json={
            "room_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T09:00:00",
            "end_time": "2026-12-10T10:00:00",
            "idempotency_key": "naive-1",
        },
    )
    assert naive_resp.status_code == 422

    inverted_resp = client.post(
        "/bookings",
        headers=headers,
        json={
            "room_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T10:00:00Z",
            "end_time": "2026-12-10T10:00:00Z",
            "idempotency_key": "inverted-1",
        },
    )
    assert inverted_resp.status_code == 422

    resp = client.post(
        "/bookings",
        headers=headers,
        json={
            "room_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T14:30:00+05:30",
            "end_time": "2026-12-10T06:00:00-04:00",
            "idempotency_key": "tz-norm-1",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["user_name"] == "Alice Morgan"
    assert datetime.fromisoformat(body["start_utc"]) == datetime(
        2026, 12, 10, 9, 0, 0, tzinfo=timezone.utc
    )
    assert datetime.fromisoformat(body["end_utc"]) == datetime(
        2026, 12, 10, 10, 0, 0, tzinfo=timezone.utc
    )


def test_idempotent_retry_returns_200_and_mismatch_returns_409(
    client: TestClient,
) -> None:
    headers = _auth_headers(client)
    payload = {
        "room_id": 1,
        "attendee_count": 3,
        "start_time": "2026-12-10T10:00:00Z",
        "end_time": "2026-12-10T11:00:00Z",
        "idempotency_key": "idem-key-1",
    }

    first = client.post("/bookings", headers=headers, json=payload)
    assert first.status_code == 201

    retry = client.post("/bookings", headers=headers, json=payload)
    assert retry.status_code == 200
    assert retry.json() == first.json()

    mismatch = client.post(
        "/bookings",
        headers=headers,
        json={**payload, "attendee_count": 2},
    )
    assert mismatch.status_code == 409

    listed = client.get("/rooms/1/bookings")
    assert listed.status_code == 200
    assert len(listed.json()) == 1


def test_overlapping_409_vs_back_to_back_201(client: TestClient) -> None:
    alice = _auth_headers(client, "alice.morgan@example.com")
    bob = _auth_headers(client, "bob.chen@example.com")

    initial = client.post(
        "/bookings",
        headers=alice,
        json={
            "room_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T10:00:00Z",
            "end_time": "2026-12-10T11:00:00Z",
            "idempotency_key": "slot-base",
        },
    )
    assert initial.status_code == 201

    overlap = client.post(
        "/bookings",
        headers=bob,
        json={
            "room_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T10:30:00Z",
            "end_time": "2026-12-10T11:30:00Z",
            "idempotency_key": "slot-overlap",
        },
    )
    assert overlap.status_code == 409

    after = client.post(
        "/bookings",
        headers=bob,
        json={
            "room_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T11:00:00Z",
            "end_time": "2026-12-10T12:00:00Z",
            "idempotency_key": "slot-after",
        },
    )
    assert after.status_code == 201

    before = client.post(
        "/bookings",
        headers=bob,
        json={
            "room_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T09:00:00Z",
            "end_time": "2026-12-10T10:00:00Z",
            "idempotency_key": "slot-before",
        },
    )
    assert before.status_code == 201


def test_capacity_400_and_missing_entities_404(client: TestClient) -> None:
    headers = _auth_headers(client)

    over_capacity = client.post(
        "/bookings",
        headers=headers,
        json={
            "room_id": 1,
            "attendee_count": 5,
            "start_time": "2026-12-10T13:00:00Z",
            "end_time": "2026-12-10T14:00:00Z",
            "idempotency_key": "over-capacity",
        },
    )
    assert over_capacity.status_code == 400

    missing_room = client.post(
        "/bookings",
        headers=headers,
        json={
            "room_id": 999,
            "attendee_count": 2,
            "start_time": "2026-12-10T13:00:00Z",
            "end_time": "2026-12-10T14:00:00Z",
            "idempotency_key": "missing-room",
        },
    )
    assert missing_room.status_code == 404

    assert client.get("/bookings/999", headers=headers).status_code == 404
    assert client.post("/bookings/999/cancel", headers=headers).status_code == 404
    assert client.get("/rooms/999/bookings").status_code == 404


def test_ownership_enforcement_and_cancellation_frees_slot(
    client: TestClient,
) -> None:
    alice = _auth_headers(client, "alice.morgan@example.com")
    bob = _auth_headers(client, "bob.chen@example.com")

    booked = client.post(
        "/bookings",
        headers=alice,
        json={
            "room_id": 2,
            "attendee_count": 4,
            "start_time": "2026-12-10T10:00:00Z",
            "end_time": "2026-12-10T11:00:00Z",
            "idempotency_key": "cancel-target",
        },
    )
    assert booked.status_code == 201
    booking_id = booked.json()["id"]

    # Bob cannot update or cancel Alice's booking
    assert (
        client.patch(
            f"/bookings/{booking_id}",
            headers=bob,
            json={"attendee_count": 3},
        ).status_code
        == 403
    )
    assert client.post(f"/bookings/{booking_id}/cancel", headers=bob).status_code == 403

    blocked = client.post(
        "/bookings",
        headers=bob,
        json={
            "room_id": 2,
            "attendee_count": 4,
            "start_time": "2026-12-10T10:30:00Z",
            "end_time": "2026-12-10T11:30:00Z",
            "idempotency_key": "rebook-slot",
        },
    )
    assert blocked.status_code == 409

    cancelled = client.post(f"/bookings/{booking_id}/cancel", headers=alice)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"

    cancelled_again = client.post(f"/bookings/{booking_id}/cancel", headers=alice)
    assert cancelled_again.status_code == 200
    assert cancelled_again.json()["status"] == "CANCELLED"

    rebooked = client.post(
        "/bookings",
        headers=bob,
        json={
            "room_id": 2,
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
    alice = _auth_headers(client, "alice.morgan@example.com")
    bob = _auth_headers(client, "bob.chen@example.com")

    first = client.post(
        "/bookings",
        headers=alice,
        json={
            "room_id": 1,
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
        headers=bob,
        json={
            "room_id": 1,
            "attendee_count": 2,
            "start_time": "2026-12-10T11:00:00Z",
            "end_time": "2026-12-10T12:00:00Z",
            "idempotency_key": "upd-2",
        },
    )
    assert second.status_code == 201

    extended = client.patch(
        f"/bookings/{first_id}",
        headers=alice,
        json={"end_time": "2026-12-10T10:30:00Z"},
    )
    assert extended.status_code == 200
    assert datetime.fromisoformat(extended.json()["end_utc"]) == datetime(
        2026, 12, 10, 10, 30, 0, tzinfo=timezone.utc
    )

    conflict = client.patch(
        f"/bookings/{first_id}",
        headers=alice,
        json={"end_time": "2026-12-10T11:30:00Z"},
    )
    assert conflict.status_code == 409

    too_small = client.patch(
        f"/bookings/{first_id}",
        headers=alice,
        json={"room_id": 4, "attendee_count": 3},
    )
    assert too_small.status_code == 400

    invalid_range = client.patch(
        f"/bookings/{first_id}",
        headers=alice,
        json={"start_time": "2026-12-10T11:00:00Z"},
    )
    assert invalid_range.status_code == 400

    assert client.patch(f"/bookings/{first_id}", headers=alice, json={}).status_code == 422

    moved = client.patch(
        f"/bookings/{first_id}",
        headers=alice,
        json={"room_id": 2, "attendee_count": 6},
    )
    assert moved.status_code == 200
    assert moved.json()["room_id"] == 2
    assert moved.json()["attendee_count"] == 6

    assert client.post(f"/bookings/{first_id}/cancel", headers=alice).status_code == 200
    assert (
        client.patch(
            f"/bookings/{first_id}",
            headers=alice,
            json={"attendee_count": 2},
        ).status_code
        == 409
    )


def test_list_rooms_my_bookings_get_booking_and_date_filter(
    client: TestClient,
) -> None:
    alice = _auth_headers(client, "alice.morgan@example.com")
    bob = _auth_headers(client, "bob.chen@example.com")

    rooms = client.get("/rooms")
    assert rooms.status_code == 200
    assert len(rooms.json()) == 8
    assert rooms.json()[0]["location_name"] == "London Central"

    morning = client.post(
        "/bookings",
        headers=alice,
        json={
            "room_id": 3,
            "attendee_count": 2,
            "start_time": "2026-12-10T08:00:00Z",
            "end_time": "2026-12-10T09:00:00Z",
            "idempotency_key": "filter-1",
        },
    ).json()
    afternoon = client.post(
        "/bookings",
        headers=bob,
        json={
            "room_id": 3,
            "attendee_count": 2,
            "start_time": "2026-12-10T14:00:00Z",
            "end_time": "2026-12-10T15:00:00Z",
            "idempotency_key": "filter-2",
        },
    ).json()

    mine = client.get("/bookings/me", headers=alice)
    assert mine.status_code == 200
    assert [b["id"] for b in mine.json()] == [morning["id"]]

    fetched = client.get(f"/bookings/{morning['id']}", headers=alice)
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
    headers = _auth_headers(client)
    payload = {
        "room_id": 1,
        "attendee_count": 2,
        "start_time": "2026-12-10T10:00:00Z",
        "end_time": "2026-12-10T11:00:00Z",
        "idempotency_key": "reset-check-1",
    }
    created = client.post("/bookings", headers=headers, json=payload)
    assert created.status_code == 201
    assert len(client.get("/rooms/1/bookings").json()) == 1

    reset_resp = client.post("/reset")
    assert reset_resp.status_code == 200
    assert reset_resp.json() == {"status": "reset"}
    assert client.get("/rooms/1/bookings").json() == []
    # Previous session token is invalidated after reset
    assert client.get("/auth/me", headers=headers).status_code == 401

    fresh_headers = _auth_headers(client)
    recreated = client.post("/bookings", headers=fresh_headers, json=payload)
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
                attendee_count=2,
                start_time=start,
                end_time=end,
                idempotency_key=f"concurrent-{idx}",
            )
            barrier.wait(timeout=5)
            _, created = create_booking(conn, (idx % 6) + 1, payload)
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
