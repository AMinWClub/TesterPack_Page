"""MongoDB aggregation and safe per-row matching.

IMPORTANT: This project assumes date_paid is a UTC ISO-8601 STRING (as provided in
sample orders). Both bounds use UTC string comparisons for an efficient index range
scan. If the underlying schema changes to BSON Date, adjust the $match bounds.
"""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import re
from zoneinfo import ZoneInfo

from bson.decimal128 import Decimal128
from pymongo import MongoClient

from .calendar import iter_dates
from .config import Settings
from .normalization import normalize_utm
from .schemas import RowFilter, RowTotals

TEHRAN = ZoneInfo("Asia/Tehran")
UTC = timezone.utc


_clients: list[MongoClient] = []


@lru_cache
def mongo_client(uri: str) -> MongoClient:
    client = MongoClient(uri, serverSelectionTimeoutMS=10000, appname="utm-daily-sales")
    _clients.append(client)
    return client


def close_mongo_clients() -> None:
    for client in _clients:
        client.close()
    _clients.clear()
    mongo_client.cache_clear()


def utc_bounds(start_day: date, end_day: date) -> tuple[str, str]:
    """Inclusive Tehran start day, exclusive day after end, as UTC ISO strings."""
    left = datetime.combine(start_day, datetime.min.time(), tzinfo=TEHRAN)
    right = datetime.combine(end_day + timedelta(days=1), datetime.min.time(), tzinfo=TEHRAN)
    # Match ISO strings with or without fractional seconds at an exact boundary.
    return (
        left.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S"),
        right.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S"),
    )


def build_pipeline(start_day: date, end_day: date, *, include_counts: bool = True) -> list[dict]:
    utc_start, utc_end = utc_bounds(start_day, end_day)
    return [
        {"$match": {
            "date_paid": {"$gte": utc_start, "$lt": utc_end},
            "state": {"$ne": "cancelled"},  # NOT the `status` field.
        }},
        {"$set": {
            "_report_paid": {"$dateFromString": {
                "dateString": "$date_paid", "onError": None, "onNull": None,
            }},
            "_report_total": {"$convert": {
                "input": "$total", "to": "decimal", "onError": None, "onNull": None,
            }},
        }},
        {"$group": {
            "_id": {
                "day": {"$dateToString": {
                    "format": "%Y-%m-%d", "date": "$_report_paid",
                    "timezone": "Asia/Tehran", "onNull": None,
                }},
                "source": "$utm_source",
                "medium": "$utm_medium",
                "campaign": "$utm_campaign",
                "discount_code": "$discount_code",
                **({"phone": "$phone"} if include_counts else {}),
            },
            **({"order_count": {"$sum": 1}} if include_counts else {}),
            "total": {"$sum": {"$ifNull": ["$_report_total", Decimal128("0")]}},
            "bad_total_count": {"$sum": {"$cond": [{"$eq": ["$_report_total", None]}, 1, 0]}},
            "bad_date_count": {"$sum": {"$cond": [{"$eq": ["$_report_paid", None]}, 1, 0]}},
        }},
    ]


def _decimal(value: object) -> Decimal:
    if isinstance(value, Decimal128):
        value = value.to_decimal()
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("MongoDB returned invalid total") from exc
    if not result.is_finite():
        raise ValueError("MongoDB returned non-finite total")
    return result


def _decimal_string(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value, "f")


def normalize_customer_phone(value: object) -> str | None:
    """Canonical Iranian mobile number; unknown numbers are not customers."""
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    phone = normalize_utm(str(value))
    # Allow common formatting but never strip arbitrary letters or extensions.
    phone = re.sub(r"[\s()\-]", "", phone)
    if phone.startswith("+98"):
        phone = phone[3:]
    elif phone.startswith("0098"):
        phone = phone[4:]
    elif len(phone) == 12 and phone.startswith("98"):
        phone = phone[2:]
    if re.fullmatch(r"9[0-9]{9}", phone):
        phone = "0" + phone
    return phone if re.fullmatch(r"09[0-9]{9}", phone) else None


def _report_by_row(
    collection, rows: list[RowFilter], start_day: date, end_day: date, max_time_ms: int,
    *, include_counts: bool,
) -> dict[int, RowTotals]:
    """One aggregation; UTM OR literal substring regex for discount_code.

    Source is required; missing medium and/or campaign are wildcards.
    A bucket matching UTM and discount is counted once per sheet row.
    """
    days = [day.isoformat() for day in iter_dates(start_day, end_day)]
    full_key_to_rows: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    source_medium_to_rows: dict[tuple[str, str], list[int]] = defaultdict(list)
    source_campaign_to_rows: dict[tuple[str, str], list[int]] = defaultdict(list)
    source_only_to_rows: dict[str, list[int]] = defaultdict(list)
    discount_to_rows: dict[str, list[int]] = defaultdict(list)
    results: dict[int, dict[str, Decimal]] = {row.row: defaultdict(Decimal) for row in rows}
    orders: dict[int, dict[str, int]] = {row.row: defaultdict(int) for row in rows}
    customers: dict[int, dict[str, set[str]]] = {row.row: defaultdict(set) for row in rows}

    for row in rows:
        source, medium, campaign = map(
            normalize_utm, (row.source, row.medium, row.campaign)
        )
        if medium and campaign:
            full_key_to_rows[(source, medium, campaign)].append(row.row)
        elif medium:
            source_medium_to_rows[(source, medium)].append(row.row)
        elif campaign:
            source_campaign_to_rows[(source, campaign)].append(row.row)
        else:
            source_only_to_rows[source].append(row.row)
        code = normalize_utm(row.discount_code)
        if code:
            discount_to_rows[code].append(row.row)

    # Re-escape user-entered codes: a dot, bracket, etc. is literal, not a regex
    # operator. This makes case-insensitive substring matching safe and stable.
    discount_patterns = [
        (re.compile(re.escape(code), re.IGNORECASE), matching_rows)
        for code, matching_rows in discount_to_rows.items()
    ]

    if rows:
        for group in collection.aggregate(
            build_pipeline(start_day, end_day, include_counts=include_counts),
            allowDiskUse=True, maxTimeMS=max_time_ms
        ):
            keys = group["_id"]
            src = normalize_utm(keys.get("source"))
            med = normalize_utm(keys.get("medium"))
            camp = normalize_utm(keys.get("campaign"))
            discount = normalize_utm(keys.get("discount_code"))

            matched = set(full_key_to_rows.get((src, med, camp), ()))
            matched.update(source_medium_to_rows.get((src, med), ()))
            matched.update(source_campaign_to_rows.get((src, camp), ()))
            matched.update(source_only_to_rows.get(src, ()))
            if discount:
                for pattern, matching_rows in discount_patterns:
                    if pattern.search(discount):
                        matched.update(matching_rows)
            if not matched:
                continue
            if group.get("bad_total_count") or group.get("bad_date_count"):
                raise ValueError("Matched order contains an invalid date_paid or total")
            day = keys.get("day")
            if day is None:
                raise ValueError("MongoDB returned null reporting date")
            if day < start_day.isoformat() or day > end_day.isoformat():
                raise ValueError("MongoDB returned a date outside the requested window")
            amount = _decimal(group["total"])
            if include_counts:
                order_count = group.get("order_count")
                if not isinstance(order_count, int) or isinstance(order_count, bool) or order_count < 1:
                    raise ValueError("MongoDB returned invalid order count")
                phone = normalize_customer_phone(keys.get("phone"))
            for row_number in matched:
                results[row_number][day] += amount
                if include_counts:
                    orders[row_number][day] += order_count
                    if phone is not None:
                        customers[row_number][day].add(phone)

    return {
        row.row: RowTotals(
            row=row.row,
            totals=[_decimal_string(results[row.row][day]) for day in days],
            order_counts=[orders[row.row].get(day, 0) for day in days],
            unique_customers=[len(customers[row.row].get(day, ())) for day in days],
        )
        for row in rows
    }


def daily_metrics_by_row(
    collection, rows: list[RowFilter], start_day: date, end_day: date, max_time_ms: int
) -> dict[int, RowTotals]:
    """One read-only aggregation for sales, order count and distinct phones."""
    return _report_by_row(collection, rows, start_day, end_day, max_time_ms,
                          include_counts=True)


def totals_by_row(
    collection, rows: list[RowFilter], start_day: date, end_day: date, max_time_ms: int
) -> dict[int, list[str]]:
    """Compatibility helper for existing sales-only callers."""
    metrics = _report_by_row(collection, rows, start_day, end_day, max_time_ms,
                             include_counts=False)
    return {row: result.totals for row, result in metrics.items()}
