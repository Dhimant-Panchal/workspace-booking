# Workspace Booking API

A minimal, self-contained **Room & Resource Booking API** built with **FastAPI**, **raw `sqlite3`** (no ORM), **Pydantic v2**, and **pytest**.

Designed for strict correctness under concurrency: transactional `BEGIN IMMEDIATE` locking, half-open UTC interval overlap detection, idempotent retries, and clean separation between HTTP transport and domain logic.

---

## Architecture

```text
workspace-booking-api/
├── schema.sql          # 3NF SQLite DDL, constraints, and composite availability index
├── app/
│   ├── db.py           # Connection factory (FKs + busy timeout) & idempotent seeding
│   ├── schemas.py      # Pydantic v2 request/response models & timezone validation
│   ├── service.py      # Transactional booking logic & domain exceptions
│   └── main.py         # FastAPI app factory, lifespan init, error handlers & routes
└── tests/
    └── test_api.py     # End-to-end API test suite using tmp_path
```

### Key Design Guarantees

- **3NF Relational Schema**: Normalized `locations`, `rooms`, `users`, and `bookings` tables with foreign keys (`PRAGMA foreign_keys = ON`) and `CHECK` constraints (`capacity > 0`, `attendee_count > 0`, `end_utc > start_utc`, valid `status`).
- **Concurrency-Safe Writes**: Booking creation and cancellation execute inside explicit `BEGIN IMMEDIATE` transactions with `busy_timeout = 5000`.
- **Half-Open Interval Overlap Check**: Uses `[start_utc, end_utc)` semantics (`start_utc < requested_end AND end_utc > requested_start`) backed by `idx_bookings_room_status_time (room_id, status, start_utc, end_utc)`. Back-to-back bookings (e.g. `10:00–11:00` and `11:00–12:00`) are permitted; overlapping ones return `409 Conflict`.
- **UTC Normalisation**: Inputs require timezone-aware ISO-8601 datetimes and are normalised to canonical UTC timestamps.
- **Idempotency**: Repeated `POST /bookings` requests with the same `idempotency_key` and payload return `200 OK` with the existing booking instead of duplicating; mismatched payloads with an existing key return `409 Conflict`.
- **Soft-Delete Cancellations**: Cancelling marks `status = 'CANCELLED'`, preserving audit history while immediately freeing the room slot.

---

## Quick Start

### Requirements

- Python 3.11+
- `fastapi`, `pydantic>=2`, `uvicorn`, `pytest`, `httpx<0.28` (for `TestClient` with Starlette 0.27)

### Run Locally

```bash
uvicorn app.main:create_app --factory --reload
```

On startup, the lifespan hook initializes `bookings.db` from `schema.sql` and seeds the following records:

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

| ID | Full Name | Email |
| :--- | :--- | :--- |
| `1` | Alice Morgan | `alice.morgan@example.com` |
| `2` | Bob Chen | `bob.chen@example.com` |
| `3` | Claire Patel | `claire.patel@example.com` |
| `4` | David Kim | `david.kim@example.com` |
| `5` | Elena Rossi | `elena.rossi@example.com` |
| `6` | Marcus Wright | `marcus.wright@example.com` |

### Run Tests

```bash
python -m pytest -v
```

---

## API Reference

| Method | Endpoint | Description | Status Codes |
| :--- | :--- | :--- | :--- |
| `POST` | `/bookings` | Create a booking (or replay idempotently) | `201`, `200`, `400`, `404`, `409`, `422` |
| `POST` | `/bookings/{booking_id}/cancel` | Soft-cancel a booking (`CANCELLED`) | `200`, `404` |
| `GET` | `/rooms/{room_id}/bookings` | List room bookings (`?include_cancelled=true` optional) | `200`, `404` |
| `POST` | `/reset` | Reset database to initial seeded state | `200` |

### Example Request

```bash
curl -X POST http://127.0.0.1:8000/bookings \
  -H "Content-Type: application/json" \
  -d '{
    "room_id": 1,
    "user_id": 1,
    "attendee_count": 3,
    "start_time": "2026-12-10T14:30:00+05:30",
    "end_time": "2026-12-10T10:00:00Z",
    "idempotency_key": "req-001"
  }'
```

```json
{
  "id": 1,
  "room_id": 1,
  "user_id": 1,
  "idempotency_key": "req-001",
  "attendee_count": 3,
  "start_utc": "2026-12-10T09:00:00Z",
  "end_utc": "2026-12-10T10:00:00Z",
  "status": "CONFIRMED",
  "created_at": "2026-12-08T00:00:00Z"
}
```
