"""DynamoDB persistence. Each create atomically books a slot and writes an audit event."""
import os
from datetime import datetime, timezone
from uuid import uuid4

class SlotFull(Exception):
    pass

class Repository:
    def __init__(self):
        import boto3
        from boto3.dynamodb.types import TypeSerializer
        self.db = boto3.resource("dynamodb")
        self.client = boto3.client("dynamodb")  # Low-level client; values are serialized below.
        self.serialize = TypeSerializer().serialize
        self.orders = os.environ["ORDERS_TABLE"]
        self.slots = os.environ["SLOTS_TABLE"]
        self.events = os.environ["EVENTS_TABLE"]
        self.capacity = int(os.environ.get("DEFAULT_SLOT_CAPACITY", "8"))

    def item(self, value):
        return {k: self.serialize(v) for k, v in value.items()}

    def create(self, order, actor):
        from botocore.exceptions import ClientError
        event = {
            "orderId": order["orderId"], "eventId": str(uuid4()),
            "type": "created", "actor": actor,
            "deviceTime": None, "serverTime": datetime.now(timezone.utc).isoformat(),
        }
        try:
            self.client.transact_write_items(TransactItems=[
                {"Put": {"TableName": self.orders, "Item": self.item(order),
                         "ConditionExpression": "attribute_not_exists(#id)",
                         "ExpressionAttributeNames": {"#id": "orderId"}}},
                {"Put": {"TableName": self.events, "Item": self.item(event),
                         "ConditionExpression": "attribute_not_exists(#id)",
                         "ExpressionAttributeNames": {"#id": "eventId"}}},
                {"Update": {
                    "TableName": self.slots,
                    "Key": self.item({"date": order["date"], "slotStart": order["slotStart"]}),
                    "UpdateExpression": "SET #cap = if_not_exists(#cap, :capacity) ADD #booked :one",
                    "ConditionExpression": "attribute_not_exists(#booked) OR #booked < #cap",
                    "ExpressionAttributeNames": {"#cap": "capacity", "#booked": "booked"},
                    "ExpressionAttributeValues": self.item({":capacity": self.capacity, ":one": 1}),
                }},
            ])
        except ClientError as exc:
            reasons = exc.response.get("CancellationReasons", [])
            if (exc.response.get("Error", {}).get("Code") == "TransactionCanceledException"
                    and len(reasons) > 2 and reasons[2].get("Code") == "ConditionalCheckFailed"):
                raise SlotFull("Selected slot is full") from exc
            raise
        return order

    def get(self, order_id):
        return self.db.Table(self.orders).get_item(Key={"orderId": order_id}, ConsistentRead=True).get("Item")

    def list_by_date(self, day):
        from boto3.dynamodb.conditions import Key
        table = self.db.Table(self.orders)
        query = {"IndexName": "DateSlotIndex", "KeyConditionExpression": Key("date").eq(day)}
        items = []
        while True:
            page = table.query(**query)
            items.extend(page["Items"])
            if not page.get("LastEvaluatedKey"):
                return items
            query["ExclusiveStartKey"] = page["LastEvaluatedKey"]
