"""Create (or update) an Amazon Cognito user and put them in the `owner` or `agent` group.

Usage (after `sam deploy`; credentials come from your AWS profile):
    python scripts/create_cognito_user.py --pool-id ap-south-1_XXXX --username asha --role owner \
        --name "Asha Verma"            # prompts for the password

The pool is admin-create-only, so this is how accounts are provisioned. The password is set as permanent
so the user can sign in straight away through POST /api/auth/login.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pool-id", default=os.getenv("COGNITO_USER_POOL_ID"), required=not os.getenv("COGNITO_USER_POOL_ID"))
    parser.add_argument("--username", required=True)
    parser.add_argument("--role", choices=["owner", "agent"], required=True)
    parser.add_argument("--name", default=None, help="Display name (stored as the `name` attribute)")
    parser.add_argument("--region", default=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "ap-south-1")
    parser.add_argument("--password", default=None, help="Omit to be prompted (recommended; avoids shell history)")
    args = parser.parse_args(argv)

    import boto3
    from botocore.exceptions import ClientError

    password = args.password or getpass.getpass("Password (min 12 chars, upper/lower/number/symbol): ")
    idp = boto3.client("cognito-idp", region_name=args.region)
    attrs = [{"Name": "name", "Value": args.name or args.username}]
    try:
        idp.admin_create_user(
            UserPoolId=args.pool_id, Username=args.username, UserAttributes=attrs, MessageAction="SUPPRESS",
        )
        action = "created"
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "UsernameExistsException":
            raise
        idp.admin_update_user_attributes(UserPoolId=args.pool_id, Username=args.username, UserAttributes=attrs)
        action = "updated"
    idp.admin_set_user_password(UserPoolId=args.pool_id, Username=args.username, Password=password, Permanent=True)

    other = "agent" if args.role == "owner" else "owner"
    try:
        idp.admin_remove_user_from_group(UserPoolId=args.pool_id, Username=args.username, GroupName=other)
    except ClientError:
        pass
    idp.admin_add_user_to_group(UserPoolId=args.pool_id, Username=args.username, GroupName=args.role)
    print(f"User '{args.username}' {action} and added to group '{args.role}'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
