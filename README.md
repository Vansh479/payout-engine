 Payout Engine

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

## Deployment (Render + Vercel)

Architecture: **Render** runs the backend (Django + PostgreSQL + Celery), **Vercel** serves the React frontend, **Upstash** provides free Redis.

```
┌──────────────────────┐     ┌──────────────────────┐
│      Vercel          │     │       Render         │
│  (React Frontend)    │────▶│  payout-api (Django) │
│  payout-dashboard    │     │  payout-worker       │
│  .vercel.app         │     │  payout-beat         │
└──────────────────────┘     │  payout-db (Postgres)│
                             └──────────────────────┘
                                       │
                              ┌────────▼────────┐
                              │     Upstash      │
                              │  (Redis - free)  │
                              └─────────────────┘
```

### Step 1: Get a free Redis URL from Upstash

1. Go to [upstash.com](https://upstash.com) → Sign up
2. Create a **Redis** database (free tier, 256 MB)
3. Copy the **Redis URL** (looks like `redis://default:password@hostname.upstash.io:6379`)

### Step 2: Deploy the backend to Render

1. Go to [render.com](https://render.com) → Sign up with GitHub
2. Click **New** → **Blueprint**
3. Connect your GitHub repo
4. Render reads `render.yaml` and creates:
   - `payout-db` — PostgreSQL (free, 90 days)
   - `payout-api` — Django API server
   - `payout-worker` — Celery background worker
   - `payout-beat` — Celery beat scheduler
5. **Before clicking Apply**, edit the following env vars in each service:
   - `REDIS_URL` → paste your Upstash Redis URL
   - `CORS_ALLOWED_ORIGINS` → leave as-is for now (update after Step 4)
   - For `payout-worker` and `payout-beat`: set `DJANGO_SECRET_KEY` to match the auto-generated one from `payout-api` (find it in `payout-api` → Environment)
6. Click **Apply**
7. Wait ~5 minutes for all services to deploy
8. Copy the `payout-api` URL (e.g. `https://payout-api.onrender.com`)

### Step 3: Deploy the frontend to Vercel

1. Go to [vercel.com](https://vercel.com) → Sign up with GitHub
2. Click **Add New** → **Project**
3. Import your repo, set:
   - **Root Directory**: `frontend`
   - **Framework Preset**: Vite
   - **Environment Variable**: `VITE_API_URL` = your Render API URL from Step 2 (e.g. `https://payout-api.onrender.com`)
4. Click **Deploy**
5. Copy the Vercel URL (e.g. `https://payout-dashboard.vercel.app`)

### Step 4: Wire them together

1. Go back to Render → `payout-api` → Environment
2. Update `CORS_ALLOWED_ORIGINS` to your Vercel URL from Step 3
3. Click **Save Changes** — Render redeploys automatically
4. Visit your Vercel URL — you should see the merchant dashboard with seeded data

### Step 5: Verify

```bash
# Test the API directly
curl https://YOUR_RENDER_URL.onrender.com/api/v1/merchants

# Test a payout
curl -X POST https://YOUR_RENDER_URL.onrender.com/api/v1/payouts \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{"amount_paise": 10000, "bank_account_id": "acct_123"}'
```

