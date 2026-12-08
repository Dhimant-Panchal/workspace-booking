from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(tmp_path / "test.db")
    with TestClient(app) as test_client:
        yield test_client


def test_utc_normalisation(client: TestClient) -> None:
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


def test_idempotent_retry_returns_200_without_duplicating(client: TestClient) -> None:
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


def test_capacity_400_rejection(client: TestClient) -> None:
    resp = client.post(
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
    assert resp.status_code == 400


def test_cancellation_frees_slot(client: TestClient) -> None:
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


def test_reset_restores_initial_state(client: TestClient) -> None:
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
