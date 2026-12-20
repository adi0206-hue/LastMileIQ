# Shared API and schema contract

## Rules
- Hybrid local-first architecture: local development runs FastAPI + SQLite + local role-based auth on `http://localhost:8000`, with React + Vite on `http://localhost:5173` proxying `/api/*` requests.
- AWS integrations (Lambda, DynamoDB, Cognito, SQS, SNS, DLQ, CloudWatch) are selected via backend service adapters and never required for local startup or on the frontend.
- All order/admin routes are `owner` only unless explicitly opened to `agent` (Phase 4) or verified reschedule token (Phase 3). Never rely on frontend role checks alone.
- Return JSON with an `error` field on failure, standard `400/401/403/404/409/500` status codes.
- `date` = `YYYY-MM-DD`, `slotStart` = `HH:MM` Asia/Kolkata. UTC ISO timestamps for `createdAt`/`updatedAt`/`serverTime`.
- Concurrency: `version` starts at `1`. Future mutations require expected version and increment atomically. Creating an order writes `Order` + `Slot` booking + `OrderEvent` in a single atomic transaction (SQLite transaction locally; DynamoDB `transact_write_items` in AWS mode).

## Phase 1 routes (Local FastAPI `/api/*` & AWS HTTP API v2)
| Method | Local Endpoint | Auth | Request | Success |
|---|---|---|---|---|
| GET | /api/health | Public | - | `200 {status, mode, adapters, awsEnabled, timestamp}` |
| POST | /api/auth/login | Public | `{username, password}` | `200 {token, user:{id,username,displayName,role,authMode}}` |
| GET | /api/auth/me | Bearer | - | `200 {user:{id,username,displayName,role,authMode}}` |
| POST | /api/auth/logout | Public/Bearer | - | `200 {ok:true}` |
| POST | /api/orders | Owner | `name, contact, address, lat, lng, date, slotStart; optional sample boolean` | `201 order` |
| POST | /api/orders/import | Owner | `{csv: string, sample: boolean}` | `200 {created,orderIds,errors}` |
| GET | /api/orders?date=YYYY-MM-DD | Owner | - | `200 {items,counts:{total,delivered,highRisk,mediumRisk,lowRisk,unknownRisk,rescheduled},riskProvider}` |
| GET | /api/orders/{id} | Owner | - | `200 order` |

## Phase 2 Weather & Risk routes
| Method | Local Endpoint | Auth | Request | Success |
|---|---|---|---|---|
| GET | /api/weather?date=YYYY-MM-DD&refresh=false | Owner | - | `200 {forecasts,count,refresh,riskProvider}` |
| POST | /api/weather/refresh?date=YYYY-MM-DD | Owner | - | `200 {checkedCells,refreshedCells,failedCells,preservedFallbackUsed,updatedOrders,riskExecution}` |
| POST | /api/simulate | Owner | `{locationCell?,lat?,lng?,hour?,date?,slotStart?,visibilityM?,clear?}` | `200 {locationCell,hour,clear,forecast,updatedOrders,items,riskExecution}` |

## Phase 3 Customer Rescheduling & Slot Recommendation routes
| Method | Local Endpoint | Auth | Request | Success |
|---|---|---|---|---|
| POST | /api/orders/{id}/reschedule-link | Owner | - | `200 {orderId,token,rescheduleUrl,expiresAt}` |
| GET | /api/reschedule/{id}?token=... | Public (token) | - | `200 {orderId,customerName,address,lat,lng,date,slotStart,risk,riskScore,riskReason,recommendations,...}` |
| POST | /api/reschedule/{id} | Public (token) | `{token,action:'confirm'|'reschedule'|'correct_address',newDate?,newSlotStart?,address?,lat?,lng?}` | `200 {action,order,riskExecution}` |

Phase 3 rules:
- Only SHA-256 token hash and UTC expiry are stored on `orders`; raw tokens are never logged or persisted.
- Invalid, wrong-order, or already-used tokens return `403`; expired tokens return `410`; full target slots return `409`.
- Address updates require valid `lat` and `lng` coordinates.
- Slot reservation (`booked < capacity`), previous slot release, order version increment, token invalidation, risk recalculation, and audit event insertion occur in one SQLite transaction.

## Phase 4 Delivery Agent & Offline Synchronization routes
| Method | Local Endpoint | Auth | Request | Success |
|---|---|---|---|---|
| GET | /api/agents | Owner | - | `200 {agents:[{id,username,displayName}]}` |
| POST | /api/orders/{id}/assign | Owner | `{agentId?,agentUsername?}` | `200 order` |
| GET | /api/agent/orders?date=YYYY-MM-DD | Agent | - | `200 {items,counts:{total,pending,dispatched,delivered,failed}}` |
| POST | /api/sync | Agent | `{events:[{eventId,orderId,expectedVersion,action:'dispatch'\|'deliver'\|'fail',reason?,deviceTime}]}` | `200 {results,summary:{applied,duplicate,conflict,rejected},riskExecution}` |

Phase 4 rules:
- Agents only see and mutate deliveries assigned to their `agentId` (`user.id`).
- Delivery statuses: `pending`, `dispatched`, `delivered`, `failed`.
- Allowed failure reasons for `fail`: `Customer unavailable`, `Incorrect address`, `Heavy fog` (normalized to `customer_unavailable`, `incorrect_address`, `heavy_fog`).
- `fail` increments `failedAttempts`, flags `incompleteAddress` when `Incorrect address`, recalculates risk via the active risk engine, and issues an expiring customer reschedule link (`rescheduleOffered: true`, `rescheduleUrl`, `rescheduleExpiresAt`).
- Each sync event is deduplicated by `(orderId, eventId)` and guarded by `expectedVersion` in a single SQLite transaction; outcomes are `applied`, `duplicate`, `conflict`, or `rejected`.

## Phase 5 Notifications, Outbox & Idempotency routes
| Method | Local Endpoint | Auth | Request | Success |
|---|---|---|---|---|
| POST | /api/orders | Owner | Optional `Idempotency-Key` header | `201 order` (`X-Idempotent-Replay: true` on replay; `409` on payload mismatch) |
| POST | /api/orders/import | Owner | Optional `Idempotency-Key` header | `200 {created,orderIds,errors}` (`409` on payload mismatch) |
| GET | /api/notifications?limit=50 | Owner | - | `200 {provider,backend,isAws,isSimulated,label,counts,items,dlqItems,awsMetrics,awsMetricsNote}` |
| POST | /api/notifications/process | Owner | - | `200 {provider,isAws,isSimulated,outbox,...}` |
| POST | /api/notifications/test | Owner | `{orderId?,eventType?,forceFail?}` | `200 {notification,provider,isAws,isSimulated}` |
| POST | /api/notifications/dlq/{dlq_id}/replay | Owner | - | `200 {notification}` |

Phase 5 reliability notes:
- Durable SQLite outbox (`notifications`) records every `high_risk_detected` and `reschedule_opportunity` event before publishing; failed publishes are marked `publish_failed` and retried by `recover_outbox`.
- Local mode (`NOTIFICATION_PROVIDER=local`) explicitly marks `isSimulated: true`, retries up to 3 times, moves exhausted items to `notification_dlq`, and sets `awsMetrics: null`.
- AWS mode (`NOTIFICATION_PROVIDER=aws`) sends messages to SQS (`maxReceiveCount=3` -> `NotificationDLQ`), processed by `NotificationWorkerFunction` (`ReportBatchItemFailures` + DynamoDB conditional `dedupeKey` + SNS publish). Because SQS Standard and SNS provide at-least-once delivery, a narrow duplicate window remains if the worker crashes after `sns:Publish` before the DynamoDB/SQS acknowledgement completes; downstream SNS subscribers should treat notifications as idempotent.

## Phase 6 Weather-Aware Route Optimization routes
| Method | Local Endpoint | Auth | Request | Success |
|---|---|---|---|---|
| POST | /api/routes/plan | Owner | `{date,agentId?,agentUsername?,depotLat?,depotLng?,slotDurationMinutes?,averageSpeedKmh?,serviceMinutesPerStop?}` | `200 {date,agentId,agentUsername,depot,source,distanceType,isAws,fallbackUsed,etaDisclaimer,totalStops,totalDistanceKm,estimatedTravelMinutes,estimatedFogDelayMinutes,estimatedTotalMinutes,orderedStops,warnings,algorithm}` |

Phase 6 rules:
- Default `ROUTE_PROVIDER=local` uses straight-line Haversine distance (`distanceType: "straight_line_haversine"`, `source: "local_haversine"`, `isAws: false`) with zero AWS credentials.
- Optional `ROUTE_PROVIDER=aws` uses Amazon Location Service `CalculateRouteMatrix` (`distanceType: "road_network_matrix"`) with explicit fallback to Haversine (`local_haversine_fallback`) when `ROUTE_AWS_ALLOW_FALLBACK=true`.
- Orders are grouped chronologically by `slotStart`, ordered via Nearest Neighbour, and improved via 2-opt within each slot group to preserve delivery time windows.
- Fog delay estimates (`<200m` = +15 min, `200–500m` = +7 min, `>500m` = +0 min) are heuristic estimates clearly distinguished from live road traffic.

Note: in AWS mode the whole FastAPI app (every route in this contract, same paths) is served by the `ApiFunction` Lambda via `backend/src/lambda_api.py`. `POST /api/auth/login` performs Amazon Cognito sign-in and returns the Cognito access token; the FastAPI layer verifies it and maps `cognito:groups` (`owner` / `agent`) to roles. The legacy `backend/src/handler.py` is no longer deployed.

CSV header names exactly: `name,contact,address,lat,lng,date,slotStart`. Coordinates must be decimal numeric in appropriate bounds. Maximum 50 data rows. CSV validation rejects entire upload before writing; runtime failures can be partial.

## DynamoDB
- Orders: PK orderId string; GSI DateSlotIndex (date HASH, slotStart RANGE); fields name, contact, address, lat, lng, date, slotStart, status, riskScore, risk, riskReason (list of strings), failedAttempts, customerConfirmed, version, isSample, createdAt, updatedAt. Future fields: rescheduleTokenHash, tokenExpiry, agentId, incompleteAddress, rescheduledAt, forecastFetchedAt, forecastSource.
- Slots: PK date, SK slotStart, capacity, booked. Starter lazily provisions a slot at capacity 8. Define slot schedule explicitly for Phase 3 and recommend only eligible slots.
- OrderEvents: PK orderId, SK eventId, type, actor, deviceTime, serverTime. Phase 4 dedupe by condition on exactly this key and transaction with mutation. Generated create eventIds are UUIDs.
- Forecasts: PK locationCell, SK hour, visibilityM, source (live/simulated), ttl epoch seconds, fetchedAt. Phase 2 must specify cell rounding/hour format and override-versus-live retention.

Never rename existing keys or break existing payloads. Use separate idempotency state or outbox resources only after both teammates agree to schema and review IAM.

## Planned contract (proposals; confirm before implementation)
- POST /simulate (owner): {locationCell,hour,visibilityM,clear}; response {updatedOrders,...}. Validate range, require explicit simulated source.
- GET /reschedule/{id}?token=... and POST /reschedule/{id} (public only with verified expiring token): whitelist minimal public fields, no bearer required. Same-slot confirm is a distinct operation, no extra booking. Atomic new/old slot and version guard. Coordinates required for a changed address.
- GET /agent/orders?date=... (agent): assigned deliveries only; agents are identified by `id` (Cognito `sub` in AWS mode, UUID in local mode); the owner assigns by `agentId` or `agentUsername`.
- POST /sync (agent): {events:[{eventId,orderId,expectedVersion,type,reason,deviceTime}]}; check assignment, deduplicate, process device order, conflicts explicit.
- POST /routes/plan (owner): {date,agentId,...}; outputs ordered stops, distanceKm, source, warnings. Preserve slots first, distinguish fallback.
- Implement notification publishing/consumption via durable outbox or order stream; dedupe / retries discussed in Phase 5.

## Coordination
Person 1 owns backend/src and template.yaml; Person 2 owns frontend/src and amplify.yml. Review contract together before changing route or schema. Person 2 mocks proposed responses until Person 1 delivers endpoints. Do not implement the same file in separate branches simultaneously.
