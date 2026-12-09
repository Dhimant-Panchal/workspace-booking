from __future__ import annotations

import os
import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime

from app.db import get_connection, init_db, reset_db
from app.schemas import (
    AuthResponse,
    BookingCreate,
    BookingResponse,
    BookingUpdate,
    ResetResponse,
    RoomResponse,
    UserLogin,
    UserRegister,
    UserResponse,
)
from app.service import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    cancel_booking,
    create_booking,
    get_booking,
    get_user_by_token,
    list_room_bookings,
    list_rooms,
    list_user_bookings,
    login_user,
    logout_user,
    register_user,
    update_booking,
)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
bearer_scheme = HTTPBearer(auto_error=False)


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

    app = FastAPI(title="Workspace Booking", lifespan=lifespan)

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    def get_db() -> Iterator[sqlite3.Connection]:
        conn = get_connection(resolved_db_path)
        try:
            yield conn
        finally:
            conn.close()

    def get_bearer_token(
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    ) -> str:
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise UnauthorizedError("Authentication required")
        return credentials.credentials

    def get_current_user(
        token: str = Depends(get_bearer_token),
        conn: sqlite3.Connection = Depends(get_db),
    ) -> UserResponse:
        return get_user_by_token(conn, token)

    @app.exception_handler(BadRequestError)
    async def handle_bad_request(
        _request: Request, exc: BadRequestError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc)}
        )

    @app.exception_handler(UnauthorizedError)
    async def handle_unauthorized(
        _request: Request, exc: UnauthorizedError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": str(exc)},
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.exception_handler(ForbiddenError)
    async def handle_forbidden(_request: Request, exc: ForbiddenError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN, content={"detail": str(exc)}
        )

    @app.exception_handler(NotFoundError)
    async def handle_not_found(_request: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)}
        )

    @app.exception_handler(ConflictError)
    async def handle_conflict(_request: Request, exc: ConflictError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)}
        )

    @app.get("/", include_in_schema=False)
    def serve_frontend() -> FileResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise NotFoundError("Frontend assets not found")
        return FileResponse(index_path)

    @app.get("/config", status_code=status.HTTP_200_OK)
    def get_config() -> dict[str, bool]:
        return {"reset_enabled": reset_enabled}

    @app.post(
        "/auth/register",
        response_model=AuthResponse,
        status_code=status.HTTP_201_CREATED,
    )
    def post_register(
        payload: UserRegister,
        conn: sqlite3.Connection = Depends(get_db),
    ) -> AuthResponse:
        return register_user(conn, payload)

    @app.post(
        "/auth/login",
        response_model=AuthResponse,
        status_code=status.HTTP_200_OK,
    )
    def post_login(
        payload: UserLogin,
        conn: sqlite3.Connection = Depends(get_db),
    ) -> AuthResponse:
        return login_user(conn, payload)

    @app.post("/auth/logout", status_code=status.HTTP_200_OK)
    def post_logout(
        token: str = Depends(get_bearer_token),
        conn: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, str]:
        logout_user(conn, token)
        return {"status": "logged_out"}

    @app.get(
        "/auth/me",
        response_model=UserResponse,
        status_code=status.HTTP_200_OK,
    )
    def get_me(current_user: UserResponse = Depends(get_current_user)) -> UserResponse:
        return current_user

    @app.get(
        "/rooms",
        response_model=list[RoomResponse],
        status_code=status.HTTP_200_OK,
    )
    def get_rooms(conn: sqlite3.Connection = Depends(get_db)) -> list[RoomResponse]:
        return list_rooms(conn)

    @app.get(
        "/bookings/me",
        response_model=list[BookingResponse],
        status_code=status.HTTP_200_OK,
    )
    def get_my_bookings(
        include_cancelled: bool = False,
        current_user: UserResponse = Depends(get_current_user),
        conn: sqlite3.Connection = Depends(get_db),
    ) -> list[BookingResponse]:
        return list_user_bookings(
            conn, current_user.id, include_cancelled=include_cancelled
        )

    @app.post(
        "/bookings",
        response_model=BookingResponse,
        status_code=status.HTTP_201_CREATED,
    )
    def post_booking(
        payload: BookingCreate,
        response: Response,
        current_user: UserResponse = Depends(get_current_user),
        conn: sqlite3.Connection = Depends(get_db),
    ) -> BookingResponse:
        booking, created = create_booking(conn, current_user.id, payload)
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
        _current_user: UserResponse = Depends(get_current_user),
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
        current_user: UserResponse = Depends(get_current_user),
        conn: sqlite3.Connection = Depends(get_db),
    ) -> BookingResponse:
        return update_booking(conn, booking_id, current_user.id, payload)

    @app.post(
        "/bookings/{booking_id}/cancel",
        response_model=BookingResponse,
        status_code=status.HTTP_200_OK,
    )
    def post_cancel_booking(
        booking_id: int,
        current_user: UserResponse = Depends(get_current_user),
        conn: sqlite3.Connection = Depends(get_db),
    ) -> BookingResponse:
        return cancel_booking(conn, booking_id, current_user.id)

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
