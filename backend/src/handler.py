"""HTTP API v2 Lambda entrypoint. API Gateway verifies the JWT; this checks the role."""
import base64
import json
import logging
import re
from decimal import Decimal
from repository import Repository, SlotFull
from validation import InputError, iso_date, make_order, parse_csv

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.INFO)

def json_default(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")

def response(code, payload):
    return {"statusCode": code, "headers": {"content-type": "application/json"},
            "body": json.dumps(payload, default=json_default)}

def body(event):
    raw = event.get("body") or "{}"
    try:
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(raw).decode("utf-8")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError
        return payload
    except (ValueError, UnicodeError, TypeError):
        raise InputError("Expected a valid JSON object") from None

def claims(event):
    return event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})

def owner(event):
    c = claims(event)
    groups = c.get("cognito:groups", [])
    if isinstance(groups, str):
        groups = re.findall(r"[\w-]+", groups)
    return c.get("sub") and c.get("token_use") == "access" and isinstance(groups, list) and "owner" in groups

def dispatch(event, repo_factory=Repository):
    if not owner(event):
        return response(403, {"error": "Owner access required"})
    actor = claims(event)["sub"]
    route = event.get("routeKey")
    try:
        if route == "POST /orders":
            order = make_order(body(event))
            return response(201, repo_factory().create(order, actor))
        if route == "POST /orders/import":
            payload = body(event)
            orders, errors = parse_csv(payload.get("csv"), payload.get("sample", False))
            if errors:
                return response(400, {"error": "CSV validation failed; no orders created", "rows": errors})
            repo = repo_factory()
            created = []
            for line, order in orders:
                try:
                    created.append(repo.create(order, actor)["orderId"])
                except SlotFull as exc:
                    errors.append({"row": line, "error": str(exc)})
                except Exception:
                    LOG.exception("csv_row_write_failed row=%s", line)
                    errors.append({"row": line, "error": "Write result uncertain; inspect orders before retrying"})
            return response(200, {"created": len(created), "orderIds": created, "errors": errors})
        if route == "GET /orders":
            day = iso_date((event.get("queryStringParameters") or {}).get("date"))
            items = repo_factory().list_by_date(day)
            items.sort(key=lambda item: (item["slotStart"], item["orderId"]))
            return response(200, {"items": items, "counts": {
                "total": len(items), "delivered": sum(x["status"] == "delivered" for x in items)
            }})
        if route == "GET /orders/{id}":
            order_id = (event.get("pathParameters") or {}).get("id")
            if not order_id:
                raise InputError("Missing order id")
            order = repo_factory().get(order_id)
            return response(200, order) if order else response(404, {"error": "Order not found"})
        return response(404, {"error": "Route not found"})
    except InputError as exc:
        return response(400, {"error": str(exc)})
    except SlotFull as exc:
        return response(409, {"error": str(exc)})

def lambda_handler(event, context):
    try:
        return dispatch(event)
    except Exception:
        LOG.exception("request_failed request_id=%s", getattr(context, "aws_request_id", "unknown"))
        return response(500, {"error": "Internal server error"})
