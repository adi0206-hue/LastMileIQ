# Two-person plan (December 17 to 20, 2026)

## Roles and file ownership

Person 1 — AWS/backend/algorithms (suggested Yash)
- template.yaml, backend/src/**, backend/tests/**, scripts/**, data/**.
- Cognito + IAM, DynamoDB transactions, all API handlers, SAM deployment.
- Weather integration and rule-based scorer, slot recommendations, secure customer tokens, agent sync/version checks, SQS/DLQ/SNS, route algorithm + Location fallback.

Person 2 — Frontend/product/testing
- frontend/**, amplify.yml, frontend PWA/IndexedDB, demo docs and UI tests.
- Login, owner dashboard, order form and upload; risk reasons/fog controls.
- Customer rescheduling UI; delivery agent workspace and offline queue.
- Notification monitor and route view; Amplify hosting setup.
- Prepare sample scenarios, screenshots, end-to-end tests, demo recording.

Shared: docs/API_CONTRACT.md (review both), root README (one editor per PR).
Person 1 alone deploys the shared AWS dev stack; Person 2 never needs Person 1's IAM credentials.
The roles can be swapped; the key is that each file has one primary owner.

## Time box

- Thu 17 Dec: Person 1 SAM + deployment + Cognito; Person 2 starter UI + npm build.
  Integrate Phase 1 before starting Phase 2. Both verify basic sample upload.
- Fri 18 Dec AM: Person 1 weather scoring + simulator; Person 2 risk badges, fog controls.
  PM: Person 1 slot/token transactions; Person 2 customer page.
- Sat 19 Dec AM: Person 1 sync/agent APIs; Person 2 agent screen + offline IndexedDB.
  PM: Person 1 SQS/SNS/DLQ + route algorithm; Person 2 monitor + route panel; integration.
- Sun 20 Dec: bug fixes, full end-to-end test, deploy, screenshots/demo video/README; no new features.

## Merge order / branches
1. chore/bootstrap (shared starter -> main)
2. feat/weather-api + feat/weather-ui
3. feat/customer-api + feat/customer-ui
4. feat/agent-api + feat/agent-pwa
5. feat/reliability-api + feat/reliability-ui
6. feat/route-api + feat/route-ui
7. fix/demo-ready (each person touches only owned files where possible)

Use separate branches from same updated main; open PRs and review. Backend contract precedes the UI merged integration. Person 2 can build mock adapters in their own branch while waiting.

```powershell
git switch main
git pull origin main
git switch -c feat/weather-api
# edit assigned files
git status
git add backend template.yaml
git commit -m "feat: add fog risk scoring API"
git push -u origin feat/weather-api
```
After GitHub PR merges:
```powershell
git switch main
git pull origin main
git switch -c feat/customer-api
```
Person 2 analogously stages frontend and amplify.yml, using their own branch names.
If remote main changed during work, commit local work, then merge origin/main into feature branch and resolve conflicts before pushing; never force-push a teammate's changes.

## Priority if time runs out
P0: reliable Phase 1 + fog scoring/demo override + secure reschedule and capacity + reproducible demo.
P1: agent status + offline sync, SQS/DLQ proof.
P2: route optimization + labelled fallback and polish.
Do not claim omitted features are implemented. Weather scorer is a rule engine, not machine learning.
