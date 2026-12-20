"""Shared moto helpers: build DynamoDB tables straight from template.yaml, Cognito pool, JWKS resolver."""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path
from typing import Any

import boto3
import yaml

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "backend" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

REGION = "ap-south-1"


class _CfnLoader(yaml.SafeLoader):
    """Loads CloudFormation YAML, turning short-form intrinsics (!Ref, !Sub...) into plain values."""


def _intrinsic(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)


_CfnLoader.add_multi_constructor("!", _intrinsic)


def load_template() -> dict[str, Any]:
    return yaml.load((ROOT_DIR / "template.yaml").read_text(encoding="utf-8"), Loader=_CfnLoader)


def create_tables_from_template() -> dict[str, str]:
    """Create every AWS::DynamoDB::Table in template.yaml in moto. Returns {logicalId: tableName}."""
    ddb = boto3.client("dynamodb", region_name=REGION)
    names: dict[str, str] = {}
    for logical_id, resource in load_template()["Resources"].items():
        if resource["Type"] != "AWS::DynamoDB::Table":
            continue
        props = resource["Properties"]
        table_name = f"test-{logical_id}"
        kwargs: dict[str, Any] = {
            "TableName": table_name,
            "BillingMode": "PAY_PER_REQUEST",
            "AttributeDefinitions": props["AttributeDefinitions"],
            "KeySchema": props["KeySchema"],
        }
        if props.get("GlobalSecondaryIndexes"):
            kwargs["GlobalSecondaryIndexes"] = props["GlobalSecondaryIndexes"]
        ddb.create_table(**kwargs)
        names[logical_id] = table_name
    return names


def moto_signing_key_resolver(_token: str) -> Any:
    """Return moto's public RSA key so JWTs minted by moto's Cognito verify for real."""
    import jwt
    import moto

    path = Path(moto.__file__).parent / "cognitoidp" / "resources" / "jwks-public.json.gz"
    jwks = json.loads(gzip.decompress(path.read_bytes()))
    return jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwks["keys"][0]))


def create_cognito_pool(users: dict[str, tuple[str, str]]) -> tuple[str, str]:
    """Create pool + client + owner/agent groups + users {username: (password, group)}."""
    idp = boto3.client("cognito-idp", region_name=REGION)
    pool_id = idp.create_user_pool(PoolName="lastmileiq-test")["UserPool"]["Id"]
    client_id = idp.create_user_pool_client(
        UserPoolId=pool_id,
        ClientName="web",
        ExplicitAuthFlows=["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"],
    )["UserPoolClient"]["ClientId"]
    for group in ("owner", "agent"):
        idp.create_group(UserPoolId=pool_id, GroupName=group)
    for username, (password, group) in users.items():
        idp.admin_create_user(
            UserPoolId=pool_id,
            Username=username,
            TemporaryPassword="Temp#Pass12345",
            UserAttributes=[{"Name": "name", "Value": username.title()}],
        )
        idp.admin_set_user_password(UserPoolId=pool_id, Username=username, Password=password, Permanent=True)
        if group:
            idp.admin_add_user_to_group(UserPoolId=pool_id, Username=username, GroupName=group)
    return pool_id, client_id
