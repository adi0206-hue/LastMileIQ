# LastMileIQ — Weather-Aware Last-Mile Delivery Intelligence Platform

LastMileIQ reduces failed last-mile deliveries by predicting weather-related visibility risks (winter fog), recommending alternative delivery slots, enabling token-based customer rescheduling, supporting offline-capable delivery agent synchronization, and optimizing weather-aware delivery routes.

Built for the **Winter & Festive Season AWS Hackathon (December 17–20, 2026)**. The backend runs in one of two modes, selected by `APP_MODE`:

| | `APP_MODE=aws` (default) | `APP_MODE=local` |
|---|---|---|
| Storage | Amazon DynamoDB | SQLite |
| Auth | Amazon Cognito (JWT verified against the pool JWKS, groups `owner` / `agent`) | Local PBKDF2 users + HMAC tokens |
| Risk scoring | AWS Lambda (falls back to the local engine, visibly flagged) | Local rule engine |
| Notifications | SQS → Lambda → SNS, DLQ, CloudWatch alarm | Simulated SQLite queue + DLQ |
| Routing | Amazon Location Service route matrix (falls back to Haversine, visibly flagged) | Haversine + 2-opt |
| Credentials | Needed | **None** |

Any adapter can be overridden individually (e.g. `RISK_PROVIDER=local` while keeping Cognito).

---

## Architecture

### Local Mode (`APP_MODE=local` — Zero AWS Credentials Required)
```mermaid
flowchart LR
    UI["React + Vite (http://localhost:5173)\nOwner Dashboard · Agent PWA · Customer Portal"] -->|/api/* proxy| API["FastAPI (http://localhost:8000)"]
    API --> DB[(SQLite: lastmileiq.db)]
    API --> OM["Open-Meteo API\n(APScheduler hourly)"]
    API --> LR["Local Risk Engine\n(rule-based)"]
    API --> LQ["Local SQLite Outbox & DLQ\n(explicitly simulated)"]
    API --> LH["Local Haversine + 2-opt\nRoute Optimizer"]
    UI -->|Offline| IDB[(IndexedDB + Service Worker)]
```

### AWS Mode (`APP_MODE=aws`, default)
```mermaid
flowchart LR
    UI["React + Vite / Amplify"] -->|"/api/* + Cognito access token"| GW["API Gateway HTTP API"]
    GW --> API["Lambda: FastAPI (Mangum)\nverifies Cognito JWT, enforces roles"]
    API --> DDB[("DynamoDB: Orders, Slots, OrderEvents,\nForecasts, Notifications, Idempotency")]
    API <-->|"sign-in, group lookup"| COG["Amazon Cognito\nowner / agent groups"]
    API -->|RISK_PROVIDER=aws| L1["Lambda: Risk Scorer"]
    API -->|NOTIFICATION_PROVIDER=aws| SQS["Amazon SQS"]
    SQS -->|Event Source| L2["Lambda: Notification Worker"]
    L2 --> SNS["Amazon SNS"]
    SQS -->|After 3 receives| DLQ["SQS Dead-Letter Queue"]
    DLQ --> CW["CloudWatch Alarm"]
    API -->|ROUTE_PROVIDER=aws| ALS["Amazon Location\nCalculateRouteMatrix"]
```

---

## Verified Test & Build Status (Observed)

| Component | Command | Result | Notes |
|---|---|---|---|
| **Backend tests** | `cd backend; python -m pytest tests -v` | **76/76 passed** | Local API, weather/risk, reschedule, agent sync, routes, plus AWS-mode tests against **moto** (Cognito, DynamoDB, SQS, SNS, CloudWatch). DynamoDB tables in tests are created *from `template.yaml`*, so code and template cannot drift. |
| **Frontend tests** | `cd frontend; npm test` | **40/40 passed** (7 files) | Vitest + React Testing Library |
| **Frontend build** | `cd frontend; npm run build` | **Succeeded** | |
| **SAM template** | `sam validate --lint` / `cfn-lint template.yaml` | **Valid** | |
| **Live AWS deployment** | `sam deploy` | **Deployed 2026-12-20** | Region ap-southeast-2; checked end to end against the live API. |

---

## Local Installation & Run Instructions (No AWS Required)

### Prerequisites
- **Python 3.12+**, **Node.js 22 LTS** & **npm**

### 1. Backend (`http://localhost:8000`)
`backend/run_local.py` and the `scripts/*.py` database helpers default to `APP_MODE=local`.
```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r backend/requirements-dev.txt
python scripts/init_db.py
python scripts/seed_demo_users.py
python backend/run_local.py
```
Demo credentials seeded locally: **Owner** `owner-demo` / `OwnerDemo!2026`, **Agent** `agent-demo` / `AgentDemo!2026`.

### 2. Frontend (`http://localhost:5173`)
```bash
cd frontend && npm install && npm run dev
```
Vite proxies `/api/*` to `http://localhost:8000`.

### 3. Tests
```bash
python -m pytest backend/tests -v
cd frontend && npm test && npm run build
```

---

## AWS Deployment (`APP_MODE=aws`)

`template.yaml` deploys: API Gateway HTTP API → **FastAPI Lambda**, six DynamoDB tables (with the `DateSlotIndex`, `AgentDateIndex`, `StatusDateIndex`, `IdIndex` GSIs and TTLs), a Cognito user pool + app client + `owner`/`agent` groups, the risk-scoring Lambda, SQS queue + DLQ (redrive after 3 receives), the SNS topic, the notification worker Lambda, the CloudWatch DLQ alarm. The API Lambda's IAM policy is scoped to exactly those resources.

1. **Configure the AWS CLI** (never commit credentials):
   ```bash
   aws configure sso --profile lastmileiq && aws sso login --profile lastmileiq
   export AWS_PROFILE=lastmileiq AWS_DEFAULT_REGION=ap-south-1
   aws sts get-caller-identity
   ```
2. **Build and deploy** (use `--use-container` so `cryptography` is built for Lambda's Linux runtime):
   ```bash
   sam validate --lint
   sam build --use-container
   sam deploy --guided --stack-name lastmileiq \
     --parameter-overrides AllowedOrigins=http://localhost:5173 TestEmailAddress=you@example.com
   ```
   Confirm the SNS subscription email.
3. **Create accounts** (the pool is admin-create-only):
   ```bash
   python scripts/create_cognito_user.py --pool-id <UserPoolId> --username asha  --role owner --name "Asha"
   python scripts/create_cognito_user.py --pool-id <UserPoolId> --username rider --role agent --name "Rider One"
   ```
4. **Point the frontend at the API** — either run `python scripts/stack_outputs_to_env.py --stack-name lastmileiq` (writes `backend/.env` and `frontend/.env.local`), or set `VITE_API_BASE_URL=<ApiUrl output>` and `VITE_SHOW_DEMO_LOGIN=false`. For Amplify, set the same variables in the app's environment, add the Amplify URL to the stack's `AllowedOrigins`, and add an SPA rewrite rule (`</^[^.]+$|\.(?!(css|gif|ico|jpg|js|png|txt|svg|woff|woff2|ttf|map|json|webp)$)([^.]+$)/>` → `/index.html`, 200) so `/reschedule/{id}` links load.
5. **Run the backend locally against AWS** (optional): `python backend/run_local.py` with `APP_MODE=aws` in `backend/.env`. Missing AWS settings fail fast with the exact variable names.

**Sign-in flow:** `POST /api/auth/login` performs Cognito `InitiateAuth` (`USER_PASSWORD_AUTH`) server-side and returns the Cognito **access token**; every request is verified in the FastAPI layer (RS256 signature via the pool JWKS, `iss`, `exp`, `token_use=access`, `client_id`), and the role comes from the `cognito:groups` claim. Public routes (`/api/health`, `/api/auth/login`, `/api/reschedule/*`) need no token.

---

## API Documentation (Relative `/api/*`)

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `GET` | `/api/health` | Public | Health check & active adapter status (`local` vs `aws`) |
| `POST` | `/api/auth/login` | Public | Local role-based login (`owner` / `agent`) |
| `GET` | `/api/auth/me` | Bearer | Current authenticated user profile |
| `POST` | `/api/auth/logout` | Bearer | Invalidate current token |
| `GET` | `/api/orders?date=YYYY-MM-DD` | Owner | List orders & daily counts |
| `POST` | `/api/orders` | Owner | Create order (`Idempotency-Key` supported) |
| `POST` | `/api/orders/import` | Owner | Import up to 50 CSV orders (`Idempotency-Key` supported) |
| `GET` | `/api/orders/{id}` | Owner | Fetch single order detail |
| `GET` | `/api/weather?date=YYYY-MM-DD` | Owner | List cached/simulated forecasts & risk provider |
| `POST` | `/api/weather/refresh` | Owner | Fetch Open-Meteo hourly visibility & recalculate risks |
| `POST` | `/api/simulate` | Owner | Apply/clear simulated fog override (`visibilityM`, `clear`) |
| `POST` | `/api/orders/{id}/reschedule-link` | Owner | Generate expiring single-use customer reschedule link |
| `GET` | `/api/reschedule/{id}?token=...` | Public (Token) | Customer portal view & ranked slot recommendations |
| `POST` | `/api/reschedule/{id}` | Public (Token) | Customer `confirm`, `reschedule`, or `correct_address` |
| `GET` | `/api/agents` | Owner | List active delivery agents |
| `POST` | `/api/orders/{id}/assign` | Owner | Assign order to an agent |
| `GET` | `/api/agent/orders?date=YYYY-MM-DD` | Agent | List deliveries assigned to authenticated agent |
| `POST` | `/api/sync` | Agent | Ordered offline sync with `(orderId, eventId)` deduplication |
| `GET` | `/api/notifications` | Owner | Notification queue, provider, and DLQ/CloudWatch metrics |
| `POST` | `/api/notifications/test` | Owner | Enqueue test notification (`forceFail` requires `ALLOW_DEMO_FORCED_FAILURE=true`) |
| `POST` | `/api/notifications/process` | Owner | Process pending local notifications / recover outbox |
| `POST` | `/api/notifications/dlq/{dlq_id}/replay` | Owner | Replay local DLQ notification |
| `POST` | `/api/routes/plan` | Owner | Plan slot-preserving, weather-aware route for date + agent |

---

## Three-Minute Hackathon Demonstration Script

> Written for local mode (`owner-demo` / `agent-demo`). In AWS mode, sign in with the Cognito owner/agent accounts you created and hide the demo buttons with `VITE_SHOW_DEMO_LOGIN=false`.

1. **0:00–0:35 — Owner Login & CSV Import:** Sign in as `owner-demo`, switch to `2026-12-20`, and upload `data/sample_orders.csv` (15 fictional Agra orders). Show the 5 delivery KPIs and 4 risk KPIs.
2. **0:35–1:15 — Weather & Fog Simulation:** Click **Refresh Open-Meteo** (or **Apply Fog Simulation** at `150 m`). Point out the active **Risk Calculation Provider** badge (`Local risk engine` locally, or `AWS Lambda` when deployed), `Simulated weather` badge, and high-risk score explanations.
3. **1:15–1:55 — Customer Rescheduling Portal:** Click **Reschedule Link** on a high-risk order, open the public `/reschedule/{id}?token=...` link (no login required), and select a clearer recommended slot. Show the **Rescheduled deliveries** KPI increment.
4. **1:55–2:30 — Route Planning:** Open **Route Planning**, select `agent-demo` and `2026-12-20`, and show the Leaflet map, slot-preserving sequence, fog delay warnings, and **Haversine straight-line** vs **Amazon Location Service** badge.
5. **2:30–3:00 — Agent Offline PWA & Notification Reliability:** Sign in as `agent-demo`, toggle **Chrome DevTools → Network → Offline**, mark a delivery `Dispatched`, reconnect to watch `POST /api/sync` apply without duplicates, and finish on **Notifications & Reliability** showing provider status and DLQ controls.

---

## AI Tools Used
- **Google Antigravity** (coding assistant used for frontend architecture, React/Vite implementation, PWA/IndexedDB offline sync, Vitest integration tests, and documentation).

---

## Known Limitations & Honest Status
- **Automated AWS tests use moto**, not a real account; the live stack was checked separately with a one-off end-to-end run.
- **No scheduled weather refresh in Lambda.** APScheduler needs a long-lived process, so it is disabled inside Lambda. Trigger `POST /api/weather/refresh` (and `/api/notifications/process` to recover outbox failures) from the dashboard, or run the backend as a long-lived process. No scheduler service was added, by request.
- **Cognito accounts are managed in Cognito** (`scripts/create_cognito_user.py`); `/api/auth/me` shows the username as display name.
- **DynamoDB notification summaries use `Scan`** — fine for alert-scale volumes, not for millions of rows.
- **Risk scoring** is deterministic and rule-based (not ML); fog delays are heuristics. Local mode distances are straight-line Haversine.
- Phase 1 `backend/src/handler.py` / `repository.py` are retained for the shared `SlotFull` error and are no longer deployed.

> **Live deployment (2026-12-20):** stack `lastmileiq` in **ap-southeast-2** (the only region the AWS organization's policy allows), frontend on Amplify at https://main.d1bvvibfe6v2ou.amplifyapp.com. The template provisions an Amazon Location route calculator (`ROUTE_PROVIDER=aws`). If an account cannot create one, remove the `RouteCalculator` resource, its IAM statement and `ROUTE_CALCULATOR_NAME`, and set `ROUTE_PROVIDER=local`.
