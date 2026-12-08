from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.responses import JSONResponse

from app.db import get_connection, init_db, reset_db
from app.schemas import BookingCreate, BookingResponse, ResetResponse
from app.service import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    cancel_booking,
    create_booking,
    list_room_bookings,
)


def create_app(db_path: Path | str = Path("bookings.db")) -> FastAPI:
    resolved_db_path = Path(db_path)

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
        conn: sqlite3.Connection = Depends(get_db),
    ) -> list[BookingResponse]:
        return list_room_bookings(conn, room_id, include_cancelled=include_cancelled)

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
