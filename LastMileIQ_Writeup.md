# LastMileIQ: Functionality and Architecture

## What it is

LastMileIQ is a weather-aware last-mile delivery platform built for the Winter & Festive Season AWS Hackathon (Dec 17-20, 2026). The problem it targets is failed deliveries caused by winter fog in Agra. It predicts which delivery slots are at risk, lets customers move to a better slot, keeps delivery agents working when offline, and plans routes that account for fog delays.

It has three user surfaces in one React app: an **owner dashboard**, an **agent PWA** and a public **customer reschedule page**. The backend is a single FastAPI app, about 7.7k lines of Python across the main `src` modules, with around 21k lines in the repo overall. The repo has 76 backend and 40 frontend tests.

---

## Functionality

### 1. Weather ingestion and risk scoring
- Forecasts come from Open-Meteo hourly visibility, cached per ~1.1 km grid cell (coordinates rounded to 2 decimals) plus hour.
- `risk_engine.py` is a pure-stdlib, deterministic rule engine:

| Factor | Points |
|---|---|
| Visibility under 200 m | +60 |
| Visibility 200-500 m | +35 |
| Failed attempts | +10 each, capped at 20 |
| Customer unconfirmed | +10 |
| Incomplete address | +10 |

  The score is capped at 100. A score of 60 or more is high risk, 35-59 is medium, and anything below that is low. A missing forecast gives "unknown".
- Each score comes with human-readable reasons, so the dashboard can explain why an order is flagged.
- The owner can apply a **simulated fog override** (`/api/simulate`) for demos. It sits on top of live data without destroying it, and the forecast is tagged `simulated`, `live` or `stale_cache`.

### 2. Slot recommendation and customer rescheduling
- For high-risk or failed orders, the owner generates an expiring (24h) single-use link. The token is `secrets.token_urlsafe(32)`, and only its SHA-256 hash is stored.
- The public portal needs no login. The customer can confirm, reschedule or correct their address.
- Candidate slots are the 4 daily slots (09, 12, 15, 18) over today and tomorrow, excluding past and full ones. They are ranked in tiers: better visibility first, then unknown visibility, then not-improved, with remaining capacity as a tiebreaker.
- Error codes are meaningful: 403 for a bad or used token, 410 for expired, 409 for a full slot.
- A reschedule is atomic: it reserves the new slot, releases the old one, bumps the version, invalidates the token, re-scores risk and writes an audit event.

### 3. Agent workflow with offline sync
- The owner assigns orders to agents, and agents only see their own.
- Agents mark orders `dispatch`, `deliver` or `fail` (reasons: Customer unavailable, Incorrect address, Heavy fog).
- Offline, the PWA queues events in IndexedDB and caches only the app shell via the service worker. It never caches `/api/*`, and it wipes sensitive data on logout.
- On reconnect, `POST /api/sync` sorts events by `deviceTime` and applies each with `(orderId, eventId)` dedupe plus an `expectedVersion` check. Each outcome is `applied`, `duplicate`, `conflict` or `rejected`.
- A failure increments `failedAttempts`, re-scores risk and automatically issues a reschedule link.

### 4. Notification reliability
- Every `high_risk_detected` and `reschedule_opportunity` event goes through a durable outbox before publishing, so a publish failure can be retried.
- Local mode simulates this with a SQLite outbox, 3 retries and a DLQ, and labels it `isSimulated`. AWS mode uses SQS, a worker Lambda and SNS.
- A dashboard panel shows the queue, the DLQ and replay controls.

### 5. Weather-aware route planning
- `route_optimizer.py` groups stops by slot to preserve time windows, then applies nearest-neighbour construction and 2-opt improvement within each slot.
- Fog delays are heuristic: +15 min per stop under 200 m, +7 min for 200-500 m. Late-delivery warnings are generated, and everything is labelled as an estimate.
- Distances come from Haversine locally, or from Amazon Location `CalculateRouteMatrix` in AWS mode, with a visibly flagged fallback to Haversine.

### 6. Cross-cutting
- Orders can be created singly or imported from CSV (max 50 rows, rejected whole if invalid).
- `Idempotency-Key` is supported on creates and imports, with 409 on a payload mismatch.
- Orders use optimistic concurrency via a `version` field.

---

## Architecture

### Layering

```
routers/  →  services/  →  repositories/ (interface + SQLite impl + DynamoDB impl)
                  ↑
          registry.py wires everything from Settings
```

- `routers/` holds thin FastAPI endpoints.
- `services/` holds the business logic: orders, weather, reschedule, agent, risk, notifications, routes and auth.
- `registry.py` is the central piece. `build_registry(settings)` instantiates the right adapter for each concern from config.
- `interfaces.py` files define abstract contracts, so services never know whether they're talking to SQLite or DynamoDB.

### Two runtime modes

`APP_MODE=local` needs zero AWS credentials, and `APP_MODE=aws` is the default. Each adapter can also be overridden independently, for example `RISK_PROVIDER=local` while keeping Cognito.

| Concern | Local | AWS |
|---|---|---|
| Storage | SQLite | DynamoDB (6 tables, GSIs, TTLs) |
| Auth | PBKDF2 + HMAC tokens | Cognito (JWT verified against JWKS, `owner`/`agent` groups) |
| Risk | In-process engine | Risk-scorer Lambda, falling back to local |
| Notifications | SQLite outbox + DLQ | SQS → Lambda → SNS, DLQ, CloudWatch alarm |
| Routing | Haversine + 2-opt | Amazon Location, falling back to Haversine |

### AWS deployment (`template.yaml`, SAM)
- API Gateway HTTP API sends requests to an `ApiFunction` Lambda, which runs the full FastAPI app via Mangum (`lambda_api.py`).
- The stack also holds the DynamoDB tables, a Cognito pool with groups, the risk Lambda, the SQS queue and DLQ (redrive after 3 receives), the SNS topic, the notification worker Lambda, a dedupe table, a CloudWatch DLQ alarm and the Location route calculator.
- The frontend is hosted on Amplify (`amplify.yml`).

```mermaid
flowchart LR
    UI["React + Vite / Amplify"] -->|"/api/* + Cognito token"| GW["API Gateway HTTP API"]
    GW --> API["Lambda: FastAPI (Mangum)"]
    API --> DDB[("DynamoDB")]
    API <--> COG["Cognito"]
    API --> L1["Lambda: Risk Scorer"]
    API --> SQS["SQS"]
    SQS --> L2["Lambda: Notification Worker"]
    L2 --> SNS["SNS"]
    SQS -->|"after 3 receives"| DLQ["DLQ"]
    DLQ --> CW["CloudWatch Alarm"]
    API --> ALS["Amazon Location"]
```

### Design decisions that stand out
- **Shared risk engine.** The same `risk_engine.py` runs locally and inside the risk Lambda, so behavior can't drift.
- **Tests built from the template.** The DynamoDB tables in tests are created from `template.yaml` under moto, so code and infrastructure can't drift.
- **Atomicity in both backends.** Create, reschedule and sync each run as one SQLite transaction locally and as DynamoDB `transact_write_items` in AWS.
- **Visible fallbacks.** Every fallback (simulated weather, Haversine instead of road routing, local risk) is surfaced in the API and shown as UI badges, not hidden.
- **Frontend adapters.** `api.js` plus `adapters/` (auth, orders, a local fallback store) isolate the UI from the backend. A `subscribeDataSource` mechanism lets the UI show which data source is active.
- **Security posture.** Roles are enforced server-side, token hashes are stored instead of tokens, public routes are whitelisted, and sensitive offline data is cleared on logout.

### Frontend stack
React 18, Vite, React Router and Leaflet for maps, tested with Vitest, Testing Library and fake-indexeddb. The main components are `Dashboard`, `AgentWorkspace`, `CustomerReschedulePage`, `RoutePlanningPanel`, `WeatherIntelligencePanel`, `NotificationReliabilityPanel` and `OrderForm`.

---

## Limitations (the README is honest about these)

- **No live AWS deployment was verified.** Everything AWS-side is tested only against moto, which doesn't run Lambda code, enforce IAM or implement Location. Expect small fixes on the first real deploy, such as IAM, `sam build` packaging and the Location data source.
- **No scheduled weather refresh in Lambda.** APScheduler needs a long-lived process, so refresh and outbox recovery are triggered manually from the dashboard. An EventBridge schedule is the obvious fix.
- **Risk is rule-based, not ML,** and fog delays are heuristics.
- **Notification summaries use a DynamoDB `Scan`,** which is fine at alert scale but not at millions of rows.
- **Possible duplicate notifications.** If the worker crashes after the SNS publish but before acknowledging, a message can be sent twice, so downstream consumers should be idempotent.
- **Leftover code.** `handler.py` and `repository.py` are Phase 1 leftovers, kept only for the shared `SlotFull` error.
- **Rules and slots are hardcoded.** Thresholds, the 4 fixed daily slots and the capacity of 8 are baked in rather than configurable per depot.

---

## Overall

It's a well-structured hackathon project. The ports-and-adapters design makes it demoable with no cloud credentials while still mapping to a real AWS deployment. The correctness details (idempotency, optimistic versioning, deduped offline sync, hashed tokens) are stronger than most projects at this scale. The main gap is that the AWS path hasn't run against a real account, so the first deploy is where remaining risk sits.
