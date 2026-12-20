"""Pure validation and domain rules. Dates/slots are local Asia/Kolkata."""
import csv
import io
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import uuid4

CSV_FIELDS = ("name", "contact", "address", "lat", "lng", "date", "slotStart")
MAX_ROWS = 50

class InputError(ValueError):
    pass

def required_text(data, key, limit):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise InputError(f"{key} must be non-empty and at most {limit} characters")
    return value.strip()

def iso_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise InputError("date must be YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise InputError("date is invalid") from exc
    return value

def coord(value, field, limit):
    try:
        answer = Decimal(str(value))
        if not answer.is_finite() or not -limit <= answer <= limit:
            raise ValueError
        # Normalise arbitrary precision to six decimal places.
        return answer.quantize(Decimal("0.000001"))
    except (InvalidOperation, ValueError, TypeError):
        raise InputError(f"{field} must be a number between {-limit} and {limit}") from None

def make_order(data):
    if not isinstance(data, dict):
        raise InputError("Expected an order object")
    day = iso_date(data.get("date"))
    slot = required_text(data, "slotStart", 5)
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", slot):
        raise InputError("slotStart must be HH:MM (24-hour IST)")
    contact = required_text(data, "contact", 25)
    if not re.fullmatch(r"[+0-9 ()-]{7,25}", contact) or not 7 <= len(re.sub(r"\D", "", contact)) <= 15:
        raise InputError("contact must be a valid phone-number format")
    now = datetime.now(timezone.utc).isoformat()
    sample = data.get("sample", False)
    if not isinstance(sample, bool):
        raise InputError("sample must be boolean")
    return {
        "orderId": str(uuid4()),
        "name": required_text(data, "name", 100),
        "contact": contact,
        "address": required_text(data, "address", 300),
        "lat": coord(data.get("lat"), "lat", 90),
        "lng": coord(data.get("lng"), "lng", 180),
        "date": day, "slotStart": slot,
        "status": "pending", "risk": "unknown", "riskScore": None,
        "riskReason": ["No forecast has been evaluated yet."],
        "failedAttempts": 0, "customerConfirmed": False, "version": 1,
        "isSample": sample, "createdAt": now, "updatedAt": now,
    }

def parse_csv(content, sample=False):
    if not isinstance(content, str) or not content.strip():
        raise InputError("csv must be a non-empty string")
    if not isinstance(sample, bool):
        raise InputError("sample must be boolean")
    if len(content.encode("utf-8")) > 100_000:
        raise InputError("CSV exceeds 100 KB")
    reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")), strict=True)
    orders, errors = [], []
    try:
        if not reader.fieldnames or set(reader.fieldnames) != set(CSV_FIELDS) or len(reader.fieldnames) != len(CSV_FIELDS):
            raise InputError("CSV header must contain exactly: " + ",".join(CSV_FIELDS))
        for i, row in enumerate(reader, start=2):
            if len(orders) + len(errors) >= MAX_ROWS:
                raise InputError(f"CSV is limited to {MAX_ROWS} orders per upload")
            try:
                if None in row or any(v is None for v in row.values()):
                    raise InputError("Incorrect number of CSV columns")
                orders.append((i, make_order({**row, "sample": sample})))
            except InputError as exc:
                errors.append({"row": i, "error": str(exc)})
    except csv.Error as exc:
        raise InputError("Invalid CSV format") from exc
    if not orders and not errors:
        raise InputError("CSV contains no orders")
    return orders, errors
