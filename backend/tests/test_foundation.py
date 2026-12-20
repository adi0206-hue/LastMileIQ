import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from validation import make_order, parse_csv, InputError
from handler import dispatch
from repository import SlotFull

ORDER = {"name": "Sample A", "contact": "0000000001", "address": "Demo address",
         "lat": 27.17, "lng": 78.01, "date": "2026-12-20", "slotStart": "09:00"}

class FakeRepo:
    def __init__(self):
        self.orders = {}
    def create(self, order, actor):
        if len(self.orders) >= 8:
            raise SlotFull("Selected slot is full")
        self.orders[order["orderId"]] = order
        return order
    def list_by_date(self, day):
        return [o for o in self.orders.values() if o["date"] == day]
    def get(self, key):
        return self.orders.get(key)

def request(route, payload=None, role="owner", **kwargs):
    return {"routeKey": route, "body": json.dumps(payload or {}),
            "requestContext": {"authorizer": {"jwt": {"claims": {
                "sub": "user-1", "cognito:groups": f"[{role}]", "token_use": "access"
            }}}}, **kwargs}

class FoundationTest(unittest.TestCase):
    def setUp(self):
        self.repo = FakeRepo()
        self.run_api = lambda event: dispatch(event, lambda: self.repo)
    def test_valid_and_unknown(self):
        item = make_order(ORDER)
        self.assertEqual(item["risk"], "unknown")
        self.assertEqual(item["version"], 1)
        self.assertEqual(item["status"], "pending")
    def test_invalid(self):
        for updates in ({"lat": 91}, {"lng": "NaN"}, {"date": "2026-02-30"},
                        {"slotStart": "24:00"}, {"name": ""}, {"contact": "123"}):
            with self.subTest(updates=updates), self.assertRaises(InputError):
                make_order({**ORDER, **updates})
    def test_owner_create_and_list(self):
        result = self.run_api(request("POST /orders", ORDER))
        self.assertEqual(result["statusCode"], 201)
        data = self.run_api(request("GET /orders", queryStringParameters={"date": ORDER["date"]}))
        self.assertEqual(json.loads(data["body"])["counts"], {"total": 1, "delivered": 0})
    def test_owner_detail(self):
        created = json.loads(self.run_api(request("POST /orders", ORDER))["body"])
        result = self.run_api(request("GET /orders/{id}", pathParameters={"id": created["orderId"]}))
        self.assertEqual(result["statusCode"], 200)
    def test_agent_forbidden(self):
        self.assertEqual(self.run_api(request("POST /orders", ORDER, role="agent"))["statusCode"], 403)
    def test_full_slot_response(self):
        for _ in range(8):
            self.assertEqual(self.run_api(request("POST /orders", ORDER))["statusCode"], 201)
        self.assertEqual(self.run_api(request("POST /orders", ORDER))["statusCode"], 409)
    def test_sample_csv(self):
        csv_file = Path(__file__).resolve().parents[2] / "data" / "sample_orders.csv"
        rows, errors = parse_csv(csv_file.read_text(), True)
        self.assertEqual(len(rows), 15)
        self.assertFalse(errors)
        self.assertTrue(rows[0][1]["isSample"])
    def test_invalid_csv_no_write(self):
        text = "name,contact,address,lat,lng,date,slotStart\nA,0000000001,Demo,99,78,2026-12-20,09:00"
        result = self.run_api(request("POST /orders/import", {"csv": text}))
        self.assertEqual(result["statusCode"], 400)
        self.assertFalse(self.repo.orders)

if __name__ == "__main__":
    unittest.main()
