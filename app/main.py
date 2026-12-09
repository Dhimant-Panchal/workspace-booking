from __future__ import annotations

import os
import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime

from app.db import get_connection, init_db, reset_db
from app.schemas import (
    BookingCreate,
    BookingResponse,
    BookingUpdate,
    ResetResponse,
    RoomResponse,
    UserResponse,
)
from app.service import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    cancel_booking,
    create_booking,
    get_booking,
    list_room_bookings,
    list_rooms,
    list_users,
    update_booking,
)


def create_app(
    db_path: Path | str = Path("bookings.db"),
    enable_reset: bool | None = None,
) -> FastAPI:
    resolved_db_path = Path(db_path)
    reset_enabled = (
        enable_reset
        if enable_reset is not None
        else os.getenv("ALLOW_RESET", "true").lower() == "true"
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        init_db(resolved_db_path)
        yield

    app = FastAPI(title="Workspace Booking API", lifespan=lifespan)

    def get_db() -> Iterator[sqlite3.Connection]:
        conn = get_connection(resolved_db_path)
        try:
            yield conn
        finally:
            conn.close()

    @app.exception_handler(BadRequestError)
    async def handle_bad_request(_request: Request, exc: BadRequestError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc)})

    @app.exception_handler(NotFoundError)
    async def handle_not_found(_request: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(ConflictError)
    async def handle_conflict(_request: Request, exc: ConflictError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})

    @app.get(
        "/rooms",
        response_model=list[RoomResponse],
        status_code=status.HTTP_200_OK,
    )
    def get_rooms(conn: sqlite3.Connection = Depends(get_db)) -> list[RoomResponse]:
        return list_rooms(conn)

    @app.get(
        "/users",
        response_model=list[UserResponse],
        status_code=status.HTTP_200_OK,
    )
    def get_users(conn: sqlite3.Connection = Depends(get_db)) -> list[UserResponse]:
        return list_users(conn)

    @app.post(
        "/bookings",
        response_model=BookingResponse,
        status_code=status.HTTP_201_CREATED,
    )
    def post_booking(
        payload: BookingCreate,
        response: Response,
        conn: sqlite3.Connection = Depends(get_db),
    ) -> BookingResponse:
        booking, created = create_booking(conn, payload)
        response.status_code = (
            status.HTTP_201_CREATED if created else status.HTTP_200_OK
        )
        return booking

    @app.get(
        "/bookings/{booking_id}",
        response_model=BookingResponse,
        status_code=status.HTTP_200_OK,
    )
    def get_booking_by_id(
        booking_id: int,
        conn: sqlite3.Connection = Depends(get_db),
    ) -> BookingResponse:
        return get_booking(conn, booking_id)

    @app.patch(
        "/bookings/{booking_id}",
        response_model=BookingResponse,
        status_code=status.HTTP_200_OK,
    )
    def patch_booking(
        booking_id: int,
        payload: BookingUpdate,
        conn: sqlite3.Connection = Depends(get_db),
    ) -> BookingResponse:
        return update_booking(conn, booking_id, payload)

    @app.post(
        "/bookings/{booking_id}/cancel",
        response_model=BookingResponse,
        status_code=status.HTTP_200_OK,
    )
    def post_cancel_booking(
        booking_id: int,
        conn: sqlite3.Connection = Depends(get_db),
    ) -> BookingResponse:
        return cancel_booking(conn, booking_id)

    @app.get(
        "/rooms/{room_id}/bookings",
        response_model=list[BookingResponse],
        status_code=status.HTTP_200_OK,
    )
    def get_room_bookings(
        room_id: int,
        include_cancelled: bool = False,
        start_from: AwareDatetime | None = None,
        end_to: AwareDatetime | None = None,
        conn: sqlite3.Connection = Depends(get_db),
    ) -> list[BookingResponse]:
        return list_room_bookings(
            conn,
            room_id,
            include_cancelled=include_cancelled,
            start_from=start_from,
            end_to=end_to,
        )

    if reset_enabled:

        @app.post(
            "/reset",
            response_model=ResetResponse,
            status_code=status.HTTP_200_OK,
        )
        def post_reset(
            conn: sqlite3.Connection = Depends(get_db),
        ) -> ResetResponse:
            reset_db(conn)
            return ResetResponse(status="reset")

    return app
