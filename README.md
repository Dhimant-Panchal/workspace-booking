# Workspace Booking

A full-stack **Room & Resource Booking Application** built with **FastAPI**, **raw `sqlite3`** (no ORM), **Pydantic v2**, **vanilla HTML/CSS/JS**, and **pytest**.

Designed for strict correctness under concurrency and clean security boundaries: salted PBKDF2-SHA256 password hashing, SHA-256 hashed bearer sessions, transactional `BEGIN IMMEDIATE` locking with SQLite WAL mode, half-open UTC interval overlap detection, idempotent retries, and booking updates/cancellations.

---

## Architecture

```text
workspace-booking/
├── schema.sql          # 3NF SQLite DDL (locations, rooms, users, sessions, bookings)
├── requirements.txt    # Runtime and test dependencies
├── pyproject.toml      # Pytest configuration
├── app/
│   ├── auth.py         # PBKDF2-SHA256 password hashing & constant-time verification
│   ├── db.py           # Connection factory (FKs, busy_timeout, WAL) & seeding/reset
│   ├── schemas.py      # Pydantic v2 request/response models & timezone validation
│   ├── service.py      # Transactional auth & booking logic + domain exceptions
│   └── main.py         # FastAPI app factory, static UI serving, auth DI & routes
├── static/
│   ├── index.html      # Interactive scheduling dashboard & auth/edit modals
│   ├── styles.css      # Responsive workspace UI styling
│   └── app.js          # Frontend client interacting with REST & auth endpoints
└── tests/
    └── test_api.py     # Auth, API, schema constraint, and concurrency test suite
```

### Key Design Guarantees

- **Hashed Credentials & Ownership Enforcement**: Passwords are never stored in plaintext—`app/auth.py` salts and hashes passwords with `PBKDF2-HMAC-SHA256` (100,000 iterations) and verifies with `hmac.compare_digest`. Session tokens are generated with `secrets.token_urlsafe(32)` and stored hashed (`SHA-256`) in `sessions`. Booking creation derives `user_id` from the authenticated session, and updates/cancellations enforce ownership (`403 Forbidden`).
- **3NF Relational Schema**: Normalized `locations`, `rooms`, `users`, `sessions`, and `bookings` tables with foreign keys (`PRAGMA foreign_keys = ON`) and `CHECK` constraints (`capacity > 0`, `attendee_count > 0`, valid UTC ISO-8601 timestamps verified via `unixepoch(..., 'subsec')`, valid `status`).
- **Concurrency-Safe Writes**: Booking creation, updates, cancellation, auth session writes, and resets run inside explicit `BEGIN IMMEDIATE` transactions with `WAL` journaling and `busy_timeout = 5000`.
- **Half-Open Interval Overlap Check**: Uses `[start_utc, end_utc)` semantics (`start_utc < requested_end AND end_utc > requested_start`) backed by `idx_bookings_room_status_time (room_id, status, start_utc, end_utc)`. Back-to-back bookings are permitted; overlapping ones return `409 Conflict`. Updates exclude the booking's own `id` (`AND id != ?`).
- **UTC Normalisation & Idempotency**: Inputs require timezone-aware ISO-8601 datetimes normalised to canonical fixed-width UTC (`%Y-%m-%dT%H:%M:%S.%fZ`). Repeated `POST /bookings` requests with the same `idempotency_key` and payload return `200 OK`; mismatched payloads return `409 Conflict`.

### Database Schema (3NF ERD)

```mermaid
erDiagram
    LOCATIONS ||--o{ ROOMS : "has (ON DELETE RESTRICT)"
    ROOMS ||--o{ BOOKINGS : "hosts (ON DELETE RESTRICT)"
    USERS ||--o{ BOOKINGS : "makes (ON DELETE RESTRICT)"
    USERS ||--o{ SESSIONS : "owns (ON DELETE CASCADE)"

    LOCATIONS {
        INTEGER id PK
        TEXT name UK "NOT NULL"
        TEXT timezone "NOT NULL"
    }

    ROOMS {
        INTEGER id PK
        INTEGER location_id FK "NOT NULL, UNIQUE(location_id, name)"
        TEXT name "NOT NULL, UNIQUE(location_id, name)"
        INTEGER capacity "NOT NULL, CHECK (capacity > 0)"
    }

    USERS {
        INTEGER id PK
        TEXT email UK "NOT NULL"
        TEXT full_name "NOT NULL"
        TEXT password_hash "NOT NULL (pbkdf2_sha256)"
    }

    SESSIONS {
        TEXT token_hash PK "SHA-256 of bearer token"
        INTEGER user_id FK "NOT NULL, INDEX idx_sessions_user_id"
        TEXT created_at "NOT NULL, UTC ISO-8601"
        TEXT expires_at "NOT NULL, UTC ISO-8601"
    }

    BOOKINGS {
        INTEGER id PK
        INTEGER room_id FK "NOT NULL"
        INTEGER user_id FK "NOT NULL"
        TEXT idempotency_key UK "NOT NULL, CHECK non-blank"
        INTEGER attendee_count "NOT NULL, CHECK (attendee_count > 0)"
        TEXT start_utc "NOT NULL, UTC *Z"
        TEXT end_utc "NOT NULL, UTC *Z, CHECK end > start"
        TEXT status "NOT NULL, CONFIRMED or CANCELLED"
        TEXT created_at "NOT NULL, UTC ISO-8601"
    }
```

---

## Quick Start

### Requirements

- Python 3.11+
- Install dependencies:

```bash
python -m pip install -r requirements.txt
```

### Run Locally

```bash
uvicorn app.main:create_app --factory --reload
```

- **Web App**: `http://127.0.0.1:8000/`
- **Interactive API Docs**: `http://127.0.0.1:8000/docs`

On startup, the lifespan hook initializes `bookings.db` from `schema.sql` (enabling WAL mode) and seeds the following records (all seeded users share demo password `password123`, stored salted & PBKDF2-hashed):

#### Locations

| ID | Name | Timezone |
| :--- | :--- | :--- |
| `1` | London Central | `Europe/London` |
| `2` | Manchester Deansgate | `Europe/London` |
| `3` | New York Midtown | `America/New_York` |

#### Rooms

| ID | Location ID | Name | Capacity |
| :--- | :--- | :--- | :--- |
| `1` | `1` | Focus Pod A | `4` |
| `2` | `1` | Boardroom B | `10` |
| `3` | `1` | Thames Meeting Room | `6` |
| `4` | `1` | Quiet Booth 1 | `2` |
| `5` | `2` | Canal View Room | `8` |
| `6` | `2` | Workshop Studio | `12` |
| `7` | `3` | Bryant Park Suite | `8` |
| `8` | `3` | Lexington Huddle | `4` |

#### Users

| ID | Full Name | Email | Demo Password |
| :--- | :--- | :--- | :--- |
| `1` | Alice Morgan | `alice.morgan@example.com` | `password123` |
| `2` | Bob Chen | `bob.chen@example.com` | `password123` |
| `3` | Claire Patel | `claire.patel@example.com` | `password123` |
| `4` | David Kim | `david.kim@example.com` | `password123` |
| `5` | Elena Rossi | `elena.rossi@example.com` | `password123` |
| `6` | Marcus Wright | `marcus.wright@example.com` | `password123` |

### Run Tests

```bash
python -m pytest -v
```

---

## API Reference

| Method | Endpoint | Auth | Description | Status Codes |
| :--- | :--- | :--- | :--- | :--- |
| `GET` | `/` | No | Serve interactive Workspace Booking web UI | `200` |
| `POST` | `/auth/register` | No | Register user (salted PBKDF2 hash) & issue token | `201`, `409`, `422` |
| `POST` | `/auth/login` | No | Verify password hash & issue bearer token | `200`, `401`, `422` |
| `POST` | `/auth/logout` | Bearer | Revoke active session token | `200`, `401` |
| `GET` | `/auth/me` | Bearer | Return currently authenticated user | `200`, `401` |
| `GET` | `/rooms` | No | List all rooms with location details | `200` |
| `GET` | `/rooms/{room_id}/bookings` | No | List room bookings (`include_cancelled`, `start_from`, `end_to`) | `200`, `400`, `404`, `422` |
| `GET` | `/bookings/me` | Bearer | List bookings owned by the authenticated user | `200`, `401` |
| `POST` | `/bookings` | Bearer | Create a booking (or replay idempotently) | `201`, `200`, `400`, `401`, `404`, `409`, `422` |
| `GET` | `/bookings/{booking_id}` | Bearer | Retrieve a single booking by ID | `200`, `401`, `404` |
| `PATCH` | `/bookings/{booking_id}` | Bearer | Update owned booking (room, attendees, or times) | `200`, `400`, `401`, `403`, `404`, `409`, `422` |
| `POST` | `/bookings/{booking_id}/cancel` | Bearer | Soft-cancel owned booking (`CANCELLED`) | `200`, `401`, `403`, `404` |
| `POST` | `/reset` | No | Reset database to initial seeded state (`ALLOW_RESET=true`) | `200`, `404` |
