from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from app.schemas import BookingCreate, BookingResponse


class BookingError(Exception):
    pass


class BadRequestError(BookingError):
    pass


class NotFoundError(BookingError):
    pass


class ConflictError(BookingError):
    pass


def _to_utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _row_to_booking(row: sqlite3.Row) -> BookingResponse:
    return BookingResponse(
        id=row["id"],
        room_id=row["room_id"],
        user_id=row["user_id"],
        idempotency_key=row["idempotency_key"],
        attendee_count=row["attendee_count"],
        start_utc=datetime.fromisoformat(row["start_utc"]),
        end_utc=datetime.fromisoformat(row["end_utc"]),
        status=row["status"],
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def create_booking(
    conn: sqlite3.Connection,
    payload: BookingCreate,
) -> tuple[BookingResponse, bool]:
    start_utc = _to_utc_iso(payload.start_time)
    end_utc = _to_utc_iso(payload.end_time)

    conn.execute("BEGIN IMMEDIATE;")
    try:
        existing = conn.execute(
            "SELECT * FROM bookings WHERE idempotency_key = ?",
            (payload.idempotency_key,),
        ).fetchone()
        if existing is not None:
            same_request = (
                existing["room_id"] == payload.room_id
                and existing["user_id"] == payload.user_id
                and existing["attendee_count"] == payload.attendee_count
                and existing["start_utc"] == start_utc
                and existing["end_utc"] == end_utc
            )
            if not same_request:
                raise ConflictError(
                    "Idempotency key already used with different booking parameters"
                )
            conn.execute("COMMIT;")
            return _row_to_booking(existing), False

        room = conn.execute(
            "SELECT id, capacity FROM rooms WHERE id = ?",
            (payload.room_id,),
        ).fetchone()
        if room is None:
            raise NotFoundError(f"Room {payload.room_id} not found")

        if payload.attendee_count > room["capacity"]:
            raise BadRequestError(
                f"Attendee count {payload.attendee_count} exceeds room capacity {room['capacity']}"
            )

        user = conn.execute(
            "SELECT id FROM users WHERE id = ?",
            (payload.user_id,),
        ).fetchone()
        if user is None:
            raise NotFoundError(f"User {payload.user_id} not found")

        overlap = conn.execute(
            """
            SELECT id FROM bookings
            WHERE room_id = ?
              AND status = 'CONFIRMED'
              AND start_utc < ?
              AND end_utc > ?
            LIMIT 1
            """,
            (payload.room_id, end_utc, start_utc),
        ).fetchone()
        if overlap is not None:
            raise ConflictError("Room is already booked for the requested time slot")

        cursor = conn.execute(
            """
            INSERT INTO bookings (
                room_id,
                user_id,
                idempotency_key,
                attendee_count,
                start_utc,
                end_utc,
                status
            ) VALUES (?, ?, ?, ?, ?, ?, 'CONFIRMED')
            """,
            (
                payload.room_id,
                payload.user_id,
                payload.idempotency_key,
                payload.attendee_count,
                start_utc,
                end_utc,
            ),
        )
        created = conn.execute(
            "SELECT * FROM bookings WHERE id = ?",
            (cursor.lastrowid,),
        ).fetchone()
        assert created is not None
        conn.execute("COMMIT;")
        return _row_to_booking(created), True
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise


def cancel_booking(conn: sqlite3.Connection, booking_id: int) -> BookingResponse:
    conn.execute("BEGIN IMMEDIATE;")
    try:
        row = conn.execute(
            "SELECT * FROM bookings WHERE id = ?",
            (booking_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Booking {booking_id} not found")

        if row["status"] != "CANCELLED":
            conn.execute(
                "UPDATE bookings SET status = 'CANCELLED' WHERE id = ?",
                (booking_id,),
            )
            row = conn.execute(
                "SELECT * FROM bookings WHERE id = ?",
                (booking_id,),
            ).fetchone()
            assert row is not None

        conn.execute("COMMIT;")
        return _row_to_booking(row)
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise


def list_room_bookings(
    conn: sqlite3.Connection,
    room_id: int,
    include_cancelled: bool = False,
) -> list[BookingResponse]:
    room = conn.execute(
        "SELECT id FROM rooms WHERE id = ?",
        (room_id,),
    ).fetchone()
    if room is None:
        raise NotFoundError(f"Room {room_id} not found")

    if include_cancelled:
        rows = conn.execute(
            "SELECT * FROM bookings WHERE room_id = ? ORDER BY start_utc ASC, id ASC",
            (room_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM bookings
            WHERE room_id = ? AND status = 'CONFIRMED'
            ORDER BY start_utc ASC, id ASC
            """,
            (room_id,),
        ).fetchall()
    return [_row_to_booking(row) for row in rows]
