from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from app.auth import (
    generate_session_token,
    hash_password,
    hash_session_token,
    verify_password,
)
from app.schemas import (
    AuthResponse,
    BookingCreate,
    BookingResponse,
    BookingUpdate,
    RoomResponse,
    UserLogin,
    UserRegister,
    UserResponse,
)

SESSION_TTL_HOURS = 24

_BOOKING_SELECT = """
    SELECT
        b.*,
        u.full_name AS user_name,
        r.name AS room_name
    FROM bookings b
    JOIN users u ON u.id = b.user_id
    JOIN rooms r ON r.id = b.room_id
"""


class BookingError(Exception):
    pass


class BadRequestError(BookingError):
    pass


class UnauthorizedError(BookingError):
    pass


class ForbiddenError(BookingError):
    pass


class NotFoundError(BookingError):
    pass


class ConflictError(BookingError):
    pass


def _to_utc_iso(dt: datetime) -> str:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise BadRequestError("datetime must be timezone-aware")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _row_to_booking(row: sqlite3.Row) -> BookingResponse:
    return BookingResponse(
        id=row["id"],
        room_id=row["room_id"],
        user_id=row["user_id"],
        user_name=row["user_name"],
        room_name=row["room_name"],
        idempotency_key=row["idempotency_key"],
        attendee_count=row["attendee_count"],
        start_utc=datetime.fromisoformat(row["start_utc"]),
        end_utc=datetime.fromisoformat(row["end_utc"]),
        status=row["status"],
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def _fetch_booking_row(conn: sqlite3.Connection, booking_id: int) -> sqlite3.Row | None:
    return conn.execute(
        f"{_BOOKING_SELECT} WHERE b.id = ?",
        (booking_id,),
    ).fetchone()


def _create_session(conn: sqlite3.Connection, user_id: int) -> str:
    raw_token = generate_session_token()
    token_hash = hash_session_token(raw_token)
    expires_at = _to_utc_iso(
        datetime.now(timezone.utc) + timedelta(hours=SESSION_TTL_HOURS)
    )
    conn.execute(
        "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
        (token_hash, user_id, expires_at),
    )
    return raw_token


def register_user(conn: sqlite3.Connection, payload: UserRegister) -> AuthResponse:
    password_hash = hash_password(payload.password)

    conn.execute("BEGIN IMMEDIATE;")
    try:
        existing = conn.execute(
            "SELECT id FROM users WHERE email = ?",
            (payload.email,),
        ).fetchone()
        if existing is not None:
            raise ConflictError("An account with this email already exists")

        cursor = conn.execute(
            "INSERT INTO users (email, full_name, password_hash) VALUES (?, ?, ?)",
            (payload.email, payload.full_name, password_hash),
        )
        user_id = int(cursor.lastrowid)
        token = _create_session(conn, user_id)
        conn.execute("COMMIT;")
        return AuthResponse(
            token=token,
            user=UserResponse(
                id=user_id,
                email=payload.email,
                full_name=payload.full_name,
            ),
        )
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise


def login_user(conn: sqlite3.Connection, payload: UserLogin) -> AuthResponse:
    row = conn.execute(
        "SELECT id, email, full_name, password_hash FROM users WHERE email = ?",
        (payload.email,),
    ).fetchone()
    if row is None or not verify_password(payload.password, row["password_hash"]):
        raise UnauthorizedError("Invalid email or password")

    conn.execute("BEGIN IMMEDIATE;")
    try:
        token = _create_session(conn, row["id"])
        conn.execute("COMMIT;")
        return AuthResponse(
            token=token,
            user=UserResponse(
                id=row["id"],
                email=row["email"],
                full_name=row["full_name"],
            ),
        )
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise


def get_user_by_token(conn: sqlite3.Connection, token: str) -> UserResponse:
    now_utc = _to_utc_iso(datetime.now(timezone.utc))
    token_hash = hash_session_token(token)
    row = conn.execute(
        """
        SELECT u.id, u.email, u.full_name
        FROM sessions s
        JOIN users u ON u.id = s.user_id
        WHERE s.token_hash = ?
          AND s.expires_at > ?
        """,
        (token_hash, now_utc),
    ).fetchone()
    if row is None:
        raise UnauthorizedError("Invalid or expired session token")
    return UserResponse(
        id=row["id"],
        email=row["email"],
        full_name=row["full_name"],
    )


def logout_user(conn: sqlite3.Connection, token: str) -> None:
    token_hash = hash_session_token(token)
    conn.execute("BEGIN IMMEDIATE;")
    try:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
        conn.execute("COMMIT;")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise


def _check_room_and_capacity(
    conn: sqlite3.Connection,
    room_id: int,
    attendee_count: int,
) -> None:
    room = conn.execute(
        "SELECT id, capacity FROM rooms WHERE id = ?",
        (room_id,),
    ).fetchone()
    if room is None:
        raise NotFoundError(f"Room {room_id} not found")

    if attendee_count > room["capacity"]:
        raise BadRequestError(
            f"Attendee count {attendee_count} exceeds room capacity {room['capacity']}"
        )


def _ensure_no_overlap(
    conn: sqlite3.Connection,
    room_id: int,
    start_utc: str,
    end_utc: str,
    exclude_booking_id: int | None = None,
) -> None:
    query = """
        SELECT id FROM bookings
        WHERE room_id = ?
          AND status = 'CONFIRMED'
          AND start_utc < ?
          AND end_utc > ?
    """
    params: list[int | str] = [room_id, end_utc, start_utc]
    if exclude_booking_id is not None:
        query += " AND id != ?"
        params.append(exclude_booking_id)
    query += " LIMIT 1"

    overlap = conn.execute(query, params).fetchone()
    if overlap is not None:
        raise ConflictError("Room is already booked for the requested time slot")


def create_booking(
    conn: sqlite3.Connection,
    user_id: int,
    payload: BookingCreate,
) -> tuple[BookingResponse, bool]:
    start_utc = _to_utc_iso(payload.start_time)
    end_utc = _to_utc_iso(payload.end_time)

    conn.execute("BEGIN IMMEDIATE;")
    try:
        existing = conn.execute(
            f"{_BOOKING_SELECT} WHERE b.idempotency_key = ?",
            (payload.idempotency_key,),
        ).fetchone()
        if existing is not None:
            same_request = (
                existing["room_id"] == payload.room_id
                and existing["user_id"] == user_id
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

        _check_room_and_capacity(conn, payload.room_id, payload.attendee_count)

        user = conn.execute(
            "SELECT id FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if user is None:
            raise NotFoundError(f"User {user_id} not found")

        _ensure_no_overlap(conn, payload.room_id, start_utc, end_utc)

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
                user_id,
                payload.idempotency_key,
                payload.attendee_count,
                start_utc,
                end_utc,
            ),
        )
        created = _fetch_booking_row(conn, int(cursor.lastrowid))
        assert created is not None
        conn.execute("COMMIT;")
        return _row_to_booking(created), True
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise


def get_booking(conn: sqlite3.Connection, booking_id: int) -> BookingResponse:
    row = _fetch_booking_row(conn, booking_id)
    if row is None:
        raise NotFoundError(f"Booking {booking_id} not found")
    return _row_to_booking(row)


def update_booking(
    conn: sqlite3.Connection,
    booking_id: int,
    user_id: int,
    payload: BookingUpdate,
) -> BookingResponse:
    conn.execute("BEGIN IMMEDIATE;")
    try:
        existing = conn.execute(
            "SELECT * FROM bookings WHERE id = ?",
            (booking_id,),
        ).fetchone()
        if existing is None:
            raise NotFoundError(f"Booking {booking_id} not found")

        if existing["user_id"] != user_id:
            raise ForbiddenError("You can only modify your own bookings")

        if existing["status"] == "CANCELLED":
            raise ConflictError("Cannot update a cancelled booking")

        target_room_id = (
            payload.room_id if payload.room_id is not None else existing["room_id"]
        )
        target_attendee_count = (
            payload.attendee_count
            if payload.attendee_count is not None
            else existing["attendee_count"]
        )
        target_start_utc = (
            _to_utc_iso(payload.start_time)
            if payload.start_time is not None
            else existing["start_utc"]
        )
        target_end_utc = (
            _to_utc_iso(payload.end_time)
            if payload.end_time is not None
            else existing["end_utc"]
        )

        if target_end_utc <= target_start_utc:
            raise BadRequestError("end_time must be after start_time")

        _check_room_and_capacity(conn, target_room_id, target_attendee_count)
        _ensure_no_overlap(
            conn,
            target_room_id,
            target_start_utc,
            target_end_utc,
            exclude_booking_id=booking_id,
        )

        conn.execute(
            """
            UPDATE bookings
            SET room_id = ?, attendee_count = ?, start_utc = ?, end_utc = ?
            WHERE id = ?
            """,
            (
                target_room_id,
                target_attendee_count,
                target_start_utc,
                target_end_utc,
                booking_id,
            ),
        )
        updated = _fetch_booking_row(conn, booking_id)
        assert updated is not None
        conn.execute("COMMIT;")
        return _row_to_booking(updated)
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise


def cancel_booking(
    conn: sqlite3.Connection,
    booking_id: int,
    user_id: int,
) -> BookingResponse:
    conn.execute("BEGIN IMMEDIATE;")
    try:
        row = _fetch_booking_row(conn, booking_id)
        if row is None:
            raise NotFoundError(f"Booking {booking_id} not found")

        if row["user_id"] != user_id:
            raise ForbiddenError("You can only cancel your own bookings")

        if row["status"] != "CANCELLED":
            conn.execute(
                "UPDATE bookings SET status = 'CANCELLED' WHERE id = ?",
                (booking_id,),
            )
            row = _fetch_booking_row(conn, booking_id)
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
    start_from: datetime | None = None,
    end_to: datetime | None = None,
) -> list[BookingResponse]:
    room = conn.execute(
        "SELECT id FROM rooms WHERE id = ?",
        (room_id,),
    ).fetchone()
    if room is None:
        raise NotFoundError(f"Room {room_id} not found")

    start_from_utc = _to_utc_iso(start_from) if start_from is not None else None
    end_to_utc = _to_utc_iso(end_to) if end_to is not None else None
    if (
        start_from_utc is not None
        and end_to_utc is not None
        and end_to_utc <= start_from_utc
    ):
        raise BadRequestError("end_to must be after start_from")

    clauses = ["b.room_id = ?"]
    params: list[int | str] = [room_id]

    if not include_cancelled:
        clauses.append("b.status = 'CONFIRMED'")
    if start_from_utc is not None:
        clauses.append("b.end_utc > ?")
        params.append(start_from_utc)
    if end_to_utc is not None:
        clauses.append("b.start_utc < ?")
        params.append(end_to_utc)

    query = (
        f"{_BOOKING_SELECT} WHERE {' AND '.join(clauses)} "
        "ORDER BY b.start_utc ASC, b.id ASC"
    )
    rows = conn.execute(query, params).fetchall()
    return [_row_to_booking(row) for row in rows]


def list_user_bookings(
    conn: sqlite3.Connection,
    user_id: int,
    include_cancelled: bool = False,
) -> list[BookingResponse]:
    clauses = ["b.user_id = ?"]
    if not include_cancelled:
        clauses.append("b.status = 'CONFIRMED'")
    query = (
        f"{_BOOKING_SELECT} WHERE {' AND '.join(clauses)} "
        "ORDER BY b.start_utc ASC, b.id ASC"
    )
    rows = conn.execute(query, (user_id,)).fetchall()
    return [_row_to_booking(row) for row in rows]


def list_rooms(conn: sqlite3.Connection) -> list[RoomResponse]:
    rows = conn.execute(
        """
        SELECT
            r.id,
            r.location_id,
            l.name AS location_name,
            l.timezone AS location_timezone,
            r.name,
            r.capacity
        FROM rooms r
        JOIN locations l ON l.id = r.location_id
        ORDER BY r.id ASC
        """
    ).fetchall()
    return [
        RoomResponse(
            id=row["id"],
            location_id=row["location_id"],
            location_name=row["location_name"],
            location_timezone=row["location_timezone"],
            name=row["name"],
            capacity=row["capacity"],
        )
        for row in rows
    ]
