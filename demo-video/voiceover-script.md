# LastMileIQ demo video script

Length: 2:13. Times are when each part starts.

## 0:00 Login page, then owner dashboard

Every winter, fog across North India makes last-mile deliveries late, risky, or impossible. LastMileIQ predicts that risk, and helps businesses act before a delivery fails. The app is live on AWS, hosted on Amplify. Sign-in is handled by Amazon Cognito, with separate roles for owners and delivery agents.

## 0:21 CSV import

As the owner, I import a day of fifteen sample deliveries in Agra. The request goes through Amazon API Gateway, to our backend running on AWS Lambda.

## 0:31 DynamoDB query (AWS CLI)

And here is the proof. This command queries Amazon DynamoDB directly, and the orders we just imported are stored there.

## 0:39 Live forecast and fog simulation

Next, we pull the live weather forecast. Then we simulate dense fog, with one hundred and fifty metres of visibility, for the nine AM slot. A separate Lambda function rescores every affected delivery, and the dashboard shows the high-risk orders, with the reasons.

## 0:55 Reschedule link

For a high-risk order, the owner creates a secure, single-use link for the customer.

## 1:01 Customer portal

The customer needs no login. They see slots ranked by visibility and capacity, choose a clearer one, and the delivery is rescheduled.

## 1:09 Agent assignment and route map

For route planning, we switch to another day of sample deliveries. The owner assigns an agent, and plans the route. Amazon Location Service provides real road distances, and the planner adds delays for fog.

## 1:24 Agent app, offline then online

This is the delivery agent's view. Here, the agent loses network. They can still mark an order as dispatched, and it is queued on the device. When the connection returns, it syncs automatically, without duplicates.

## 1:38 Notifications panel

High-risk alerts go to Amazon SQS. A Lambda worker picks them up, and publishes them to Amazon SNS. Failed messages go to a dead-letter queue, watched by a CloudWatch alarm.

## 1:49 CloudWatch logs (AWS CLI)

These are the worker's real CloudWatch logs, showing alerts published to SNS.

## 1:54 CloudFormation resources (AWS CLI)

The whole backend is defined in one AWS SAM template, and deployed as a single CloudFormation stack. These are the live resources.

## 2:03 Health check, then dashboard

The health check confirms that every service is running on AWS. This is LastMileIQ. Safer, smarter deliveries, even in the fog. Thank you for watching.
