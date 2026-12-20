# LastMileIQ

**Tomorrow's fog is in today's forecast. LastMileIQ moves the delivery before the rider leaves.**

**Live app:** https://main.d1bvvibfe6v2ou.amplifyapp.com · **Repo:** https://github.com/adi0206-hue/LastMileIQ · **Team:** [TEAM NAME AND MEMBERS]

> ### Try it in 90 seconds
> 1. Open the live app and sign in as the owner: `owner-demo` / `OwnerDemo!2026`.
> 2. Set the date to **22 December 2026**. These are sample Agra deliveries, with simulated fog on the 9 AM slot.
> 3. Open a high-risk order to see why it was flagged, then create its reschedule link and open it as the customer.

## The problem

It is 9 AM in Agra in December. A small seller has fifteen parcels going out, and visibility is 150 metres. The rider leaves anyway, because nobody looked at the forecast slot by slot. Some parcels arrive late, some come back, and someone has ridden through dense fog to find that out.

This is happening right now. On 17 December, fog-hit Delhi airport had [184 departures delayed and 33 cancelled by 11 AM](https://www.thedailyjagran.com/india/news/delhi-weather-dense-fog-disrupts-air-rail-traffic-184-flights-delayed-33-cancelled-imd-issues-forecast-10340361). On 20 December, the day we submitted, visibility fell to [zero in parts of Lucknow](https://english.dainikjagranmpcg.com/states/uttar-pradesh/up-weather-dense-fog-zero-visibility-in-lucknow/article-52828). On the roads, foggy and misty weather was recorded in [37,513 accidents and 17,015 deaths in 2025](https://www.dynamitenews.com/national/india-road-accident-deaths-2025-21-deaths-every-hour), according to a news report citing the road transport ministry.

Airlines and railways replan around fog. A small seller with one rider has no tool for it.

## Who it is for

| Who | What they get |
|---|---|
| **The seller** | A list of which deliveries are at risk tomorrow, why, and what to do about each |
| **The customer** | A private link to pick a clearer slot, with no app and no login |
| **The rider** | A fog-aware route, and a delivery list that keeps working without signal |

## What it does

1. **Spots the risk.** The seller uploads a CSV of orders. LastMileIQ matches each address and slot to the hourly visibility forecast and scores it. Every score comes with its reasons, such as "visibility 150m (<200m): +60".
2. **Fixes it with the customer.** For a high-risk order, the seller creates a single-use link that expires. The customer sees open slots ranked by visibility and remaining capacity, picks one, and the order moves. A full slot cannot be overbooked.
3. **Plans the route.** Stops are ordered using road distances, without breaking any promised slot, and extra minutes are added where fog is expected.
4. **Survives lost signal.** The rider can mark an order dispatched while offline. The update waits on the phone and syncs on reconnect, and sending it twice does not apply it twice.

## How we built it

- **Frontend:** React and Vite, installable as a PWA, with IndexedDB holding the rider's offline updates.
- **Backend:** Python and FastAPI running on AWS Lambda.
- **Scoring is rules, not AI.** A seller has to trust the score enough to call a customer, so it is plain arithmetic that anyone can check. The same code runs on a laptop and in Lambda.
- **One template.** The backend is a single AWS SAM template. Our tests create their DynamoDB tables from that same file, so the code and the deployed tables stay in step.
- **117 automated tests:** 77 backend and 40 frontend. One backend test depends on the time of day and fails when run in the evening; the other 116 pass at any hour we have tried. The whole app also runs locally without an AWS account.

## Where AWS fits, and where to see it in the video

| Service | Its job in LastMileIQ | Video |
|---|---|---|
| **AWS Amplify Hosting** | Serves the web app | 0:00 |
| **Amazon Cognito** | Signs people in and separates sellers from riders | 0:00 |
| **Amazon API Gateway** | Receives every request from the app | 0:21 |
| **AWS Lambda** (3 functions) | Runs the API, scores risk, and sends alerts | 0:21, 0:39, 1:38 |
| **Amazon DynamoDB** (7 tables) | Stores orders and forecasts, and enforces slot limits with conditional writes | 0:31 |
| **Amazon Location Service** | Supplies road distances for route planning | 1:09 |
| **Amazon SQS** and a dead-letter queue | Holds alerts, and keeps any that fail three times | 1:38 |
| **Amazon SNS** | Publishes high-risk alerts | 1:38 |
| **Amazon CloudWatch** | Keeps logs, and has an alarm on the dead-letter queue | 1:49 |
| **AWS SAM** (open source) and **CloudFormation** | Deploys the whole backend as one stack | 1:54 |

The app's [public health check](https://dxqbicwaui.execute-api.ap-southeast-2.amazonaws.com/api/health) shows which AWS services are active.

## What broke, and what we learned

- **Longer routes quietly lost their road distances.** Our route calculator accepts at most 10 points per request, so any route over nine stops fell back to straight-line distance. Small tests never showed it. We now split the request into 10 × 10 blocks, and a 20-stop route on the live app uses road distances.
- **Our planned region was blocked.** We had planned on Mumbai, but our AWS organisation's policy allowed only Sydney. Because everything was in one template, moving meant changing the region and not rebuilding the stack.
- **Lambda does not stay awake.** Our hourly weather refresh worked on a laptop, but a background timer cannot run reliably inside Lambda. For now, the seller refreshes the forecast with a button.

## Honest limits

- Orders and customers are sample data. We have not run this with a real seller, so we make no claim about deliveries saved.
- Forecasts come from Open-Meteo. The fog in the demo is simulated, and the app labels it as simulated.
- Risk points and fog delays are our own estimates, not a published standard.
- Alerts are published to SNS, but no phone or email is subscribed in the demo. The seller shares the reschedule link themselves.
- The notifications page can still show an alert as pending after it has been published.

## What's next

1. Refresh forecasts automatically with Amazon EventBridge Scheduler.
2. Send the reschedule link straight to the customer, in Hindi and English.
3. Pilot with one seller for a few foggy weeks, and compare failed deliveries before and after.

## AI tools used

- **Google Antigravity:** frontend, offline sync, frontend tests and documentation.
- **Claude Code:** AWS deployment, live testing, the route-splitting fix, recording the demo video, and drafting this writeup.
- **Amazon Polly:** the voice in the demo video.

The app itself does not use AI when it runs.

## Credits

Weather data by [Open-Meteo](https://open-meteo.com) (CC BY 4.0). Maps use Leaflet with © OpenStreetMap contributors. Other libraries are listed in the repo's `requirements.txt` and `package.json`.
