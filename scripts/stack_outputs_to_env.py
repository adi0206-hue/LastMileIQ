"""Write backend/.env (and frontend/.env.local) from a deployed SAM stack's CloudFormation outputs.

Usage:
    python scripts/stack_outputs_to_env.py --stack-name lastmileiq [--region ap-south-1] [--profile lastmileiq]

This lets you run the FastAPI backend locally (python backend/run_local.py) against the real AWS resources,
and point the frontend at the deployed API. Existing files are never overwritten unless --force is passed.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]

# CloudFormation output key -> environment variable consumed by backend/src/config.py
OUTPUT_TO_ENV = {
    "OrdersTable": "ORDERS_TABLE",
    "SlotsTable": "SLOTS_TABLE",
    "EventsTable": "EVENTS_TABLE",
    "ForecastsTable": "FORECASTS_TABLE",
    "NotificationsTable": "NOTIFICATIONS_TABLE",
    "IdempotencyTable": "IDEMPOTENCY_TABLE",
    "UserPoolId": "COGNITO_USER_POOL_ID",
    "UserPoolClientId": "COGNITO_APP_CLIENT_ID",
    "RiskEngineFunctionName": "RISK_LAMBDA_FUNCTION_NAME",
    "NotificationQueueUrl": "NOTIFICATION_QUEUE_URL",
    "NotificationDLQUrl": "NOTIFICATION_DLQ_URL",
    "NotificationDLQAlarmName": "NOTIFICATION_DLQ_ALARM_NAME",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stack-name", required=True)
    parser.add_argument("--region", default=None)
    parser.add_argument("--profile", default=None)
    parser.add_argument("--force", action="store_true", help="Overwrite existing backend/.env and frontend/.env.local")
    args = parser.parse_args(argv)

    import boto3

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    region = session.region_name or "ap-south-1"
    stack = session.client("cloudformation").describe_stacks(StackName=args.stack_name)["Stacks"][0]
    outputs = {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
    missing = [k for k in OUTPUT_TO_ENV if k not in outputs]
    if missing:
        print(f"Stack is missing expected outputs: {', '.join(missing)}. Redeploy with the current template.yaml.", file=sys.stderr)
        return 1

    backend_env = ROOT_DIR / "backend" / ".env"
    frontend_env = ROOT_DIR / "frontend" / ".env.local"
    for target in (backend_env, frontend_env):
        if target.exists() and not args.force:
            print(f"{target} already exists; pass --force to overwrite.", file=sys.stderr)
            return 1

    lines = [
        f"# Generated from CloudFormation stack '{args.stack_name}'. Contains no secrets, but do not commit it.",
        "APP_MODE=aws",
        f"AWS_REGION={region}",
        "ALLOWED_ORIGINS=http://localhost:5173,http://127.0.0.1:5173",
        "ENABLE_AWS_CLOUDWATCH=true",
    ] + [f"{env}={outputs[key]}" for key, env in OUTPUT_TO_ENV.items()]
    backend_env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    frontend_env.write_text(
        f"VITE_API_BASE_URL={outputs['ApiUrl']}\nVITE_SHOW_DEMO_LOGIN=false\nVITE_DATA_MODE=api-only\n",
        encoding="utf-8",
    )
    print(f"Wrote {backend_env} and {frontend_env}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
