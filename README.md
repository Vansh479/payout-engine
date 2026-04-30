# Playto Payout Engine

Production-grade payout engine for Playto Pay — cross-border payment infrastructure for Indian agencies and freelancers.

## Architecture

```
┌─────────────┐     ┌──────────────┐     ┌────────────┐
│  React UI   │────▶│  Django/DRF  │────▶│ PostgreSQL │
│  (Vite)     │     │  API Server  │     │   (Ledger) │
└─────────────┘     └──────┬───────┘     └────────────┘
                           │
                    ┌──────▼───────┐
                    │    Celery    │
                    │   Workers    │
                    └──────┬───────┘
                           │
                    ┌──────▼───────┐
                    │    Redis     │
                    │   (Broker)   │
                    └──────────────┘
```

## Quick Start (Docker)

```bash
docker compose up --build
```

This starts:
- PostgreSQL 16 on port 5432
- Redis 7 on port 6379
- Django API on http://localhost:8000
- Celery worker (processes payouts)
- Celery beat (periodic task scheduler)

The backend auto-runs migrations and seeds 3 merchants with credit history on startup.

Visit the API at http://localhost:8000/api/v1/merchants to verify.

## Manual Setup

### Backend

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Requires PostgreSQL and Redis running locally
createdb playto
python manage.py migrate
python manage.py seed_data
python manage.py runserver
```

In another terminal (for background workers):
```bash
cd backend
source .venv/bin/activate
celery -A config worker -l info
```

And for the periodic task scheduler:
```bash
celery -A config beat -l info
```

### Frontend

```bash
cd frontend
npm install
npm run dev
```

The frontend runs on http://localhost:5173 and proxies API requests to the backend.

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/api/v1/payouts` | Request a payout (requires `Idempotency-Key` header) |
| GET | `/api/v1/payouts/list` | List payouts for a merchant |
| GET | `/api/v1/balance` | Get merchant balance summary |
| GET | `/api/v1/transactions` | List ledger entries |
| GET | `/api/v1/merchants` | List all merchants |

### Headers

- `Idempotency-Key`: UUID v4 string (required for POST /api/v1/payouts)
- `X-Merchant-ID`: Merchant ID (optional, defaults to 1 for demo)

## Running Tests

```bash
cd backend
pytest -v
```

Two critical tests:
1. **Concurrency**: Two threads simultaneously request 60 INR against a 100 INR balance. Verifies exactly one succeeds.
2. **Idempotency**: Same key called twice returns identical response, no duplicate payout.

## Key Design Decisions

- **Paise, not rupees**: All amounts stored as `BigIntegerField` in paise. No floats.
- **Append-only ledger**: Balance is `SUM(amount_paise)` from the ledger — no mutable balance column.
- **SELECT FOR UPDATE**: Merchant row is locked during balance checks to prevent race conditions.
- **24-hour idempotency**: Keys expire after 24 hours. Cleanup via database TTL or periodic job.
