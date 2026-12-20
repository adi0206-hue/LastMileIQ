# LastMileIQ structured AI coding prompts

Use the common context at the start of each coding-agent conversation. Then paste ONLY the prompt for your role and phase. Ask for exact changed paths, complete file contents or changes in the checked-out branch, commands, tests, and a concise summary. Run tests and commit after each stage. Never paste secrets.

## Prompt 0 — shared context (paste first, both people)

```
You are contributing to LastMileIQ, a weather-aware last-mile delivery hackathon app. Read README.md, docs/API_CONTRACT.md, docs/TEAM_PLAN.md, template.yaml and git status before editing. Use the existing Phase 1 starter, not a fresh unrelated codebase.

Stack: React + Vite on AWS Amplify Hosting; Lambda Python 3.12; API Gateway HTTP API v2; DynamoDB Orders, Slots, OrderEvents, Forecasts; SQS, SNS, EventBridge, Cognito, CloudWatch; AWS SAM; Amazon Location Service. Use Asia/Kolkata dates/slots and UTC system timestamps. Clearly label simulated/sample/fallback data. No ML model: risk is rule-based.

Person 1 owns backend/src, backend/tests, template.yaml, scripts, data. Person 2 owns frontend/src, frontend PWA and amplify.yml. Do not change a teammate's files or break the shared API. Coordinate and request approval before changing database keys, schema, public API shape or infrastructure permissions. Never hardcode AWS secret keys, Cognito passwords, real customer details or tokens. Do not log PII. Keep IAM permissions least-privilege and validate roles on the backend.

Give a brief plan, inspect current files, implement the requested scope only, report exact changed paths, complete code when I request it, deployment/run commands and tests. Add focused regression cases. Test before committing; don't say an AWS feature was deployed or verified unless we actually tested it. Work in a feature branch. No unrelated styling churn.
```

## Prompt 1A — Person 1 foundation

```
Review the provided Phase 1 backend foundation. Do not recreate it. Explain template.yaml, validation.py, repository.py and handler.py. Validate SAM, run unittest, build and guide me through deploying lastmileiq-dev in ap-south-1, creating owner and agent Cognito groups/users and reading CloudFormation outputs. Verify owner-only POST /orders, POST /orders/import, GET /orders?date and GET /orders/{id}; validate CSV and audit events. Verify slot booking + order + create event are atomic and confirm a full slot returns 409. Use fake sample data. Only fix foundation bugs, provide the exact commands and report any untested cloud steps.
```

## Prompt 1B — Person 2 foundation

```
Review the provided React starter. Configure the existing Cognito pool using three VITE_ environment variables, sign in as owner and agent, test the add order form and import data/sample_orders.csv into the dashboard for 2026-12-20. Verify loading/errors/empty states and mobile layout. Run npm ci and npm run build; preserve the included lockfile unless dependencies change. Guide me through Amplify Hosting with frontend app root and exact CORS origin once Person 1 provides backend outputs. Do not change the backend, invent data or expose credentials. Keep the frontend visually clear.
```

## Prompt 2A — Person 1 weather + risk

```
Implement weather risk in a separate backend module plus handler, SAM function/routes and tests. Query Open-Meteo hourly visibility for each pending order's rounded location cell; EventBridge triggers hourly. Store forecast visibility, hour, cell, fetchedAt, TTL and source. Decide cell/hour format with teammate, preserve last live observation and separate overrides so clear can restore it; never classify missing forecasts as low. Expose owner-only POST /simulate and clear. Recalculate affected orders on forecast/override changes and use flags: visibility <200m =60, 200–500m inclusive =35, >500m =0; +10 per failed attempt, cap 20; +10 unconfirmed, +10 incomplete address. Cap total at 100. High >=60, medium 35–59, low <35. Store reasons and source, forecast age; unknown if no forecast. Include stale/failed API behavior and unit tests for 199/200/500/501, cap, missing data and owner auth. Demonstrate override -> high risk.
```

## Prompt 2B — Person 2 weather UI

```
Using agreed /simulate contract and expanded order responses, implement risk levels, score, reason list, visibility/source and forecast age on owner dashboard. Add high-risk count, fog visibility slider for a chosen location/hour, clear override and loading/error states. Never label unknown as low; visibly distinguish live, simulated and stale. Initially use a clearly labelled mock adapter until backend is available and remove/disable mock for real demo. Test high-risk changes and mobile layout.
```

## Prompt 3A — Person 1 customer API

```
Build secure expiring reschedule links for high-risk orders, with CSPRNG token and only token hash stored on Orders; do not log raw token, use constant-time compare and reasonable expiry, invalidate after successful use or issue policy, avoid exposing full customer records. Define a clear owner-only generation endpoint; GET /reschedule/{id}?token and POST /reschedule/{id} allow no-login token validation only. Rank eligible open slots with best available visibility then remaining capacity, report unknown visibility distinctly. Confirm current slot without double booking; move using one DynamoDB transaction that reserves new capacity, releases old slot, checks version/token and updates Order plus audit event; block full slot. Address correction requires new valid coordinates before routing. Recalculate risk after changes. Include expiration, invalid/used token, wrong order token, same-slot and concurrent full slot tests. Agree contract with Person 2 before edits.
```

## Prompt 3B — Person 2 customer UI

```
Implement a customer-accessible reschedule page with public token-based API calls, no Cognito login required on that page. Show current slot, recommendation reasons and availability, confirm, reschedule, or correct address with coordinates. Handle expiry/invalid tokens, full slot conflict and success; keep raw token out of logs and persistent storage. Dashboard owner gets generate/copy link and rescheduled count. Add SPA rewrite guidance for Amplify. Test on mobile with expired and valid links.
```

## Prompt 4A — Person 1 agent API

```
Implement backend-agent authorization and assignments: agents see only assigned deliveries; agree agentId (Cognito sub) and owner assignment flow. Add status transitions dispatched/delivered/failed and allowed failure reasons. For customer unavailable increment failedAttempts and offer reschedule; update risk. POST /sync accepts ordered device events with eventId, orderId, expectedVersion, type/reason/deviceTime. For each event, verify agent assignment, enforce valid transition/version, conditionally insert unique event (orderId,eventId) and update order atomically, return applied/duplicate/conflict/rejected results. Old updates cannot overwrite new ones. Test duplicates, retries, conflicts, unauthorized access, ordering and audit.
```

## Prompt 4B — Person 2 agent UI & PWA

```
Create agent's mobile delivery page with today/assigned order list, dispatch/delivered/failed actions and listed failure reasons. Implement a PWA manifest/service worker, cache app shell; keep sensitive delivery records in a scoped IndexedDB store only as needed for offline access, clear on logout. Queue actions locally with crypto.randomUUID eventId, expectedVersion and deviceTime; survive reload and independently track pending/synced/conflict state; sync on reconnect in order. Show explicit retry/conflict handling and never present unsynced updates as server-confirmed. Test Chrome offline/reconnect, duplicate response, conflict, logout cache cleanup.
```

## Prompt 5A — Person 1 reliability

```
Add reliable notifications using SQS -> Lambda -> SNS test email, queue redrive to DLQ after 3 receives, partial batch responses, visibility timeout appropriate to Lambda timeout, structured logs without PII and CloudWatch DLQ alarm. Use an agreed durable idempotency strategy for notification jobs and HTTP order create/CSV import keyed by owner+idempotency key and request hash; reject conflicting reuse. Avoid promising strict exactly-once delivery through standard SNS/SQS: document duplicate window or choose a demonstrably safe design, and prove duplicate handling with tests. Ensure notification enqueue/update failures are recoverable, e.g. outbox or stream design after schema review. Add demo-only configurable forced failure, never active by default or on production. Document test email subscription confirmation and DLQ verification. Test retries, dedupe, partial failure, replay, owner-only protection and no double booking.
```

## Prompt 5B — Person 2 reliability visibility

```
Wire stable idempotency keys into order create and CSV import; reuse the same key on retry of the same submission, create a new key for a genuinely new request. Show user-friendly partial import status and safe retry guidance. Build a compact reliability panel only if a real owner-only backend endpoint is agreed; do not fabricate queue counts. Otherwise prepare CloudWatch/SQS console screenshots for the demo. Show notification state and distinguish test failure from customer data.
```

## Prompt 6A — Person 1 routes

```
Implement POST /routes/plan owner-only, one day and agent, scheduled slots first. Ask for a depot and slot duration or agree demo assumptions. Use Amazon Location Service travel distances with IAM permissions and correct available regional API; fallback to Haversine straight-line distance clearly labelled. Optimize within time-compatible slot groups with nearest neighbour then 2-opt, preserve slot constraints, use a simple labelled fog delay heuristic, compute distance and late-risk warnings without claiming actual traffic-aware ETAs unless supported. Validate empty/one-stop, duplicate coordinates, fallback and slot order. Return stable ordering and source. Avoid unnecessary API cost; document route assumptions.
```

## Prompt 6B — Person 2 route and simulator integration

```
Expose owner route panel with chosen day/agent, planned ordered stops, total distance, source and late-risk warnings. Keep the route and weather risk connected: after applying or clearing fog, refresh risk and route from the backend; disable overlapping requests or ignore stale responses. Show fallback clearly. Use a simple ordered stop list or map only when real coordinates/source are available. Verify scenario fog off -> on -> reschedule -> route refresh.
```

## Prompt 7 — both people final check

```
Do not add unrelated features. Verify in the merged branch and deployed environment: owner login, valid CSV import, fog override -> high risk, customer link -> slot reschedule, route update, agent offline action -> reconnect and exactly-once state mutation, forced notification -> SQS DLQ, invalid/expired tokens, full slot, owner-only authorization. Check browser console, API failures, mobile UI, and all claims in README. Reset only dedicated synthetic demo data after explicit confirmation; do not delete unrelated records. Provide a 3-minute demo script and architecture diagram showing real deployed AWS services; state any fallback or unfinished feature honestly. Include final deployment and teardown commands. Run regression tests and production build; fix bugs only.
```
